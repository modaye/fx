"""地图标注：KML 往返、符号库、画布交互、导出渲染。

重点锁住四件容易退化的行为：

1. **写回 KML 不能破坏原文件**——奥维的扩展标签、``gx:Track``、命名空间前缀都要原样保留。
2. **写两次不能重复**——覆盖语义，不是追加。
3. **图钉必须钉在经纬度上**——换个视野还得到同一个地方。
4. **成品用施工图例表**——旧的「只列已落符号」表格不再烘进预览和导出图。
"""

from __future__ import annotations

import pytest
from PySide6.QtCore import QPoint, QPointF
from PySide6.QtGui import QImage

from fx.features.map.infrastructure.map_annotations import (
    AnchorCorner,
    AnnotationDocument,
    PinAnnotation,
    SymbolLibrary,
    TextBoxAnnotation,
    merge_annotations_into_kml,
    read_annotations_from_kml,
)
from fx.features.map.infrastructure.map_export import ExportOptions, render_map_image
from fx.features.map.infrastructure.ovital import read_ovital_bytes
from fx.features.map.presentation.widgets.annotation_controller import InteractionMode

_KML_WITH_EXTENSIONS = """<?xml version="1.0" encoding="UTF-8"?>
<kml xmlns="http://www.opengis.net/kml/2.2" xmlns:gx="http://www.google.com/kml/ext/2.2">
<Document>
  <name>阿坝施工7标</name>
  <Folder>
    <name>线路</name>
    <Placemark>
      <name>N1-N4</name>
      <OvCoordType>CGCS2000</OvCoordType>
      <OvAttr><OvIgnore>0</OvIgnore></OvAttr>
      <Style><LineStyle><color>ff0000ff</color><width>2</width></LineStyle></Style>
      <LineString><coordinates>105.8400,32.4300,0 105.8500,32.4400,0</coordinates></LineString>
    </Placemark>
    <Placemark>
      <name>轨迹</name>
      <gx:Track><when>2024-01-01T00:00:00Z</when><gx:coord>105.84 32.43 0</gx:coord></gx:Track>
      <Point><coordinates>105.84,32.43,0</coordinates></Point>
    </Placemark>
  </Folder>
</Document>
</kml>
""".encode()

_PLAIN_KML = """<?xml version="1.0"?><kml xmlns="http://www.opengis.net/kml/2.2"><Document>
<Placemark><name>线</name><LineString><coordinates>
105.8300,32.4300,0 105.8650,32.4400,0 105.8810,32.4435,0
</coordinates></LineString></Placemark>
</Document></kml>""".encode()


def _sample_annotations() -> AnnotationDocument:
    return AnnotationDocument(
        pins=[
            PinAnnotation(id="p1", symbol_key="office", lon=105.845, lat=32.435, label="项目部"),
            PinAnnotation(id="p2", symbol_key="team", lon=105.848, lat=32.437, label="一班"),
        ],
        texts=[
            TextBoxAnnotation(
                id="t1",
                title="工程简要说明",
                body="新建架空线路 50.639km。\n第二行。",
                corner=AnchorCorner.BOTTOM_LEFT,
            )
        ],
    )


# ------------------------------------------------------------------ KML 往返


def test_kml_roundtrip_preserves_original_content() -> None:
    """
    写回标注不能破坏原文件。

    这组断言每一条都对应一个实测过的坑：``ElementTree`` 默认会把默认命名空间
    改成 ``ns0:``、未注册 ``gx`` 时声明会丢、``gx:Track`` 会变非法前缀。
    """
    merged = merge_annotations_into_kml(_KML_WITH_EXTENSIONS, _sample_annotations())
    text = merged.decode("utf-8")

    assert 'xmlns="http://www.opengis.net/kml/2.2"' in text, "默认命名空间被改写"
    assert 'xmlns:gx="http://www.google.com/kml/ext/2.2"' in text, "gx 声明丢失"
    assert "gx:Track" in text, "gx:Track 被破坏"
    assert "ns0:" not in text, "出现了 ns0 前缀污染"
    assert "OvCoordType" in text, "奥维扩展标签丢失"
    assert "OvIgnore" in text
    assert "ff0000ff" in text, "原样式丢失"
    assert "105.8400,32.4300,0" in text, "原几何丢失"
    assert "阿坝施工7标" in text, "中文丢失"


