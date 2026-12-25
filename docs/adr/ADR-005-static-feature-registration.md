# ADR-005: Feature 静态注册

- 状态：Accepted
- 日期：2026-12-25
- 相关模块：`fx.features.crossing_net.presentation.panel`、`fx.ui.tabs`

## 背景
FX 是自有桌面应用，功能集合在发布时确定。

## 决策
通过静态装配接入 Actions、Tabs、Navigation 和任务处理。不做动态插件市场，不在运行时扫描第三方插件。

## 备选方案
1. 运行时发现插件。
2. 每个功能自行向主窗口注册。
3. 静态 Feature 贡献清单。

## 理由
静态注册可追踪、可调试，符合单机自有应用。

## 后果
- 正面：启动路径明确。
- 负面：新 Feature 需要显式接入装配。
- 需要跟进：CAD 页仍通过现有 Tab 打开，封网面板只调用 crossing_net 的 Application API。

## 验证方式
CAD 页直接装配 `CrossingNetPanel`，现有 Tab 注册表仍能打开封网面板。
