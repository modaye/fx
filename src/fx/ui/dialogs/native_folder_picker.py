"""Windows 原生「多选文件夹」对话框。

背景
----
``QFileDialog`` 在目录模式下只有两条路，各有短板：

* **原生模式**（``QFileDialog.getExistingDirectory``）界面完整——快速访问、最近、
  新建文件夹、搜索、网络位置、面包屑导航全都在——但 Qt 对 ``Directory`` 模式只设置
  ``FOS_PICKFOLDERS``，**没有**叠加 ``FOS_ALLOWMULTISELECT``，并且只用
  ``GetResult`` 取单个结果，所以无法多选；
* **非原生模式**（``DontUseNativeDialog``）可以多选，但侧边栏是 Qt 手绘的静态列表，
  没有「最近」聚合、没有系统网络位置等能力。

本模块直接调用 Qt 原生对话框背后的同一个 COM 控件 ``IFileOpenDialog``，在系统默认
选项上叠加 ``FOS_PICKFOLDERS | FOS_ALLOWMULTISELECT``，再用
``IFileOpenDialog::GetResults`` 取回全部选中目录，于是同时具备「原生界面」与
「多选文件夹」。

稳定性设计
----------
* **无新依赖**：Win32 Shell 接口没有类型库，这里用 ``ctypes`` 按虚表下标调用；
  下标全部来自公开头文件，集中在 ``_FileDialogVtbl`` 等常量类里注明出处；
* **写后回读校验**：设置选项后重新 ``GetOptions``，确认两个关键位真的生效，否则
  视作不可用而不弹出一个「看起来能多选、实际只能选一个」的窗口；
* **取消不是错误**：用户点取消返回 ``ERROR_CANCELLED``，一律折算成空列表；
* **失败必降级**：任何异常都收敛为 ``None``，由调用方回退到 Qt 对话框；最坏情况
  只是回到原有行为，不会让功能消失；
* **引用与内存**：接口指针封装成可 ``with`` 的 :class:`_ComPtr`，``release()`` 幂等，
  ``CoTaskMemFree`` 释放系统分配的字符串；
* **可测试**：底层实现通过 :class:`FolderPickerBackend` 协议注入，选项计算与路径
  去重是纯函数。

参考：``_FILEOPENDIALOGOPTIONS``、``IFileOpenDialog::GetResults``、
``Common Item Dialog``（learn.microsoft.com/windows/win32/shell/common-file-dialog）。
"""

from __future__ import annotations

import ctypes
import sys
import uuid
from collections.abc import Sequence
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, Protocol

from loguru import logger

__all__ = [
    "FolderPickerBackend",
    "NativeFolderPicker",
    "NativeFolderPickerError",
    "Win32FolderDialogBackend",
    "dedupe_paths",
    "merge_folder_options",
]


# --------------------------------------------------------------------------- #
# 常量
# --------------------------------------------------------------------------- #

_IS_WINDOWS: Final = sys.platform == "win32"

_CLSCTX_INPROC_SERVER: Final = 0x1
_COINIT_APARTMENTTHREADED: Final = 0x2

_S_OK: Final = 0
_S_FALSE: Final = 1
_RPC_E_CHANGED_MODE: Final = -2147417850  # 0x80010106：线程已以 MTA 初始化
_ERROR_CANCELLED: Final = -2147023673  # HRESULT_FROM_WIN32(ERROR_CANCELLED)

# _FILEOPENDIALOGOPTIONS
_FOS_NOCHANGEDIR: Final = 0x00000008
_FOS_PICKFOLDERS: Final = 0x00000020
_FOS_FORCEFILESYSTEM: Final = 0x00000040
_FOS_ALLOWMULTISELECT: Final = 0x00000200
_FOS_PATHMUSTEXIST: Final = 0x00000800

# 原生选择文件夹时需要的选项：只列文件夹、允许 Ctrl/Shift 多选、只返回真实路径。
_REQUIRED_FOLDER_BITS: Final = _FOS_PICKFOLDERS | _FOS_ALLOWMULTISELECT

_SIGDN_FILESYSPATH: Final = 0x80058000


class NativeFolderPickerError(RuntimeError):
    """原生文件夹对话框调用失败。"""


# --------------------------------------------------------------------------- #
# COM 基础结构
# --------------------------------------------------------------------------- #


class _GUID(ctypes.Structure):
    """``GUID`` / ``IID`` / ``CLSID`` 的二进制布局。"""

    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


class _IUnknownVtbl:
    """``IUnknown`` 的虚表位置。"""

    QUERY_INTERFACE = 0
    ADD_REF = 1
    RELEASE = 2


