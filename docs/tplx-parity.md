# py-tplx 能力对照与 FX 待实现清单

本文基于仓库 **`F:\ai20260401\tplx\py-tplx\src\py_tplx`** 目录结构与主要模块阅读整理，用于对照当前 **fx** 项目已具备能力与**尚未对齐**的功能点，便于分阶段实现。

> **说明**：py-tplx 是「智能文档生成」场景（模板 + 数据表 + 批量生成 + 任务中心）；fx 当前聚焦「虚拟文件树 + 工作空间 + 预览 Tab」。对照目的不是逐行复刻，而是**明确可借鉴的产品与工程能力**，避免遗漏高价值特性。

---

## 1. 已在 FX 中大致对齐或等价的能力

| py-tplx 参考 | FX 现状（要点） |
|--------------|----------------|
| `AppStatusBar` + 任务对话框 | `fx/ui/components/status_bar.py`，主窗口已接 ZIP 等任务 |
| `Icons` / 工具栏尺寸与 SVG 风格 | `fx/ui/icons/*` + `file_icon_registry` |
| 浅色 QSS / 状态栏与任务控件样式 | `resources/style.qss` |
| 工作空间导出/导入 | ZIP 导出/导入（`workspace_registry`） |
| 左侧树 + 中间 Tab | `MainWindow` + `VfsTreeModel`；**大目录**导入完成后若子树节点过多则 `invalidate_and_reset`，避免逐行插入拖死 UI |
| 文件夹表格式浏览 | `FolderBrowseTab`（子项列表、面包屑、上一级、**顶栏名称筛选**）；与树上共用 `ActionRegistry`；与 tplx 全文检索 / 更深层集成仍有差距 |
| PDF / Word 预览 Tab | ``PdfPreviewTab`` / ``DocxPreviewTab`` + ``SpecialTabRegistry``：工具条/版式与 py-tplx 的 ``PdfPreviewTab`` / ``TemplatePreviewTab`` 对齐；PDF 含页码跳转、缩放、适合宽度/页面、单多页切换；Word 为 ``DocxHtmlPreview``（HTML/CSS 与 ``DocxConverter`` 一致）+ ``extract_variables`` + WebEngine / ``QTextBrowser`` 回退 |
| 树上打开文件 / 文件夹 | 单击防抖 + `open_tree_node`；普通文件走系统关联 |
| 虚拟存储 + 树操作 | SQLModel + `VirtualFsService`（与 tplx 的 fsspec/FilFS **架构不同**，但用途同为工作区内虚拟树） |
| 可扩展「动作」 | `ActionProvider` / `ActionRegistry`；文档类扩展见 `document_actions/`（仍较 tplx `FileActionRegistry` **面更窄**：无统一 `FileActionContext`；**本地导入 / docx2pdf 等**已用 `QThread` worker） |
| 应用信号总线 | `fx/ui/signals.py` 中 `AppSignals`；`MainWindow` 连接状态栏、刷新树、欢迎页导入等 |
| 欢迎页 Tab | `fx/ui/welcome_tab.py`：`WelcomeTab` + 卡片触发 `AppSignals`（导入文件/文件夹、刷新树）；工作区打开后默认置于第 0 页且不可关闭 |

---

## 2. 主界面与布局（UI Shell）

| 功能点 | py-tplx | FX | 状态 |
|--------|---------|-----|------|
| 主工具栏 | `ui/components/toolbar.py`：导入文件、导入数据、保存、任务中心、设置 | 主工具栏：导入文件/夹、导入数据、刷新树、保存（无任务/设置） | **部分实现** |
| 三栏布局：树 / 中央 / **属性** | `FileTreePanel` + `CenterPanel` + `PropertiesPanel` + 可隐藏 | 仅树 + Tab | **未实现**（属性面板） |
| 视图菜单：切换文件树/属性、F5 刷新树 | `main_window.py` | **视图**：刷新树 **F5**、主工具栏显隐；无树/属性面板切换 | **部分实现** |
| 欢迎页 Tab | `CenterPanel` 卡片：导入文件/数据/任务 | `fx/ui/welcome_tab.py`：导入文件/文件夹、刷新树（无数据表/任务中心卡片） | **部分实现** |
| Tab 可拖拽排序 | `setMovable(True)` 等 | `MainWindow` 已对 `QTabWidget` 开启 `tabBar().setMovable(True)` | **已实现** |
| `QSettings` 恢复窗口与布局 | `MainWindow._restore_state` | 主窗口 `geometry`、左右 `splitter` 状态（`QSettings`） | **已实现** |
| 关于对话框 | 帮助菜单 | 「帮助 → 关于 FX」；版本自包元数据 | **已实现** |

---

## 3. 文件树与 VFS 策略

