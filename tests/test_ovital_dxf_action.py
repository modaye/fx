"""
树右键「转换为DXF」：匹配范围、默认文件名，以及真实转换产出。

这一组用例的重点是第二段——右键能点到只是入口，真正要保证的是
「点了之后工作区里确实多出一个可用的 DXF」。
"""

from __future__ import annotations

import pytest
from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QMenu, QWidget

from fx.core.vfs.service import ROOT_NODE_ID, VirtualFsService
from fx.ui.action_registry import ActionContext
from fx.features.map.presentation.actions.ovital_dxf import (
    ExportOvitalDxfProvider,
    default_dxf_output_name,
)

_OVKML = """<?xml version="1.0" encoding="UTF-8"?>
<kml xmlns="http://www.opengis.net/kml/2.2">
<Document>
  <name>转换样本</name>
  <Folder>
    <name>线路</name>
    <Placemark>
      <name>L回</name>
      <Style><LineStyle><color>ffff0000</color><width>3</width></LineStyle></Style>
      <OvCoordType>CGCS2000</OvCoordType>
      <LineString><coordinates>103.32,31.55,0 103.34,31.56,0 103.36,31.57,0</coordinates></LineString>
    </Placemark>
    <Placemark>
      <name>L回_04</name>
      <OvCoordType>CGCS2000</OvCoordType>
      <Point><coordinates>103.33,31.555,0</coordinates></Point>
    </Placemark>
  </Folder>
</Document>
</kml>
""".encode()


class _Host(QWidget):
    """最小宿主：只关心状态栏消息与新建节点通知。

    必须是真的 ``QWidget``：``QAction`` 的父对象就是它，传 ``QObject`` 时
    Qt 侧父子关系不成立，销毁顺序会让进程以访问违例退出。
    """

    def __init__(self) -> None:
        super().__init__()
        self.signals = _Signals()
        self.status_bar = None
        self.messages: list[str] = []
        self.created: list[tuple[str, str]] = []
        self.signals.status_message.connect(lambda text, _t: self.messages.append(text))

    def on_tree_node_created(self, parent_id: str, child_id: str) -> None:
        self.created.append((parent_id, child_id))


class _Signals(QObject):
    status_message = Signal(str, int)


def _ctx(vfs: VirtualFsService, node_id: str, host: _Host) -> ActionContext:
    node = vfs.get(node_id)
    assert node is not None
    return ActionContext(vfs=vfs, host=host, selected_nodes=[node])  # type: ignore[arg-type]


def test_default_output_name() -> None:
    """默认名沿用源文件主名，扩展名换成 .dxf。"""
    assert default_dxf_output_name("阿坝施工7标.ovkml") == "阿坝施工7标.dxf"
    assert default_dxf_output_name("对象.ovobj") == "对象.dxf"
    assert default_dxf_output_name("工程.kml") == "工程.dxf"


@pytest.mark.parametrize("filename", ["工程.ovkml", "工程.kml", "工程.OVOBJ"])
def test_applies_to_ovital_files(qapp, vfs: VirtualFsService, filename: str) -> None:  # noqa: ARG001
    """三种奥维扩展名都要能右键转换，扩展名大小写不敏感。"""
    folder = vfs.create_folder(ROOT_NODE_ID, "地图")
    node = vfs.create_file(folder.id, filename, _OVKML)
    provider = ExportOvitalDxfProvider()

    assert provider.applies_to(_ctx(vfs, node.id, _Host())) is True


@pytest.mark.parametrize("filename", ["说明.docx", "图纸.dxf", "数据.xlsx"])
def test_ignores_other_files(qapp, vfs: VirtualFsService, filename: str) -> None:  # noqa: ARG001
    """非奥维文件不应出现这个菜单项。"""
    folder = vfs.create_folder(ROOT_NODE_ID, "其他")
    node = vfs.create_file(folder.id, filename, b"x")
    provider = ExportOvitalDxfProvider()

    assert provider.applies_to(_ctx(vfs, node.id, _Host())) is False


def test_ignores_unrealated_ovital_folder(qapp, vfs: VirtualFsService) -> None:  # noqa: ARG001
    """文件夹本身不能被转换。"""
    folder = vfs.create_folder(ROOT_NODE_ID, "地图.ovkml")
    provider = ExportOvitalDxfProvider()
    node = vfs.get(folder.id)
    assert node is not None

    ctx = ActionContext(vfs=vfs, host=_Host(), selected_nodes=[node])  # type: ignore[arg-type]
    assert provider.applies_to(ctx) is False


