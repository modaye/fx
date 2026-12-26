# FX 系统架构设计（第三方评审稿）

| 项 | 内容 |
|---|---|
| 文档性质 | 现状架构说明，依据仓库代码，供外部评审 |
| 产品 | FX，单用户 Windows 桌面应用 |
| 代码版本口径 | 以当前工作区源码为准，不以既有需求表的状态列为准 |
| 写作日期 | 2026-12-25 |
| 读者 | 不熟悉本仓库的架构评审人 |

本文描述系统**现在如何分层、如何存数据、如何跑进程、各业务能力如何接入**。评审人应能据此判断：边界是否清楚、失败时数据是否一致、后台线程与界面是否隔离、发行约束是否可维护。

能力状态以当前代码为准。`docs/requirements.md` 与 `docs/features.md` 已按实现同步：回收站可移入并还原，表格页是只读预览，任务中心历史写入 `task_record`。

---

## 1. 系统要解决什么

FX 是面向工程资料整理的本地工作台。用户在一个虚拟目录树里管理文件，并在同一窗口完成预览、外部编辑回写、表格批量生成文档、证件 OCR、CAD 预览编辑、奥维地图预览出图，以及「跨越封网」场景下的图纸与点位表联动。

它不是多用户服务，也不是通用网盘。默认数据落在启动时工作目录下的 `.fx/`。工作空间可以新建、切换、整包备份和导入。

产品上它承接了 `py-tplx` 的一部分「模板 + 数据表 + 批量生成」能力，同时把文件树、预览页签和工作空间做成主界面。对照关系见 [tplx-parity.md](./tplx-parity.md)。能力清单见 [features.md](./features.md)，但状态列已部分过期。

### 1.1 范围内

- 虚拟文件树、工作空间、本地导入、回收站与彻底删除
- 内置预览：PDF、Word、表格、图片、DWG/DXF、奥维地图
- 外部程序打开临时副本，保存后写回工作区
- Word/Excel 转 PDF、双层 PDF、合并、Word 比对、完整性检查
- 数据表按模板批量生成 Word/Excel
- 证件有效期检查与证件信息提取
- 地图环境图导出、标注、转 DXF
- 场景规则驱动的跨越封网
- 离线注册码门禁
- Windows 发行：开发源码、PyInstaller 目录包、同事源码分享包

### 1.2 范围外

- 多用户、权限、服务端、对象存储后端
- 跨平台一等支持。注册码、Office COM、CAD 与 Word 比对扩展都按 Windows 准备
- 在线激活
- 跨机器、跨进程的完整灾难恢复。本机打开工作区时会恢复未完成的 blob 提交日志，并回收无人引用的 blob；这不是独立的备份恢复产品

---

## 2. 质量目标与硬约束

| 目标 | 架构上的落实 |
|---|---|
| 单机可用 | 全部元数据在本地 SQLite，文件字节在工作空间目录 |
| 界面不被重活堵住 | OCR、Office COM、图纸解析、批量生成、地图出图放工作线程 |
| 工作区内容可备份 | 一个工作空间是自包含目录：`catalog.db` + `data/blobs` |
| 相同文件少占空间 | blob 按 SHA-256 内容寻址，多节点可共用一份字节 |
| 第三方库要真实路径 | VFS 没有操作系统路径，统一先落临时文件再交给外部程序或解析器 |
| 能力缺失可降级 | CAD 扩展不可用时不注册预览页，打开回落系统程序；地图网络失败仍画项目要素 |
| 卫星能力可单独演进 | OCR/双层 PDF、证件判定、注册码、docxtpl 拆成 workspace 包，宿主负责界面 |

硬约束：

- Python `>=3.13,<3.14`
- 主要运行平台为 Windows。`pywin32` 仅在 Windows 安装
- `cadcore`、`fx-word-diff`、`pyovobj`、`cad-editor` 以 `thirdparty/` 下的 wheel 安装，不走 PyPI
- `cadcore` 必须用内嵌 SHX 字体的 wheel，源码安装会静默缺字
- `fx-word-diff` 必须用预编译 wheel。当前 `native/fx_word_diff/` 只留下构建产物，源码和 `scripts/build_word_diff_wheel.py` 不在工作区
- 应用数据根绑定**进程当前工作目录**，不是用户主目录，也不是安装目录

---

## 3. 上下文

```mermaid
flowchart LR
  User[操作者] --> GUI[FX 桌面进程]
  GUI --> FXData["启动目录 .fx"]
  GUI --> OCR[oar-ocr-json 子进程]
  GUI --> Office[本机 Word / Excel COM]
  GUI --> SysApp[系统默认程序]
  GUI --> Net[瓦片与 Overpass]
  GUI --> CAD[cadcore / cad_editor]
  GUI --> Diff[fx-word-diff]
```

外部依赖的职责：