| 功能点 | py-tplx | FX | 状态 |
|--------|---------|-----|------|
| 树模型 | `FSSpecTreeModel` / `LocalFSTreeModel` + 兄弟顺序持久化 JSON | `VfsTreeModel` + DB `order_index` | **已各有实现**（机制不同） |
| 进程级 fsspec filecache 清理 | `FileTreePanel` | 不适用当前架构 | **不适用** |
| **路径级 UI 策略**（读/写/创建） | `WorkspaceVfsUiPolicy` + `vfs_path_policy_dialog.py` | 无 | **未实现** |
| 文件夹视图内**搜索过滤** | `FolderViewTab` + `QLineEdit` | `FolderBrowseTab` 顶栏**名称筛选**（子串、忽略大小写）；非全文检索 | **部分实现** |
| 文件夹表内右键与 **FileActionRegistry** 扩展 | `folder_view_tab.py` 与注册表深度集成 | 与树上共用 `ActionRegistry`（`FolderBrowseTab` 传入注册表） | **部分实现** |

---

## 4. 文件操作与异步（FileActionRegistry + Workers）

py-tplx 的 `ui/file_action_registry.py` 聚合大量基于路径的动作（另存为、docx 转 PDF、合并、PDF 合并等），并配合 `QThread` worker。

| 功能点 | py-tplx | FX | 状态 |
|--------|---------|-----|------|
| 统一 `FileActionContext`（document_ops、spreadsheet、fs、策略） | 有 | 无对等抽象 | **未实现** |
| `FileImportWorker` / `VfsImportWorker`（后台导入 + 进度） | 有 | `LocalImportWorker` + 状态栏；**待导入文件数在子线程统计**（避免主线程大目录 `rglob`）；**关闭窗口时可协作取消**（`requestInterruption` + `VirtualFsService.ImportCancelled`）；无双 Worker 拆分 | **部分实现** |
| `WorkspaceExportWorker` / `WorkspaceImportWorker` | 有 | 同步 + 状态栏任务 | **部分实现**（缺后台线程与细粒度进度） |
| `DocumentOperationsService`（LibreOffice 转 PDF、python-docx 合并等） | `services/document_operations_service.py` | `fx/services/document_ops.py`：单文件转 PDF **默认 docx2pdf**（可选保留 `convert_docx_to_pdf` LibreOffice）、`docxcompose` 合并 Word、`pypdf` 合并 PDF | **部分实现**（同步调用、无独立 Service 门面层） |
| 上下文菜单中的「导出 PDF / 合并」等 | 注册表驱动 | `document_actions/`（pdf_export、merge、folder_export、multi_file_convert）；**树与文件夹表**均可弹出（受 `applies_to` 限制） | **部分实现** |

---

## 5. 数据源与电子表格（Spreadsheet）

| 功能点 | py-tplx | FX | 状态 |
|--------|---------|-----|------|
| `SpreadsheetService`（pandas/openpyxl、隐藏列处理等） | `services/spreadsheet_service.py` | `fx/services/excel/`（`service.py` 门面 + `ooxml/header/hidden_columns/text/reader` 五个职责模块；VFS 字节路径，xlsx 展示为 `pd.read_excel` + `drop_hidden_excel_columns_*`） | **部分实现** |
| `SpreadsheetTab`（表预览、列配置、行勾选、触发生成） | `ui/tabs/spreadsheet_tab.py` | `fx/ui/tabs/spreadsheet_tab.py` 只做装配与预览编排，职责拆到 `spreadsheet_preview_load.py`（后台加载与作废规则）、`spreadsheet_columns.py`（可见列 / 自适应列宽 / 节点 extra 读写）、`spreadsheet_table_chrome.py`（行头勾选、全选按钮、列宽菜单）、`spreadsheet_batch_generation.py`、`spreadsheet_goal_seek.py`；公式格配合 `excel_workbook_editor.py`：展示用工作簿 XML 缓存合并进 DataFrame，编辑用 `DataFrameTableModel` 的公式网格；写回 openpyxl；可选 xlwings 全表重算；loguru `[excel]` 诊断 | **部分实现** |
| `ColumnConfigDialog` | `ui/dialogs/column_config_dialog.py` | `fx/ui/dialogs/column_config_dialog.py`，勾选结果由 `ui/tabs/spreadsheet_columns.py` 落盘与落地到表头 | **已实现** |
| `SpreadsheetLoadWorker` | `workers/spreadsheet_load_worker.py` | `fx/ui/workers/spreadsheet_preview_load_worker.py`：后台解析整表，大表先用 `preview_ready` 交出前若干行，Tab 用加载序号作废过期结果 | **已实现** |
| `DataImportDialog`（选表、预览 DataFrame） | `ui/dialogs/data_import_dialog.py` | `DataImportDialog`：Excel 整本 + `excel_visible_sheets`；非 Excel 原文件复制（非 tplx 式 Parquet） | **部分实现** |

---

## 6. 模板绑定与批量生成（Generation）

