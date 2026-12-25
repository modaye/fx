"""证件信息提取：子树 → OCR → 归类 → 抽字段 → 按类型写出 Excel。

与「检查证件有效期」是**两个独立功能**（独立的入口、worker 与结果类型）：
用户明确要求两者互不影响，避免为了加字段抽取而牵动已有的判定流程。

共享的只有底层纯工具：VFS 读写、OCR 适配、Word 正文/内嵌图片解析、
证书类型档案与报表生成。判定逻辑不共享——信息表虽然也给出「状态」列，
但那是调用同一个规则求值函数得到的结果，不是复制一份判定代码。

输出位置：被扫描目录同级的「证件扫描结果」文件夹（没有就创建），
一类证件一个文件，文件名形如 ``建造师证.xlsx``。
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from loguru import logger

from fx.domain.dtos import NodeDTO
from fx.features.certificates.domain.info_extract_result import CertInfoExtractResult, CertInfoFile
from fx.features.document_ops.application.api import (
    DocxCertificateText,
    DocxImageExtractError,
    DocxTextExtractError,
    enumerate_docx_images,
    extract_certificate_text,
    read_docx_image,
)
from fx.core.vfs.service import VirtualFsService
from fx_certscan.cert_profile import CertProfile, ProfileSet, default_profile_set
from fx_certscan.fields import ExtractedFields, FieldSpec, extract_fields
from fx_certscan.info_report import InfoRow, group_rows_by_profile, write_info_workbook
from fx_certscan.ocr import is_supported_image, lines_from_paddle_rows
from fx_certscan.rules import RuleSet, evaluate
from fx_certscan.types import OcrLine, Rect, Verdict

__all__ = [
    "CertInfoExtractOptions",
    "cert_extract_fit_columns",
    "collect_info_targets_in_subtree",
    "run_cert_info_extract",
]


def cert_extract_fit_columns() -> bool:
    """信息表是否按内容收窄列宽。经结果 Port 读取，便于测试替换。"""
    from fx.features.certificates.composition import result_port

    return result_port().extract_fit_columns()


@dataclass(frozen=True)
class CertInfoExtractOptions:
    """提取范围配置。"""

    scan_docx: bool = True
    """是否处理 Word 文档（正文 + 内嵌图片合并成一条材料）。"""

    dedupe_same_image: bool = True
    """是否去掉内容完全相同的独立图片。"""

    skip_ids: frozenset[str] = frozenset()
    """需要整体跳过的子树根节点 id（默认自动跳过回收站）。"""

    stamp: str = ""
    """文件名时间戳。为空时用 ``类型名.xlsx``，便于直接当数据源复用。"""


@dataclass
class _Material:
    """一份待提取的材料：一张图片或一份 Word 文档。"""

    node: NodeDTO
    """所属工作区文件节点。"""

    digest: bytes = b""
    """独立图片的内容摘要，用于去重。"""

    whole_document: bool = False
    """Word 整份处理（正文 + 表格 + 内嵌图片合并）。"""


# --------------------------------------------------------------------------- #
# 目标收集
# --------------------------------------------------------------------------- #


def collect_info_targets_in_subtree(
    vfs: VirtualFsService,
    folder_id: str,
    *,
    include_docx: bool = True,
    skip_ids: frozenset[str] | None = None,
) -> tuple[list[NodeDTO], list[NodeDTO]]:
    """
    返回子树内 ``(图片文件, Word 文档)`` 两类候选，各自按名称排序。

    供界面预估工作量，也便于测试断言「哪些文件会被处理」。
    """
    skipped = set(skip_ids or ())
    if not skipped:
        recycle = vfs.find_recycle_bin_folder()
        skipped = {recycle.id} if recycle is not None else set()

    images: list[NodeDTO] = []
    docs: list[NodeDTO] = []
    for node in _iter_candidate_nodes(
        vfs, folder_id, skip_ids=skipped, include_docx=include_docx
    ):
        if _is_docx(node.name):
            docs.append(node)
        else:
            images.append(node)
    images.sort(key=lambda node: node.name.lower())
    docs.sort(key=lambda node: node.name.lower())
    return images, docs


def _iter_candidate_nodes(
    vfs: VirtualFsService,
    folder_id: str,
    *,
    skip_ids: set[str],
    include_docx: bool,
) -> Iterator[NodeDTO]:
    """遍历子树中的图片（可选 Word 文档），跳过回收站等系统子树。"""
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
            include_docx and _is_docx(node.name)
        ):
            yield node


def _is_docx(name: str) -> bool:
    return Path(name).suffix.lower() in (".docx", ".docm")


def _is_under_skipped(node_id: str, vfs: VirtualFsService, skipped: set[str]) -> bool:
    """节点自身或其某位祖先是跳过集合中的节点。"""
    if not skipped:
        return False
    if node_id in skipped:
        return True
    current = vfs.get(node_id)
    depth = 0
    while current is not None and current.parent_id and depth < 64:
        if current.parent_id in skipped:
            return True
        current = vfs.get(current.parent_id)
        depth += 1
    return False


# --------------------------------------------------------------------------- #
# 主流程
# --------------------------------------------------------------------------- #


def run_cert_info_extract(
    vfs: VirtualFsService,
    folder_id: str,
    *,
    ocr: Callable[[bytes], list[dict]],
    profile_set: ProfileSet | None = None,
    rule_set: RuleSet | None = None,
    today: date | None = None,
    progress: Callable[[int, int, str], None] | None = None,
    should_stop: Callable[[], bool] | None = None,
    display_path: Callable[[str], str] | None = None,
    options: CertInfoExtractOptions | None = None,
    field_registry: Mapping[str, FieldSpec] | None = None,
) -> CertInfoExtractResult:
    """
    对子树内的证件提取结构化信息，并按证件类型写出 Excel。

    Args:
        vfs: 工作区服务。
        folder_id: 要处理的文件夹节点。
        ocr: OCR 引擎（接收图片字节、返回含 ``box`` / ``score`` / ``text`` 的行）。
        profile_set: 证件类型档案；``None`` 表示用内置默认。
        rule_set: 有效期规则；给出时信息表额外带上「状态 / 到期日 / 剩余天数」。
        today: 判定基准日，默认系统日期。
        progress: ``(已完成, 总数, 当前名称)`` 回调。
        should_stop: 返回 ``True`` 时中断，已完成部分照常出表。
        display_path: ``node_id -> 展示路径``；不传则用节点名。
        options: 范围配置；``None`` 表示用默认（含 Word、去重、跳过回收站）。
        field_registry: 字段提取规则。``None`` 用内置字段表。

    Returns:
        :class:`CertInfoExtractResult`，含逐条明细与已生成文件清单。
    """
    opts = options or CertInfoExtractOptions()
    profiles = profile_set or default_profile_set()

    images, docs = collect_info_targets_in_subtree(
        vfs, folder_id, include_docx=opts.scan_docx, skip_ids=opts.skip_ids
    )
    materials = _build_materials(vfs, images, docs, opts)
    total = len(materials)

    display = display_path or (lambda node_id: _default_display(vfs, node_id))
    result = CertInfoExtractResult(total=total)
    root = vfs.get(folder_id)
    result.folder_display_path = root.name if root is not None else ""

    if total == 0:
        return result
    if progress is not None:
        progress(0, total, f"共发现 {total} 项")

    # 独立图片材料先分块 OCR（带进度），Word 材料仍在循环内处理。
    image_ocr_cache, prefetch_failed = _prefetch_image_material_ocr(
        materials,
        vfs,
        ocr,
        result,
        progress=progress,
        progress_total=total,
    )
    rows: list[InfoRow] = []
    for index, material in enumerate(materials, start=1):
        if should_stop is not None and should_stop():
            result.cancelled = True
            break
        if (index - 1) in prefetch_failed:
            # 预取阶段已经失败并计过数，这里只推进进度，不再重试造成重复计数。
            result.processed += 1
            if progress is not None:
                progress(index, total, material.node.name)
            continue
        path_text = display(material.node.id)
        row = _extract_from_material(
            material,
            vfs,
            path_text=path_text,
            profiles=profiles,
            rule_set=rule_set,
            ocr=ocr,
            today=today,
            result=result,
            field_registry=field_registry,
            precomputed_image_rows=image_ocr_cache.get(index - 1),
        )
        if row is not None:
            rows.append(row)
        result.processed += 1
        if progress is not None:
            progress(index, total, material.node.name)

    _write_info_files(vfs, folder_id, rows, profiles, result, stamp=opts.stamp)
    return result


def _build_materials(
    vfs: VirtualFsService,
    images: list[NodeDTO],
    docs: list[NodeDTO],
    opts: CertInfoExtractOptions,
) -> list[_Material]:
    """把节点列表转成材料列表，并按需去重。"""
    materials: list[_Material] = []
    seen: set[tuple[str, bytes]] = set()
    for node in images:
        digest = b""
        if opts.dedupe_same_image:
            payload = _read_node_bytes(vfs, node)
            digest = hashlib.sha1(payload).digest() if payload else b""
            key = (node.parent_id or "", digest)
            if digest and key in seen:
                continue
            seen.add(key)
        materials.append(_Material(node=node, digest=digest))
    for node in docs:
        materials.append(_Material(node=node, whole_document=True))
    materials.sort(key=lambda item: item.node.name.lower())
    return materials


# --------------------------------------------------------------------------- #
# 单份材料
# --------------------------------------------------------------------------- #


def _extract_from_material(
    material: _Material,
    vfs: VirtualFsService,
    *,
    path_text: str,
    profiles: ProfileSet,
    rule_set: RuleSet | None,
    ocr: Callable[[bytes], list[dict]],
    today: date | None,
    result: CertInfoExtractResult,
    field_registry: Mapping[str, FieldSpec] | None = None,
    precomputed_image_rows: list[dict] | None = None,
) -> InfoRow | None:
    """处理一份材料，返回可写入报表的一行；失败时只记录并返回 ``None``。"""
    lines, image_texts, structured_months = _collect_lines(
        material,
        vfs,
        ocr,
        result,
        precomputed_image_rows=precomputed_image_rows,
    )
    if lines is None:
        return None
    if not lines:
        result.unrecognized_count += 1
        result.add_detail(
            material.node.id,
            "未识别",
            f"{path_text} — OCR 未识别到任何文字，图片可能模糊或不是证件照片。",
        )
        return None

    text = "\n".join(line.text for line in lines)
    profile = profiles.classify(text)
    fields = extract_fields(lines, keys=profile.field_keys, registry=field_registry)
    verdict = _evaluate_safely(
        lines,
        rule_set,
        material,
        today=today,
        structured_months=structured_months,
        image_texts=image_texts,
        result=result,
        path_text=path_text,
    )

    if not fields.has_any():
        result.empty_count += 1
        result.add_detail(
            material.node.id,
            profile.name,
            f"{path_text} — 归属于「{profile.name}」，但一个字段都没抽到，请人工核对。",
        )
        return _row(profile, fields, verdict, path_text, material)

    result.extracted += 1
    _record_notable(material, profile, verdict, path_text, result)
    return _row(profile, fields, verdict, path_text, material)


def _row(
    profile: CertProfile,
    fields: ExtractedFields,
    verdict: Verdict | None,
    path_text: str,
    material: _Material,
) -> InfoRow:
    """把抽取结果与判定结果打包成报表一行。"""
    return InfoRow.from_verdict(
        profile_key=profile.key,
        values=fields.values,
        verdict=verdict,
        source_path=path_text,
        source_name=material.node.name,
    )


def _record_notable(
    material: _Material,
    profile: CertProfile,
    verdict: Verdict | None,
    path_text: str,
    result: CertInfoExtractResult,
) -> None:
    """只在值得关注时进任务中心明细：判定异常状态，或信息残缺。"""
    if verdict is None:
        return
    if not verdict.status.is_bad:
        return
    result.add_detail(
        material.node.id,
        profile.name,
        f"{path_text} — {verdict.status.value}：{verdict.reason}",
    )


def _evaluate_safely(
    lines: list[OcrLine],
    rule_set: RuleSet | None,
    material: _Material,
    *,
    today: date | None,
    structured_months: list | None,
    image_texts: list[str] | None,
    result: CertInfoExtractResult,
    path_text: str,
) -> Verdict | None:
    """
    调用有效期规则求值（仅为了信息表的「状态」列）。

    规则集未提供、或求值出错时返回 ``None``：宁可在状态列留空，
    也不能因为判定失败而丢掉已经抽到的信息。
    """
    if rule_set is None:
        return None
    try:
        return evaluate(
            lines,
            rule_set,
            today=today,
            extra_text=Path(material.node.name).stem,
            structured_months=structured_months or None,
            image_texts=image_texts or None,
        )
    except Exception as exc:  # noqa: BLE001 - 判定失败不应影响信息提取
        logger.warning("信息提取时判定有效期失败: {} ({})", material.node.name, exc)
        result.add_detail(
            material.node.id,
            "-",
            f"{path_text} — 有效期判定失败，状态列留空：{exc}",
        )
        return None


def _collect_lines(
    material: _Material,
    vfs: VirtualFsService,
    ocr: Callable[[bytes], list[dict]],
    result: CertInfoExtractResult,
    *,
    precomputed_image_rows: list[dict] | None = None,
) -> tuple[list[OcrLine] | None, list[str], list]:
    """
    取一份材料的全部文字。

    Returns:
        ``(行列表, 按图片分开的文本, Word 缴费月份列)``；读取失败时行列表为 ``None``。
    """
    if not material.whole_document and precomputed_image_rows is not None:
        lines = lines_from_paddle_rows(precomputed_image_rows)
        return lines, ["\n".join(line.text for line in lines)], []

    payload = _read_node_bytes(vfs, material.node)
    if payload is None:
        result.error_count += 1
        result.add_detail(material.node.id, "-", f"{material.node.name} — 读取文件失败。")
        return None, [], []

    if not material.whole_document:
        rows = _ocr_bytes(payload, ocr, material.node.name, result, material.node.id)
        if rows is None:
            return None, [], []
        lines = lines_from_paddle_rows(rows)
        return lines, ["\n".join(line.text for line in lines)], []

    extracted = _document_text(payload, material.node.name)
    image_lines, image_texts = _document_image_lines(
        payload, material.node.name, ocr, result, material.node.id
    )
    body_lines = _lines_from_plain_text(extracted.body_text)
    return body_lines + image_lines, image_texts, list(extracted.pay_months)


def _prefetch_image_material_ocr(
    materials: list[_Material],
    vfs: VirtualFsService,
    ocr: Callable[[bytes], list[dict]],
    result: CertInfoExtractResult,
    *,
    progress: Callable[[int, int, str], None] | None = None,
    progress_total: int | None = None,
) -> tuple[dict[int, list[dict]], set[int]]:
    """
    独立图片材料：主线程读字节，分块 OCR。

    Returns:
        ``(已识别结果, 失败的材料下标)``。失败项由调用方跳过，避免重试重复计数。
    """
    indexed: list[tuple[int, bytes, str, str]] = []
    failed: set[int] = set()
    for index, material in enumerate(materials):
        if material.whole_document:
            continue
        payload = _read_node_bytes(vfs, material.node)
        if payload is None:
            result.error_count += 1
            result.add_detail(material.node.id, "-", f"{material.node.name} — 读取文件失败。")
            failed.add(index)
            continue
        indexed.append((index, payload, material.node.name, material.node.id))
    if not indexed:
        return {}, failed

    total = progress_total if progress_total is not None else len(materials)
    if progress is not None:
        progress(0, total, "正在加载 OCR 引擎…")
    _ensure_ocr_engine_ready(ocr)

    out: dict[int, list[dict]] = {}
    chunk = _ocr_prefetch_chunk_size()
    for start in range(0, len(indexed), chunk):
        part = indexed[start : start + chunk]
        for (index, payload, name, node_id) in part:
            # 单张失败只计数并跳过，不能中断整批——与循环内的 _ocr_bytes 语义一致。
            try:
                rows = _map_ocr(ocr, [payload])[0]
            except Exception as exc:  # noqa: BLE001 - 单张失败不能中断整批
                logger.warning("证件信息 OCR 失败: {} ({})", name, exc)
                result.error_count += 1
                result.add_detail(node_id, "-", f"{name} — OCR 失败：{exc}")
                failed.add(index)
                continue
            out[index] = rows
            # 进度统一由外层逐项循环上报，这里再报会让同一条被计两次。
    return out, failed


def _ensure_ocr_engine_ready(ocr: Callable[[bytes], list[dict]]) -> None:
    try:
        from layer.ocr.engine import effective_ocr_backend, get_oar_pool, lock, ocr_image
    except Exception:  # noqa: BLE001
        return
    if ocr is not ocr_image or effective_ocr_backend() != "oar":
        return
    with lock:
        get_oar_pool()


def _ocr_prefetch_chunk_size() -> int:
    try:
        from layer.ocr.engine import effective_oar_image_batch

        return max(1, int(effective_oar_image_batch()))
    except Exception:  # noqa: BLE001
        return 1


def _map_ocr(ocr: Callable[[bytes], list[dict]], payloads: list[bytes]) -> list[list[dict]]:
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


def _ocr_bytes(
    payload: bytes,
    ocr: Callable[[bytes], list[dict]],
    name: str,
    result: CertInfoExtractResult,
    node_id: str,
) -> list[dict] | None:
    """对图片字节做 OCR；失败时计数并返回 ``None``。"""
    try:
        return ocr(payload)
    except Exception as exc:  # noqa: BLE001 - 单张失败不能中断整批
        logger.warning("证件信息 OCR 失败: {} ({})", name, exc)
        result.error_count += 1
        result.add_detail(node_id, "-", f"{name} — OCR 失败：{exc}")
        return None


def _document_text(payload: bytes, name: str) -> DocxCertificateText:
    """读 Word 正文与缴费月份列；失败时返回空文本，仍继续识别内嵌图片。"""
    try:
        return extract_certificate_text(payload)
    except DocxTextExtractError as exc:
        logger.warning("读取 Word 正文失败: {} ({})", name, exc)
        return DocxCertificateText.empty()


def _document_image_lines(
    payload: bytes,
    name: str,
    ocr: Callable[[bytes], list[dict]],
    result: CertInfoExtractResult,
    node_id: str,
) -> tuple[list[OcrLine], list[str]]:
    """识别 Word 内每张可 OCR 的图片，返回行列表与按图片分开的文本。"""
    try:
        refs = [ref for ref in enumerate_docx_images(payload) if ref.is_ocr_supported]
    except DocxImageExtractError as exc:
        logger.warning("枚举 Word 内嵌图片失败: {} ({})", name, exc)
        result.add_detail(node_id, "-", f"{name} — 读取内嵌图片失败：{exc}")
        return [], []

    payloads: list[bytes] = []
    kept_refs: list = []
    for ref in refs:
        try:
            payloads.append(read_docx_image(payload, ref.part_name))
            kept_refs.append(ref)
        except Exception as exc:  # noqa: BLE001 - 单张图片失败继续
            logger.warning("Word 内嵌图片读取失败: {} {} ({})", name, ref.part_name, exc)
    rows_list = _map_ocr(ocr, payloads)

    lines: list[OcrLine] = []
    texts: list[str] = []
    for ref, rows in zip(kept_refs, rows_list, strict=False):
        recognized = lines_from_paddle_rows(rows)
        if not recognized:
            continue
        lines.extend(recognized)
        texts.append("\n".join(line.text for line in recognized))
    return lines, texts


def _lines_from_plain_text(text: str) -> list[OcrLine]:
    """把 Word 正文拆成 OCR 行。坐标只为满足行结构，抽取主要靠文本。"""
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


# --------------------------------------------------------------------------- #
# 写出文件
# --------------------------------------------------------------------------- #


def _write_info_files(
    vfs: VirtualFsService,
    folder_id: str,
    rows: list[InfoRow],
    profiles: ProfileSet,
    result: CertInfoExtractResult,
    *,
    stamp: str,
) -> None:
    """按类型生成工作簿，写进被扫描目录同级的「证件扫描结果」文件夹。"""
    if not rows:
        return
    sheets = group_rows_by_profile(rows, profiles)
    if not sheets:
        return

    try:
        from fx.features.certificates.composition import result_port

        parent_id, container_id = result_port().ensure_result_folder(vfs, folder_id)
    except Exception as exc:  # noqa: BLE001 - 目录创建失败则整批信息表都写不出去
        logger.warning("创建证件扫描结果文件夹失败: {}", exc)
        from fx.features.certificates.composition import result_port

        result.add_detail(None, "-", f"无法创建「{result_port().result_folder_name()}」文件夹：{exc}")
        return
    result.output_container_id = container_id
    from fx.features.certificates.composition import result_port

    result.output_location = result_port().result_folder_name()
    for sheet in sheets:
        try:
            payload = write_info_workbook(sheet, fit_columns=cert_extract_fit_columns())
        except Exception as exc:  # noqa: BLE001 - 报表失败不影响已抽到的结果
            logger.warning("生成证件信息表失败: {} ({})", sheet.profile.name, exc)
            result.add_detail(
                None, sheet.profile.name, f"生成「{sheet.profile.name}」信息表失败：{exc}"
            )
            continue
        file_name = _stamped_name(sheet.file_name(), stamp)
        try:
            node = vfs.create_file(parent_id, file_name, payload)
        except Exception as exc:  # noqa: BLE001 - 单个文件失败继续写其余类型
            logger.warning("写入证件信息表失败: {} ({})", file_name, exc)
            result.add_detail(None, sheet.profile.name, f"写入「{file_name}」失败：{exc}")
            continue
        result.info_files.append(
            CertInfoFile(
                type_name=sheet.profile.name,
                file_name=node.name,
                node_id=node.id,
                row_count=sheet.row_count,
                parent_id=parent_id,
            )
        )


def _stamped_name(name: str, stamp: str) -> str:
    """给文件名插入时间戳：``建造师证.xlsx`` → ``建造师证_20261114_2130.xlsx``。"""
    if not stamp:
        return name
    path = Path(name)
    return f"{path.stem}_{stamp}{path.suffix}"


def _read_node_bytes(vfs: VirtualFsService, node: NodeDTO) -> bytes | None:
    """读取节点字节；失败时记日志并返回 ``None``。"""
    try:
        return vfs.read_file_bytes(node.id)
    except Exception as exc:  # noqa: BLE001
        logger.warning("读取文件失败: {} ({})", node.name, exc)
        return None


def _default_display(vfs: VirtualFsService, node_id: str) -> str:
    """用当前这次任务自己的 vfs 拼路径，避免后台线程再去碰界面上的数据库连接。"""
    return vfs.node_display_path(node_id) or node_id