| 外部系统 | 谁调用 | 失败时 |
|---|---|---|
| `oar-ocr-json.exe` | `layer` OCR | 证件扫描不可用，其它功能继续。启动预热失败不阻止进入主界面 |
| 本机 Word | `docx2pdf`、外部编辑、双层 PDF | 转换失败，状态栏报错。进程内用锁串行化 Word 转 PDF |
| 本机 Excel | `layer` 转 PDF、`xlwings` 变量求解 | 非 Windows 或未装 Excel 时求解直接失败 |
| 系统默认程序 | 未命中预览页的文件 | 写出临时副本并登记监听 |
| 地图瓦片、Overpass | 地图预览与出图 | 先磁盘缓存，再本地 OSM，再在线；都失败则只画项目要素 |
| `cadcore` / `cad_editor` | CAD 预览、跨越封网、地图转 DXF | 不注册 CAD 页；DXF 导出不可用 |
| `fx-word-diff` | Word 比对 | 抛出能力不可用错误 |

`poppler-24.02.0` 会随发行目录复制。当前 Python 源码里没有调用 poppler 工具的路径，评审时可把它视为发行遗留物，而不是运行时主链路。

---

## 4. 仓库与包边界

根包是 `fx`。uv workspace 成员如下。

| 目录 | 导入名 | 边界 |
|---|---|---|
| `src/fx` | `fx` | 桌面宿主：界面、工作空间、VFS、业务编排 |
| `layer` | `layer` | Word/Excel 转双层 PDF，以及 OCR 子进程封装。不做界面和授权 |
| `fx-license` | `fx_license` | 离线注册码：设备指纹、HMAC 签发与校验、本地存储。另有签发 CLI/GUI |
| `fx-certscan` | `fx_certscan` | 证件日期、规则判定、字段抽取、扫描与报表。不依赖 GUI，OCR 由宿主注入 |
| `fx-docxtpl` | `docxtpl` | python-docx-template 0.20.2 的本地 fork，默认保留子文档样式 |

非 workspace、但被根包直接依赖的 wheel：

| 包 | 位置 | 作用 |
|---|---|---|
| `cadcore` | `thirdparty/cadcore-*.whl` | Rust DWG/DXF 读写，abi3，Windows x64 |
| `cad-editor` | `thirdparty/cad_editor-*.whl` | CAD 画布与命令 |
| `fx-word-diff` | `thirdparty/fx_word_diff-*.whl` | Word 比对原生扩展，`cp313-win_amd64` |
| `pyovobj` | `thirdparty/pyovobj-*.whl` | 奥维 `.ovobj` 解析 |

拆包原则：卫星包不持有界面、不持有工作空间会话。FX 负责入口、线程、配置文件和结果写回 VFS。`fx-certscan` 明确不直接依赖 `layer`；宿主把 `layer.ocr.engine` 的识别函数传进去。

```text
fx 宿主
  ├─ 调用 layer          双层 PDF、Office 转 PDF、OCR
  ├─ 调用 fx_certscan    判定与抽字段，注入 OCR
  ├─ 调用 fx_license     启动门禁
  ├─ import docxtpl      模板渲染
  └─ 延迟导入 cadcore / cad_editor / fx_word_diff / pyovobj
```

---

## 5. 宿主内部分层

```text
fx.core               平台能力：工作区会话、VFS、Blob 提交日志、任务运行时、纯 Python 事件合同、文档引擎、外部编辑
fx.features           业务能力：跨越封网、地图、证件、批量生成、文档操作、CAD
                      每个 Feature 含 application / domain（如有）/ infrastructure / presentation
fx.presentation       Qt Adapter、Host Port、设置读取
fx.ui                 PySide6 壳：窗口、树、页签、动作、通用控件
fx.persistence        SQLModel 表、引擎、仓储
fx.domain             跨 Feature 的无 Qt 规则与 DTO
fx.paths / settings / license_gate / constants
```

`fx.services` 已拆除。旧工具箱按归属迁入 Core 或对应 Feature，调用方不再走这条公共出口。

约定的依赖方向是：

```text
ui / presentation → Feature Application API → Domain + Ports
                                              ↑
                                       Infrastructure
ui / presentation → core
```

- Application 只导出 Domain 类型、Use Case 和稳定 DTO，不导入 Infrastructure
- Feature Presentation 经 Application API 进入用例，不直接依赖 Feature Infrastructure
- Feature 之间只走对方 Application API，或对方公开的 `presentation.factory` 装配入口
- Core 不依赖 Presentation、Feature、旧 services
- Domain 不依赖 PySide6、SQLModel
- Feature Presentation 经 `fx.presentation.ports.host` 使用宿主能力，不导入 `fx.ui` 宿主实现

`tests/test_architecture_boundaries.py` 用 AST 导入图和真实运行时行为锁住这些方向。地图绘制可以使用 QtGui/QImage，但渲染器不再导入 UI Widget。出图渲染实现放在 `features/map/drawing/`。

界面和 Presentation 通过各 Feature 的 Application API 进入用例。CAD 页通过 `create_crossing_net_panel` 装配封网面板；场景规则和封网偏好也从跨越封网 Application API 读取。地图标注、文档和上下文模型在 `features/map/domain/`。出图参数 `ExportOptions`、`ExportResult`、`ImageFormat` 放在 `features/map/application/dtos.py`，Application API 不再为了这些类型加载 Qt 渲染器。VFS 用例层只通过 `NodeRepository` 读写节点。装配放在 Feature 根的 `composition.py`：Application 只从 Port 容器取实现。