class _IModalWindowVtbl:
    """``IModalWindow``：``Show`` 紧接 ``IUnknown`` 之后。"""

    SHOW = 3


class _FileDialogVtbl:
    """``IFileDialog`` 的虚表位置（``IModalWindow`` 之后）。"""

    SET_FILE_TYPES = 4
    SET_FILE_TYPE_INDEX = 5
    GET_FILE_TYPE_INDEX = 6
    ADVISE = 7
    UNADVISE = 8
    SET_OPTIONS = 9
    GET_OPTIONS = 10
    SET_DEFAULT_FOLDER = 11
    SET_FOLDER = 12
    GET_FOLDER = 13
    GET_CURRENT_SELECTION = 14
    SET_FILE_NAME = 15
    GET_FILE_NAME = 16
    SET_TITLE = 17


class _FileOpenDialogVtbl:
    """``IFileOpenDialog`` 在 ``IFileDialog`` 之后追加的方法。"""

    GET_RESULTS = 27
    GET_SELECTED_ITEMS = 28


class _ShellItemVtbl:
    """``IShellItem`` 的虚表位置。"""

    BIND_TO_HANDLER = 3
    GET_PARENT = 4
    GET_DISPLAY_NAME = 5
    GET_ATTRIBUTES = 6
    COMPARE = 7


class _ShellItemArrayVtbl:
    """``IShellItemArray`` 的虚表位置。"""

    BIND_TO_HANDLER = 3
    GET_PROPERTY_STORE = 4
    GET_PROPERTY_DESCRIPTION_LIST = 5
    GET_ATTRIBUTES = 6
    GET_COUNT = 7
    GET_ITEM_AT = 8
    ENUM_ITEMS = 9


def _com_method(
    pointer: ctypes.c_void_p,
    index: int,
    argtypes: tuple[Any, ...],
) -> Any:
    """取 ``pointer`` 虚表中第 ``index`` 个方法的可调用原型。"""
    vtable = ctypes.cast(
        pointer, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))
    ).contents
    prototype = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *argtypes)
    return prototype(vtable[index])


class _ComPtr:
    """极简 COM 接口指针：按虚表偏移调用方法，并负责 ``Release``。"""

    __slots__ = ("_ptr",)

    def __init__(self, raw: int | None) -> None:
        self._ptr = ctypes.c_void_p(raw or 0)

    @property
    def handle(self) -> ctypes.c_void_p:
        """供需要一个 ``void*`` 形参的 COM 方法直接透传。"""
        return self._ptr

    def __bool__(self) -> bool:
        return bool(self._ptr.value)

    def __enter__(self) -> _ComPtr:
        return self

    def __exit__(self, *_exc_info: object) -> None:
        self.release()

    def _call(
        self,
        index: int,
        argtypes: tuple[Any, ...],
        args: tuple[Any, ...],
    ) -> int:
        """调用虚表方法并返回 HRESULT（不做成功性判断）。"""
        if not self._ptr:
            raise NativeFolderPickerError("COM 接口指针已释放")
        return int(_com_method(self._ptr, index, argtypes)(self._ptr, *args))

    def _invoke(
        self,
        index: int,
        argtypes: tuple[Any, ...],
        args: tuple[Any, ...],
    ) -> None:
        """调用虚表方法，失败即抛出 :class:`NativeFolderPickerError`。"""
        hresult = self._call(index, argtypes, args)
        if hresult < _S_OK:
            raise NativeFolderPickerError(
                f"COM 方法 #{index} 调用失败：{_hresult_text(hresult)}"
            )

    def release(self) -> None:
        """释放接口引用；重复调用安全。"""
        if not self._ptr:
            return
        pointer = self._ptr
        self._ptr = ctypes.c_void_p()
        _com_method(pointer, _IUnknownVtbl.RELEASE, ())(pointer)


class _ShellItem(_ComPtr):
    """``IShellItem``：这里只用到「取文件系统路径」。"""

    def filesystem_path(self) -> Path | None:
        """返回该项的文件系统路径；非文件系统项返回 ``None``。"""
        buffer = wintypes.LPWSTR()
        self._invoke(
            _ShellItemVtbl.GET_DISPLAY_NAME,
            (wintypes.DWORD, ctypes.POINTER(wintypes.LPWSTR)),
            (wintypes.DWORD(_SIGDN_FILESYSPATH), ctypes.byref(buffer)),
        )
        if not buffer:
            return None
        try:
            text = buffer.value
        finally:
            _co_task_mem_free(buffer)
        return Path(text) if text else None