def test_annotations_roundtrip() -> None:
    """写进去的标注要能原样读回来。"""
    merged = merge_annotations_into_kml(_PLAIN_KML, _sample_annotations())
    back = read_annotations_from_kml(merged)

    assert len(back.pins) == 2
    assert len(back.texts) == 1
    pin = back.pins[0]
    assert pin.id == "p1"
    assert pin.symbol_key == "office"
    assert pin.label == "项目部"
    assert pin.lon == pytest.approx(105.845, abs=1e-6)
    assert pin.lat == pytest.approx(32.435, abs=1e-6)

    box = back.texts[0]
    assert box.title == "工程简要说明"
    assert box.corner is AnchorCorner.BOTTOM_LEFT
    assert "50.639km" in box.body
    assert "\n" in box.body, "换行必须保留"


def test_writing_twice_does_not_duplicate() -> None:
    """
    写回是覆盖语义，不是追加。

    用户删掉一个图钉再保存，旧的那条必须消失；重复保存也不能越存越多。
    """
    first = merge_annotations_into_kml(_PLAIN_KML, _sample_annotations())
    second = merge_annotations_into_kml(first, _sample_annotations())
    assert first == second, "两次写入结果不同，说明在追加而不是覆盖"
    assert second.decode("utf-8").count("<name>施工标注</name>") == 1


def test_removing_a_pin_disappears_after_save() -> None:
    """删掉一个图钉后重新写回，文件里不应该再有它。"""
    document = _sample_annotations()
    merged = merge_annotations_into_kml(_PLAIN_KML, document)
    document.remove("p2")
    merged_again = merge_annotations_into_kml(merged, document)
    back = read_annotations_from_kml(merged_again)
    assert [pin.id for pin in back.pins] == ["p1"]


def test_reading_kml_without_annotations_returns_empty() -> None:
    """没有标注是正常情况（用户还没加），不该报错。"""
    back = read_annotations_from_kml(_PLAIN_KML)
    assert back.is_empty
    assert back.legend_visible is True


def test_reading_broken_kml_returns_empty_instead_of_raising() -> None:
    """文件坏了也不能让"打开地图"整个失败——标注只是附加层。"""
    back = read_annotations_from_kml(b"this is not xml at all")
    assert back.is_empty


def test_merge_rejects_kml_without_document_node() -> None:
    """没有 ``Document`` 就没地方放标注，必须明确报错而不是静默丢弃。"""
    with pytest.raises(ValueError, match="Document"):
        merge_annotations_into_kml(b'<kml xmlns="http://www.opengis.net/kml/2.2"></kml>', _sample_annotations())


def test_legend_settings_survive_roundtrip() -> None:
    """图例位置与标题也要存住，否则每次打开都回默认。"""
    document = _sample_annotations()
    document.legend_corner = AnchorCorner.TOP_RIGHT
    document.legend_title = "工地对象"
    document.legend_visible = False
    back = read_annotations_from_kml(merge_annotations_into_kml(_PLAIN_KML, document))
    assert back.legend_corner is AnchorCorner.TOP_RIGHT
    assert back.legend_title == "工地对象"
    assert back.legend_visible is False


# ------------------------------------------------------------------ 符号库


def test_builtin_symbols_include_the_three_site_objects() -> None:
    """参考图里的三种工地对象必须在内置库里，否则用户第一眼就找不到。"""
    library = SymbolLibrary(root=None) if False else SymbolLibrary()
    keys = {symbol.key for symbol in library.all_symbols()}
    assert {"office", "material", "team"} <= keys
    labels = {symbol.label for symbol in library.all_symbols()}
    assert {"项目部", "中心材料站", "施工班组"} <= labels


