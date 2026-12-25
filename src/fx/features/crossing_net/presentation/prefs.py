"""跨越封网 Presentation 偏好出口。

实现位于 Feature 公开设置模块，本文件只给本 Feature 界面保留旧导入路径。
其他 Feature 不得从这里读取偏好。
"""

from fx.features.crossing_net.settings import (
    read_crossing_net_prefs,
    read_scene_rules,
    write_crossing_net_prefs,
    write_scene_rules,
)

__all__ = [
    "read_crossing_net_prefs",
    "read_scene_rules",
    "write_crossing_net_prefs",
    "write_scene_rules",
]
