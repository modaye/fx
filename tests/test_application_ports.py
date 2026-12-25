"""Application 层边界：不导入 Infrastructure / 旧 services，用例只依赖 Port。"""

from __future__ import annotations

import ast
from pathlib import Path

from fx.features.batch_generation.application.use_cases.batch import CheckOutputConflict, SelectRows
from fx.features.cad.application.use_cases.cad import CacheCadDocument, LoadCadDocument
from fx.features.certificates.application.use_cases.certificates import ExtractLocalFolder, ScanLocalFolder
from fx.features.crossing_net.application.use_cases.crossing_net import (
    CreateSpans,
    ExportResult,
    GenerateResult,
    InspectScene,
    SavePoint,
)
from fx.features.document_ops.application.use_cases.document_ops import (
    CheckDocxIntegrity,
    CompareDocuments,
    ConvertOffice,
    MergeDocuments,
    PreviewDocument,
)
from fx.features.map.application.use_cases.map import ExportMap, FetchContext, ReadMap, ReadWriteAnnotations

SRC = Path(__file__).resolve().parents[1] / "src" / "fx"
FEATURES = SRC / "features"


def _imports(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.append(node.module)
    return found


def test_application_modules_do_not_import_infrastructure_or_legacy_services() -> None:
    """各 Feature Application 不得静态导入本层 Infrastructure 或 ``fx.services``。"""
    offenders: list[str] = []
    for path in FEATURES.glob("*/application/**/*.py"):
        for module in _imports(path):
            if ".infrastructure" in module or module == "fx.services" or module.startswith("fx.services."):
                offenders.append(f"{path.relative_to(SRC)} -> {module}")
    assert offenders == []


def test_application_api_modules_do_not_import_infrastructure() -> None:
    """Application API 源码中不得出现 Infrastructure 导入。"""
    offenders: list[str] = []
    for path in FEATURES.glob("*/application/api.py"):
        text = path.read_text(encoding="utf-8")
        if "infrastructure" in text:
            offenders.append(str(path.relative_to(SRC)))
    assert offenders == []


class _CrossingNetFake:
    """跨越封网用例的假 Port。"""

    def inspect_scene(self, vfs, dwg_node_id, prefs):  # noqa: ANN001
        return ("inspect", vfs, dwg_node_id, prefs)

    def resolve_scene(self, vfs, dwg_node_id, prefs):  # noqa: ANN001
        return ("resolve", vfs, dwg_node_id, prefs)

    def node_has_feature(self, vfs, node_id, feature_id, rules=None):  # noqa: ANN001
        return True

    def find_data_workbook_node(self, vfs, prefs, scene_folder_id):  # noqa: ANN001
        return ("workbook", vfs, prefs, scene_folder_id)

    def find_source_dwg_node(self, vfs, node_id):  # noqa: ANN001
        return ("dwg", vfs, node_id)

    def save_result_dwg(self, vfs, context, document):  # noqa: ANN001
        return ("dwg-save", vfs, context, document)

    def save_result_docx(self, vfs, context, payload):  # noqa: ANN001
        return ("docx-save", vfs, context, payload)

    def load_points(self, vfs, workbook_id, span_name, prefs):  # noqa: ANN001
        return ("load", vfs, workbook_id, span_name, prefs)

    def save_point(self, vfs, workbook_id, span_name, kind, point, prefs):  # noqa: ANN001
        return ("save", vfs, workbook_id, span_name, kind, point, prefs)

    def save_point_bytes(self, data, filename, span_name, kind, point, prefs):  # noqa: ANN001
        return ("save-bytes", data, filename, span_name, kind, point, prefs)

    def build_point_bytes(self, data, filename, span_name, kind, point, prefs):  # noqa: ANN001
        return ("build-bytes", data, filename, span_name, kind, point, prefs)

    def read_points_from_bytes(self, data, filename, span_name, prefs):  # noqa: ANN001
        return ("read-bytes", data, filename, span_name, prefs)

    def ensure_rope_tension_headers(self, vfs, workbook_id, prefs):  # noqa: ANN001
        return ("headers", vfs, workbook_id, prefs)

    def create_span_folders_from_table(self, vfs, prefs, scene_folder_id=None):  # noqa: ANN001
        return ("create", vfs, prefs, scene_folder_id)

    def rename_span(self, vfs, prefs, old_name, new_name, scene_folder_id=None):  # noqa: ANN001
        return ("rename", vfs, prefs, old_name, new_name, scene_folder_id)

    def draw(self, document, table, prefs):  # noqa: ANN001
        return ("draw", document, table, prefs)

    def add_distance_dimension(self, document, a, b, prefs):  # noqa: ANN001
        return ("dim", document, a, b, prefs)

    def clone_document(self, document, *, suffix=".dxf"):  # noqa: ANN001
        return ("clone", document, suffix)

    def build_docx(self, *, title, png_bytes, caption=""):  # noqa: ANN001
        return b"docx:" + title.encode() + png_bytes + caption.encode()


def test_crossing_net_use_cases_delegate_to_port() -> None:
    port = _CrossingNetFake()
    prefs = object()
    vfs = object()
    assert InspectScene(port).inspect(vfs, "dwg", prefs)[0] == "inspect"  # type: ignore[arg-type]
    assert SavePoint(port).load(vfs, "wb", "A", prefs)[0] == "load"  # type: ignore[arg-type]
    assert CreateSpans(port).create_from_table(vfs, prefs)[0] == "create"  # type: ignore[arg-type]
    assert GenerateResult(port).draw(object(), object(), prefs)[0] == "draw"  # type: ignore[arg-type]
    assert ExportResult(port).build_docx(title="t", png_bytes=b"p") == b"docx:tp"


class _MapFake:
    """地图用例的假 Port。"""

    def read_map_bytes(self, data, **kwargs):  # noqa: ANN001
        return ("map", data, kwargs)

    def load_annotations(self, vfs, node, raw_bytes):  # noqa: ANN001
        return ("ann", vfs, node, raw_bytes)

    def read_sidecar(self, vfs, ovobj):  # noqa: ANN001
        return ("sidecar", vfs, ovobj)

    def write_sidecar(self, vfs, ovobj, annotations):  # noqa: ANN001
        return ("write", vfs, ovobj, annotations)

    def read_annotations_from_kml(self, kml_bytes):  # noqa: ANN001
        return ("kml", kml_bytes)

    def merge_annotations_into_kml(self, kml_bytes, annotations):  # noqa: ANN001
        return b"merged"

    def visible_nodes(self, nodes):  # noqa: ANN001
        return list(nodes)

    def fetch_context(self, bounds, **kwargs):  # noqa: ANN001
        return ("ctx", bounds, kwargs)

    def render_image(self, document, context, options, **kwargs):  # noqa: ANN001
        return ("render", document, context, options, kwargs)

    def export_dxf(self, document, target, **kwargs):  # noqa: ANN001
        return ("dxf", document, target, kwargs)


def test_map_use_cases_delegate_to_port() -> None:
    port = _MapFake()
    assert ReadMap(port).execute(b"ov", filename="a.ovkml")[0] == "map"  # type: ignore[arg-type]
    assert ReadWriteAnnotations(port).read_kml(b"<kml/>")[0] == "kml"  # type: ignore[arg-type]
    assert FetchContext(port).execute((0.0, 0.0, 1.0, 1.0))[0] == "ctx"  # type: ignore[arg-type]
    assert ExportMap(port).render(None, None, object())[0] == "render"  # type: ignore[arg-type]


class _CadFake:
    """CAD 用例的假 Port。"""

    def is_available(self) -> bool:
        return True

    def create_loader(self, vfs):  # noqa: ANN001
        return ("loader", vfs)

    def bytes_digest(self, data: bytes) -> str:
        return data.hex()

    def take_cached(self, digest: str) -> object | None:
        return ("cached", digest)

    def remember(self, digest: str, document: object) -> None:
        self.last = (digest, document)

    def drop_cached(self, digest: str) -> None:
        self.dropped = digest

    def materialize(self, loader, node_id, filename):  # noqa: ANN001
        return Path(filename)


def test_cad_use_cases_delegate_to_port() -> None:
    port = _CadFake()
    assert LoadCadDocument(port).available() is True  # type: ignore[arg-type]
    assert LoadCadDocument(port).digest(b"ab") == "6162"  # type: ignore[arg-type]
    cache = CacheCadDocument(port)  # type: ignore[arg-type]
    cache.remember("d", object())
    cache.drop("d")
    assert port.dropped == "d"


class _BatchFake:
    """批量生成用例的假 Port。"""

    def create_service(self, workspace_root, registry=None):  # noqa: ANN001
        return ("svc", workspace_root, registry)

    def create_marker_validation_service(self, workspace_root):  # noqa: ANN001
        return ("validate", workspace_root)

    def rows_for_format(self, df, row_indices, template_column, template_format):  # noqa: ANN001
        return [0]

    def planned_output_collides(self, vfs, workspace_root, **kwargs):  # noqa: ANN001
        return True


def test_batch_use_cases_delegate_to_port() -> None:
    port = _BatchFake()
    assert SelectRows(port).execute(object(), [1], "模板", "docx") == [0]  # type: ignore[arg-type]
    assert CheckOutputConflict(port).execute(object(), Path("."), name="a") is True  # type: ignore[arg-type]


class _LocalFolderFake:
    """证件本机目录用例的假 Port。"""

    def scan_local_folder(self, folder, rule_set, *, ocr, today=None, **kwargs):  # noqa: ANN001
        return ("scan", folder, rule_set, today, kwargs)

    def extract_local_folder(self, folder, *, ocr, profiles, **kwargs):  # noqa: ANN001
        return ("extract", folder, profiles, kwargs)


def test_certificate_local_folder_use_cases_delegate_to_port() -> None:
    port = _LocalFolderFake()
    folder = Path(".")
    ocr = lambda _data: []  # noqa: E731
    assert ScanLocalFolder(port).execute(folder, object(), ocr=ocr)[0] == "scan"  # type: ignore[arg-type]
    assert ExtractLocalFolder(port).execute(folder, ocr=ocr, profiles=object())[0] == "extract"  # type: ignore[arg-type]


class _DocOpsFake:
    """文档操作用例的假 Port。"""

    def convert_office_to_pdf(self, source_path, pdf_path, **kwargs):  # noqa: ANN001
        return pdf_path

    def is_excel_pdf_source(self, path):  # noqa: ANN001
        return str(path).endswith(".xlsx")

    def merge_docx_files(self, source_paths, output_path, **kwargs):  # noqa: ANN001
        return output_path

    def merge_pdf_files(self, source_paths, output_path, **kwargs):  # noqa: ANN001
        return output_path

    def recover_after_docx_to_pdf_worker_abort(self) -> None:
        self.recovered = True

    def collect_docx_files(self, vfs, folder_id):  # noqa: ANN001
        return [("docx", folder_id)]

    def is_docx_bytes_healthy(self, data: bytes) -> bool:
        return data.startswith(b"PK")

    def ensure_word_diff_available(self) -> None:
        self.ready = True

    def compare_docx_paths(self, left, right):  # noqa: ANN001
        return ("cmp", left, right)

    def export_marked_docx(self, left, right, output):  # noqa: ANN001
        return 0

    def build_embedded_preview(self, left, right):  # noqa: ANN001
        return ("preview", left, right)

    def format_change_list(self, result):  # noqa: ANN001
        return str(result)

    def create_preview_server(self, docx_path, **kwargs):  # noqa: ANN001
        return ("server", docx_path)


def test_document_ops_use_cases_delegate_to_port() -> None:
    port = _DocOpsFake()
    src = Path("a.docx")
    out = Path("b.pdf")
    assert ConvertOffice(port).execute(src, out) == out  # type: ignore[arg-type]
    assert MergeDocuments(port).merge_docx([src], Path("m.docx")) == Path("m.docx")  # type: ignore[arg-type]
    assert CheckDocxIntegrity(port).collect(object(), "folder") == [("docx", "folder")]  # type: ignore[arg-type]
    CompareDocuments(port).ensure_available()  # type: ignore[arg-type]
    assert port.ready is True
    assert PreviewDocument(port).create_server(src)[0] == "server"  # type: ignore[arg-type]
