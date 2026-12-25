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


def _looks_like_filesystem_path(text: str) -> bool:
    """只接受盘符、UNC 或 file URL，避免把 ``Book1`` 这类标题解析成当前目录下的文件。"""
    lowered = text.lower()
    if lowered.startswith("file:"):
        return True
    if text.startswith("\\\\"):
        return True
    return len(text) >= 3 and text[0].isalpha() and text[1] == ":"


def _office_display_path_key(display: str) -> str | None:
    """把 Office 显示名或 ``FullName`` 收成可比较的路径键。不是文件路径时返回 ``None``。"""
    text = display.replace("\x00", "").strip()
    if text.startswith("!"):
        text = text[1:].strip()
    if not _looks_like_filesystem_path(text):
        return None
    return _path_key(text)


def _document_path_key(doc: Any) -> str | None:
    """读取已打开文档的路径键。读不到，或只是未保存标题时返回 ``None``。"""
    try:
        full_name = str(doc.FullName)
    except Exception:  # noqa: BLE001
        _LOG.debug("读取已打开文档路径失败", exc_info=True)
        return None
    return _office_display_path_key(full_name)


def _exclusive_denial_means_locked(winerror: int) -> bool:
    """独占打开失败时，只有共享冲突或拒绝访问才表示别的程序正占用该文件。"""
    return winerror in _LOCKED_WINERRORS


def snapshot_running_office_path_keys() -> set[str]:
    """
    当前 Word / Excel 已打开文档的路径键。

    只收录能对上具体文件路径的文档。同一个 Excel 里开着另一个工作簿，
    不会变成「所有 xlsx 都算打开」。枚举失败时返回空集，调用方再靠独占打开兜底。
    """
    try:
        return _collect_running_office_path_keys()
    except Exception:  # noqa: BLE001
        _LOG.debug("枚举已打开的 Office 文档失败", exc_info=True)
        return set()


def _collect_running_office_path_keys() -> set[str]:
    keys: set[str] = set()
    for display in _rot_file_display_names():
        key = _office_display_path_key(display)
        if key:
            keys.add(key)
    for doc in _active_office_documents():
        key = _document_path_key(doc)
        if key:
            keys.add(key)
    return keys


def _rot_file_display_names() -> list[str]:
    """正在运行对象表里的显示名。取不到时返回空列表，不启动 Office。"""
    try:
        import pythoncom
    except ImportError:
        return []
    try:
        context = pythoncom.CreateBindCtx(0)
        running = pythoncom.GetRunningObjectTable()
    except Exception:  # noqa: BLE001
        _LOG.debug("无法枚举正在运行的 Office 文档", exc_info=True)
        return []
    names: list[str] = []
    for moniker in running:
        try:
            names.append(str(moniker.GetDisplayName(context, None)))
        except Exception:  # noqa: BLE001
            continue
    return names


def _active_office_documents() -> list[Any]:
    """已经在运行的 Word 文档和 Excel 工作簿。没启动过的程序不会被拉起来。"""
    documents: list[Any] = []
    documents.extend(_documents_from_active_app("Word.Application", "Documents"))
    documents.extend(_documents_from_active_app("Excel.Application", "Workbooks"))
    return documents


def is_open_in_external_app(
    path: Path,
    *,
    settle_retries: int = 2,
    running_keys: set[str] | None = None,
) -> bool:
    """
    判断这个文件是否仍被外部程序打开着。

    Office 是否打开，只认「正在运行的文档路径就是这个文件」。
    同一个 Excel 进程里开着别的工作簿，不能把本文件算成未关闭。
    路径对不上时，再试独占打开；只有共享冲突或拒绝访问才算被占用。

    ``running_keys`` 可传入 :func:`snapshot_running_office_path_keys` 的结果，
    一次退出检查里复用同一份枚举，避免每个文件都去问一次 Word / Excel。

    Word 关闭后句柄可能短暂残留；``settle_retries`` 在 Office 路径未命中时
    短暂重试独占打开，减轻「文件已关仍提示未关闭」的误报。
    """
    if _marked_open_by_office(path, running_keys):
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


def _marked_open_by_office(path: Path, running_keys: set[str] | None) -> bool:
    """这个路径是否出现在已打开的 Office 文档里。"""
    if running_keys is not None:
        return _path_key(path) in running_keys
    return _path_matches_running_office_document(path)


def _path_matches_running_office_document(path: Path) -> bool:
    """该路径是否就是某个已打开 Office 文档的 ``FullName``。

    运行对象表对不上路径时，活动进程会返回全部已打开文档。
    不能把「列表非空」当成这个文件仍打开。
    """
    try:
        documents = _running_documents_for(path)
    except Exception:  # noqa: BLE001
        _LOG.debug("检查 Office 打开状态失败: %s", path, exc_info=True)
        return False
    target = _path_key(path)
    for doc in documents:
        if _document_path_key(doc) == target:
            return True
    return False


def _can_open_exclusively(path: Path) -> bool:
    """
    以「不共享写」的方式打开文件，成功表示没有其它程序持有写入句柄。

    非 Windows、检测过程本身失败，或失败原因不是共享冲突/拒绝访问时返回 ``True``，
    避免把「文件不存在」这类错误当成仍被 Word / Excel 打开。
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
            err = ctypes.get_last_error()
            if _exclusive_denial_means_locked(err):
                return False
            _LOG.debug("独占打开失败但不是文件占用: %s winerror=%s", path, err)
            return True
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
    "snapshot_running_office_path_keys",
]
