"""原生「多选文件夹」对话框的单元测试（不弹出真实窗口）。

覆盖三块：
* 纯函数：选项位合并、路径去重；
* 后端契约：``None`` / ``[]`` / 多路径 三种返回值的语义；
* 降级路径：非 Windows、COM 失败、系统吞掉多选位时都必须回退到 Qt 实现。

真实 ``IFileOpenDialog`` 的交互行为由手工验收覆盖；这里只验证不依赖弹窗的逻辑，
以免 CI 中出现无人值守的模态窗口。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from fx.ui.dialogs import native_folder_picker as nfp
from fx.ui.dialogs.native_folder_picker import (
    NativeFolderPicker,
    Win32FolderDialogBackend,
    dedupe_paths,
    merge_folder_options,
)


# --------------------------------------------------------------------------- #
# 选项合并
# --------------------------------------------------------------------------- #


def test_merge_folder_options_adds_pick_folders_and_multiselect() -> None:
    """必须在系统默认选项上叠加「只选文件夹」与「允许多选」两位。"""
    merged = merge_folder_options(0)

    assert merged & nfp._FOS_PICKFOLDERS
    assert merged & nfp._FOS_ALLOWMULTISELECT


def test_merge_folder_options_keeps_system_defaults() -> None:
    """系统已有选项不能被覆盖掉，否则会丢隐藏文件、只读等默认行为。"""
    system_default = 0x1808  # Windows 11 上 FileOpenDialog 的默认组合

    merged = merge_folder_options(system_default)

    assert merged & system_default == system_default


def test_merge_folder_options_is_idempotent() -> None:
    """重复合并结果不变，便于「读-改-写」以外的场景安全调用。"""
    once = merge_folder_options(0x1808)

    assert merge_folder_options(once) == once


def test_required_bits_cover_multiselect() -> None:
    """``_REQUIRED_FOLDER_BITS`` 就是回读校验的判据，必须包含多选位。"""
    assert nfp._REQUIRED_FOLDER_BITS == (
        nfp._FOS_PICKFOLDERS | nfp._FOS_ALLOWMULTISELECT
    )


# --------------------------------------------------------------------------- #
# 路径去重
# --------------------------------------------------------------------------- #


def test_dedupe_paths_keeps_order_and_drops_blanks() -> None:
    """去空、去重，并保持用户选择顺序。"""
    assert dedupe_paths(["C:/a", "C:/a", "", "  ", "C:/b"]) == dedupe_paths(
        ["C:/a", "C:/b"]
    )


def test_dedupe_paths_prefers_first_occurrence() -> None:
    """重复项保留第一次出现的位置，不让后面的覆盖前面的。"""
    result = dedupe_paths(["C:/first", "C:/second", "C:/first"])

    assert [p.name for p in result] == ["first", "second"]


def test_dedupe_paths_accepts_path_objects(tmp_path: Path) -> None:
    """``Path`` 与字符串混合输入都应正常处理。"""
    target = tmp_path / "ws"

    assert dedupe_paths([target, str(target)]) == [target]


# --------------------------------------------------------------------------- #
# 后端契约与降级
# --------------------------------------------------------------------------- #


class _StubBackend:
    """记录调用参数并返回预设结果的替身后端。"""

    def __init__(self, result: list[Path] | None) -> None:
        self.result = result
        self.calls: list[dict[str, object]] = []

    def select(
        self,
        owner: int | None,
        *,
        title: str = "",
        start_dir: Path | None = None,
    ) -> list[Path] | None:
        self.calls.append({"owner": owner, "title": title, "start_dir": start_dir})
        return self.result


def test_native_picker_returns_deduped_paths() -> None:
    """成功路径：后端结果经去重后返回。"""
    backend = _StubBackend([Path("C:/a"), Path("C:/a"), Path("C:/b")])

    result = NativeFolderPicker(title="选择文件夹", backend=backend).show()

    assert result == [Path("C:/a"), Path("C:/b")]


def test_native_picker_passes_request_through() -> None:
    """标题、父窗口句柄、起始目录都要透传给后端。"""
    backend = _StubBackend([])

    NativeFolderPicker(
        owner=12345, title="选择文件夹（可多选）", start_dir=Path("C:/ws"), backend=backend
    ).show()

    assert backend.calls == [
        {"owner": 12345, "title": "选择文件夹（可多选）", "start_dir": Path("C:/ws")}
    ]


def test_native_picker_returns_empty_when_cancelled() -> None:
    """用户取消返回空列表，不能误判为「不支持」而触发回退。"""
    assert NativeFolderPicker(backend=_StubBackend([])).show() == []


def test_native_picker_returns_none_when_unsupported() -> None:
    """``None`` 表示环境不支持，调用方据此回退。"""
    assert NativeFolderPicker(backend=_StubBackend(None)).show() is None


def test_win32_backend_returns_none_on_non_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    """非 Windows 平台直接报告不支持，不尝试加载 ole32。"""
    monkeypatch.setattr(nfp, "_IS_WINDOWS", False)

    backend = Win32FolderDialogBackend()

    assert backend.select(None, title="t", start_dir=None) is None


def test_win32_backend_returns_none_when_com_init_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """COM 初始化失败属于「不可用」，应安静回退而不是把异常抛给界面。"""
    monkeypatch.setattr(nfp, "_IS_WINDOWS", True)

    def _boom() -> bool:
        raise nfp.NativeFolderPickerError("CoInitializeEx 失败")

    monkeypatch.setattr(nfp, "_co_initialize", _boom)

    assert Win32FolderDialogBackend().select(None, title="t", start_dir=None) is None


def test_win32_backend_returns_none_when_dialog_creation_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``CoCreateInstance`` 失败（如第三方 Shell 替换）同样回退。"""
    monkeypatch.setattr(nfp, "_IS_WINDOWS", True)
    monkeypatch.setattr(nfp, "_co_initialize", lambda: False)

    def _boom() -> nfp._FileOpenDialog:
        raise nfp.NativeFolderPickerError("创建文件对话框失败")

    monkeypatch.setattr(nfp, "_create_dialog", _boom)

    assert Win32FolderDialogBackend().select(None, title="t", start_dir=None) is None


