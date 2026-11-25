# layer

Word / Excel → 双层 PDF（OCR 文字层 + 图像层）。

作为 fx workspace 成员使用：宿主负责 UI / 授权；本包只提供转换核心。

## 支持格式

| 类型 | 扩展名 |
|------|--------|
| Word | `.docx`、`.docm` |
| Excel | `.xlsx`、`.xls`、`.xlsm` |

## 公开 API

```python
from layer import main, run_task, begin_batch, end_batch, OfficeSession

# 单文件（可指定输出路径）
run_task(r"C:\docs\a.docx", dpi=300, output_path=r"C:\out\a.pdf")

# 批处理：整批复用 Word/Excel COM 实例
begin_batch()
try:
    for path in files:
        run_task(path, dpi=300)
finally:
    end_batch()
```

## OCR 资源

使用 `oar-ocr-json` 常驻子进程（PP-OCRv6 **small**）。可通过 `LAYER_OAROCR_SIZE=tiny|small|medium`
切换三款模型；FX 全局设置「OCR 模型设置」也会写入同一偏好。

可执行文件由 `layer/oar-ocr-json` 构建（`cargo build --release`）。
编译结果在仓库 `build/oar-ocr-json/`，不留在 `layer` 里。
发给同事时用 `uv run --with nox nox -s share`，它会把 exe 同步到 `runtime/oar-ocr-json/` 并打源码包。

也可以通过环境变量指定：

- `LAYER_OAROCR_EXE`
- `FX_LAYER_OAROCR_EXE`