`HostShell` 现位于 `src/fx/presentation/ports/host.py`，用 Protocol 声明主窗口能力。测试 `tests/test_host_shell_protocol.py` 校验 `MainWindow` 具备全部成员。`MainWindow` 不继承该协议。树控制器取工作区事件时仍保留一处 `getattr`。

---

## 6. 运行时结构

### 6.1 进程

FX 主进程是一个 GUI 进程。OCR 是它拉起的常驻子进程。Word、Excel 是本机独立进程，由 COM 或 `xlwings` 驱动。

```text
fx 主进程
  Qt 主线程          窗口、树、页签、主 catalog 会话
  QThread            导入、批量生成、OCR 扫描、转换、出图、解析
  daemon 线程        启动后 OCR 预热
  daemon 线程        外部临时文件轮询
  COM STA 线程       layer 在专用线程里跑 Word/Excel
oar-ocr-json         stdin/stdout JSON 行协议
本机 Office          外部进程
```

单实例由 `SingleInstanceGuard` 保证：共享内存记录 PID，`QLocalServer` 接收 `ACTIVATE`。第二个实例通知主实例后退出。`FX_ALLOW_MULTI=1` 可跳过。

### 6.2 启动顺序

入口是 `fx = "fx:main"`，转到 `fx.ui.main_window.launch`。

1. `QtWebView.initialize()`，必须早于 `QApplication`
2. 创建 `QApplication`，组织名 `FX`，应用名 `VirtualFileWorkspace`
3. 把 OCR 模型偏好同步给 `layer`
4. 单实例检查
5. 先包装原生风格，再加载浅色 QSS。代码明确不要设置 Fusion
6. 授权门禁。失败则 `sys.exit(1)`
7. 加载 `qtbase_zh_CN`
8. 在 cwd 下准备 `.fx`，打开或创建活动工作空间
9. 构造并显示 `MainWindow`
10. 约 800ms 后后台预热 OCR，再进入事件循环

授权在主窗口之前。未激活时弹出设备码对话框。`FX_SKIP_LICENSE` 为真时跳过，仅用于开发。

### 6.3 主窗口组成

`MainWindow` 是装配层，交互拆给若干控制器，但窗口自身仍实现全部 `HostShell`，并承担关窗守卫、外部编辑写回和工作空间切换。

- 中央是水平分割：左树 `TreeAreaController`，右页签 `DocumentAreaController`
- 导航页 `NavigationPanelTab` 不可关闭
- 状态栏承担消息和后台任务进度
- 主菜单与工具栏由 `MainWindowChrome` 直接接线，不走右键动作注册表
- 窗口几何和分割比例经 Qt Settings Adapter 写入本机配置

`WorkspaceSession` 是生命周期权威。状态为 `CLOSED`、`OPENING`、`OPEN`、`QUIESCING`、`DRAINING`。只有 `CLOSED` 才能 `open()`。`OPEN` 允许新任务和写入；`QUIESCING` 拒绝新的 workspace-scoped 任务，但同代次在跑任务仍可写完；`DRAINING`、`CLOSED`、`OPENING` 拒绝写入。`write_guard_for()` 同时检查身份、代次和状态。任务准入与 `begin_quiesce()` 共用同一把生命周期锁：`acquire_task_lease(context)` 在同一把锁内确认 `OPEN`、工作区 id 和代次后登记租约。`TaskRuntime` 把租约记在申请它的会话上，任务结束时还给同一个会话，不因后来 `bind_workspace_session()` 换绑而释放到新会话。仍有租约时 `close()` 拒绝进入排空。`OPENING` 期间的 `close()` 会取消这次打开并等到收口，不会在关闭返回后让 `open()` 再发布 `OPEN`。重叠的第二次 `close()` 等待同一次排空，不会把同一 Catalog 关两次。`open()` 在 catalog 恢复和注册表写入都成功、且这次打开仍有效时才发布 `OPEN`；失败或清理失败时会话回到 `CLOSED`，活动工作区标记恢复为打开前的值，原始错误不会被清理失败掩盖。

打开工作空间的顺序：

1. 必要时关闭全部页签并放回导航页
2. 若当前会话已打开，先 `begin_quiesce()`，再 `close()` 走到 `CLOSED`
3. `WorkspaceSession.open` 在 `OPENING` 中打开新的 `WorkspaceCatalog` 并恢复 blob 提交日志，注册表写入成功后才进入 `OPEN`
4. 把主窗口持有的 `QtWorkspaceEventAdapter` 挂到 catalog，并 `clear()` 丢掉旧代次
5. 树绑定新的 `VirtualFsService`
6. 任务中心改绑该工作空间的 `task_record`

切换和删除工作空间前，主窗口查询 `ShutdownCoordinator` 里仍绑定当前工作区的任务。批量生成、变量求解、地图出图、导入、证件任务和备份都走同一道检查。仍有任务时拒绝切换，并提示任务名。确认没有旧任务后，先进入静默并 `DocumentAreaController.reset()`，再关闭旧 Catalog。旧 generation 的任务即使还握着旧会话参数，也不能写入新工作区。

---

## 7. 数据架构

### 7.1 磁盘布局