def test_multi_select_check_rejects_dialog_without_multiselect_bit() -> None:
    """系统若吞掉多选位，必须判定为不可用，避免弹出只能选一个的窗口。"""

    class _Dialog:
        def __init__(self, options: int) -> None:
            self._options = options

        def options(self) -> int:
            return self._options

    assert Win32FolderDialogBackend._multi_select_is_active(_Dialog(0x1A68))
    assert not Win32FolderDialogBackend._multi_select_is_active(
        _Dialog(nfp._FOS_PICKFOLDERS)
    )


def test_multi_select_check_treats_read_failure_as_unsupported() -> None:
    """回读失败按不支持处理（宁可回退，也不要弹出行为不确定的窗口）。"""

    class _BrokenDialog:
        def options(self) -> int:
            raise nfp.NativeFolderPickerError("回读失败")

    assert not Win32FolderDialogBackend._multi_select_is_active(_BrokenDialog())


# --------------------------------------------------------------------------- #
# 虚表下标（改错会直接崩进程，必须锁死）
# --------------------------------------------------------------------------- #


def test_vtable_indices_match_public_headers() -> None:
    """下标来自 ``shobjidl_core.h``，改动前请对照头文件确认。"""
    assert nfp._IUnknownVtbl.RELEASE == 2
    assert nfp._IModalWindowVtbl.SHOW == 3
    assert nfp._FileDialogVtbl.SET_OPTIONS == 9
    assert nfp._FileDialogVtbl.GET_OPTIONS == 10
    assert nfp._FileDialogVtbl.SET_TITLE == 17
    assert nfp._FileOpenDialogVtbl.GET_RESULTS == 27
    assert nfp._ShellItemVtbl.GET_DISPLAY_NAME == 5
    assert nfp._ShellItemArrayVtbl.GET_COUNT == 7
    assert nfp._ShellItemArrayVtbl.GET_ITEM_AT == 8


def test_vtable_indices_are_contiguous() -> None:
    """``IFileDialog`` 的方法必须从 ``IModalWindow`` 之后依次递增。"""
    order = [
        nfp._FileDialogVtbl.SET_FILE_TYPES,
        nfp._FileDialogVtbl.SET_FILE_TYPE_INDEX,
        nfp._FileDialogVtbl.GET_FILE_TYPE_INDEX,
        nfp._FileDialogVtbl.ADVISE,
        nfp._FileDialogVtbl.UNADVISE,
        nfp._FileDialogVtbl.SET_OPTIONS,
        nfp._FileDialogVtbl.GET_OPTIONS,
        nfp._FileDialogVtbl.SET_DEFAULT_FOLDER,
        nfp._FileDialogVtbl.SET_FOLDER,
        nfp._FileDialogVtbl.GET_FOLDER,
        nfp._FileDialogVtbl.GET_CURRENT_SELECTION,
        nfp._FileDialogVtbl.SET_FILE_NAME,
        nfp._FileDialogVtbl.GET_FILE_NAME,
        nfp._FileDialogVtbl.SET_TITLE,
    ]

    assert order == list(range(nfp._IModalWindowVtbl.SHOW + 1, order[0] + len(order)))


def test_guid_parsing_matches_windows_byte_order() -> None:
    """``_guid`` 必须用 ``bytes_le``，否则 CLSID 会被解析成完全不同的对象。"""
    guid = nfp._guid("{DC1C5A9C-E88A-4DDE-A5A1-60F82A20AEF7}")

    assert guid.Data1 == 0xDC1C5A9C
    assert guid.Data2 == 0xE88A
    assert guid.Data3 == 0x4DDE
    assert bytes(guid.Data4) == bytes([0xA5, 0xA1, 0x60, 0xF8, 0x2A, 0x20, 0xAE, 0xF7])
