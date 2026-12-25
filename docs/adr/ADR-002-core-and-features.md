# ADR-002: Core 与 Feature 垂直分层

- 状态：Accepted
- 日期：2026-12-25
- 相关模块：`fx.core.vfs`、`fx.core.workspace`、`fx.features.*`

## 背景
工作区、VFS、Blob、任务和事件被多个业务复用；地图、证件、跨越封网、批量生成各自拥有业务规则。

## 决策
平台能力放在 Core。业务能力按 Feature 垂直组织。旧路径可暂时保留 Facade，新代码进入新边界。

## 备选方案
1. 继续把所有业务放进全局 `services/`。
2. 每个 Feature 复制一份存储和任务实现。
3. Core 提供平台契约，Feature 拥有自己的 domain/application/infrastructure/presentation。

## 理由
平台能力应复用，业务规则应由业务模块拥有。

## 后果
- 正面：改一个功能时边界更清楚。
- 负面：迁移期会同时存在新旧导入路径。
- 需要跟进：无调用方的 Facade 再删除。

## 验证方式
跨越封网、证件、批量生成、文档操作、CAD、地图已进入 `features/`；VFS 与工作区进入 `core/`。