```text
<启动时 cwd>/.fx/
  registry.db                 全局工作空间登记
  active_workspace.json       当前打开的工作空间 id
  license.json                已激活注册码
  template_library/           应用级模板库
  cert_*.json                 证件规则与档案
  map-context/                Overpass 缓存
  map-tiles/、symbols/        地图瓦片与符号
  workspaces/<uuid>/
    catalog.db                该工作空间的虚拟树与任务历史
    data/blobs/<sha256前2位>/<sha256>
    data/blob_commit_journal.jsonl
    .fx-cache/batch-docx/     批量生成时的临时物化，备份时排除
```

`registry.db` 只有 `workspace` 表：id、名称、根路径、创建时间、最近打开时间。引擎按路径缓存。当前打开 id 另存在 `active_workspace.json`。

每个工作空间的 `catalog.db` 含：

- `vfs_node`：虚拟树
- `task_record`：任务中心历史，惰性建表

catalog 连接打开 WAL、`synchronous=NORMAL`、`foreign_keys=ON`，并允许跨线程使用独立会话。主窗口持有一个长生命周期会话。工作线程通过 `open_workspace_vfs` 另开引擎和会话，写同一个 `catalog.db`。工作线程结束后，主会话 `expire_all()` 再刷新树。应用层没有跨会话写锁，并发安全依赖 SQLite WAL。

### 7.2 节点模型

节点只有 `folder` 与 `file`。根节点 id 固定为 `root`，不能改名、移动或删除。同一父节点下名称唯一。

文件字节不进数据库。`storage_key` 保存相对 POSIX 键，例如 `data/blobs/8f/8f3c...`。禁止把用户磁盘绝对路径写入该字段。本地导入必须复制进 blob。

`extra` 是 JSON，承载扩展语义，而不是新增节点种类：

| extra 键 | 用途 |
|---|---|
| `excel_visible_sheets` 等 | 工作簿在树上显示哪些表 |
| `fx_reference_dir` | 引用目录绑定 |
| `fx_recycle_bin` | 回收站系统文件夹 |
| `fx_trashed_from_parent_id` | 软删除时记录原父节点 |
| `fx_docx_integrity` | Word 完整性检查结果 |

写入 blob 采用临时文件、`fsync`、再 `os.replace`。内容相同则复用已有文件。更新文件内容时不原地覆盖 blob，先写新键，再改节点上的 `storage_key`；引用计数为 0 才删除旧 blob。`StoragePort` 拒绝越出工作空间根的键。

blob 先落盘、数据库后提交。每次新写入先记入 `blob_commit_journal.jsonl`：完整一行并 `flush`。顺序是 blob 落盘 → `prepared` → SQLite commit → `committed`。提交成功后才把日志标为 committed。回滚或提交失败时，引用计数为 0 的新键会被回收；已被其他节点共用的 Blob 保留。

打开工作区时先恢复未完成日志，再扫描磁盘上没有任何 `storage_key` 引用的孤儿文件。日志按字节逐行解码：尾行截断、非法 UTF-8 和中间损坏行都记警告后跳过，不阻断打开。回放只接受 blob 键（内容寻址的 `data/blobs/{两位}/{sha256}` 或历史 UUID 键）；`catalog.db` 这类路径会被忽略，恢复时不得按孤儿删除。若仍是 `prepared` 但节点已引用该 blob，只补记恢复，不删文件。SQLite 已提交后若 journal 的 committed 标记失败，只记恢复告警，业务写入仍算成功并继续发布事件。恢复可重复执行；完成后压缩日志，只保留仍 pending 的键。

地图标注旁路的新建和更新放在同一次 `unit_of_work` 里：旁路文件、Owner 元数据和主节点关联 ID 一起提交或一起回滚。

### 7.3 回收站

软删除把节点移到根下的「回收站」文件夹，并记录原父节点 id。彻底删除走 `delete_subtree`，同时删数据库行和无人引用的 blob。回收站系统文件夹本身不能改名、移动或硬删。

还原读取 `fx_trashed_from_parent_id`，把项移回原父节点；原位置不可用时还原到工作区根下。回收站内的右键菜单提供「还原」和「彻底删除」。

### 7.4 引用目录

引用目录是普通文件夹，绑定写在 `extra` 里：数据表节点、列名、源文件夹、可选工作表、匹配目标种类。展开时按表格当前内容重新匹配，不复制节点。同一个真实节点可以同时出现在原位置和引用目录里。

约束：

- 不能在引用目录下新建、导入或移入
- 投影出来的子项只读
- 源必须是工作区内的真实文件夹，不能是另一个引用目录
- 证件检查、信息提取、Word 校验和文件夹导出会处理匹配到的原文件

表格尚未保存时，匹配优先使用进程内的 `ReferenceLiveTable`。

### 7.5 备份

工作空间导出为 zip。备份排除 `.fx-cache`，并附带模板库快照和可迁移应用设置。可迁移设置包括 `preferences/` 下的 QSettings 键，以及四个证件 JSON。窗口几何、授权文件和工作空间注册表不进入备份。

---

## 8. VFS 用例与变更通知

`VirtualFsService` 是目录树的用例入口：查询、新建、重命名、移动、排序、读写字节、导入、回收站、冲突命名。地图标注旁路通过 `SidecarHooks` 登记，Core 不导入地图基础设施。钩子只给出计划：`plan_delete` / `plan_rename` / `plan_move` / `plan_clone`，不再自己调用会提交的 VFS API。`VirtualFsService` 在同一次单元工作里改主节点和旁路，一次提交后再发事件。提交失败时主节点和旁路一起回滚。处理旁路节点时不再二次规划旁路。

