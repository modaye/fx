# FX 功能点清单

> 本文档汇总 **FX 虚拟文件资源管理** 当前版本已实现与未实现的能力，便于验收与规划。  
> 与 py-tplx 的差异对照见 [tplx-parity.md](./tplx-parity.md)；产品需求跟踪见 [requirements.md](./requirements.md)。

**图例**：✅ 已实现　⚙️ 部分实现　⬜ 未实现

---

## 1. 工作空间与数据目录

| 功能 | 状态 | 说明 |
|------|------|------|
| 默认数据目录 `.fx/`（相对启动时工作目录） | ✅ | `get_app_data_dir()` |
| 全局工作空间注册表（SQLite） | ✅ | `registry.db` |
| 每工作空间 `catalog.db` + `data/blobs` | ✅ | 独立于注册表路径 |
| 新建 / 切换 / 删除工作空间 | ✅ | 菜单「工作空间」 |
| 导出工作空间备份（.zip） | ✅ | 模态进度 + ``WorkspaceExportBackupWorker``；完成前阻塞主界面 |
| 从备份导入工作空间（.zip） | ✅ | 模态进度 + ``WorkspaceImportBackupWorker``；新建工作空间并可切换 |

**任务模型**：工作空间**备份**的导入 / 导出为**阻塞型**（应用程序级模态进度框 + 后台线程，期间勿操作主界面；**关闭窗口时若任务未完仍会提示等待**）；**本地文件导入**、**Word 转 PDF** 等为**后台任务**（状态栏任务进度，可继续操作界面；**导入进行中关闭窗口可选择取消导入并退出**，协作式中断，已写入部分保留）。

---

## 2. 虚拟文件树（VFS）

| 功能 | 状态 | 说明 |
|------|------|------|
| 虚拟根节点 `root` | ✅ | 稳定主键 |
| 新建文件夹 / 文件 | ✅ | 上下文菜单 |
| 重命名 | ✅ | 文件夹、文件节点（树上与列表中） |
| 删除子树（硬删除） | ✅ | DB + blob；禁止删根 |
| 树内拖拽移动（改父节点） | ✅ | `VirtualFsService.move` |
| 同级 `order_index` / `reorder_within_parent` | ✅ | API 已有；树拖拽不按行序重排 |
| 本地路径导入（复制进工作区） | ✅ | `LocalImportWorker`（`QThread`）：**文件计数在子线程**，状态栏先不确定进度再显示按文件进度；**关闭窗口时可取消导入**（协作式 `requestInterruption` + `ImportCancelled`）；导入大目录完成后子树节点数 **>800** 时用 `invalidate_and_reset` 刷新树，避免逐行 `beginInsertRows` 长时间卡住（≤800 仍用 `notify_subtree_inserted_bfs` 保持增量体验） |
| 多选 | ✅ | 扩展选择；批量删除等 |
| 引用目录 | ✅ | 按数据表某一列匹配源文件夹中的文件或文件夹，紫色图标、蓝色正体。创建在工作空间顶层，默认名称是「本次人员」。目录结构和文件名只读；检查证件、提取信息、校验 Word 和导出会处理匹配到的原文件。表格变化后名单跟着变 |
| 软删除 / 回收站 | ⬜ | — |
| 虚拟路径栏 / 全局搜索 | ⬜ | — |

---

## 3. 主界面与布局

| 功能 | 状态 | 说明 |
|------|------|------|
| 菜单：文件 / 工作空间 / 编辑 / 视图 / 帮助 | ✅ | — |
| 菜单：文件 → 导入数据…（Excel 整本 + 树可见 sheet；其它格式原样复制） | ✅ | `DataImportDialog`；与 ``import_local_path`` 的 Excel 元数据一致 |
| 左树 + 右 `QTabWidget` + 可调分割条 | ✅ | `QSplitter` |
| 窗口大小与分割条比例持久化 | ✅ | `QSettings`（`geometry`、`splitter_state`） |
| 主工具栏（导入 / 导入夹 / 导入数据 / 刷新 / 保存） | ✅ | 可隐藏（视图菜单） |
| 欢迎页 Tab（不可关闭） | ✅ | 导入、刷新等卡片 + `AppSignals` |
| 文档 Tab 可关闭、可拖拽排序 | ✅ | — |
| 关于对话框 | ✅ | 帮助菜单；版本来自包元数据 |
| 右侧属性面板 | ⬜ | — |
| `QSettings` 以外的布局细节（工具栏位置等） | ⚙️ | 未单独持久化工具栏显隐 |
| 工作区变更订阅（统一总线） | ✅ | `fx.services.workspace_events`：VFS 写字节/改元数据/增删改移后统一发布，页签按节点订阅。同一节点同一代次只投递一次；`ignore_origins` 让订阅方跳过自己刚写的内容。CAD 页在 Excel 更新后自动刷新点位面板 |