class _ShellItemArray(_ComPtr):
    """``IShellItemArray``：多选结果集合。"""

    def count(self) -> int:
        """选中项数量。"""
        value = wintypes.DWORD()
        self._invoke(
            _ShellItemArrayVtbl.GET_COUNT,
            (ctypes.POINTER(wintypes.DWORD),),
            (ctypes.byref(value),),
        )
        return int(value.value)

    def item(self, index: int) -> _ShellItem:
        """第 ``index`` 项；所有权转交调用方，需自行 ``release()``。"""
        raw = ctypes.c_void_p()
        self._invoke(
            _ShellItemArrayVtbl.GET_ITEM_AT,
            (wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p)),
            (wintypes.DWORD(index), ctypes.byref(raw)),
        )
        return _ShellItem(raw.value)


class _FileOpenDialog(_ComPtr):
    """``IFileOpenDialog`` 的最小可用封装。"""

    def set_title(self, title: str) -> None:
        """设置窗口标题。"""
        self._invoke(_FileDialogVtbl.SET_TITLE, (wintypes.LPCWSTR,), (title,))

    def options(self) -> int:
        """读取当前 ``FILEOPENDIALOGOPTIONS``。"""
        value = wintypes.DWORD()
        self._invoke(
            _FileDialogVtbl.GET_OPTIONS,
            (ctypes.POINTER(wintypes.DWORD),),
            (ctypes.byref(value),),
        )
        return int(value.value)

    def set_options(self, options: int) -> None:
        """覆盖 ``FILEOPENDIALOGOPTIONS``（不是按位叠加，调用方负责合并）。"""
        self._invoke(_FileDialogVtbl.SET_OPTIONS, (wintypes.DWORD,), (int(options),))

    def set_folder(self, folder: _ShellItem) -> None:
        """设置初始目录。"""
        self._invoke(_FileDialogVtbl.SET_FOLDER, (wintypes.LPVOID,), (folder.handle,))

    def show(self, owner: int | None) -> int:
        """模态显示对话框，返回 HRESULT（由调用方区分取消与失败）。"""
        return self._call(
            _IModalWindowVtbl.SHOW,
            (wintypes.HWND,),
            (wintypes.HWND(owner or 0),),
        )

    def results(self) -> _ShellItemArray:
        """多选结果；所有权转交调用方。"""
        raw = ctypes.c_void_p()
        self._invoke(
            _FileOpenDialogVtbl.GET_RESULTS,
            (ctypes.POINTER(ctypes.c_void_p),),
            (ctypes.byref(raw),),
        )
        return _ShellItemArray(raw.value)


# --------------------------------------------------------------------------- #
# Win32 绑定
# --------------------------------------------------------------------------- #


def _guid(text: str) -> _GUID:
    return _GUID.from_buffer_copy(uuid.UUID(text).bytes_le)


_CLSID_FILE_OPEN_DIALOG = _guid("{DC1C5A9C-E88A-4DDE-A5A1-60F82A20AEF7}")
_IID_IFILE_OPEN_DIALOG = _guid("{D57C7288-D4AD-4768-BE02-9D969532D960}")
_IID_ISHELL_ITEM = _guid("{43826D1E-E718-42EE-BC55-A1E261C37BFE}")

_ole32: Any = None
_shell32: Any = None

if _IS_WINDOWS:
    _ole32 = ctypes.WinDLL("ole32", use_last_error=True)
    _shell32 = ctypes.WinDLL("shell32", use_last_error=True)

    _ole32.CoInitializeEx.argtypes = [wintypes.LPVOID, wintypes.DWORD]
    _ole32.CoInitializeEx.restype = ctypes.c_long
    _ole32.CoUninitialize.argtypes = []
    _ole32.CoUninitialize.restype = None
    _ole32.CoCreateInstance.argtypes = [
        ctypes.POINTER(_GUID),
        wintypes.LPVOID,
        wintypes.DWORD,
        ctypes.POINTER(_GUID),
        ctypes.POINTER(ctypes.c_void_p),
    ]
    _ole32.CoCreateInstance.restype = ctypes.c_long
    _ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
    _ole32.CoTaskMemFree.restype = None

    _shell32.SHCreateItemFromParsingName.argtypes = [
        wintypes.LPCWSTR,
        wintypes.LPVOID,
        ctypes.POINTER(_GUID),
        ctypes.POINTER(ctypes.c_void_p),
    ]
    _shell32.SHCreateItemFromParsingName.restype = ctypes.c_long