def test_fallback_returns_placeholder_for_unknown_key() -> None:
    """
    未知符号必须给占位而不是 ``None``。

    返回 ``None`` 会让那个图钉整张图上消失，用户完全不知道少了什么。
    """
    library = SymbolLibrary()
    placeholder = library.fallback("no-such-symbol")
    assert placeholder.key == "no-such-symbol"
    assert placeholder.label
    assert placeholder.icon == "warning"


def test_uploading_custom_icon_copies_file(tmp_path) -> None:
    """上传的图片要复制到应用目录，不能只记原路径——原文件会被删会会移动。"""
    from PySide6.QtGui import QImage

    source = tmp_path / "logo.png"
    image = QImage(64, 64, QImage.Format.Format_ARGB32)
    image.fill(0xFF0000FF)
    image.save(str(source))

    library = SymbolLibrary(tmp_path / "symbols")
    symbol = library.add_custom(source, label="营地")
    assert symbol.is_custom
    assert symbol.label == "营地"
    from pathlib import Path

    assert Path(symbol.image_path).is_file()
    assert Path(symbol.image_path).parent == library.root


def test_custom_icon_persists_across_library_instances(tmp_path) -> None:
    """自定义图标是应用级的，重启后还得在。"""
    from PySide6.QtGui import QImage

    source = tmp_path / "logo.png"
    image = QImage(32, 32, QImage.Format.Format_ARGB32)
    image.fill(0xFF00FF00)
    image.save(str(source))

    root = tmp_path / "symbols"
    SymbolLibrary(root).add_custom(source, label="搅拌站")
    reopened = SymbolLibrary(root)
    labels = {symbol.label for symbol in reopened.custom_symbols()}
    assert "搅拌站" in labels


def test_rejects_unsupported_image_format(tmp_path) -> None:
    """不支持的格式要明确报错，不能悄悄存一个打不开的文件。"""
    bad = tmp_path / "icon.svg"
    bad.write_text("<svg/>", encoding="utf-8")
    library = SymbolLibrary(tmp_path / "symbols")
    with pytest.raises(ValueError, match="不支持"):
        library.add_custom(bad, label="矢量")


def test_missing_image_file_degrades_to_placeholder(tmp_path) -> None:
    """
    副本图片被手动删掉后，符号降级成占位但仍保留定义。

    整条记录消失会让图钉变成"未知符号"，比显示"图片丢失"更让人困惑。
    """
    from PySide6.QtGui import QImage

    source = tmp_path / "logo.png"
    image = QImage(32, 32, QImage.Format.Format_ARGB32)
    image.fill(0xFF0000FF)
    image.save(str(source))

    root = tmp_path / "symbols"
    library = SymbolLibrary(root)
    symbol = library.add_custom(source, label="临时")
    from pathlib import Path

    Path(symbol.image_path).unlink()

    reopened = SymbolLibrary(root)
    restored = reopened.find(symbol.key)
    assert restored is not None
    assert "丢失" in restored.label


# ------------------------------------------------------------------ 文档行为


def test_used_symbol_keys_only_lists_placed_symbols() -> None:
    """
    图例只列**画布上真有的**符号。

    列出全部已定义符号是常见事故：用户定义了十种班组、图上只放两种，
    图例却印十行。
    """
    document = _sample_annotations()
    assert document.used_symbol_keys() == ["office", "team"]


def test_used_symbol_keys_keeps_first_appearance_order() -> None:
    """顺序按首次出现，图例才不会随数据顺序乱跳。"""
    document = AnnotationDocument(
        pins=[
            PinAnnotation(id="a", symbol_key="team", lon=105.8, lat=32.4),
            PinAnnotation(id="b", symbol_key="office", lon=105.81, lat=32.41),
            PinAnnotation(id="c", symbol_key="team", lon=105.82, lat=32.42),
        ]
    )
    assert document.used_symbol_keys() == ["team", "office"]


def test_remove_reports_whether_something_was_removed() -> None:
    document = _sample_annotations()
    assert document.remove("p1") is True
    assert document.remove("does-not-exist") is False