| 功能点 | py-tplx | FX | 状态 |
|--------|---------|-----|------|
| `TemplateEngineService` | `services/template_engine_service.py` | `fx/services/template_engine/`：`base.py` 格式无关协议与注册表；Word 侧 `service.py` 渲染编排 + `prepare.py` 模板 XML 预备缓存 + `subdocuments.py` 子文档嵌套 + `postprocess.py` 生成后清洗；Excel 侧 `excel/`（`cells.py` 表达式扫描 + `values.py` 类型还原 + `regions.py` 区域扩展 + `service.py` 渲染门面） | **部分实现** |
| Excel（xlsx）模板渲染 | py-tplx 无此项 | `fx/services/template_engine/excel/`：只改单元格值以保留图表/条件格式/批注/宏；区域扩展显式复制样式、行高、合并与公式；按目标格式还原数值/日期类型（不引入 `xltpl`） | **已实现** |
| Excel 公式约定 | — | 公式**只随行号平移**（`=C2*D2` → `=C3*D3`），不推断汇总范围。合计行请写成 `=SUM(E2:E100)` 这类留足余量的范围；行级增删按 Excel 自身语义调整范围，余量足够时始终覆盖全部明细行 | **约定** |
| `GenerationService`（任务创建、行范围、输出目录、取消） | `services/generation_service.py` | `fx/services/batch_docx/`（`service.py` 批量循环与结果记账 + `renderer.py` 行渲染 + `paths.py` 模板物化 + `context.py` 行上下文 + `output.py` 命名与落盘）+ `SpreadsheetTab` 勾选行（无任务表 DB） | **部分实现** |
| `GenerationWorker` | `workers/generation_worker.py` | `fx/ui/workers/batch_docx_generation_worker.py` | **部分实现** |
| `GenerationResultsTab`（任务列表、进度条、统计、日志详情） | `ui/tabs/generation_results_tab.py` | `GenerationTaskCenterTab` + `GenerationTaskCenter`（内存、无 DB）+ 状态栏 + 结束弹窗；无独立 `TaskListModel` | **部分实现** |
| `TaskListModel` | `ui/models/task_list_model.py` | 无 | **未实现** |
| `template_binding_repo` / `data_source_repo` / `generation_task_repo` | `models/*` | 无；列约定见 `fx/domain/template_generation.py` | **未实现** |

---

## 7. 设置与全局配置

| 功能点 | py-tplx | FX | 状态 |
|--------|---------|-----|------|
| `SettingsDialog`（冲突策略、自动打开输出、回收站、VFS 默认策略表单） | `ui/dialogs/settings_dialog.py` + `VfsDefaultPolicyForm` | 无 | **未实现** |
| `SettingsService` | `services/settings_service.py` | 无 | **未实现** |
| `global_config` | `services/global_config.py` | 仅项目级 `paths`/`constants` 等 | **部分** |

---

## 8. 其他模块与工程能力

| 功能点 | py-tplx | FX | 状态 |
|--------|---------|-----|------|
| `AppSignals` 集中信号总线 | `ui/signals.py` | `fx/ui/signals.py`：含 `generation_task_*`（任务中心）、`generation_*` 占位；`MainWindow` 统一连接 | **部分实现**（未覆盖 tplx 全部横切信号） |
| `FileIndexService` / `file_entry_repo`（与 VFS 条目关联的索引语义） | 有 | 仅 `VfsNodeRow` | **未实现**（若需「业务条目」层） |
| `docx_converter` 等专用转换 | `services/docx_converter.py` | 预览链路：`docx_html.py`（HTML 供 WebEngine）；**无** tplx 级完整排版/导出一体化转换链 | **部分实现** |
| `create_samples` | 示例数据 | 无 | **未实现** |
| `windows_storage` | 平台存储适配 | 无 | **未实现** |

---

## 9. 建议实现顺序（仅供「慢慢做」时参考）

优先级**不代表**必须全部完成；按产品目标取舍。

1. **体验与可发现性**：主工具栏（已有简化版）；欢迎页；`QSettings` 窗口与分割条；关于对话框（已实现）。  
2. **布局**：右侧属性面板（与树选中节点联动）、视图菜单中树/属性等面板显隐（刷新树 F5 与「视图」菜单入口已具备）。  
3. **文件夹 Tab**：名称筛选已实现；与 `ActionRegistry` 深度集成（专用文件上下文模型等）仍可加强。  
4. **后台任务**：本地导入已 **QThread + 状态栏** 且支持**关闭时协作取消**；工作空间 ZIP、逐字节 ETA 等仍可加强。  
5. **设置**：`SettingsDialog` + 冲突策略等（与 FX 重命名/导入逻辑对齐）。  
6. **数据与生成**（若 FX 走向 tplx 同款业务）：`SpreadsheetService` → `DataImportDialog` → `SpreadsheetTab` → 数据库表与 `GenerationService` / `GenerationResultsTab`。

---

## 10. 维护说明

- 每组对齐完成后，请在本表对应行将 **状态** 改为「已实现」或「部分实现」并补充 **FX 路径**。  
- `docs/requirements.md` 继续描述 **FX 自有需求**；本表专注 **与 tplx 的能力差分**。  
- **FX 已实现能力总清单**（验收用）：[`features.md`](./features.md)。

**最后阅读 tplx 源码位置**：以你本地 `py-tplx\src\py_tplx` 目录为准（本文基于该树内 60+ 个 `.py` 模块归纳，不逐函数列举）。
