# DWG/DXF 预览与编辑接入说明

fx 通过第三方 `cad_editor`（画布与命令系统）与 `cadcore`（Rust 编译的 DWG 读写扩展）
提供 DWG/DXF 的预览与编辑能力。本文记录接入契约、依赖约束与已知限制。

## 一、能力范围

| 能力 | 支持 |
|---|---|
| 打开 DWG / DXF | ✅ |
| 缩放、平移、点选、框选、拖拽 | ✅ |
| 绘图与修改命令（32 个，含 5 种标注） | ✅ 浮动命令面板 |
| 撤销 / 重做 | ✅ |
| 编辑后写回工作区（VFS 节点） | ✅ 保存时置脏标记清除，树图标刷新 |
| 图层查看 | ✅ 画布内图层面板（`cad_editor` 提供） |
| 文件树缩略图 | ❌ 未实现（当前仅按扩展名显示 CAD 图标） |

## 二、依赖约束（重要）

### 必须用 wheel，不能用源码目录

`pyproject.toml` 中：

```toml
[tool.uv.sources]
cadcore = { path = "thirdparty/cadcore-0.1.0-cp310-abi3-win_amd64.whl" }
cad-editor = { path = "thirdparty/cad_editor-0.1.0-py3-none-any.whl" }
```

两个 wheel 放在仓库 `thirdparty/`，原因：

1. **`cadcore` 不在 PyPI 上**，`cad_editor` 的元数据声明 `Requires-Dist: cadcore`，
   必须用 `[tool.uv.sources]` 重定向，否则依赖解析会失败。
2. **wheel 内嵌 86 个 SHX 工程字体，源码目录安装没有**。缺字体会让工程图文字静默
   退回系统字体（方块字 vs 单线工程字），这种退化极难发现。
   `fx.services.cad.diagnose()` 会显式检查字体数量，缺失时打 warning。

### 平台限制

`cadcore` 是编译产物，**只能装在构建它的平台**：当前为 Windows x86_64，
Python ≥ 3.10（abi3，一个 wheel 覆盖 3.10~3.14）。fx 要求 Python ≥ 3.13，满足。

### 新增依赖

`cad_editor` 仅依赖 `PySide6` / `cadcore` / `numpy`，后两者 fx 早已具备，
因此 **fx 没有引入任何额外的第三方依赖**。

## 三、代码结构

| 文件 | 职责 |
|---|---|
| `services/cad/service.py` | 能力诊断、后缀/MIME 声明、VFS→临时文件适配。**唯一**直接 import `cadcore` / `cad_editor` 的地方（worker 除外） |
| `ui/workers/cad_document_load_worker.py` | 后台落盘与解析（真实图纸约 0.66s，不能占主线程） |
| `ui/tabs/dwg_preview_tab.py` | 页签：加载、脏标记、写回 VFS、临时文件生命周期 |
| `ui/tabs/__init__.py` | `DwgPreviewTabProvider`，优先级 88（低于 PDF 100，高于表格 85） |

### 数据流

```
VFS 节点字节
  → CadDocumentLoader 写临时文件（后台线程）
  → cadcore.CadDocument.open（后台线程，释放主线程）
  → CadCanvas.set_document（主线程，会立刻算视图变换）
  → 用户编辑
  → document.save 到临时文件 → 读字节 → vfs.write_file_bytes
```

`cadcore` 只接受本地路径，这是必须落临时文件的原因。临时文件由 `CadDocumentLoader`
统一登记，页签 `cleanup()` 时删除。

### 能力缺失时的降级

`build_default_special_tab_registry()` 中：

```python
if cad_available():
    reg.register(DwgPreviewTabProvider())
```

`cadcore` 缺失时**不注册** Provider，双击 `.dwg` 回落系统默认程序，
而不是打开一个空白页签。

## 四、已知限制

### 图纸自带的第三方字体可能缺失

真实图纸常引用绘图员本机字体（例如 `AAA.SHX`），这类字体不在 AutoCAD 标准字体集里，
也不在随包的 86 个字体里。此时该文字会**退回替代字形**，几何与布局正确，字形可能不同。

这是 CAD 领域的普遍现象（图纸依赖绘图环境），不是本项目的分发缺陷。
若用户需要完全一致的字形，把对应 `.shx` 放到 `CAD_SHX_PATH` 指向的目录即可：

```powershell
# 用户自定义字体目录优先于随包字体
$env:CAD_SHX_PATH = "D:\我的CAD字体"
```

### 其他

- 渲染在 offscreen（无显示）平台上命令面板文字会显示为方块——该平台无可用字体族，
  真实桌面环境正常。
- `.dwg` 写回尚未在真实 AutoCAD 中打开验证（上游项目已知限制）。
- DWG 版本支持范围取决于 `acadrust`，当前实测 AC1024 正常。

## 五、测试

| 文件 | 覆盖 |
|---|---|
| `tests/test_cad_service.py` | 能力诊断、字体数量、VFS→临时文件、真实 DWG 打开 |
| `tests/test_dwg_preview_tab.py` | Provider 匹配、优先级、加载、脏标记、写回、关闭提示、资源清理 |

真实图纸用例依赖 `F:\ai20260401\cad-editor\artifacts\n63_roundtrip.dwg`，
缺失时自动 skip，不影响 CI。

> **测试注意**：等待后台加载必须用 `QEventLoop`/`processEvents` 让出主线程。
> 若用 `time.sleep` 或 `thread.msleep`，worker 的 `finished_ok` 信号永远投递不到，
> 测试会一直卡住。