def _hresult_text(hresult: int) -> str:
    return f"0x{hresult & 0xFFFFFFFF:08X}"


def _co_task_mem_free(pointer: Any) -> None:
    if _ole32 is not None and pointer:
        _ole32.CoTaskMemFree(ctypes.cast(pointer, ctypes.c_void_p))


def _co_initialize() -> bool:
    """
    把当前线程初始化为 STA（原生 Shell 对话框要求）。

    返回 ``True`` 表示本次调用**首次**初始化了 COM，结束时需要 ``CoUninitialize``；
    若 Qt 已初始化过（``S_FALSE``）或线程已经处在 MTA（``RPC_E_CHANGED_MODE``），
    返回 ``False``，清理工作由原初始化方负责。
    """
    hresult = int(_ole32.CoInitializeEx(None, _COINIT_APARTMENTTHREADED))
    if hresult == _S_OK:
        return True
    if hresult in (_S_FALSE, _RPC_E_CHANGED_MODE):
        return False
    raise NativeFolderPickerError(f"CoInitializeEx 失败：{_hresult_text(hresult)}")


def _create_dialog() -> _FileOpenDialog:
    """创建 ``CLSID_FileOpenDialog`` 实例。"""
    raw = ctypes.c_void_p()
    hresult = int(
        _ole32.CoCreateInstance(
            ctypes.byref(_CLSID_FILE_OPEN_DIALOG),
            None,
            _CLSCTX_INPROC_SERVER,
            ctypes.byref(_IID_IFILE_OPEN_DIALOG),
            ctypes.byref(raw),
        )
    )
    if hresult < _S_OK or not raw.value:
        raise NativeFolderPickerError(f"创建文件对话框失败：{_hresult_text(hresult)}")
    return _FileOpenDialog(raw.value)


def _folder_item(start_dir: Path | None) -> _ShellItem | None:
    """把起始目录解析成 ``IShellItem``；目录无效时安静地返回 ``None``。"""
    if start_dir is None:
        return None
    try:
        if not Path(start_dir).is_dir():
            return None
    except OSError:
        return None
    raw = ctypes.c_void_p()
    hresult = int(
        _shell32.SHCreateItemFromParsingName(
            str(start_dir),
            None,
            ctypes.byref(_IID_ISHELL_ITEM),
            ctypes.byref(raw),
        )
    )
    if hresult < _S_OK or not raw.value:
        logger.debug("起始目录无法解析为 Shell 项：{}", start_dir)
        return None
    return _ShellItem(raw.value)


# --------------------------------------------------------------------------- #
# 选项与结果处理（纯函数，便于单元测试）
# --------------------------------------------------------------------------- #


def merge_folder_options(existing: int) -> int:
    """
    在系统默认选项上叠加「只选文件夹 + 允许多选」。

    ``FOS_ALLOWMULTISELECT`` 正是 Qt 在目录模式下漏掉的那一位；少了它，原生对话框
    只能选一个目录。``FOS_FORCEFILESYSTEM`` 保证 ``GetResults`` 返回的都是真实路径，
    避免「此电脑」「网络」这类虚拟节点混入。
    """
    return int(existing) | (
        _REQUIRED_FOLDER_BITS
        | _FOS_FORCEFILESYSTEM
        | _FOS_PATHMUSTEXIST
        | _FOS_NOCHANGEDIR
    )


def _paths_from_results(dialog: _FileOpenDialog) -> list[Path]:
    """读取 ``GetResults`` 的全部文件系统路径。"""
    with dialog.results() as items:
        paths: list[Path] = []
        for index in range(items.count()):
            with items.item(index) as item:
                path = item.filesystem_path()
            if path is not None:
                paths.append(path)
        return paths


def dedupe_paths(raw: Sequence[str | Path]) -> list[Path]:
    """去空、去重，并保持用户选择的原始顺序。"""
    seen: set[str] = set()
    out: list[Path] = []
    for item in raw:
        text = str(item).strip()
        if not text:
            continue
        path = Path(text)
        try:
            key = str(path.resolve()) if path.exists() else str(path)
        except OSError:
            key = str(path)
        if key in seen:
            continue
        seen.add(key)
        out.append(path)
    return out


# --------------------------------------------------------------------------- #
# 后端与对外接口
# --------------------------------------------------------------------------- #


class FolderPickerBackend(Protocol):
    """
    真正弹出系统对话框的底层实现（可注入替身便于测试）。

    ``select`` 的返回值约定：

    * ``None``：当前平台或环境不支持，调用方应回退到其它对话框；
    * ``[]``：用户取消；
    * ``[...]``：用户选中的目录。
    """

    def select(
        self,
        owner: int | None,
        *,
        title: str,
        start_dir: Path | None,
    ) -> list[Path] | None:
        """弹出对话框并返回选中目录。"""
        ...


