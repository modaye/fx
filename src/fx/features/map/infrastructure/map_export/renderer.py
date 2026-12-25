"""兼容出口：出图渲染器已迁到 drawing。

测试和旧导入路径仍从这里取符号；把本模块别名到 drawing 实现，
这样 monkeypatch ``TileFetcher`` 等名字会打到真正的渲染模块上。
界面绘制细节改由 Presentation 入口提供。
"""

from __future__ import annotations

import sys

from fx.features.map.drawing import map_renderer as _map_renderer

sys.modules[__name__] = _map_renderer
