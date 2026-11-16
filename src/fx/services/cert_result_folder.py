"""证件扫描结果的输出文件夹。

有效期报告和信息提取表都写到名为「证件扫描结果」的文件夹里。
文件夹与被扫描目录同级；没有时创建。扫描时跳过这个文件夹，避免把上次的
结果再扫一遍。
"""

from __future__ import annotations

from fx.services.virtual_fs import VirtualFsService
from fx_certscan.report import RESULT_FOLDER_NAME

__all__ = [
    "RESULT_FOLDER_NAME",
    "ensure_result_folder",
    "node_is_inside_result_folder",
]


def ensure_result_folder(vfs: VirtualFsService, scanned_folder_id: str) -> tuple[str, str]:
    """
    确保结果文件夹存在。

    Returns:
        ``(结果文件夹 id, 它所在的父节点 id)``。
        父节点要一起刷新，否则新建的文件夹不会出现在目录树上。
    """
    folder = vfs.get(scanned_folder_id)
    container_id = (
        folder.parent_id if folder is not None and folder.parent_id else scanned_folder_id
    )
    result = vfs.ensure_folder(container_id, RESULT_FOLDER_NAME)
    return result.id, container_id


def node_is_inside_result_folder(
    vfs: VirtualFsService,
    node_id: str,
    *,
    stop_at: str,
) -> bool:
    """
    节点是否位于「证件扫描结果」文件夹之内。

    不把扫描起点本身算进去：用户若直接打开这个文件夹，里面的材料仍可扫描。
    """
    current = vfs.get(node_id)
    depth = 0
    while current is not None and current.id != stop_at and depth < 64:
        if current.is_folder and current.name == RESULT_FOLDER_NAME:
            return True
        parent_id = current.parent_id
        current = vfs.get(parent_id) if parent_id else None
        depth += 1
    return False
