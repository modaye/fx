"""证件有效期扫描：虚拟目录树子树 → OCR 判定 → Excel 报告写回工作区。

与「Word 文件校验」的分工一致：本模块只做业务，不碰界面；
进度、取消与任务中心上报由 :mod:`fx.ui.cert_scan_ui` 负责。

报告落在**被扫描目录的同级**：VFS 中即「父节点下新建 .xlsx」，
同时按用户要求写一份到工作空间的镜像磁盘目录，便于直接用 Excel 打开。
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path

from loguru import logger

from fx.domain.dtos import NodeDTO
from fx.services.cert_scan_result import CertScanTaskResult
from fx.services.virtual_fs import VirtualFsService
from fx_certscan.ocr import is_supported_image, lines_from_paddle_rows
from fx_certscan.report import build_report_bytes, default_report_path
from fx_certscan.rules import RuleSet, evaluate
from fx_certscan.types import CertStatus, ImageScanResult, ScanSummary, Verdict

__all__ = [
    "CertScanCancelledError",
    "collect_image_files_in_subtree",
    "run_cert_scan",
]


class CertScanCancelledError(RuntimeError):
    """扫描被用户取消（保留已完成部分，调用方据此收尾）。"""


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
    skipped = set(skip_ids or ())
    out: list[NodeDTO] = []
    for node_id in vfs.subtree_node_ids(folder_id):
        if _is_under_skipped(node_id, vfs, skipped):
            continue
        node = vfs.get(node_id)
        if node is None or not node.is_file:
            continue
        if is_supported_image(Path(node.name)):
            out.append(node)
    out.sort(key=lambda n: n.name.lower())
    return out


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


def run_cert_scan(
    vfs: VirtualFsService,
    folder_id: str,
    rule_set: RuleSet,
    *,
    ocr: Callable[[bytes], list[dict]],
    today=None,
    progress: Callable[[int, int, str], None] | None = None,
    should_stop: Callable[[], bool] | None = None,
    display_path: Callable[[str], str] | None = None,
) -> CertScanTaskResult:
    """
    对子树内所有图片做有效期扫描，并生成 Excel 报告。

    Args:
        vfs: 工作区服务。
        folder_id: 要扫描的文件夹节点。
        rule_set: 有效期规则。
        ocr: OCR 引擎，接收图片字节、返回 PaddleOCR 风格结果。
        today: 判定基准日，默认系统日期。
        progress: ``(已完成, 总数, 当前文件名)`` 回调。
        should_stop: 返回 ``True`` 时中断（已完成部分保留）。
        display_path: ``node_id -> 展示路径``；不传则用节点名。

    Returns:
        :class:`CertScanTaskResult`

    Raises:
        CertScanCancelledError: 用户取消。调用方需捕获后仍使用其部分结果——
            因此取消时会通过 ``result`` 返回而不是抛异常（见 ``cancelled`` 字段）。
    """
    skip_ids = _collect_skip_subtree_ids(vfs)
    nodes = collect_image_files_in_subtree(vfs, folder_id, skip_ids=skip_ids)
    total = len(nodes)

    result = CertScanTaskResult(total=total)
    if total == 0:
        return result

    if progress is not None:
        progress(0, total, f"共发现 {total} 张图片")

    display = display_path or (lambda node_id: _default_display(vfs, node_id))
    summary = ScanSummary()

    for index, node in enumerate(nodes, start=1):
        if should_stop is not None and should_stop():
            result.cancelled = True
            summary.cancelled = True
            break
        node_path = display(node.id)
        try:
            data = vfs.read_file_bytes(node.id)
        except Exception as exc:  # noqa: BLE001
            scan = ImageScanResult(
                path=Path(node_path),
                filename=node.name,
                verdict=Verdict(status=CertStatus.ERROR, reason=f"读取失败：{exc}"),
                error=str(exc),
            )
        else:
            scan = _scan_bytes(node, data, rule_set, ocr, today, node_path=node_path)

        summary.results.append(scan)
        _accumulate(result, scan, node_path, node.id)
        if progress is not None:
            progress(index, total, node.name)

    _fill_counts(result)
    _write_report_into_vfs(vfs, folder_id, summary, result)
    return result


def _default_display(vfs: VirtualFsService, node_id: str) -> str:
    """默认展示路径：节点名（完整路径由 UI 层提供的回调补齐）。"""
    node = vfs.get(node_id)
    return node.name if node is not None else node_id


def _scan_bytes(
    node: NodeDTO,
    data: bytes,
    rule_set: RuleSet,
    ocr: Callable[[bytes], list[dict]],
    today,
    *,
    node_path: str | None = None,
) -> ImageScanResult:  # noqa: ANN001
    """
    对单个文件字节做 OCR + 判定，异常收敛成 ERROR。

    Args:
        node_path: 该文件在工作区中的完整展示路径；缺省用文件名。
            报告里的「完整路径」列直接取这个值，因此必须由调用方传入。
    """
    display_path = node_path or node.name
    try:
        rows = ocr(data)
    except Exception as exc:  # noqa: BLE001
        logger.warning("证件 OCR 失败: {} ({})", node.name, exc)
        return ImageScanResult(
            path=Path(display_path),
            filename=node.name,
            verdict=Verdict(status=CertStatus.ERROR, reason=f"OCR 失败：{exc}"),
            error=str(exc),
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
        )

    return ImageScanResult(
        path=Path(display_path),
        filename=node.name,
        verdict=verdict,
        ocr_text=flat,
        line_count=len(lines),
    )


def _accumulate(
    result: CertScanTaskResult,
    scan: ImageScanResult,
    path_text: str,
    node_id: str,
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
    elif status is CertStatus.UNRECOGNIZED:
        result.unrecognized_count += 1
    else:
        result.error_count += 1

    if not status.is_bad:
        return
    detail = f"{path_text} — {scan.verdict.reason}"
    result.row_details.append((len(result.row_details), status.value, detail))
    # 与 row_details 等长对齐，任务中心据此在树中定位该文件
    result.row_detail_node_ids.append(node_id)


def _fill_counts(result: CertScanTaskResult) -> None:
    """保证未扫描任何文件时各计数为零（占位，便于将来扩展）。"""


def _write_report_into_vfs(
    vfs: VirtualFsService,
    folder_id: str,
    summary: ScanSummary,
    result: CertScanTaskResult,
) -> None:
    """
    生成报告并写回工作区（放在被扫描目录的**同级**，即父节点下）。

    失败只记日志，不影响扫描结果本身。
    """
    if not summary.results:
        return
    folder = vfs.get(folder_id)
    folder_label = folder.name if folder is not None else "扫描结果"

    report_name = default_report_path(Path(folder_label)).name
    try:
        payload = build_report_bytes(summary)
    except Exception as exc:  # noqa: BLE001
        logger.warning("证件扫描报告生成失败: {}", exc)
        return

    parent_id = folder.parent_id if folder is not None and folder.parent_id else folder_id
    try:
        node = vfs.create_file(parent_id, report_name, payload)
    except Exception as exc:  # noqa: BLE001
        logger.warning("证件扫描报告写入工作区失败: {}", exc)
        return
    result.report_display_path = node.name
    result.report_node_id = node.id
    # 上报报告所在父节点，供 UI 在完成后增量刷新该目录（否则用户看不到新文件）
    result.report_parent_id = parent_id