`WorkspaceCatalog.vfs()` 每次新建一个服务实例；会话、内容代次和事件总线挂在 catalog 上，这样不同页签看到同一代次。同一 session 上的单元工作深度、待发事件、blob 与 journal 键也挂在该 session 上，另一份 VFS 不能提交别人尚未结束的单元工作。Catalog 打开时把 `PRAGMA user_version` 标成当前 schema 版本。

默认每次写入后提交。批量生成把多次写入包在 `unit_of_work` 里一次提交。事件只在提交成功后发布。

### 8.1 事件总线

Core 依赖 `EventPublisherPort`。进程内实现是 `InProcessEventBus`。Qt 投递由 `QtWorkspaceEventAdapter` 承担。事件有三类：

| 主题 | 事件 | 当前生产订阅 |
|---|---|---|
| `content` | 节点字节变化，带代次和来源 | 树、表格页、文本页、CAD 页 |
| `meta` | 名称、图标等元数据 | 树 |
| `structure` | 增删改移 | 没有生产订阅。树的结构变化仍走增量插入 API |

不变量：

1. 同一订阅、同一节点、同一代次最多投递一次
2. 命中 `ignore_origins` 时记为已投递，不再回调。该过滤只作用于内容事件
3. 投递异步、串行，发生在总线所属线程，避免订阅方在写入栈里重入

来源用 `contextvars` 标记，默认 `USER`。已使用的来源包括文本保存、外部 Excel、CAD 拾取、变量求解、地图标注、批量生成。`IMPORT` 已定义，但生产代码没有用它标记导入。

主窗口构造总线时没有传入节点存在性检查，因此「节点已删则跳过内容事件」这条保护不会生效。

导入、批量生成、证件扫描打开工作线程会话时，带上当前 Catalog 的 `versions`、`events`、`workspace_id` 和 `generation`。写入前校验这次打开是否仍有效；工作区已切换则拒绝旧任务写入。批量生成结束后，树仍按新节点增量插入，并补发结构事件，因为结构主题目前没有生产订阅方。导入结束后主会话失效并刷新树。

`WorkspaceSnapshots` 按代次缓存只读字节。`WorkspaceCatalog.read_snapshot` 供调用方复用同一代内容；当前界面主路径仍直接读 VFS 字节。

### 8.2 另一条应用信号

`AppSignals` 仍负责导航卡片、工具栏、状态栏和任务中心进度。它是界面级信号，不替代工作区变更总线。外部保存的主路径是 `ExternalEditService.committed`。旧信号 `external_content_changed` 仍被桥接到总线。

---

## 9. 界面扩展点

### 9.1 打开文件

`DocumentTabOpener`：

1. 文件夹打开 `FolderBrowseTab`
2. 文件交给 `SpecialTabRegistry`，按优先级取第一个匹配的提供者
3. 都不匹配则写临时文件，用系统默认程序打开

| 提供者 | 优先级 | 匹配 |
|---|---|---|
| PDF 预览 | 100 | `.pdf` |
| Word 预览 | 90 | `.docx` |
| CAD 预览 | 88 | `.dwg` / `.dxf`，且 `cadcore` 可用 |
| 奥维地图 | 87 | `.ovkml` / `.kml` / `.ovobj` |
| 表格 | 85 | csv、parquet、json、xlsx、xlsm |
| 图片 | 80 | 已登记的图片类型 |

同一文件再次打开会复用地签。地图出图页、任务中心、筛选页不经过这张注册表。

当前表格页是只读预览：可配置可见列、勾选行做批量生成和变量求解，不提供单元格编辑。`excel_workbook_editor` 仍被跨越封网写点位复用。

### 9.2 右键动作

`ActionRegistry` 按优先级合并菜单。树、文件夹表和筛选页共用同一注册表。动作是否出现由 `applies_to` 和 `structure_lock` 决定。引用投影下的改名、删除、移动会被锁住。

主菜单不使用这套注册表。

### 9.3 场景规则

场景规则按祖先文件夹名打开功能，而不是按文件类型：

| 规则 | 默认文件夹名 | 打开的能力 |
|---|---|---|
| 跨越封网 | 跨越封网 | CAD 页上的封网点位面板 |
| 总平面图 | 总平面图 | 提示，以及奥维预览中的图上工具 |

规则可在设置中修改，保存在 QSettings。

---

## 10. 业务能力

各能力都遵守同一条接入方式：Feature Application 用例完成业务，界面用页签或右键进入，需要真实路径时先物化临时文件，重活放接到 `TaskRuntime` 的 `QThread`。

### 10.1 文档

- PDF：字节落到临时文件，主线程用 QtPdf 打开
- Word：字节落到临时文件，本机 `127.0.0.1` 资源服务配合 `QWebView` 与 `docx-preview` 做近似预览
- 转 PDF：Word 走 `docx2pdf`；Excel 走 `layer` 的 Excel COM
- 双层 PDF：`layer` 用 Office 导出 PDF，再栅格化，再 OCR 出透明文字层
- 合并、完整性检查、Word 比对分别由右键动作触发。比对依赖 `fx-word-diff`