# ------------------------------------------------------------------ 画布交互


@pytest.fixture
def annotated_canvas(qapp, tmp_path):
    """带一条线、已开启标注层的画布。"""
    from fx.features.map.presentation.widgets.map_canvas import OvitalMapCanvas

    document = read_ovital_bytes(_PLAIN_KML, filename="t.ovkml")
    canvas = OvitalMapCanvas(basemap=False)
    canvas.resize(1000, 800)
    canvas.set_document(document)
    canvas.fit_view()
    controller = canvas.enable_annotations(SymbolLibrary(tmp_path / "symbols"))
    return canvas, controller


def test_dropping_a_pin_records_geographic_position(annotated_canvas) -> None:
    """落点必须记成经纬度，这样换视野、换窗口尺寸都还在同一个地理位置上。"""
    _canvas, controller = annotated_canvas
    pin = controller.add_pin("office", screen=QPointF(500, 400))
    assert pin is not None
    assert 105.7 < pin.lon < 106.0
    assert 32.3 < pin.lat < 32.6
    assert pin.label == "项目部", "新图钉默认带上符号名"


def test_hit_test_finds_pin_at_its_screen_position(annotated_canvas) -> None:
    _canvas, controller = annotated_canvas
    pin = controller.add_pin("office", screen=QPointF(500, 400))
    assert controller.hit_test(QPointF(500, 400)) == pin.id
    # 远离的位置不该命中
    assert controller.hit_test(QPointF(120, 120)) == ""


def test_dragging_moves_pin_and_old_position_no_longer_hits(annotated_canvas) -> None:
    """拖动后旧位置不该还留着命中区，否则用户会点到"幽灵图钉"。"""
    _canvas, controller = annotated_canvas
    pin = controller.add_pin("office", screen=QPointF(500, 400))
    controller.handle_press(QPointF(500, 400))
    controller.handle_move(QPointF(600, 500))
    controller.handle_release(QPointF(600, 500))

    moved = controller.document.find_pin(pin.id)
    assert moved.lon != pytest.approx(pin.lon)
    assert controller.hit_test(QPointF(600, 500)) == pin.id
    assert controller.hit_test(QPointF(500, 400)) != pin.id


def test_clicking_empty_space_does_not_block_panning(annotated_canvas) -> None:
    """
    点空白处必须让画布继续平移。

    如果标注层把所有按下都拦下来，用户就没法拖地图了——这个功能会废掉半个画布。
    """
    _canvas, controller = annotated_canvas
    controller.add_pin("office", screen=QPointF(500, 400))
    assert controller.handle_press(QPointF(120, 120)) is False


def test_pressing_on_pin_blocks_panning(annotated_canvas) -> None:
    """点在图钉上则要拦下来，否则拖图标会变成拖地图。"""
    _canvas, controller = annotated_canvas
    controller.add_pin("office", screen=QPointF(500, 400))
    assert controller.handle_press(QPointF(500, 400)) is True


def test_click_without_drag_does_not_mark_changed(annotated_canvas) -> None:
    """只是点一下选中，不该把文件标记成已修改。"""
    _canvas, controller = annotated_canvas
    controller.add_pin("office", screen=QPointF(500, 400))
    signals: list[int] = []
    controller.changed.connect(lambda: signals.append(1))
    controller.handle_press(QPointF(500, 400))
    controller.handle_release(QPointF(500, 400))
    assert signals == [], "单击选中不应触发 changed"


def test_select_mode_emits_region_bounds(annotated_canvas) -> None:
    """框选要给出世界坐标范围，导出才用得上。"""
    canvas, controller = annotated_canvas
    captured: list[tuple[float, float, float, float]] = []
    canvas.region_selected.connect(captured.append)

    canvas.set_annotation_mode(InteractionMode.SELECT)
    controller.handle_press(QPointF(200, 200))
    controller.handle_move(QPointF(600, 500))
    controller.handle_release(QPointF(600, 500))

    assert len(captured) == 1
    selection = captured[0]
    west, south, east, north = selection.bounds
    assert east > west and north > south
    assert len(selection.corners) == 4


