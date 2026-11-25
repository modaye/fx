"""Word（.docx）字节级完整性检测，供目录校验与图标标记使用。"""

from __future__ import annotations

from dataclasses import dataclass, field
from io import BytesIO

from fx.domain.dtos import NodeDTO
from fx.services.virtual_fs import VirtualFsService


@dataclass(slots=True)
class DocxIntegrityTaskResult:
    """
    文件夹 Word 校验任务结果，供任务中心展示逐文件状态。

    ``row_details``：仅含异常文件；每项为 ``(序号 0-based, 状态, 工作区内完整虚拟路径)``。
    ``row_detail_node_ids``：与 ``row_details`` 等长的 VFS 节点 id（供在树中定位）。
    """

    folder_display_path: str
    total: int
    processed: int
    ok_count: int
    bad_count: int
    cancelled: bool = False
    row_details: list[tuple[int, str, str]] = field(default_factory=list)
    row_detail_node_ids: list[str | None] = field(default_factory=list)


def is_docx_bytes_healthy(data: bytes) -> bool:
    """
    判断是否为可打开的 OOXML Word（ZIP + ``word/document.xml`` + python-docx 可加载）。

    任一环节失败则视为损坏（与批量生成、外部同步等场景一致）。
    """
    if len(data) < 4 or data[:2] != b"PK":
        return False
    try:
        from zipfile import BadZipFile, ZipFile

        with ZipFile(BytesIO(data)) as zf:
            names = {i.filename for i in zf.infolist()}
            if "word/document.xml" not in names:
                return False
    except (BadZipFile, OSError, RuntimeError):
        return False
    try:
        from docx import Document
        from docx.opc.exceptions import PackageNotFoundError

        Document(BytesIO(data))
    except (PackageNotFoundError, OSError, ValueError, KeyError, TypeError):
        return False
    except Exception:  # noqa: BLE001
        return False
    return True


def collect_docx_files_in_subtree(vfs: VirtualFsService, folder_id: str) -> list[NodeDTO]:
    """返回某文件夹子树内所有 ``.docx`` 文件节点（含子目录），按名称排序。

    引用目录没有真实子项，这里改走匹配到的原文件及其子树。
    """
    from fx.services.reference_directory import ReferenceDirectoryService

    out: list[NodeDTO] = []
    for nid in ReferenceDirectoryService(vfs).content_node_ids(folder_id):
        n = vfs.get(nid)
        if n is None or not n.is_file:
            continue
        low = n.name.lower()
        if low.endswith(".docx") or low.endswith(".docm"):
            out.append(n)
    out.sort(key=lambda x: x.name.lower())
    return out


__all__ = [
    "DocxIntegrityTaskResult",
    "collect_docx_files_in_subtree",
    "is_docx_bytes_healthy",
]
