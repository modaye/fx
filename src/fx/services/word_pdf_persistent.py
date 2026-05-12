"""
Windows 下通过 pywin32 常驻 ``Word.Application`` 执行 docx→PDF。

COM 必须在**固定 STA 线程**上调用；本模块使用单后台线程 + 队列串行执行转换，
空闲超时后 ``Quit`` Word 释放资源，下次转换再启动（仍避免 docx2pdf 每次冷启动脚本的开销路径差异）。

非 Windows 或未安装 pywin32 时，对外接口表现为不可用，由调用方回退 ``docx2pdf``。
"""

from __future__ import annotations

import queue
import sys
import threading
from pathlib import Path
from typing import Callable

from loguru import logger

# Word ``WdExportFormat``：PDF
_WD_EXPORT_FORMAT_PDF = 17

# ``WdAlertLevel``：wdAlertsNone — 禁止警报框阻塞自动化
_WD_ALERTS_NONE = 0

# Office ``MsoAutomationSecurity``：强制禁用宏
_MSO_AUTOMATION_SECURITY_FORCE_DISABLE_MACROS = 3

# ``WdWindowState``：最小化主窗口，减轻启动瞬间闪屏（配合 ``Visible=False``）
_WD_WINDOW_STATE_MINIMIZE = 2

# 常见可恢复 COM 失败：进程已死或 RPC 代理失效，丢弃 ``Word.Application`` 后重建即可重试
_HRESULT_RPC_E_DISCONNECTED = -2147417848  # 0x80010108
_HRESULT_RPC_SERVER_UNAVAILABLE = -2147023174  # 0x800706BA

_DEFAULT_IDLE_RELEASE_SEC = 300
_SHUTDOWN = object()


def _normalize_hresult(hr: int) -> int:
    """将 pywin32 可能返回的无符号 HRESULT 转为带符号 32 位整数，便于与常量比较。"""
    hr = int(hr)
    if hr > 0x7FFFFFFF:
        return hr - 0x100000000
    return hr


def _is_recoverable_word_com_error(exc: BaseException) -> bool:
    """
    判断是否应在丢弃 ``Word.Application`` 引用后重建并重试一次。

    与「未隐藏窗口」无关；多为 Word 异常退出、用户结束进程或 RPC 层失效。
    """
    if sys.platform != "win32":
        return False
    try:
        import pythoncom
    except ImportError:
        return False
    if not isinstance(exc, pythoncom.com_error):
        return False
    hr = _normalize_hresult(exc.args[0])
    return hr in (
        _HRESULT_RPC_E_DISCONNECTED,
        _HRESULT_RPC_SERVER_UNAVAILABLE,
    )


class _Job:
    __slots__ = ("docx", "pdf", "progress", "done", "error")

    def __init__(
        self,
        docx: Path,
        pdf: Path,
        progress: Callable[[str], None] | None,
    ) -> None:
        self.docx = docx
        self.pdf = pdf
        self.progress = progress
        self.done = threading.Event()
        self.error: list[BaseException] = []