def test_select_mode_returns_to_view_after_selection(annotated_canvas) -> None:
    """框完一次自动切回查看模式，否则用户下次拖地图又画了个框。"""
    canvas, controller = annotated_canvas
    canvas.set_annotation_mode(InteractionMode.SELECT)
    controller.handle_press(QPointF(200, 200))
    controller.handle_move(QPointF(600, 500))
    controller.handle_release(QPointF(600, 500))
    assert controller.mode is InteractionMode.VIEW


def test_selection_edge_can_be_dragged_after_box(annotated_canvas) -> None:
    """框选完成后可以拖边改范围，不必重新拖一个框。"""
    canvas, controller = annotated_canvas
    captured: list[object] = []
    canvas.region_selected.connect(captured.append)
    canvas.set_annotation_mode(InteractionMode.SELECT)
    controller.handle_press(QPointF(200, 200))
    controller.handle_move(QPointF(600, 500))
    controller.handle_release(QPointF(600, 500))
    assert len(captured) == 1
    first = captured[0]
    canvas.set_annotation_mode(InteractionMode.SELECT)
    controller.restore_last_selection()
    rect = controller.committed_screen_rect()
    assert rect is not None
    edge = QPointF(rect.right(), rect.center().y())
    controller.handle_press(edge)
    controller.handle_move(QPointF(rect.right() + 80, rect.center().y()))
    controller.handle_release(QPointF(rect.right() + 80, rect.center().y()))
    assert len(captured) == 2
    second = captured[1]
    assert second.bounds[2] > first.bounds[2]


def test_tiny_selection_is_ignored(annotated_canvas) -> None:
    """只点一下（选框只有几个像素）不算框选，避免误触发导出。"""
    canvas, controller = annotated_canvas
    captured: list[object] = []
    canvas.region_selected.connect(captured.append)
    canvas.set_annotation_mode(InteractionMode.SELECT)
    controller.handle_press(QPointF(300, 300))
    controller.handle_release(QPointF(303, 302))
    assert captured == []


def test_canvas_paints_without_crashing(annotated_canvas) -> None:
    """带标注的画面必须能完整渲染一帧。"""
    canvas, controller = annotated_canvas
    controller.add_pin("office", screen=QPointF(500, 400))
    controller.add_pin("team", screen=QPointF(600, 300))
    image = QImage(canvas.size(), QImage.Format.Format_ARGB32)
    canvas.render(image, QPoint())
    assert not image.isNull()


def test_adding_pin_invalidates_bitmap_cache(annotated_canvas) -> None:
    """
    加图钉必须让位图缓存失效。

    画布静止时贴的是缓存的整幅位图。只调 ``update()`` 会把旧图再贴一遍，
    新加的图钉根本不会出现——实测踩过这个坑：导出图上有图标、屏幕上没有，
    因为导出走的是另一条绘制路径，反而"看起来正常"。
    """
    canvas, controller = annotated_canvas
    image = QImage(canvas.size(), QImage.Format.Format_ARGB32)
    # 先渲染一次，让缓存建立起来。
    canvas.render(image, QPoint())
    assert canvas._cache is not None

    controller.add_pin("office", screen=QPointF(500, 400))
    assert canvas._cache is None, "加图钉后位图缓存没有失效，屏幕上不会出现新图标"


def test_pin_is_visible_in_rendered_canvas(annotated_canvas) -> None:
    """图钉要真的画在画布上，而不只是记在数据里。"""
    canvas, controller = annotated_canvas
    pin = controller.add_pin("office", screen=QPointF(500, 400))
    image = QImage(canvas.size(), QImage.Format.Format_ARGB32)
    canvas.render(image, QPoint())

    center = controller._screen_of(pin)
    assert center is not None
    color = image.pixelColor(round(center.x()), round(center.y()))
    # 项目部是绿色系。图标有明暗变化，只断言"偏绿"。
    assert color.green() > color.red() + 20, f"图钉位置颜色 {color.name()} 不是绿色"
    assert color.green() > color.blue() + 20, f"图钉位置颜色 {color.name()} 不是绿色"