Word 预览走 `QWebView` 与 `docx-preview`。转 PDF 走 `docx2pdf` 与 Excel COM。

### 10.2 外部编辑

系统打开会复制一份带白名单前缀的临时文件并登记。后台线程轮询修改时间和大小。确认外部保存后，主窗口以 `EXTERNAL_EXCEL` 来源写回 VFS，预览再按提交结果刷新。若外部文件仍被占用或工作区内容已更新，则不盲目覆盖。关窗时若仍有登记副本未关闭，会提示。

### 10.3 表格与批量生成

导入 xlsx/xlsm 时可选树上显示的工作表。整本文件仍完整保存。树上为工作簿挂虚拟工作表行。

批量生成读取约定列「模板文件 / 模版文件」和「保存文件名 / 输出文件名」。模板后缀决定走 Word 引擎还是 Excel 引擎。引擎通过 `RendererRegistry` 分派。模板来自 VFS 或应用模板库。生成过程先把模板物化到工作空间 `.fx-cache/batch-docx`，成品再写回 VFS。单行失败不中断整批。任务历史写入当前工作空间的 `task_record`，并在任务中心页展示。

变量求解在勾选行上调用本机 Excel，结果写回工作簿。

### 10.4 证件

两条并列能力：

- 检查有效期：OCR 后按规则判定已过期、即将过期、有效、永久有效、不合格、待核对、未识别、识别失败
- 提取信息：先归类证件类型，再按标签抽字段，一类证件输出一个 Excel

扫描范围可以是工作区文件夹，也可以是本机文件夹。引用目录按投影后的原文件处理。报告写到被扫描目录同级的「证件扫描结果」，并跳过该目录和回收站。

规则和证件档案存在 `.fx` 下的 JSON，设置页也支持 Excel 导入导出。`fx-certscan` 负责判定；FX 负责注入 OCR、后台线程和写回。

### 10.5 CAD

`features/cad/infrastructure/service.py` 集中诊断并适配 `cadcore` / `cad_editor`。加载图纸、缓存文档走 CAD Application API。画布创建留在 `features/cad/presentation/canvas.py`。`cadcore` 只接受本地路径，因此加载线程把 VFS 字节写成临时文件并解析，画布在主线程装入。保存时把文档写回临时文件，再写回 VFS 节点。

缺少扩展时不注册预览页。SHX 字体数量不足时仍可看图，但会打警告。

### 10.6 地图

奥维文件解析为 `MapDocument` 后在页签中预览。标注写回原 KML，或对 `.ovobj` 写隐藏旁路 KML。环境图导出是静态 PNG/JPEG，不是第二个交互地图。出图需要底图瓦片和可选的周边要素。

坐标系按数据源处理。WGS84 源与线路直接对齐；GCJ-02 源需要纠偏，否则线路会偏离影像。周边要素优先磁盘缓存，其次本地 OSM，再次在线 Overpass。

地图出图的绘制、主题和瓦片定义在 `features/map/drawing/`。界面细节由 Presentation 入口提供，出图不再反向依赖 `fx.ui` Widget。

### 10.7 跨越封网

领域规则在 `features/crossing_net/domain/crossing_net.py`，不含 Qt。默认场景目录名为「跨越封网」，其下按档号分为「初始」和「结果」，点位来自工作表「跨越封网」。用例入口是 `features/crossing_net/application/api.py`。

CAD 页在路径命中后挂出点位面板。用户可拾取点位、写回数据表、从初始图生成结果图，并导出「封网示意图.docx」。初始图的工作副本禁止覆盖保存。CAD 拾取写表时带来源 `CAD_PICK`，表格页忽略整本重读，避免把用户正在看的表整页刷新掉。

---

## 11. 线程、取消与关窗

原则：主线程持有界面主会话；耗时解析、COM、OCR、网络出图进入 `QThread`；工作线程若要写库，自行打开短生命周期会话。

`TaskRuntime` 是统一的任务生命周期：`TaskHandle`、`TaskContext`、`CancellationToken`、`TaskResult`、`TaskState`。合法迁移之外的状态变化会失败。完成只生效一次。取消后的任务不能再通过写守卫提交。`BackgroundTaskBoard` 是 Qt Adapter：登记、取消、进度、结束都回写运行时，并按成功、失败、取消写入真实终态。Worker 以 token 为第一取消协议，`requestInterruption()` 只作为 Adapter 同步手段。

关窗和切库只通过 `ShutdownCoordinator` 看 `TaskRuntime` 快照。本地导入在关窗时仍可协作等待，必要时终止；其余后台任务默认协作取消，不强杀正在写库或走 COM 的线程。转 PDF、双层 PDF 仍占用互斥槽位。证件扫描和信息提取控制器提供 `stop_for_shutdown`。

关窗顺序是：确认取消导入，等待备份空闲，确认外部副本已关，确认后台任务，关闭页签，保存布局，进入静默并关闭事件总线和工作空间，停止外部编辑监听。关窗路径会取消仍在跑的任务；停不下来则拒绝退出。

仍留在主线程的工作包括：多数 VFS 读写、树增量更新、Word 完整性检查中的逐文件处理、PDF 文档装入、CAD 画布装入。Office 转换过程本身仍可能要等 COM 返回。

