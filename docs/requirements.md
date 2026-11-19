# FX 虚拟文件资源管理系统 — 需求功能点与实现状态

> 状态说明：**已实现** / **部分实现** / **未实现**（以当前代码仓库为准）。

## 1. 数据与运行环境

| 功能点 | 状态 | 说明 |
|--------|------|------|
| 默认数据目录为「启动时工作目录」下的 `.fx/` | **已实现** | [`src/fx/paths.py`](../src/fx/paths.py) 中 `get_app_data_dir()` → `Path.cwd().resolve() / ".fx"` |
| 全局工作空间注册表（SQLite） | **已实现** | `registry.db` 位于上述 `.fx` 目录 |
| 每工作空间独立 `catalog.db` + `data/` 树存储 | **已实现** | [`workspace_registry.py`](../src/fx/services/workspace_registry.py) |
| 软删除 / 回收站 | **未实现** | 当前为硬删除（DB + blob） |

## 2. 资源模型与树操作

| 功能点 | 状态 | 说明 |
|--------|------|------|
| 节点类型：文件夹、文件 | **已实现** | `NodeKind`，预留扩展名 |
| 虚拟根节点（稳定主键） | **已实现** | `root` 固定 id |
| 树 CRUD：新建文件夹/文件 | **已实现** | 上下文菜单 + [`virtual_fs.py`](../src/fx/services/virtual_fs.py) + [`builtin_actions.py`](../src/fx/ui/builtin_actions.py) |
| 重命名 | **已实现** | 树与文件夹表格上下文菜单；[`VirtualFsService.rename`](../src/fx/services/virtual_fs.py) |
| 删除子树 | **已实现** | `delete_subtree`，根禁止删除 |
| 复制 / 剪切 / 粘贴（逻辑剪贴板） | **未实现** | — |
| 移动层级（改父节点） | **已实现** | 树内拖拽；`VirtualFsService.move` |
| 同级自定义排序（`order_index`） | **部分实现** | `reorder_within_parent` 已实现；**树拖拽未接同级重排** |
| 多选后批量操作 | **部分实现** | 多选支持；批量能力有限 |
| 虚拟路径展示 | **未实现** | 未在 UI 显示路径栏 |
| 挂载点 / 虚拟节点类型 | **未实现** | — |
| 引用目录 | **已实现** | 按数据表某一列匹配源文件夹。引用目录建在工作空间顶层，默认名称「本次人员」。结构和文件名只读，检查与导出处理原文件。见 `reference_directory.py` |

## 3. 内容与存储（fsspec）

| 功能点 | 状态 | 说明 |
|--------|------|------|
| 文件字节存 `data/blobs/<uuid>`，元数据在 SQL | **已实现** | [`storage_spec.py`](../src/fx/domain/storage_spec.py)、[`storage/port.py`](../src/fx/storage/port.py) |
| 打开/保存字节流（fsspec file） | **已实现** | 文本 Tab UTF-8 读写 |
| 多后端（S3、memory 等） | **未实现** | 当前单工作空间本地根 |
| 大文件分块 / 进度 | **未实现** | — |

## 4. 元数据（SQLModel）

| 功能点 | 状态 | 说明 |
|--------|------|------|
| 节点表字段（含 `mime`、`size`、`extra` JSON） | **已实现** | [`tables.py`](../src/fx/persistence/tables.py) 中 `VfsNodeRow` |
| 按父节点列举子节点（有序） | **已实现** | `NodeRepository.list_children` |
| 搜索（名称/标签） | **未实现** | — |
| 移动子树事务 | **部分实现** | 单步操作为主 |

## 5. 工作空间

| 功能点 | 状态 | 说明 |
|--------|------|------|
| 新建 / 切换 / 删除工作空间 | **已实现** | 菜单「工作空间」 |
| 导出 / 导入工作空间备份（.zip） | **已实现** | 同 `workspace_registry.py` + 模态进度 |
| 从本地文件系统导入（复制，非引用） | **已实现** | `VirtualFsService.import_local_path`（支持 `cancel_check` → `ImportCancelled`）；UI 侧 **`LocalImportWorker`（QThread）**：**文件计数在子线程**；状态栏进度；**关闭主窗口时可取消导入**（限时等待线程）；大目录导入完成后子树节点超过阈值时 **`invalidate_and_reset`** 刷新树（见 `MainWindow._IMPORT_SUBTREE_INCREMENTAL_MAX`） |

## 6. UI（PySide6）