def test_moving_pin_invalidates_cache(annotated_canvas) -> None:
    """拖动图钉后屏幕上的位置要跟着变，不能停在缓存里的旧位置。"""
    canvas, controller = annotated_canvas
    pin = controller.add_pin("office", screen=QPointF(500, 400))
    image = QImage(canvas.size(), QImage.Format.Format_ARGB32)
    canvas.render(image, QPoint())

    controller.handle_press(QPointF(500, 400))
    controller.handle_move(QPointF(650, 520))
    controller.handle_release(QPointF(650, 520))

    # 位置变了要重新查：``replace_pin`` 换成了新实例，旧的 ``pin`` 已是过期快照。
    fresh = controller.document.find_pin(pin.id)
    assert fresh is not None
    moved = controller._screen_of(fresh)
    assert moved is not None
    canvas.render(image, QPoint())
    color = image.pixelColor(round(moved.x()), round(moved.y()))
    assert color.green() > color.red() + 20, f"拖动后新位置 ({moved.x():.0f},{moved.y():.0f}) 没有图钉，颜色 {color.name()}"


# ------------------------------------------------------------------ 导出


def test_export_draws_annotations_on_white_background(qapp) -> None:
    """导出图要画上标注：白底上应该出现符号的主色像素。"""
    import numpy as np

    document = read_ovital_bytes(_PLAIN_KML, filename="t.ovkml")
    annotations = _sample_annotations()
    result = render_map_image(
        document,
        None,
        ExportOptions(
            width=1200,
            height=900,
            basemap=None,
            annotations=annotations,
            show_legend=False,
            show_scale_bar=False,
        ),
    )
    image = result.image.convertToFormat(QImage.Format.Format_RGB32)
    width, height = image.width(), image.height()
    buffer = np.frombuffer(image.constBits(), dtype=np.uint8, count=height * width * 4)
    pixels = buffer.reshape(height, width, 4)[:, :, :3]

    # 项目部是绿色 #2E7D32。图标内部有明暗变化，用"偏绿"而不是精确匹配。
    green = (
        (pixels[:, :, 1].astype(int) > pixels[:, :, 0].astype(int) + 20)
        & (pixels[:, :, 1].astype(int) > pixels[:, :, 2].astype(int) + 20)
        & (pixels[:, :, 1].astype(int) > 80)
    )
    # 班组是红色 #C62828，同理用"偏红"。
    red = (
        (pixels[:, :, 0].astype(int) > pixels[:, :, 1].astype(int) + 40)
        & (pixels[:, :, 0].astype(int) > pixels[:, :, 2].astype(int) + 40)
        & (pixels[:, :, 0].astype(int) > 100)
    )
    assert green.sum() > 200, f"找不到项目部图标（绿像素 {int(green.sum())}）"
    assert red.sum() > 200, f"找不到班组图标（红像素 {int(red.sum())}）"


def test_preview_does_not_bake_the_old_annotation_legend(qapp) -> None:
    """预览底图不再画旧的标注图例。开关 ``legend_visible`` 不该改变预览像素。"""
    document = read_ovital_bytes(_PLAIN_KML, filename="t.ovkml")
    shown = _sample_annotations()
    hidden = _sample_annotations()
    hidden.legend_visible = False
    common = dict(
        width=640,
        height=480,
        basemap=None,
        show_legend=True,
        show_scale_bar=False,
        sheet_chrome=False,
        bake_overlay=False,
        bake_annotation_pins=False,
    )
    first = render_map_image(document, None, ExportOptions(annotations=shown, **common))
    second = render_map_image(document, None, ExportOptions(annotations=hidden, **common))
    assert first.image == second.image


