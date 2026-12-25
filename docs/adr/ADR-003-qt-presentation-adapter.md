# ADR-003: Qt 只属于 Presentation Adapter

- 状态：Accepted
- 日期：2026-12-25
- 相关模块：`fx.core.events`、`fx.core.tasks`、`fx.presentation.adapters`

## 背景
任务状态、工作区事件和取消协议原先与 Qt 信号、线程绑在一起，业务用例难以在无界面下测试。

## 决策
Domain 和 Application 不依赖 PySide6。Qt Signal、Timer、Widget 留在 Presentation。事件合同使用纯 Python，Qt 总线只负责投递。

## 备选方案
1. 继续让服务层直接发 Qt 信号。
2. 全部改成无界面回调，界面自己轮询。
3. 纯 Python 合同加 Qt Adapter。

## 理由
用例可以不启动 `QApplication` 测试，后台写入也能把事件送回当前工作区会话。

## 后果
- 正面：`TaskRuntime`、`WorkspaceContext`、Blob 日志可不启动界面测试。
- 负面：需要显式 Adapter。
- 需要跟进：地图绘制仍可使用 QtGui/QImage，但不得导入 UI Widget。

## 验证方式
`tests/test_core_runtime.py` 与地图渲染边界测试。