| 功能点 | 状态 | 说明 |
|--------|------|------|
| 主布局：菜单 + **工具栏** + 左树 + 右 Tab | **已实现** | [`main_window.py`](../src/fx/ui/main_window.py)；工具栏可隐藏 |
| 窗口几何与分割条 | **已实现** | `QSettings` 持久化（`main_window/geometry`、`splitter_state`） |
| 帮助 / 关于 | **已实现** | 版本读取 `importlib.metadata.version("fx")` |
| 目录树系统图标 + 可注册类型图标 | **已实现** | `QFileIconProvider` + [`file_icon_registry.py`](../src/fx/ui/file_icon_registry.py)；可 `register_extension` / `register_mime` |
| 文件夹表格：**名称筛选**、右键与树共享 `ActionRegistry` | **已实现** | [`folder_browse_tab.py`](../src/fx/ui/tabs/folder_browse_tab.py) |
| Excel：虚拟 sheet 子行、导入选 sheet、表格式 Tab、**公式展示/编辑/写回** | **已实现** | [`tree_model.py`](../src/fx/ui/tree_model.py)、[`excel_metadata.py`](../src/fx/services/excel_metadata.py)、[`spreadsheet_tab.py`](../src/fx/ui/tabs/spreadsheet_tab.py)、[`spreadsheet_preview_load.py`](../src/fx/ui/tabs/spreadsheet_preview_load.py)、[`spreadsheet_columns.py`](../src/fx/ui/tabs/spreadsheet_columns.py)、[`excel_workbook_editor.py`](../src/fx/services/excel_workbook_editor.py)、[`dataframe_table_model.py`](../src/fx/ui/models/dataframe_table_model.py)；公式展示依赖 xlsx 内缓存值，必要时 Excel 重算后保存；排查见 loguru 前缀 `[excel]` |
| 欢迎页、`AppSignals` | **已实现** | [`welcome_tab.py`](../src/fx/ui/welcome_tab.py)、[`signals.py`](../src/fx/ui/signals.py) |
| 文档：PDF/Word 预览、DOCX 转 PDF、合并 Word/PDF | **已实现** | 见 [`document_ops.py`](../src/fx/services/document_ops.py)、[`document_actions/`](../src/fx/ui/document_actions/) |
| Tab：关闭、未保存提示、单例打开同一文件 | **已实现** | `TextEditorTab` |
| 树与 Tab 联动（双击打开） | **已实现** | — |
| 外部变更自动刷新 | **未实现** | — |

## 7. 可扩展动作系统

| 功能点 | 状态 | 说明 |
|--------|------|------|
| `ActionProvider` + `ActionRegistry` | **已实现** | [`action_registry.py`](../src/fx/ui/action_registry.py) |
| 按优先级合并菜单 | **已实现** | `priority` 降序 |
| 按类型/MIME 注册动作示例 | **已实现** | `PythonFileActionProvider` 等 |

## 8. 非功能需求

| 功能点 | 状态 | 说明 |
|--------|------|------|
| 单用户桌面 | **已实现** | — |
| 崩溃恢复 / WAL | **未实现** | — |
| 虚拟库专有导入导出格式 | **未实现** | 当前 ZIP + 目录 |

## 9. 自动化测试（目录树核心）

运行：`uv sync --group dev` 后执行 `uv run pytest`。

| 测试模块 | 覆盖范围 |
|----------|----------|
| [`tests/test_virtual_fs_tree.py`](../tests/test_virtual_fs_tree.py) | 根节点、子节点列举与排序、新建文件夹/文件、重命名、删除子树与 blob、移动（含环与同名约束）、同级 `reorder_within_parent`、读写字节、本地导入文件/目录、**`ImportCancelled`/`cancel_check`**、`collect_descendant_ids` |
| [`tests/test_excel_workbook_editor.py`](../tests/test_excel_workbook_editor.py) | 可见列与公式网格、写回工作簿、`merge_data_only_cached_values_into_dataframe` 等 |
| [`tests/test_tree_model.py`](../tests/test_tree_model.py) | `QAbstractItemModel`：行数、index/parent、Display/Decoration、`mimeData`、放置移动、`canDropMimeData` 拒绝非法 MIME、`invalidate_and_reset`、`set_vfs` |
| [`tests/test_import_worker.py`](../tests/test_import_worker.py) | `count_import_files` 统计逻辑 |
| [`tests/test_generation_task_center.py`](../tests/test_generation_task_center.py) | `GenerationTaskCenter` 任务登记、进度、完成/失败与 `clear_finished` |
| [`tests/conftest.py`](../tests/conftest.py) | 隔离工作空间目录、Session/Engine 清理（避免 Windows 下 SQLite 锁定） |

---

## 10. 与 py-tplx 能力对照与功能总览

- **FX 已实现功能总清单（验收用）**：[features.md](./features.md)
- 与 `py_tplx` 工程梳理的「已对齐 / 待实现」：[tplx-parity.md](./tplx-parity.md)

---

## 维护说明

- 实现新功能或变更行为后，请同步更新 **[features.md](./features.md)** 与下表「状态」与「说明」。
- **扩展树图标**：使用 [`FileIconRegistry`](../src/fx/ui/file_icon_registry.py) 的 `register_extension` / `register_mime`；主窗口实例提供只读属性 `file_icon_registry`，可在界面创建后动态注册，树重绘时会生效。
