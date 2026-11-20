"""从已经打开的 Word / Excel 读取正在编辑的文档。

外部程序保存后，本机文件往往仍被独占，普通 ``read_bytes`` 会得到共享冲突。
这里只附着到**已经在运行**的 Office 进程，把对应文档另存成副本再读取，
不会另外启动 Word 或 Excel。
"""

from __future__ import annotations

import io
import logging
import os
import tempfile
import zipfile
from pathlib import Path, PureWindowsPath
from typing import Any, Protocol

_LOG = logging.getLogger(__name__)

_ZIP_SUFFIXES = {".docx", ".docm", ".xlsx", ".xlsm"}
_OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_OLE_SUFFIXES = {".doc", ".xls"}
# ACCESS_DENIED、SHARING_VIOLATION、LOCK_VIOLATION
_LOCKED_WINERRORS = {5, 32, 33}


class _SaveCopyDocument(Protocol):
    """已打开的 Word 文档或 Excel 工作簿。"""

    FullName: str

    def SaveCopyAs(self, filename: str) -> None:
        """另存副本，不改变用户正在编辑的那个文件。"""


def is_file_locked(exc: BaseException) -> bool:
    """判断读取失败是不是因为外部程序正占用该文件。"""
    if isinstance(exc, PermissionError):
        return True
    winerror = getattr(exc, "winerror", None)
    return winerror in _LOCKED_WINERRORS


def office_snapshot_is_complete(filename: str, data: bytes) -> bool:
    """
    判断读到的字节是否已经是一份完整的 Office 文件。

    保存过程中可能先看到空文件或写了一半的压缩包，这种内容不能写回工作区。
    """
    if not data:
        return False
    suffix = PureWindowsPath(filename).suffix.lower()
    if suffix in _ZIP_SUFFIXES:
        return zipfile.is_zipfile(io.BytesIO(data))
    if suffix in _OLE_SUFFIXES:
        return data.startswith(_OLE_MAGIC)
    return True


def load_external_edit_bytes(path: Path) -> bytes | None:
    """
    读取外部编辑后的文件内容。

    能直接读到完整内容时用磁盘上的字节。文件被 Word/Excel 独占时，改为从
    已打开的进程另存副本。内容还不完整、或占用中又取不到副本时返回 ``None``，
    调用方应稍后重试，不要把半成品写进工作区。

    文件不存在等其它 ``OSError`` 会原样抛出。
    """
    try:
        data = path.read_bytes()
    except OSError as exc:
        if not is_file_locked(exc):
            raise
        data = read_locked_office_document(path)
        if data is None:
            return None
    if not office_snapshot_is_complete(path.name, data):
        return None
    return data


def read_locked_office_document(
    path: Path,
    *,
    documents: list[_SaveCopyDocument] | None = None,
) -> bytes | None:
    """
    在已打开的 Word/Excel 中按路径找到文档，另存副本并返回字节。

    ``documents`` 仅用于测试注入。省略时枚举本机正在运行的 Office 文档。
    """
    opened = documents if documents is not None else _running_documents_for(path)
    return _save_copy_from_documents(path, opened)


def _save_copy_from_documents(path: Path, documents: list[_SaveCopyDocument]) -> bytes | None:
    target = _path_key(path)
    for doc in documents:
        try:
            full_name = str(doc.FullName)
        except Exception:
            _LOG.debug("读取已打开文档路径失败", exc_info=True)
            continue
        if _path_key(full_name) != target:
            continue
        dest = _new_copy_path(path)
        try:
            doc.SaveCopyAs(str(dest))
            return dest.read_bytes()
        except Exception:
            _LOG.warning("从已打开的 Office 文档另存副本失败: %s", path, exc_info=True)
            return None
        finally:
            dest.unlink(missing_ok=True)
    return None


def _running_documents_for(path: Path) -> list[Any]:
    """只查找已经打开的文档，不启动新的 Word/Excel。"""
    suffix = path.suffix.lower()
    if suffix in {".docx", ".docm", ".doc"}:
        programs = (("Word.Application", "Documents"),)
    elif suffix in {".xlsx", ".xlsm", ".xls"}:
        programs = (("Excel.Application", "Workbooks"),)
    else:
        return []
    found = _documents_from_running_object_table(path)
    if found:
        return found
    collected: list[Any] = []
    for prog_id, collection_name in programs:
        collected.extend(_documents_from_active_app(prog_id, collection_name))
    return collected