---

## 12. 配置面

| 配置 | 存放 | 作用 |
|---|---|---|
| `config.toml`、`.env`、`FX_*` | 启动目录 | 仅 `debug` 和隐藏目录规则。优先级为环境变量、`.env`、`config.toml`、默认值 |
| QSettings | 本机用户配置 | 经 `presentation/adapters/qt_settings.py` 读写窗口布局和 `preferences/` 业务偏好 |
| 证件 JSON | `.fx/` | 有效期规则、抽取规则、证件档案、字段规则 |
| 工作空间数据 | `.fx/workspaces/<id>/` | 虚拟树和文件内容 |
| OCR 可执行文件 | 环境变量或发行目录 | `LAYER_OAROCR_EXE`、`FX_LAYER_OAROCR_EXE` |

隐藏目录只影响展示，不改变 VFS 中的节点。`debug=true` 时不隐藏。

发给最终用户的包不应附带开发用 `config.toml` 和 `.env`。分享包按文件名排除 `.env`。PyInstaller 会话若在仓库根发现这两份文件，会复制到 `dist/fx/`。

---

## 13. 授权

启动时校验本地注册码。设备指纹由平台、主机名和机器信息生成，Windows 上加入 `MachineGuid`，再摘要成设备码。注册码带设备码和到期日，用 HMAC 校验。激活结果写在 `.fx/license.json`。

签发端与客户端共用同一密钥材料。默认密钥在 `fx-license` 源码中，可用环境变量覆盖。校验完全离线，没有激活服务器。

这套设计能阻止未持有注册码的普通使用，不能抵抗能够修改客户端或读取默认密钥的人。若评审范围包含软件授权强度，应把它定位为离线许可门禁，而不是密码学意义上的防篡改。

---

## 14. 发行

三种形态：

| 形态 | 做法 | 产物 |
|---|---|---|
| 开发 | `uv sync` 后 `uv run fx` | 本机虚拟环境 |
| 最终用户包 | `nox -s exe`，PyInstaller onedir | `dist/fx/`，`fx.exe` 与依赖同目录 |
| 同事源码包 | `nox -s share` | `dist/fx-share-<时间>.zip` |

OCR 可执行文件、其 DLL、`poppler-24.02.0` 复制到 exe 同级，不打进 PyInstaller 内嵌资源。分享包带源码、workspace 成员、`thirdparty` wheel、`runtime/oar-ocr-json` 和 poppler，不带虚拟环境、构建目录和 `.env`。同事执行 `uv sync` 后启动。

发行约束集中在 Windows x64、Python 3.13，以及必须保持与 wheel 一致的原生扩展。

---

## 15. 测试结构

测试在 `tests/`，用 pytest 与 pytest-qt。覆盖重点包括：

- 虚拟树、导入取消、回收站、命名冲突
- 树模型、打开链路、动作菜单、主窗口冒烟
- 工作空间会话、备份契约、事件总线
- 表格预览、模板引擎、批量生成、任务中心
- 证件扫描与信息提取
- CAD 加载与拾取、地图预览与出图、跨越封网
- 授权概况、单实例、分享包
- 架构门禁：分层导入图、工作区状态机、任务终态、损坏日志恢复、旁路同提交、旧代次拒写、关窗排空路径

`tests/conftest.py` 隔离工作空间目录，并在结束后释放会话与引擎，避免 Windows 下 SQLite 文件被占用。

`tests/test_architecture_boundaries.py` 覆盖 Application 不导入 Infrastructure、Core 不依赖 Presentation/Feature/旧 services、Feature 不导入其他 Feature 内部实现、Feature Presentation 不直接依赖 Feature Infrastructure，以及上述运行时不变量。真实数据迁移，以及在 Windows 主窗口上手工切库和关窗，仍应作为补充验证。

测试证明的是模块行为和若干集成路径。它不替代对并发写同一 `catalog.db` 和备份一致性的专项评审。

---

## 16. 关键数据流

### 16.1 导入本地目录

```text
用户选择本机路径
  → LocalImportWorker 在后台统计并复制
  → 工作线程打开独立 catalog 会话
  → 文件字节写入内容寻址 blob，节点写入 vfs_node
  → 取消则抛出 ImportCancelled，已写入部分保留
  → 主线程 expire_all，刷新树
```

### 16.2 打开并外部编辑

```text
单击或双击树节点
  → 预览页直接读 VFS 字节，或系统程序打开临时副本
  → 外部程序保存临时文件
  → 监听线程发现变化，回到 Qt 线程
  → 写回 VFS，发布内容变更
  → 已打开的预览刷新
```

### 16.3 批量生成

```text
表格页勾选行
  → 校验模板占位符与表头
  → 后台线程打开独立会话，unit_of_work 内逐行渲染
  → 成品写入 VFS
  → 工作线程会话把事件送回当前工作区总线，任务中心写入 task_record
```

### 16.4 证件扫描

```text
文件夹右键或导航页
  → 后台线程收集图片和 Word 内嵌图
  → layer OCR 子进程识别
  → fx-certscan 按规则判定或抽字段
  → 报告写入「证件扫描结果」
```

---

## 17. 评审时建议核对的架构风险

