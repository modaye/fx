"""证件有效期扫描：虚拟目录树子树 → OCR 判定 → Excel 报告写回工作区。

与「Word 文件校验」的分工一致：本模块只做业务，不碰界面；
进度、取消与任务中心上报由 :mod:`fx.features.certificates.presentation.scan_ui` 负责。

报告落在被扫描目录**同级**的「证件扫描结果」文件夹里；没有这个文件夹就创建。

关于 Word 文档（可选能力，由用户勾选开启）
------------------------------------------
很多证件是「表格写在 Word 里、照片再插进去」的方式保存的。开启后，一份
``.docx`` / ``.docm`` **只产生一条结论**：正文、表格（含缴费月份列）和内嵌
图片的 OCR 文字合并后再判定。这样表格里的缴费月份不会因为图片只是公章而被漏掉。

统计口径：独立图片一张算一条，Word 文档一份算一条。内嵌图片张数另行统计，
只用于说明这份文档里识别了几张图，不再各自占一行。
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from loguru import logger

from fx.domain.dtos import NodeDTO
from fx.features.certificates.domain.scan_result import CertScanTaskResult
from fx.features.document_ops.application.api import (
    DocxCertificateText,
    DocxImageExtractError,
    DocxTextExtractError,
    enumerate_docx_images,
    extract_certificate_text,
    read_docx_image,
)
from fx.core.vfs.service import VirtualFsService
from fx_certscan.ocr import is_supported_image, lines_from_paddle_rows
from fx_certscan.report import build_report_bytes, default_report_path
from fx_certscan.rules import RuleSet, evaluate
from fx_certscan.types import CertStatus, ImageScanResult, OcrLine, Rect, ScanSummary, Verdict

__all__ = [
    "DOCX_SUFFIXES",
    "CertScanCancelledError",
    "CertScanOptions",
    "cert_scan_fit_columns",
    "collect_image_files_in_subtree",
    "collect_scan_targets_in_subtree",
    "document_lines",
    "is_supported_docx",
    "judge_docx_bytes",
    "run_cert_scan",
]


def cert_scan_fit_columns() -> bool:
    """扫描报告是否按内容收窄列宽。经结果 Port 读取，便于测试替换。"""
    from fx.features.certificates.composition import result_port

    return result_port().scan_fit_columns()


DOCX_SUFFIXES: frozenset[str] = frozenset({".docx", ".docm"})
"""可抽取内嵌图片的 Word 文档后缀。"""


class CertScanCancelledError(RuntimeError):
    """扫描被用户取消（保留已完成部分，调用方据此收尾）。"""


@dataclass(frozen=True)
class CertScanOptions:
    """扫描范围配置（对应界面上用户勾选的选项）。"""

    scan_docx_images: bool = True
    """是否扫描 Word 文档中内嵌的图片（用户可关闭；默认开启）。"""

    dedupe_same_image: bool = True
    """是否去掉内容完全相同的图片（如证件既存图片又插进 Word）。"""

    skip_ids: frozenset[str] = frozenset()
    """需要整体跳过的子树根节点 id（如回收站）。"""


@dataclass
class _ScanUnit:
    """一张待识别的图片，以及它在工作区中的来源信息。"""

    node: NodeDTO
    """所属的工作区文件节点：独立图片，或包含该图片的 Word 文档。"""

    doc_part: str = ""
    """Word 包内图片路径；独立图片为空串。"""

    image_index: int = 0
    """Word 内图片序号（1 基）；独立图片为 0。"""

    image_total: int = 0
    """Word 内图片总数；独立图片为 0。"""

    digest: bytes = b""
    """图片内容的摘要，用于识别同一文件夹里重复的独立图片。"""

    whole_document: bool = False
    """Word 整份判定。为真时不按内嵌图片拆成多条。"""

    embedded_images: int = 0
    """该 Word 中可 OCR 的内嵌图片张数，只用于进度说明。"""

    @property
    def from_docx(self) -> bool:
        return self.whole_document or bool(self.doc_part)

    @property
    def image_label(self) -> str:
        """``图片 2/3`` 形式的标识，便于定位同一文档中的具体图片。"""
        if not self.from_docx:
            return ""
        return f"图片 {self.image_index}/{self.image_total}"

    @property
    def where(self) -> str:
        """人可读的来源描述，用于日志与重复项提示。"""
        if self.from_docx:
            return f"{self.node.name} 的{self.image_label}"
        return self.node.name


def is_supported_docx(path: Path | str) -> bool:
    """是否为可抽取内嵌图片的 Word 文档。"""
    return Path(path).suffix.lower() in DOCX_SUFFIXES


# --------------------------------------------------------------------------- #
# 收集扫描目标
# --------------------------------------------------------------------------- #


def collect_image_files_in_subtree(
    vfs: VirtualFsService,
    folder_id: str,
    *,
    skip_ids: frozenset[str] | None = None,
) -> list[NodeDTO]:
    """
    返回子树内所有图片文件节点，按名称排序。

    Args:
        vfs: 工作区文件服务。
        folder_id: 起始文件夹。
        skip_ids: 需要整体跳过的子树根节点 id（如回收站）。

    回收站子树会被自动跳过（避免扫到已删除文件）。
    """
    nodes = list(
        _iter_candidate_nodes(
            vfs,
            folder_id,
            skip_ids=set(skip_ids or ()),
            include_docx=False,
        )
    )
    nodes.sort(key=lambda n: n.name.lower())
    return nodes


def collect_scan_targets_in_subtree(
    vfs: VirtualFsService,
    folder_id: str,
    *,
    include_docx: bool = True,
    skip_ids: frozenset[str] | None = None,
) -> tuple[list[NodeDTO], list[NodeDTO]]:
    """
    返回 ``(图片文件, Word 文档)`` 两类候选节点，各自按名称排序。

    供界面预估工作量、以及测试断言「哪些文件会被扫到」。
    """
    skipped = set(skip_ids or ())
    images: list[NodeDTO] = []
    docs: list[NodeDTO] = []
    for node in _iter_candidate_nodes(
        vfs, folder_id, skip_ids=skipped, include_docx=include_docx
    ):
        if is_supported_docx(node.name):
            docs.append(node)
        else:
            images.append(node)
    images.sort(key=lambda n: n.name.lower())
    docs.sort(key=lambda n: n.name.lower())
    return images, docs


def _iter_candidate_nodes(
    vfs: VirtualFsService,
    folder_id: str,
    *,
    skip_ids: set[str],
    include_docx: bool,
) -> Iterator[NodeDTO]:
    """遍历子树中的候选文件节点（图片，以及可选的 Word 文档）。"""
    from fx.features.certificates.composition import result_port, scope_port

    scope = scope_port()
    results = result_port()
    for node_id in scope.content_node_ids(vfs, folder_id):
        if _is_under_skipped(node_id, vfs, skip_ids):
            continue
        node = vfs.get(node_id)
        if node is None or not node.is_file:
            continue
        if results.node_is_inside_result_folder(
            vfs, node_id, stop_at=scope.operation_stop_id(vfs, folder_id)
        ):
            continue
        if is_supported_image(Path(node.name)) or (
            include_docx and is_supported_docx(node.name)
        ):
            yield node


def _is_under_skipped(node_id: str, vfs: VirtualFsService, skipped: set[str]) -> bool:
    """节点自身或其某个祖先是跳过集合中的节点。"""
    if not skipped:
        return False
    if node_id in skipped:
        return True
    cur = vfs.get(node_id)
    seen = 0
    while cur is not None and cur.parent_id and seen < 64:
        if cur.parent_id in skipped:
            return True
        cur = vfs.get(cur.parent_id)
        seen += 1
    return False


def _collect_skip_subtree_ids(vfs: VirtualFsService) -> frozenset[str]:
    """需要整体跳过的系统子树（回收站）。"""
    bin_folder = vfs.find_recycle_bin_folder()
    return frozenset({bin_folder.id}) if bin_folder is not None else frozenset()


def _expand_scan_units(
    vfs: VirtualFsService,
    nodes: list[NodeDTO],
    *,
    include_docx: bool,
    want_digest: bool = False,
) -> list[_ScanUnit]:
    """
    把文件节点展开成扫描单元。

    独立图片一张一条。Word 一份一条：正文、表格和内嵌图片在扫描时再合并，
    这里只确认文档能打开，并记下可 OCR 的图片张数。打不开的文档直接跳过，
    不让一个坏文件中断整批。

    Args:
        want_digest: 是否计算独立图片的内容摘要。仅在开启重复去重时需要。
            Word 不参与按图片字节去重，否则会把带表格的文档和一张同内容照片当成重复。
    """
    units: list[_ScanUnit] = []
    for node in nodes:
        if not include_docx or not is_supported_docx(node.name):
            digest = _digest_of_node(vfs, node) if want_digest else b""
            units.append(_ScanUnit(node=node, digest=digest))
            continue
        payload = _read_node_bytes(vfs, node)
        if payload is None:
            continue
        try:
            refs = enumerate_docx_images(payload)
        except DocxImageExtractError as exc:
            logger.warning("无法读取 Word 文档: {} ({})", node.name, exc)
            continue
        embedded = sum(1 for ref in refs if ref.is_ocr_supported)
        units.append(
            _ScanUnit(node=node, whole_document=True, embedded_images=embedded)
        )
    units.sort(key=lambda u: u.node.name.lower())
    return units


def _digest_of_node(vfs: VirtualFsService, node: NodeDTO) -> bytes:
    """独立图片文件的内容摘要；读取失败返回空（不参与去重）。"""
    payload = _read_node_bytes(vfs, node)
    return _digest(payload) if payload else b""


def _read_node_bytes(vfs: VirtualFsService, node: NodeDTO) -> bytes | None:
    """读取节点字节；失败时记日志并返回 ``None``（扫描继续）。"""
    try:
        return vfs.read_file_bytes(node.id)
    except Exception as exc:  # noqa: BLE001
        logger.warning("读取文件失败: {} ({})", node.name, exc)
        return None


def _digest(payload: bytes) -> bytes:
    """内容摘要，用于识别重复图片（不保存原图，避免占内存）。"""
    return hashlib.sha1(payload).digest()


def _drop_duplicate_units(units: list[_ScanUnit]) -> list[_ScanUnit]:
    """
    去掉同一文件夹里内容完全相同的独立图片。

    Word 不参与这次去重：一份文档的结论来自正文、表格和全部图片，
    不能因为其中一张图和旁边的 png 字节相同就把整份文档丢掉。
    """
    kept: list[_ScanUnit] = []
    standalone_slots: dict[tuple[str, bytes], int] = {}
    docx_slots: dict[tuple[str, bytes], int] = {}

    for unit in units:
        if not unit.digest:
            kept.append(unit)
            continue
        key = (unit.node.parent_id or "", unit.digest)

        if unit.from_docx:
            if key in standalone_slots or key in docx_slots:
                continue  # 同内容已在报告中，无需重复
            docx_slots[key] = len(kept)
            kept.append(unit)
            continue

        index = docx_slots.pop(key, None)
        if index is not None:
            # 用独立图片替换先前的 Word 内嵌条目：点开即可直接查看
            kept[index] = unit
            standalone_slots[key] = index
            continue
        standalone_slots[key] = len(kept)
        kept.append(unit)
    return kept


# --------------------------------------------------------------------------- #
# 扫描主流程
# --------------------------------------------------------------------------- #


def run_cert_scan(
    vfs: VirtualFsService,
    folder_id: str,
    rule_set: RuleSet,
    *,
    ocr: Callable[[bytes], list[dict]],
    today: date | None = None,
    progress: Callable[[int, int, str], None] | None = None,
    should_stop: Callable[[], bool] | None = None,
    display_path: Callable[[str], str] | None = None,
    options: CertScanOptions | None = None,
) -> CertScanTaskResult:
    """
    对子树内的证件图片做有效期扫描，并生成 Excel 报告。

    Args:
        vfs: 工作区服务。
        folder_id: 要扫描的文件夹节点。
        rule_set: 有效期规则。
        ocr: OCR 引擎，接收图片字节、返回含 ``box`` / ``score`` / ``text`` 的行。
        today: 判定基准日，默认系统日期。
        progress: ``(已完成, 总数, 当前文件名)`` 回调。
        should_stop: 返回 ``True`` 时中断（已完成部分保留）。
        display_path: ``node_id -> 展示路径``；不传则用节点名。
        options: 扫描范围配置；``None`` 表示按默认（含 Word 内嵌图片）。

    Returns:
        :class:`CertScanTaskResult`
    """
    opts = options or CertScanOptions()
    nodes = list(
        _iter_candidate_nodes(
            vfs,
            folder_id,
            skip_ids=set(opts.skip_ids or _collect_skip_subtree_ids(vfs)),
            include_docx=opts.scan_docx_images,
        )
    )
    raw_units = _expand_scan_units(
        vfs,
        nodes,
        include_docx=opts.scan_docx_images,
        want_digest=opts.dedupe_same_image,
    )
    units = _drop_duplicate_units(raw_units) if opts.dedupe_same_image else raw_units
    total = len(units)

    display = display_path or (lambda node_id: _default_display(vfs, node_id))
    result = CertScanTaskResult(total=total)
    result.docx_file_count = sum(1 for unit in units if unit.whole_document)
    result.docx_image_count = sum(
        unit.embedded_images for unit in units if unit.whole_document
    )
    result.duplicate_skipped = max(0, len(raw_units) - total)
    if total == 0:
        return result

    if progress is not None:
        progress(0, total, _progress_summary(result, total))

    summary = ScanSummary()
    summary.duplicate_skipped = result.duplicate_skipped
    # 独立图片先读字节并分块 OCR；分块过程中持续汇报进度，避免进度条长时间停在 0。
    prefetched = _prefetch_standalone_image_ocr(
        units,
        vfs,
        ocr,
        rule_set=rule_set,
        today=today,
        display=display,
        progress=progress,
        progress_total=total,
    )
    for index, unit in enumerate(units, start=1):
        if should_stop is not None and should_stop():
            result.cancelled = True
            summary.cancelled = True
            break
        node_path = display(unit.node.id)
        cached = prefetched.get(index - 1)
        if cached is not None:
            scan = cached
        else:
            scan = _scan_unit(unit, vfs, node_path, rule_set, ocr, today)
        summary.results.append(scan)
        _accumulate(result, scan, node_path, unit)
        if progress is not None:
            progress(index, total, scan.item_label)

    _write_report_into_vfs(vfs, folder_id, summary, result)
    return result


def _progress_summary(result: CertScanTaskResult, total: int) -> str:
    """首条进度文案：独立图片与 Word 文档各算一项。"""
    found = total + result.duplicate_skipped
    text = f"共发现 {found} 项"
    if result.duplicate_skipped:
        text += f"，去重后扫描 {total} 项"
    if result.docx_file_count:
        text += (
            f"，其中 Word 文档 {result.docx_file_count} 份"
            "（正文、表格与图片合并判定）"
        )
    return text


def _scan_unit(
    unit: _ScanUnit,
    vfs: VirtualFsService,
    node_path: str,
    rule_set: RuleSet,
    ocr: Callable[[bytes], list[dict]],
    today: date | None,
) -> ImageScanResult:
    """读取一张图片或一份 Word 并判定；异常收敛成 ERROR，不中断整批。"""
    if unit.whole_document:
        return _scan_docx_document(unit, vfs, node_path, rule_set, ocr, today)
    try:
        payload = vfs.read_file_bytes(unit.node.id)
        data = read_docx_image(payload, unit.doc_part) if unit.doc_part else payload
    except Exception as exc:  # noqa: BLE001
        detail = (
            f"读取 {unit.node.name} 的{unit.image_label} 失败：{exc}"
            if unit.from_docx
            else f"读取失败：{exc}"
        )
        return _error_scan(
            node_path,
            unit.node.name,
            detail,
            image_index=unit.image_index,
            image_total=unit.image_total,
        )

    return _scan_bytes(
        unit.node,
        data,
        rule_set,
        ocr,
        today,
        node_path=node_path,
        image_index=unit.image_index,
        image_total=unit.image_total,
    )


def judge_docx_bytes(
    payload: bytes,
    *,
    filename: str,
    display_path: str,
    rule_set: RuleSet,
    ocr: Callable[[bytes], list[dict]],
    today: date | None = None,
) -> ImageScanResult:
    """
    把一份 Word 的正文、缴费月份列和内嵌图片 OCR 合并成一条结论。

    工作区扫描和本机文件夹扫描共用这一段，避免两套判定各写一遍。
    正文解析失败时仍继续识别图片；图片 OCR 失败时仍用正文判定。
    两边都没有文字才记为未识别。
    """
    lines, image_texts, pay_months = document_lines(payload, filename, ocr)
    flat = "\n".join(line.text for line in lines)
    shown = display_path or filename
    if not lines:
        return ImageScanResult(
            path=Path(shown),
            filename=filename,
            verdict=Verdict(
                status=CertStatus.UNRECOGNIZED,
                reason="Word 文档中没有可识别的正文、表格或图片文字。",
            ),
            doc_name=filename,
        )

    try:
        verdict = evaluate(
            lines,
            rule_set,
            today=today,
            extra_text=Path(filename).stem,
            structured_months=pay_months,
            image_texts=image_texts,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("证件判定失败: {} ({})", filename, exc)
        return ImageScanResult(
            path=Path(shown),
            filename=filename,
            verdict=Verdict(status=CertStatus.ERROR, reason=f"判定失败：{exc}"),
            ocr_text=flat,
            line_count=len(lines),
            error=str(exc),
            doc_name=filename,
        )

    return ImageScanResult(
        path=Path(shown),
        filename=filename,
        verdict=verdict,
        ocr_text=flat,
        line_count=len(lines),
        doc_name=filename,
    )


def document_lines(
    payload: bytes,
    name: str,
    ocr: Callable[[bytes], list[dict]],
) -> tuple[list[OcrLine], list[str], tuple]:
    """
    读取 Word 的正文行、按图片分开的 OCR 文本，以及表格里的缴费月份。

    信息提取和有效期判定都要这三样，放在一处避免各读一遍文档。
    """
    extracted = _safe_certificate_text(payload, name)
    image_lines, image_texts = _ocr_embedded_images(payload, name, ocr)
    body_lines = _lines_from_plain_text(extracted.body_text)
    return body_lines + image_lines, image_texts, extracted.pay_months


def _scan_docx_document(
    unit: _ScanUnit,
    vfs: VirtualFsService,
    node_path: str,
    rule_set: RuleSet,
    ocr: Callable[[bytes], list[dict]],
    today: date | None,
) -> ImageScanResult:
    """读取工作区里的一份 Word，再交给 :func:`judge_docx_bytes`。"""
    display_path = node_path or unit.node.name
    try:
        payload = vfs.read_file_bytes(unit.node.id)
    except Exception as exc:  # noqa: BLE001
        return _error_scan(
            display_path,
            unit.node.name,
            f"读取失败：{exc}",
            as_document=True,
        )
    return judge_docx_bytes(
        payload,
        filename=unit.node.name,
        display_path=display_path,
        rule_set=rule_set,
        ocr=ocr,
        today=today,
    )


def _safe_certificate_text(payload: bytes, name: str) -> DocxCertificateText:
    """读取正文和缴费月份列；失败时返回空文本，让图片 OCR 继续。"""
    try:
        return extract_certificate_text(payload)
    except DocxTextExtractError as exc:
        logger.warning("读取 Word 正文失败: {} ({})", name, exc)
        return DocxCertificateText.empty()


def _ocr_embedded_images(
    payload: bytes,
    name: str,
    ocr: Callable[[bytes], list[dict]],
) -> tuple[list[OcrLine], list[str]]:
    """识别文档内每张可 OCR 的图片，返回行列表和按图片分开的文本。"""
    try:
        refs = [ref for ref in enumerate_docx_images(payload) if ref.is_ocr_supported]
    except DocxImageExtractError as exc:
        logger.warning("枚举 Word 内嵌图片失败: {} ({})", name, exc)
        return [], []

    payloads: list[bytes] = []
    kept_refs: list = []
    for ref in refs:
        try:
            payloads.append(read_docx_image(payload, ref.part_name))
            kept_refs.append(ref)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Word 内嵌图片读取失败: {} {} ({})", name, ref.part_name, exc)
    rows_list = _map_ocr(ocr, payloads)

    lines: list[OcrLine] = []
    texts: list[str] = []
    for ref, rows in zip(kept_refs, rows_list, strict=False):
        try:
            recognized = lines_from_paddle_rows(rows)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Word 内嵌图片 OCR 失败: {} {} ({})", name, ref.part_name, exc)
            continue
        if not recognized:
            continue
        lines.extend(recognized)
        texts.append("\n".join(line.text for line in recognized))
    return lines, texts


def _map_ocr(ocr: Callable[[bytes], list[dict]], payloads: list[bytes]) -> list[list[dict]]:
    """批量 OCR：默认引擎走 worker 池；其它回调逐张调用（异常交给调用方）。"""
    if not payloads:
        return []
    try:
        from layer.ocr.engine import map_ocr as engine_map_ocr
        from layer.ocr.engine import ocr_image as engine_ocr_image

        if ocr is engine_ocr_image:
            return engine_map_ocr(ocr, payloads)
    except Exception:  # noqa: BLE001
        pass
    return [ocr(item) for item in payloads]


def _prefetch_standalone_image_ocr(
    units: list,
    vfs: VirtualFsService,
    ocr: Callable[[bytes], list[dict]],
    *,
    rule_set: RuleSet,
    today: date | None,
    display: Callable[[str], str],
    progress: Callable[[int, int, str], None] | None = None,
    progress_total: int | None = None,
) -> dict[int, ImageScanResult]:
    """
    预先读取并分块 OCR 所有「非整份 Word」扫描单元。

    返回 ``{unit_index: ImageScanResult}``；读取失败的单元也放入结果，
    主循环命中缓存后不再访问 vfs。整份 Word 不在此预取（内部再并发其内嵌图）。

    分块识别时持续调用 ``progress``，避免引擎冷启动 + 整批 OCR 期间进度条卡死。
    取消仍由主循环的 ``should_stop`` 处理（预取阶段以进度刷新为主）。
    """
    indexed_payloads: list[tuple[int, object, bytes, str]] = []
    ready: dict[int, ImageScanResult] = {}
    total = progress_total if progress_total is not None else len(units)
    for index, unit in enumerate(units):
        if unit.whole_document:
            continue
        node_path = display(unit.node.id)
        try:
            payload = vfs.read_file_bytes(unit.node.id)
            data = read_docx_image(payload, unit.doc_part) if unit.doc_part else payload
        except Exception as exc:  # noqa: BLE001
            detail = (
                f"读取 {unit.node.name} 的{unit.image_label} 失败：{exc}"
                if unit.from_docx
                else f"读取失败：{exc}"
            )
            ready[index] = _error_scan(
                node_path,
                unit.node.name,
                detail,
                image_index=unit.image_index,
                image_total=unit.image_total,
            )
            continue
        indexed_payloads.append((index, unit, data, node_path))

    if not indexed_payloads:
        return ready

    if progress is not None:
        progress(0, total, "正在加载 OCR 引擎…")
    _ensure_ocr_engine_ready(ocr)

    chunk = _ocr_prefetch_chunk_size()
    for start in range(0, len(indexed_payloads), chunk):
        part = indexed_payloads[start : start + chunk]
        try:
            rows_list: list[list[dict] | BaseException] = list(
                _map_ocr(ocr, [item[2] for item in part])
            )
        except Exception:  # noqa: BLE001
            rows_list = []
            for _index, _unit, data, _node_path in part:
                try:
                    rows_list.append(ocr(data))
                except Exception as exc:  # noqa: BLE001
                    rows_list.append(exc)
        for (index, unit, _data, node_path), rows in zip(part, rows_list, strict=False):
            if isinstance(rows, BaseException):
                ready[index] = _error_scan(
                    node_path,
                    unit.node.name,
                    f"OCR 失败：{rows}",
                    image_index=unit.image_index,
                    image_total=unit.image_total,
                )
            else:
                ready[index] = _scan_bytes(
                    unit.node,
                    b"",
                    rule_set,
                    ocr,
                    today,
                    node_path=node_path,
                    image_index=unit.image_index,
                    image_total=unit.image_total,
                    precomputed_rows=rows,
                )
            if progress is not None:
                progress(index + 1, total, unit.node.name)
    return ready


def _ensure_ocr_engine_ready(ocr: Callable[[bytes], list[dict]]) -> None:
    """在真正识别前拉起 oar 池，便于进度文案覆盖冷启动等待。"""
    try:
        from layer.ocr.engine import effective_ocr_backend, get_oar_pool, lock, ocr_image
    except Exception:  # noqa: BLE001
        return
    if ocr is not ocr_image:
        return
    if effective_ocr_backend() != "oar":
        return
    with lock:
        get_oar_pool()


def _ocr_prefetch_chunk_size() -> int:
    """预取分块大小：与 image_batch 对齐，保证进度能阶段性刷新。"""
    try:
        from layer.ocr.engine import effective_oar_image_batch

        return max(1, int(effective_oar_image_batch()))
    except Exception:  # noqa: BLE001
        return 1


def _lines_from_plain_text(text: str) -> list[OcrLine]:
    """把 Word 正文拆成 OCR 行。坐标只为满足行结构，判定主要靠文本。"""
    lines: list[OcrLine] = []
    for index, raw in enumerate(text.splitlines()):
        stripped = raw.strip()
        if not stripped:
            continue
        top = float(index * 20)
        lines.append(
            OcrLine(
                text=stripped,
                score=1.0,
                rect=Rect(0.0, top, 400.0, top + 18.0),
            )
        )
    return lines


def _error_scan(
    path_text: str,
    filename: str,
    message: str,
    *,
    image_index: int = 0,
    image_total: int = 0,
    as_document: bool = False,
) -> ImageScanResult:
    return ImageScanResult(
        path=Path(path_text),
        filename=filename,
        verdict=Verdict(status=CertStatus.ERROR, reason=message),
        error=message,
        doc_name=filename if (image_index or as_document) else "",
        image_index=image_index,
        image_total=image_total,
    )


def _default_display(vfs: VirtualFsService, node_id: str) -> str:
    """用当前这次任务自己的 vfs 拼路径，避免后台线程再去碰界面上的数据库连接。"""
    return vfs.node_display_path(node_id) or node_id


def _scan_bytes(
    node: NodeDTO,
    data: bytes,
    rule_set: RuleSet,
    ocr: Callable[[bytes], list[dict]],
    today: date | None,
    *,
    node_path: str | None = None,
    image_index: int = 0,
    image_total: int = 0,
    precomputed_rows: list[dict] | None = None,
) -> ImageScanResult:
    """
    对单个图片字节做 OCR + 判定，异常收敛成 ERROR。

    Args:
        node_path: 该文件在工作区中的完整展示路径；缺省用文件名。
            报告里的「完整路径」列直接取这个值，因此必须由调用方传入。
        image_index: Word 内图片序号（1 基）；独立图片为 0。
        image_total: Word 内图片总数；独立图片为 0。
        precomputed_rows: 已并发算好的 OCR 行；给出时跳过再次调用 ``ocr``。
    """
    display_path = node_path or node.name
    doc_name = node.name if image_index else ""
    try:
        rows = precomputed_rows if precomputed_rows is not None else ocr(data)
    except Exception as exc:  # noqa: BLE001
        logger.warning("证件 OCR 失败: {} ({})", node.name, exc)
        return ImageScanResult(
            path=Path(display_path),
            filename=node.name,
            verdict=Verdict(status=CertStatus.ERROR, reason=f"OCR 失败：{exc}"),
            error=str(exc),
            doc_name=doc_name,
            image_index=image_index,
            image_total=image_total,
        )

    lines = lines_from_paddle_rows(rows)
    flat = "".join(line.text for line in lines)
    if not lines:
        return ImageScanResult(
            path=Path(display_path),
            filename=node.name,
            verdict=Verdict(
                status=CertStatus.UNRECOGNIZED,
                reason="OCR 未识别到文字，图片可能模糊、过小或不是证件照片。",
            ),
            doc_name=doc_name,
            image_index=image_index,
            image_total=image_total,
        )

    try:
        verdict = evaluate(lines, rule_set, today=today, extra_text=Path(node.name).stem)
    except Exception as exc:  # noqa: BLE001
        logger.warning("证件判定失败: {} ({})", node.name, exc)
        return ImageScanResult(
            path=Path(display_path),
            filename=node.name,
            verdict=Verdict(status=CertStatus.ERROR, reason=f"判定失败：{exc}"),
            ocr_text=flat,
            line_count=len(lines),
            error=str(exc),
            doc_name=doc_name,
            image_index=image_index,
            image_total=image_total,
        )

    return ImageScanResult(
        path=Path(display_path),
        filename=node.name,
        verdict=verdict,
        ocr_text=flat,
        line_count=len(lines),
        doc_name=doc_name,
        image_index=image_index,
        image_total=image_total,
    )


def _accumulate(
    result: CertScanTaskResult,
    scan: ImageScanResult,
    path_text: str,
    unit: _ScanUnit,
) -> None:
    """把单张结果并入汇总，并把「需要关注」的行写入明细。"""
    result.processed += 1
    status = scan.status
    if status is CertStatus.EXPIRED:
        result.expired_count += 1
    elif status is CertStatus.URGENT:
        result.urgent_count += 1
    elif status is CertStatus.VALID:
        result.valid_count += 1
    elif status is CertStatus.PERMANENT:
        result.permanent_count += 1
    elif status is CertStatus.NOT_QUALIFIED:
        result.not_qualified_count += 1
    elif status is CertStatus.NEEDS_REVIEW:
        result.needs_review_count += 1
    elif status is CertStatus.UNRECOGNIZED:
        result.unrecognized_count += 1
    else:
        result.error_count += 1

    if not status.is_bad:
        return
    where = (
        f"{path_text} [{scan.image_label}]" if scan.image_label else path_text
    )
    detail = f"{where} — {scan.verdict.reason}"
    result.row_details.append((len(result.row_details), status.value, detail))
    # 与 row_details 等长对齐，任务中心据此在树中定位该文件
    result.row_detail_node_ids.append(unit.node.id)


def _write_report_into_vfs(
    vfs: VirtualFsService,
    folder_id: str,
    summary: ScanSummary,
    result: CertScanTaskResult,
) -> None:
    """
    生成报告并写回工作区。

    文件放在被扫描目录同级的「证件扫描结果」文件夹里；没有就创建。
    失败只记日志，不影响扫描结果本身。
    """
    if not summary.results:
        return
    folder = vfs.get(folder_id)
    folder_label = folder.name if folder is not None else "扫描结果"

    report_name = default_report_path(Path(folder_label)).name
    try:
        payload = build_report_bytes(summary, fit_columns=cert_scan_fit_columns())
    except Exception as exc:  # noqa: BLE001
        logger.warning("证件扫描报告生成失败: {}", exc)
        return

    try:
        from fx.features.certificates.composition import result_port

        result_folder_id, container_id = result_port().ensure_result_folder(vfs, folder_id)
        node = vfs.create_file(result_folder_id, report_name, payload)
    except Exception as exc:  # noqa: BLE001
        logger.warning("证件扫描报告写入工作区失败: {}", exc)
        return
    from fx.features.certificates.composition import result_port

    result.report_display_path = f"{result_port().result_folder_name()}/{node.name}"
    result.report_node_id = node.id
    # 结果文件夹和它的父节点都要刷新，新建的目录和里面的 xlsx 才会出现在树上
    result.report_parent_id = result_folder_id
    result.report_container_id = container_id