class PersistentWordPdfBridge:
    """
    单例：后台线程持有 COM，队列串行转换。

    - **性能**：连续预览多次时复用同一 Word 进程，省去重复进程启动成本。
    - **局限**：首次转换仍需启动 Word；导出 PDF 本身耗时取决于文档复杂度。
    """

    _instance: PersistentWordPdfBridge | None = None
    _instance_lock = threading.Lock()

    def __init__(self, *, idle_release_seconds: float = _DEFAULT_IDLE_RELEASE_SEC) -> None:
        self._idle_release_seconds = idle_release_seconds
        self._job_queue: queue.Queue[_Job | object] = queue.Queue()
        self._thread: threading.Thread | None = None
        self._shutdown = threading.Event()
        self._word = None
        self._com_ready = threading.Event()

    @classmethod
    def instance(cls) -> PersistentWordPdfBridge:
        with cls._instance_lock:
            if cls._instance is None:
                cls._instance = cls()
                cls._instance._start_worker_thread()
            return cls._instance

    @classmethod
    def is_supported(cls) -> bool:
        """当前进程是否具备启用常驻 Word 的条件。"""
        if sys.platform != "win32":
            return False
        try:
            import pythoncom  # noqa: F401
            import win32com.client  # noqa: F401
        except ImportError:
            return False
        return True

    def convert_blocking(
        self,
        docx_path: Path,
        pdf_path: Path,
        *,
        progress: Callable[[str], None] | None = None,
        timeout_sec: float = 600.0,
    ) -> Path:
        """从任意线程调用：阻塞直至 COM 线程完成或失败。"""
        if not self.is_supported():
            raise RuntimeError("常驻 Word 不可用（非 Windows 或未安装 pywin32）")

        self._com_ready.wait(timeout=30.0)
        if self._thread is None or not self._thread.is_alive():
            raise RuntimeError("Word COM 工作线程未就绪")

        job = _Job(docx_path.resolve(), pdf_path.resolve(), progress)
        self._job_queue.put(job)
        if not job.done.wait(timeout=timeout_sec):
            raise TimeoutError("Word 转 PDF 超时")
        if job.error:
            raise job.error[0]
        return job.pdf

    def shutdown(self, *, join_timeout_sec: float = 30.0) -> None:
        """退出应用时调用：结束队列并释放 Word。"""
        self._shutdown.set()
        self._job_queue.put(_SHUTDOWN)
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=join_timeout_sec)
        self._thread = None
        with self.__class__._instance_lock:
            self.__class__._instance = None

    def _start_worker_thread(self) -> None:
        self._thread = threading.Thread(target=self._com_thread_main, name="fx-word-pdf-com", daemon=True)
        self._thread.start()

    def _com_thread_main(self) -> None:
        try:
            import pythoncom

            pythoncom.CoInitialize()
        except Exception as e:  # noqa: BLE001
            logger.warning("Word COM 初始化失败: {}", e)
            self._com_ready.set()
            return

        try:
            self._com_ready.set()
            while not self._shutdown.is_set():
                try:
                    item = self._job_queue.get(timeout=self._idle_release_seconds)
                except queue.Empty:
                    self._release_word_process()
                    continue

                if item is _SHUTDOWN:
                    break

                assert isinstance(item, _Job)
                try:
                    self._run_export_job(item)
                except BaseException as e:  # noqa: BLE001
                    item.error.append(e)
                finally:
                    item.done.set()

            self._release_word_process()
        finally:
            try:
                import pythoncom

                pythoncom.CoUninitialize()
            except Exception:  # noqa: BLE001
                pass

    def _apply_word_automation_guardrails(self, w: object) -> None:
        """
        抑制界面刷新与各类对话框，避免 Word 在前台弹窗导致自动化卡住。

        - 禁止屏幕/UI 更新（减轻闪烁与部分交互）
        - 禁止警报（另存为、损坏修复提示等）
        - 强制禁用宏与安全提示中对宏的处理分支
        - 全局选项：不确认格式转换、不在打开时更新链接（减少悬停提示）
        """
        try:
            w.Visible = False
        except Exception:  # noqa: BLE001
            pass
        try:
            w.DisplayAlerts = _WD_ALERTS_NONE
        except Exception:  # noqa: BLE001
            pass
        try:
            w.ScreenUpdating = False
        except Exception:  # noqa: BLE001
            pass
        try:
            w.AutomationSecurity = _MSO_AUTOMATION_SECURITY_FORCE_DISABLE_MACROS
        except Exception:  # noqa: BLE001
            pass
        try:
            w.ShowStartupDialog = False
        except Exception:  # noqa: BLE001
            pass
        try:
            opts = w.Options
            opts.ConfirmConversions = False
            opts.UpdateLinksAtOpen = False
        except Exception:  # noqa: BLE001
            pass
        # 主窗口最小化 + 隐藏已有文档窗口，减轻「闪一下 Word」与任务栏感知
        try:
            w.WindowState = _WD_WINDOW_STATE_MINIMIZE
            w.FeatureInstall = 0
        except Exception:  # noqa: BLE001
            pass
        try:
            windows = w.Windows
            n = int(windows.Count)
            for i in range(1, n + 1):
                try:
                    windows(i).Visible = False
                except Exception:  # noqa: BLE001
                    pass
        except Exception:  # noqa: BLE001
            pass

    def _drop_word_com(self) -> None:
        """丢弃失效的 ``Word.Application`` 引用（不调用 ``Quit``，避免对已退出进程再发 RPC）。"""
        self._word = None

    @staticmethod
    def _word_com_alive(w: object) -> bool:
        """轻量探测 COM 代理是否仍指向存活进程。"""
        try:
            _ = w.Name
            return True
        except Exception:  # noqa: BLE001
            return False

    def _ensure_word(self) -> None:
        if self._word is not None and not self._word_com_alive(self._word):
            logger.debug("Word.Application COM 已失效，将重新 Dispatch")
            self._drop_word_com()
        if self._word is not None:
            try:
                self._apply_word_automation_guardrails(self._word)
            except Exception:  # noqa: BLE001
                pass
            return
        import win32com.client

        logger.debug("启动 Word.Application（常驻转换）")
        w = win32com.client.DispatchEx("Word.Application")
        self._apply_word_automation_guardrails(w)
        self._word = w

    def _release_word_process(self) -> None:
        if self._word is None:
            return
        try:
            logger.debug("空闲超时或关闭：退出 Word.Application")
            self._word.Quit(SaveChanges=False)
        except Exception as e:  # noqa: BLE001
            logger.debug("Word.Quit: {}", e)
        finally:
            self._word = None

    def _run_export_job(self, job: _Job) -> None:
        """执行一次转换；遇 RPC 断开等可恢复错误时丢弃 Word 实例并重试一轮。"""
        docx = job.docx
        pdf = job.pdf
        if not docx.is_file():
            raise FileNotFoundError(f"找不到 Word 文档: {docx}")

        if job.progress:
            job.progress("Word：准备引擎…")

        for attempt in range(2):
            try:
                self._run_export_job_once(job)
                return
            except BaseException as e:  # noqa: BLE001
                if attempt == 0 and _is_recoverable_word_com_error(e):
                    logger.warning(
                        "Word COM 异常（进程断开或 RPC 失效），将丢弃实例并重试一次: {}",
                        e,
                    )
                    self._drop_word_com()
                    continue
                raise

    def _run_export_job_once(self, job: _Job) -> None:
        """单次打开→导出→关闭；调用方保证已在 COM 线程内。"""
        docx = job.docx
        pdf = job.pdf

        self._ensure_word()
        assert self._word is not None
        self._apply_word_automation_guardrails(self._word)

        if job.progress:
            job.progress("Word：打开文档…")

        doc = self._word.Documents.Open(
            FileName=str(docx),
            ConfirmConversions=False,
            ReadOnly=True,
            AddToRecentFiles=False,
            Visible=False,
            OpenAndRepair=False,
        )
        export_err: BaseException | None = None
        try:
            pdf.parent.mkdir(parents=True, exist_ok=True)
            if pdf.exists():
                try:
                    pdf.unlink()
                except OSError:
                    pass

            if job.progress:
                job.progress("Word：导出 PDF…")

            try:
                doc.ExportAsFixedFormat(
                    OutputFileName=str(pdf),
                    ExportFormat=_WD_EXPORT_FORMAT_PDF,
                    OpenAfterExport=False,
                )
            except BaseException as ex:  # noqa: BLE001
                export_err = ex
                raise
        finally:
            try:
                doc.Close(SaveChanges=False)
            except BaseException as close_err:  # noqa: BLE001
                logger.debug("Word Document.Close: {}", close_err)
                if export_err is not None and _is_recoverable_word_com_error(close_err):
                    raise export_err from close_err
                raise

        if not pdf.is_file():
            raise FileNotFoundError(f"未生成 PDF: {pdf}")

        if job.progress:
            job.progress("Word：转换完成")