---

## 4. 目录树视图（`QTreeView` + `VfsTreeModel`）

| 功能 | 状态 | 说明 |
|------|------|------|
| 懒加载、图标与 MIME/扩展名 | ✅ | `FileIconRegistry` |
| 增量插入 / 删除 / 重绘 | ✅ | `notify_*` 系列；**大目录导入完成**见上：超限则整树轻量重建 |
| Excel 工作簿下 **虚拟工作表子行** | ✅ | `.xlsx`/`.xlsm`；`extra["excel_visible_sheets"]` 控制显示子集 |
| 虚拟 sheet 行：单击打开表格 Tab | ✅ | `SpreadsheetTab`；**固定当前表、无工作表下拉框**（双击整本 xlsx 且多表时仍有切换器） |
| 虚拟 sheet 行：不参与拖拽 | ✅ | — |
| 刷新树（F5 / 菜单 / 工具栏 / 信号） | ✅ | `invalidate_and_reset` |
| 工作簿字节更新后刷新 sheet 缓存 | ✅ | 统一由工作区变更总线发布 `CONTENT`，树订阅后自行刷新；不再依赖各页签手工通知 |

---

## 5. 文件夹浏览 Tab（`FolderBrowseTab`）

| 功能 | 状态 | 说明 |
|------|------|------|
| 子项表格、面包屑、上一级 | ✅ | — |
| **名称筛选**（子串、忽略大小写） | ✅ | 顶栏搜索框 |
| 单击进入子文件夹 / 打开文件 | ✅ | 复用 `open_tree_node` |
| 表格 **扩展多选** + **右键 `ActionRegistry`** | ✅ | 与树上相近的导出/合并/删除等（受 provider `applies_to` 约束） |

---

## 6. 预览与系统打开

| 功能 | 状态 | 说明 |
|------|------|------|
| PDF 内置预览 Tab（与 py-tplx 同款工具条：翻页、跳转、缩放、适合宽度/页、单/多页） | ✅ | `PdfPreviewTab` / QtPdf；`preview_toolbar_styles` |
| DOCX 内置预览（``QWebView`` + ``docx-preview``；近似版式） | ✅ | `DocxPreviewTab` + `DocxPreviewTabProvider`；双击 `.docx` 打开预览页 |
| 注册表扩展特殊 Tab | ✅ | `SpecialTabRegistry` |
| **DWG/DXF 内置预览与编辑**（缩放、平移、拾取、32 个绘图/修改命令、撤销重做；编辑后可写回工作区） | ✅ | `DwgPreviewTab` + `DwgPreviewTabProvider`（优先级 88）；画布来自 `cad_editor`，DWG 读写来自 `cadcore`（Rust 扩展，随仓库 `thirdparty/`）；`cadcore` 不可用时自动跳过注册，回落系统程序 |
| 无预览类型：写临时文件并系统默认打开 | ✅ | — |
| CSV / Parquet / JSON / 整本 xlsx 内置表格 Tab | ✅ | `SpreadsheetTab` + `SpreadsheetTabProvider`（优先于系统打开） |
| Excel（xlsx/xlsm）表 Tab：**展示**为 pandas 读入 + 剔除隐藏列后，用 `data_only=True` 再读 XML **公式缓存**合并进 DataFrame（与 `read_formula_grid` 行列对齐）；**编辑**时公式格显示 `=...`；**保存**走 `formula_grid` + openpyxl 写回；可选 **Excel 重算**（xlwings）；排查可用 loguru `[excel]` 日志 | ✅ | `excel_workbook_editor.py`、`DataFrameTableModel`、`spreadsheet_tab.py`、`spreadsheet_columns.py` |
| Excel 虚拟 sheet 子行单击 | ✅ | 同 `SpreadsheetTab`；无表切换器；树上点其他 sheet 仍可在同一 Tab 内切换内容 |
| 数据表 + 约定列批量生成 Word / Excel 模板文档 | ✅ | 列见 `template_generation.py`；模板格式由单元格后缀决定（`.docx` / `.xlsx`），按 `RendererRegistry` 分派；`批量生成文档`、状态栏任务；**任务中心 Tab**（视图菜单 / 工具栏）汇总历史、进度与错误详情 |

---

## 6b. Word 批量生成任务中心