def test_sheet_legend_uses_the_same_custom_icon_as_pins(qapp, tmp_path) -> None:
    """图例格子和落下的图钉必须用同一张自定义图标。"""
    from PySide6.QtGui import QColor

    icon = tmp_path / "office.png"
    image = QImage(24, 24, QImage.Format.Format_RGB32)
    image.fill(QColor("#0055ff"))
    assert image.save(str(icon), "PNG")
    document = read_ovital_bytes(_PLAIN_KML, filename="t.ovkml")
    annotations = AnnotationDocument(
        pins=[PinAnnotation(id="p1", symbol_key="office", lon=105.845, lat=32.435, label="项目部")]
    )
    library = SymbolLibrary(tmp_path / "symbols")
    library.apply_legend_symbol("office", label="项目部", image_path=str(icon))
    result = render_map_image(
        document,
        None,
        ExportOptions(
            width=800,
            height=600,
            basemap=None,
            annotations=annotations,
            symbols=library,
            show_legend=True,
            show_scale_bar=False,
            bake_annotation_pins=True,
        ),
    )
    pixels = result.image.convertToFormat(QImage.Format.Format_RGB32)
    blue = 0
    for y in range(pixels.height()):
        for x in range(pixels.width()):
            color = pixels.pixelColor(x, y)
            if color.blue() > 180 and color.red() < 80 and color.green() < 120:
                blue += 1
    assert blue > 80, f"图例或图钉没有用上自定义蓝色图标（蓝像素 {blue}）"


def test_export_viewport_overrides_auto_bounds(qapp) -> None:
    """
    给了 ``viewport`` 就按它导出，不再自动求范围。

    这是"框选一块导出"的基础：用户框哪儿就该出哪儿。
    """
    from fx.features.map.infrastructure.ovital.projection import WebMercatorProjector

    document = read_ovital_bytes(_PLAIN_KML, filename="t.ovkml")
    projector = WebMercatorProjector(document.source_crs)
    x0, y0 = projector.project_one(105.8450, 32.4350)
    x1, y1 = projector.project_one(105.8550, 32.4420)
    viewport = (x0, y0, x1, y1)

    result = render_map_image(
        document,
        None,
        ExportOptions(width=600, height=450, basemap=None, viewport=viewport),
    )
    assert result.image.width() == 600


def test_export_without_annotations_keeps_old_behaviour(qapp) -> None:
    """没开标注层的旧调用不能受影响：自动图例仍然要画。"""
    document = read_ovital_bytes(_PLAIN_KML, filename="t.ovkml")
    result = render_map_image(document, None, ExportOptions(width=400, height=300, basemap=None))
    assert result.image.width() == 400
    assert result.feature_count == 1


def test_text_box_stays_in_corner_across_sizes(qapp) -> None:
    """
    文本框钉在图幅上，换尺寸仍在左下角。

    这是图幅锚定和经纬度锚定的本质差别：后者换视野会跟着跑。

    直接调用 ``draw_text_box`` 取实测矩形，而不是在成图上找颜色——成图里
    线路本身也可能是橙色，按颜色取样会把线误当成文本框。
    """
    from PySide6.QtCore import QRectF
    from PySide6.QtGui import QImage, QPainter

    from fx.features.map.drawing.annotation_painter import draw_text_box

    box = TextBoxAnnotation(
        id="t1",
        title="说明",
        body="正文",
        corner=AnchorCorner.BOTTOM_LEFT,
        width_px=200,
    )
    for width, height in ((800, 600), (1600, 1200)):
        frame = QRectF(0, 0, width, height)
        image = QImage(width, height, QImage.Format.Format_RGB32)
        image.fill(0)
        painter = QPainter(image)
        try:
            rect = draw_text_box(painter, box, frame, scale_hint=1.0)
        finally:
            painter.end()

        assert frame.contains(rect), f"{width}×{height} 文本框超出图幅: {rect}"
        # 左边、下边贴边。
        assert rect.left() == pytest.approx(0.0, abs=1.0), f"{width}×{height} 没贴左边"
        assert rect.bottom() == pytest.approx(height, abs=1.0), f"{width}×{height} 没贴下边"
        # 宽度按设置值。
        assert rect.width() == pytest.approx(200.0, abs=2.0)