def _documents_from_running_object_table(path: Path) -> list[Any]:
    try:
        import pythoncom
        import win32com.client
    except ImportError:
        return []
    target = _path_key(path)
    try:
        context = pythoncom.CreateBindCtx(0)
        running = pythoncom.GetRunningObjectTable()
    except Exception:
        _LOG.debug("无法枚举正在运行的 Office 文档", exc_info=True)
        return []
    matched: list[Any] = []
    for moniker in running:
        try:
            display = moniker.GetDisplayName(context, None)
        except Exception:
            continue
        if _path_key(display) != target:
            continue
        try:
            unknown = moniker.BindToObject(context, None, pythoncom.IID_IDispatch)
            matched.append(win32com.client.Dispatch(unknown))
        except Exception:
            _LOG.debug("绑定已打开文档失败: %s", display, exc_info=True)
    return matched


def _documents_from_active_app(prog_id: str, collection_name: str) -> list[Any]:
    try:
        import win32com.client
    except ImportError:
        return []
    try:
        app = win32com.client.GetActiveObject(prog_id)
        collection = getattr(app, collection_name)
        count = int(collection.Count)
    except Exception:
        return []
    documents: list[Any] = []
    for index in range(1, count + 1):
        try:
            documents.append(collection.Item(index))
        except Exception:
            _LOG.debug("读取 %s 第 %s 个文档失败", prog_id, index, exc_info=True)
    return documents


def _new_copy_path(source: Path) -> Path:
    fd, name = tempfile.mkstemp(prefix="fx_office_copy_", suffix=source.suffix or ".tmp")
    os.close(fd)
    dest = Path(name)
    dest.unlink(missing_ok=True)
    return dest


def _path_key(path: str | Path) -> str:
    text = str(path).strip()
    if text.lower().startswith("file:///"):
        text = text[8:]
    text = text.replace("/", "\\")
    try:
        text = str(Path(text).resolve())
    except OSError:
        pass
    return os.path.normcase(text)


def is_open_in_external_app(path: Path, *, settle_retries: int = 2) -> bool:
    """
    判断文件是否仍被外部程序（如 Word / Excel 窗口）打开着。

    两步判定，任一成立即视为「未关闭」：

    1. 该文件仍出现在 Office 的「正在运行对象表」中（最准确，且不会误判）；
    2. 以独占方式尝试打开失败 —— 说明有别进程序持有文件句柄。

    第 2 步只用于兜底非 Office 程序（如 PDF 阅读器、记事本）；只读打开无法判定占用，
    因此用 ``GENERIC_READ`` + 不共享写的方式实测。

    Word 关闭后句柄可能短暂残留；``settle_retries`` 在 ROT 已无该文档时短暂重试独占打开，
    减轻退出时「文件已关仍提示未关闭」的误报。
    """
    if _path_matches_running_office_document(path):
        return True
    attempts = max(0, settle_retries) + 1
    for index in range(attempts):
        if _can_open_exclusively(path):
            return False
        if index + 1 >= attempts:
            break
        try:
            import time

            time.sleep(0.12)
        except Exception:  # noqa: BLE001
            break
    return True


def _path_matches_running_office_document(path: Path) -> bool:
    """该路径是否为某个已打开 Office 文档的 ``FullName``。"""
    try:
        return bool(_running_documents_for(path))
    except Exception:  # noqa: BLE001
        _LOG.debug("检查 Office 打开状态失败: %s", path, exc_info=True)
        return False


def _can_open_exclusively(path: Path) -> bool:
    """
    以「不共享写」的方式打开文件，成功表示没有其它程序持有写入句柄。

    用 ``os.open`` 便于精确控制共享标志；非 Windows 或检测失败时保守返回 ``True``，
    避免在无相关能力的环境里造成退出误报。
    """
    if os.name != "nt":
        return True
    try:
        import msvcrt  # noqa: F401  # 仅确认平台支持
        import ctypes
        from ctypes import wintypes
    except ImportError:
        return True

    GENERIC_READ = 0x80000000
    OPEN_EXISTING = 3
    FILE_ATTRIBUTE_NORMAL = 0x80
    # 允许读、允许别人读；不允许别人写 —— Office 打开文件时会拒绝这种共享组合。
    FILE_SHARE_READ = 0x00000001

    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        create = kernel32.CreateFileW
        create.restype = wintypes.HANDLE
        create.argtypes = [
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.LPVOID,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.HANDLE,
        ]
        handle = create(
            str(path),
            GENERIC_READ,
            FILE_SHARE_READ,
            None,
            OPEN_EXISTING,
            FILE_ATTRIBUTE_NORMAL,
            None,
        )
        INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
        if handle == INVALID_HANDLE_VALUE or handle is None:
            return False
        kernel32.CloseHandle(handle)
        return True
    except Exception:  # noqa: BLE001
        _LOG.debug("独占打开检测失败，按未占用处理: %s", path, exc_info=True)
        return True


__all__ = [
    "is_file_locked",
    "is_open_in_external_app",
    "load_external_edit_bytes",
    "office_snapshot_is_complete",
    "read_locked_office_document",
]
