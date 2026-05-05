"""节点与存储相关的领域枚举。"""

from enum import StrEnum


class NodeKind(StrEnum):
    """虚拟文件树中的节点类型。"""

    FOLDER = "folder"
    FILE = "file"