def test_menu_has_convert_action(vfs: VirtualFsService, qapp) -> None:  # noqa: ARG001
    """菜单里实际加进去的项应当叫「转换为DXF」。"""
    folder = vfs.create_folder(ROOT_NODE_ID, "地图")
    node = vfs.create_file(folder.id, "工程.ovkml", _OVKML)
    host = _Host()
    provider = ExportOvitalDxfProvider()
    menu = QMenu(host)

    try:
        provider.add_actions(menu, _ctx(vfs, node.id, host))
        actions: list[QAction] = menu.actions()
        assert [action.text() for action in actions] == ["转换为DXF"]
    finally:
        # 显式清掉，避免 action 与 host 的父子关系在解释器退出时纠缠。
        menu.clear()
        menu.deleteLater()


def test_convert_writes_dxf_into_workspace(qapp, vfs: VirtualFsService, monkeypatch) -> None:  # noqa: ARG001
    """
    端到端：确认工作区里真的出现一个可读的 DXF。

    对话框用桩代替，其余流程（读字节、解析、导出、写回、通知）全走真实实现。
    """
    cadcore = pytest.importorskip("cadcore")
    folder = vfs.create_folder(ROOT_NODE_ID, "地图")
    node = vfs.create_file(folder.id, "工程.ovkml", _OVKML)
    host = _Host()
    provider = ExportOvitalDxfProvider()

    _stub_dialog(monkeypatch, "工程.dxf")

    provider._run(_ctx(vfs, node.id, host))  # noqa: SLF001

    produced = vfs.find_child_file_by_name(folder.id, "工程.dxf")
    assert produced is not None, "工作区里没有生成 DXF"
    assert host.created and host.created[0][1] == produced.id

    reopened = cadcore.CadDocument.open(_materialize(vfs, produced.id))
    # 一条线 + 一个点，点还带一个名称标注
    counts = reopened.entity_type_counts()
    assert counts.get("LwPolyline") == 1
    assert counts.get("Point") == 1
    assert {"线路", "塔位点"} <= set(reopened.layer_names())


def test_convert_reports_summary(qapp, vfs: VirtualFsService, monkeypatch) -> None:  # noqa: ARG001
    """完成后状态栏要给出线/点/标注数量与坐标系，便于用户核对。"""
    pytest.importorskip("cadcore")
    folder = vfs.create_folder(ROOT_NODE_ID, "地图")
    node = vfs.create_file(folder.id, "工程.ovkml", _OVKML)
    host = _Host()
    provider = ExportOvitalDxfProvider()

    _stub_dialog(monkeypatch, "工程.dxf")

    provider._run(_ctx(vfs, node.id, host))  # noqa: SLF001

    assert any("已转换为 DXF" in message for message in host.messages)


def test_convert_failure_does_not_write(qapp, vfs: VirtualFsService, monkeypatch) -> None:  # noqa: ARG001
    """源文件损坏时应提示失败，且不要留下半成品。"""
    pytest.importorskip("cadcore")
    folder = vfs.create_folder(ROOT_NODE_ID, "地图")
    node = vfs.create_file(folder.id, "坏的.ovkml", b"<kml>not closed")
    host = _Host()
    provider = ExportOvitalDxfProvider()

    _stub_dialog(monkeypatch, "坏的.dxf")
    warnings: list[str] = []
    monkeypatch.setattr(
        "fx.features.map.presentation.actions.ovital_dxf.QMessageBox.warning",
        lambda _parent, _title, text: warnings.append(text),
    )

    provider._run(_ctx(vfs, node.id, host))  # noqa: SLF001

    assert warnings, "应该提示转换失败"
    assert vfs.find_child_file_by_name(folder.id, "坏的.dxf") is None


def _stub_dialog(monkeypatch, filename: str) -> None:
    """把文件名对话框换成直接返回给定名字。"""

    class _Dialog:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        def exec(self) -> int:  # noqa: D401 - 模仿 QDialog
            from PySide6.QtWidgets import QDialog

            return QDialog.DialogCode.Accepted

        def normalized_filename(self) -> str:
            return filename

    monkeypatch.setattr("fx.features.map.presentation.actions.ovital_dxf.OutputFilenameDialog", _Dialog)
    monkeypatch.setattr(
        "fx.features.map.presentation.actions.ovital_dxf.QMessageBox.information",
        lambda *_args, **_kwargs: None,
    )


def _materialize(vfs: VirtualFsService, node_id: str) -> str:
    """把节点字节落到临时文件，供 cadcore 打开。"""
    import tempfile

    data = vfs.read_file_bytes(node_id)
    handle = tempfile.NamedTemporaryFile(suffix=".dxf", delete=False)
    handle.write(data)
    handle.close()
    return handle.name
