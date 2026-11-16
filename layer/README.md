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

默认识别使用 RapidOCR（PP-OCRv6 medium）。首次识别会下载模型。
设置 `LAYER_OCR_BACKEND=paddle` 可改用 PaddleOCR-json 1.4.1；RapidOCR 失败时也会退回它。

PaddleOCR-json 需本机提供 `PaddleOCR-json.exe`，或通过环境变量指定：

- `LAYER_PADDLEOCR_EXE`
- `FX_LAYER_PADDLEOCR_EXE`