def try_convert_with_persistent_word(
    docx_path: Path,
    pdf_path: Path,
    *,
    progress: Callable[[str], None] | None = None,
) -> Path | None:
    """
    尝试使用常驻 Word 转换。

    Returns:
        成功返回 ``pdf_path``；不可用或未启用时返回 ``None``（调用方回退 docx2pdf）。
    """
    if not PersistentWordPdfBridge.is_supported():
        return None
    try:
        bridge = PersistentWordPdfBridge.instance()
        return bridge.convert_blocking(docx_path, pdf_path, progress=progress)
    except Exception as e:  # noqa: BLE001
        logger.warning("常驻 Word 转 PDF 失败，将尝试 docx2pdf: {}", e)
        return None


def shutdown_persistent_word_pdf_bridge() -> None:
    """应用退出时释放 COM（由 ``QApplication.aboutToQuit`` 调用）。"""
    with PersistentWordPdfBridge._instance_lock:
        inst = PersistentWordPdfBridge._instance
    if inst is not None:
        try:
            inst.shutdown()
        except Exception as e:  # noqa: BLE001
            logger.debug("shutdown_persistent_word_pdf_bridge: {}", e)


__all__ = [
    "PersistentWordPdfBridge",
    "shutdown_persistent_word_pdf_bridge",
    "try_convert_with_persistent_word",
]