| 功能 | 状态 | 说明 |
|------|------|------|
| 内存任务记录（按会话） | ✅ | `GenerationTaskCenter` + `BatchGenerationTaskRecord` |
| `AppSignals.generation_task_*` 与表格 Tab 联动 | ✅ | `SpreadsheetTab` 在批量生成各阶段发射 |
| 单例 Tab：表格列表、清除已结束、双击详情 | ✅ | `GenerationTaskCenterTab`；**视图 → 批量生成任务…**、主工具栏图标 |

---

## 7. 文档操作（上下文菜单）

| 功能 | 状态 | 说明 |
|------|------|------|
| 内置：打开、另存为、重命名、删除、新建等 | ✅ | `builtin_actions.py` |
| 单 DOCX → 转换pdf（docx2pdf、QThread + 状态栏任务；VFS 同目录） | ✅ | `document_actions/pdf_export.py` + `workers/docx2pdf_worker.py` |
| 多 DOCX → 合并（另存为本机路径） | ✅ | `merge_docx_files`；系统「另存为」 |
| 多 PDF → 合并（虚拟目录内仅输文件名） | ✅ | `merge_pdf_files` + `OutputFilenameDialog` + `on_tree_node_created` |
| 树上与文件夹表中均可触发（多选语义一致） | ⚙️ | 依赖各 `ActionProvider` 的 `applies_to` |
| 文件夹右键：**校验 Word 文档…** | ✅ | 递归检查 .docx/.docm；损坏项树上标红，明细进任务中心 |
| 文件夹右键：**检查证件有效期…** | ✅ | OCR 判定过期/临期/不合格/待核对；Excel 写到同级「证件扫描结果」，表内无汇总文字 |
| 文件夹右键：**提取证件信息…** | ✅ | 按证件类型抽字段并**一类证件出一个 Excel**；同样写入「证件扫描结果」 |
| 导航面板：**检查证件有效期** / **提取证件信息** | ✅ | 默认显示；选择本机文件夹扫描，不依赖工作区 |
| 设置 → **证件有效期规则…** | ✅ | 规则表编辑 + **Excel 导入导出**（枚举列带下拉），旧 JSON 仍可导入 |
| 设置 → **证件信息提取设置…** | ✅ | 类型与列映射，以及可编辑的字段提取规则（同义词、取值方式），分别存 `cert_profiles.json` / `cert_field_rules.json` |

---

## 8. Excel 导入与元数据

| 功能 | 状态 | 说明 |
|------|------|------|
| 导入 `.xlsx`/`.xlsm` 前选择要在树中显示的 sheet | ✅ | `pick_excel_visible_sheets` |
| 整本文件仍完整存入 VFS | ✅ | 非按 sheet 拆文件 |
| 解析 sheet 列表（openpyxl） | ✅ | `excel_metadata.py` |

---

## 9. 状态栏、信号与样式

| 功能 | 状态 | 说明 |
|------|------|------|
| 临时消息、工作区路径展示 | ✅ | `AppStatusBar` |
| 多任务进度条 / 明细 | ✅ | ZIP 等 |
| 集中 `AppSignals` | ✅ | 含 `generation_task_*`（任务中心）及旧占位 `generation_*` |
| 浅色 QSS | ✅ | `resources/style.qss` |

---

## 10. 工程与测试

| 功能 | 状态 | 说明 |
|------|------|------|
| 控制台入口 `fx` | ✅ | `fx:main` |
| VFS、树模型、导入、Excel 与**批量生成任务中心**测试 | ✅ | 同上 + `test_generation_task_center` |

---

## 11. 明确未纳入（与 tplx 对齐的长期项）

以下为当前 **未实现** 或仅在对照表中标记为长期能力，**不在上述清单中逐项展开**：

- 与 py-tplx **同级**的电子表格「业务线」：独立数据仓储、任务中心 DB、`SpreadsheetLoadWorker`、完整设置页等（FX 已实现表 Tab 就地编辑与公式，见第 6 节）
- 与 py-tplx **同级**的生成「任务 DB / 结果 Tab 全功能」：FX 已有**内存任务中心 Tab**（无 SQLite 任务表、无独立 `GenerationResultsTab` 全量统计）
- **更细粒度** 后台任务（逐字节 ETA、工作空间 ZIP 导入/导出取消等；**本地导入**已支持关闭时协作取消）
- 完整 `SettingsDialog` / VFS 策略对话框
- 多存储后端（S3 等）、大文件分块

详见 [tplx-parity.md](./tplx-parity.md) 第 5–8 节。

---

## 维护

发布或重要变更后请同步更新本清单与 [requirements.md](./requirements.md) 中的状态列。