下列各项都能在当前代码中对上，不是对未来版本的猜测。

1. **工作线程与主界面的一致性。** 导入、批量生成和证件扫描已共享代次与事件总线。其他后台写入若漏传 `worker_open_kwargs`，已打开页签仍可能显示旧内容。
2. **SQLite 多会话写入。** 主会话与工作线程会话同时打开同一 catalog。WAL 允许这种用法，应用层用工作区代次拒绝过期写入，但没有跨会话写锁。
3. **blob 与数据库不是同一事务。** 提交日志和打开时的孤儿回收覆盖失败与重启。它不是跨系统原子事务。
4. **关窗与切库。** 关窗和切库查询 `TaskRuntime` 快照。停止失败则拒绝退出或切换。Office 转换在调用前后检查中断，转换过程本身仍可能要等 COM 返回。本地导入在关窗时仍允许必要时终止线程。
5. **分层回潮。** `fx.services` 已删除。Feature Presentation 仍可使用 `fx.ui` 通用控件和图标；宿主窗口、任务板和偏好实现已收到 Port / Adapter。主窗口通过 `WorkspaceCatalog.task_record_repository()` 取任务历史。
6. **回收站还原依赖原父节点仍可用。** 原目录已删除或也在回收站里时，项会回到工作区根下。
7. **数据根绑定启动目录。** 从不同工作目录启动会得到另一套 `.fx`。这对便携使用方便，对「用户以为数据跟着程序走」则容易误解。
8. **发行对原生 wheel 和本机 Office 的绑定。** CAD、Word 比对、注册码、COM 转换都不能按纯 Python 跨平台理解。`fx-word-diff` 的可重建源码当前不在工作区。
9. **授权强度有限。** 默认 HMAC 密钥在源码中，跳过开关由环境变量控制。适合作为使用许可，不适合作为对抗篡改的唯一措施。
10. **快照读取尚未接入界面主路径。** `read_snapshot` 已实现并有测试，页签仍直接读 VFS 字节。
11. **地图出图会访问外部网络。** 瓦片源的许可和条款并不相同。高德抓取在现有说明中被标为违约风险，商业交付需要另选有授权的底图。

---

## 18. 建议的评审问题

评审人可以用这些问题检验设计是否成立：

1. 单用户桌面场景下，VFS「SQLite 元数据 + 内容寻址 blob」是否足够，还是应该把字节也纳入可校验的提交协议？
2. 工作线程写库后，是否必须共享内容代次和事件总线，而不是由每个调用方补刷新？
3. Application 与 Feature Presentation 现在禁止直接依赖 Infrastructure 和 Qt 宿主实现。地图出图、偏好读取、备份写回配置是否都落在约定层？
4. 关窗、切工作空间、取消后台任务已经收到 `TaskRuntime` 与 `WorkspaceSession`。本地导入的强制终止是否仍可接受？
5. 回收站、引用目录、隐藏目录都建立在 `extra` 与展示策略上。这种「一种节点、多种解释」是否还能继续扩展？
6. 卫星包边界是否清楚：`layer`、`fx-certscan`、`fx-license` 是否仍保持无界面？
7. 当前发行是否可在一台没有开发工具的 Windows 机器上，仅凭分享包或 PyInstaller 目录复现？
8. 旧文档与代码不一致时，验收应以哪一份为准，以及谁负责同步？

---

## 19. 阅读地图

| 想核对的主题 | 从这里读 |
|---|---|
| 启动 | `src/fx/__init__.py`、`src/fx/ui/main_window.py` 的 `launch` |
| 数据根 | `src/fx/paths.py` |
| 表结构 | `src/fx/persistence/tables.py`、`session.py` |
| blob 规则 | `src/fx/domain/storage_spec.py`、`src/fx/core/storage/blob_store.py`、`commit_protocol.py` |
| 目录树用例 | `src/fx/core/vfs/service.py`、`src/fx/core/vfs/` |
| 工作空间打开 | `src/fx/core/workspace/session.py`、`catalog.py`、`registry.py`、`context.py` |
| 任务运行时 | `src/fx/core/tasks/runtime.py`、`src/fx/presentation/adapters/qt_task_runtime.py` |
| 变更总线 | `src/fx/core/events/`、`src/fx/presentation/adapters/qt_workspace_events.py` |
| 架构门禁 | `tests/test_architecture_boundaries.py`、`docs/adr/` |
| 页签分派 | `src/fx/ui/tabs/__init__.py`、`tab_registry.py` |
| 右键动作 | `src/fx/ui/actions/registry.py` |
| 主窗口契约 | `src/fx/presentation/ports/host.py` |
| CAD 接入 | `docs/cad-preview.md`、`src/fx/features/cad/infrastructure/service.py` |
| 地图出图 | `docs/地图环境图导出.md`、`src/fx/features/map/infrastructure/map_export/` |
| 跨越封网 | `src/fx/features/crossing_net/application/api.py` |
| 证件核心 | `fx-certscan/README.md` |
| 双层 PDF 与 OCR | `layer/README.md` |
| 注册码 | `fx-license/README.md`、`src/fx/license_gate.py` |
| 打包 | `noxfile.py`、`scripts/share_bundle.py`、`pyproject.toml` |
