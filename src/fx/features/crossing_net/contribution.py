"""跨越封网的静态装配说明。

CAD 页仍通过现有 Tab 打开。封网面板只调用本 Feature 的 Application API。
"""

from __future__ import annotations

FEATURE_ID = "crossing_net"


class CrossingNetContribution:
    """静态注册项。当前由既有 CAD 页签装配面板，不另开动态插件。"""

    feature_id = FEATURE_ID

    def panel_factory(self):
        """返回封网面板类型，供 CAD 页创建。"""
        from fx.features.crossing_net.presentation.panel import CrossingNetPanel

        return CrossingNetPanel