@dataclass(frozen=True, slots=True)
class _PickerRequest:
    """一次选择请求的参数。"""

    owner: int | None = None
    title: str = ""
    start_dir: Path | None = None


class Win32FolderDialogBackend:
    """
    用 Win32 Common Item Dialog 实现的多选文件夹对话框。

    界面与系统「打开」对话框完全一致，因此快速访问、最近、新建文件夹、搜索、
    网络位置等能力都由系统提供。
    """

    def select(
        self,
        owner: int | None,
        *,
        title: str = "",
        start_dir: Path | None = None,
    ) -> list[Path] | None:
        if not _IS_WINDOWS:
            return None
        try:
            needs_cleanup = _co_initialize()
        except NativeFolderPickerError as exc:
            logger.debug("COM 初始化失败，回退 Qt 对话框：{}", exc)
            return None
        try:
            return self._select(_PickerRequest(owner, title, start_dir))
        finally:
            if needs_cleanup:
                _ole32.CoUninitialize()

    def _select(self, request: _PickerRequest) -> list[Path] | None:
        try:
            dialog = _create_dialog()
        except NativeFolderPickerError as exc:
            logger.debug("原生文件对话框创建失败，回退 Qt 对话框：{}", exc)
            return None
        try:
            return self._run(dialog, request)
        except NativeFolderPickerError as exc:
            logger.warning("原生文件夹对话框调用失败，回退 Qt 对话框：{}", exc)
            return None
        finally:
            dialog.release()

    def _run(self, dialog: _FileOpenDialog, request: _PickerRequest) -> list[Path] | None:
        if request.title:
            dialog.set_title(request.title)
        dialog.set_options(merge_folder_options(dialog.options()))
        if not self._multi_select_is_active(dialog):
            logger.info("当前系统不支持原生多选文件夹，回退 Qt 对话框")
            return None
        self._apply_start_dir(dialog, request.start_dir)
        hresult = dialog.show(request.owner)
        if hresult == _ERROR_CANCELLED:
            return []
        if hresult < _S_OK:
            raise NativeFolderPickerError(
                f"显示文件对话框失败：{_hresult_text(hresult)}"
            )
        return _paths_from_results(dialog)

    @staticmethod
    def _multi_select_is_active(dialog: _FileOpenDialog) -> bool:
        """
        回读选项，确认「文件夹 + 多选」两位真的生效。

        某些精简系统或第三方 Shell 替换会吞掉 ``FOS_ALLOWMULTISELECT``；这种情况下
        继续弹窗会得到一个只能选一个目录的窗口，让用户以为多选坏了，因此宁可回退。
        """
        try:
            effective = dialog.options()
        except NativeFolderPickerError:
            logger.debug("回读对话框选项失败", exc_info=True)
            return False
        return (effective & _REQUIRED_FOLDER_BITS) == _REQUIRED_FOLDER_BITS

    @staticmethod
    def _apply_start_dir(dialog: _FileOpenDialog, start_dir: Path | None) -> None:
        folder = _folder_item(start_dir)
        if folder is None:
            return
        try:
            dialog.set_folder(folder)
        except NativeFolderPickerError:
            logger.debug("设置起始目录失败，使用系统默认位置：{}", start_dir, exc_info=True)
        finally:
            folder.release()


class NativeFolderPicker:
    """
    系统原生「多选文件夹」选择器。

    用法::

        picker = NativeFolderPicker(
            owner=hwnd, title="选择文件夹（可多选）", start_dir=Path.home()
        )
        folders = picker.show()
        if folders is None:      # 当前环境不支持，请自行回退
            ...
        elif not folders:        # 用户取消
            ...
    """

    def __init__(
        self,
        *,
        owner: int | None = None,
        title: str = "",
        start_dir: Path | None = None,
        backend: FolderPickerBackend | None = None,
    ) -> None:
        self._owner = owner
        self._title = title
        self._start_dir = start_dir
        self._backend = backend if backend is not None else Win32FolderDialogBackend()

    def show(self) -> list[Path] | None:
        """弹出对话框：返回去重后的路径；取消返回 ``[]``；不支持返回 ``None``。"""
        chosen = self._backend.select(
            self._owner,
            title=self._title,
            start_dir=self._start_dir,
        )
        if chosen is None:
            return None
        return dedupe_paths(chosen)
