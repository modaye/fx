# fx-certscan

证件图片有效期识别：OCR 抽取日期 + 可配置规则判定「已过期 / 即将过期 / 有效 / 永久有效」。

作为 fx workspace 成员使用：宿主负责界面、后台任务与配置存储；本包只提供核心能力，
不依赖任何 GUI 库。

## 能力

| 模块 | 职责 |
|------|------|
| `fx_certscan.ocr` | 把 PaddleOCR 输出转成带坐标的 `OcrLine`（引擎由宿主注入） |
| `fx_certscan.dates` | 从文本中抽取所有日期并打分，选出最可能代表「到期日」的候选 |
| `fx_certscan.rules` | 规则模型（匹配条件 + 失效日策略）、求值与 JSON 存取 |
| `fx_certscan.scanner` | 目录递归扫描、跳过规则、进度回调与取消 |
| `fx_certscan.report` | 带状态配色的 Excel 报告 |

## 规则策略

一条规则的语义是「**命中条件 → 用某策略算出失效日**」：

| 策略 | 用途 | 场景 |
|------|------|------|
| `EXTRACT_DATE` | 直接取证件上的有效期（默认） | 有「有效期至」字样的常见证件 |
| `PERMANENT` | 永久有效，短路跳过判定 | 出现「工程师」等字样即长期有效 |
| `OFFSET_FROM_ISSUE` | 签发日 + 偏移（年/天） | 「质量检查员」证书有效期为 5 年 |
| `OFFSET_FROM_TODAY` | 今天 + 偏移，忽略纸面日期 | 社保证明要求近 3 个月内开具 |

求值顺序严格按上表语义执行：`PERMANENT` 命中即短路，`OFFSET_FROM_TODAY` 会覆盖纸面日期。

## 快速开始

```python
from pathlib import Path

from fx_certscan import ScanOptions, default_rules, scan_folder
from fx_certscan.report import default_report_path, write_report


def fake_ocr(image_bytes: bytes) -> list[dict]:
    """替换为真实 OCR。PaddleOCR-json 的结果即可直接用。"""
    return []


folder = Path(r"D:\证件照片")
summary = scan_folder(folder, fake_ocr, default_rules(), ScanOptions(recursive=True))
write_report(summary, default_report_path(folder))

for result in summary.results:
    print(result.filename, result.status.value, result.expires_text)
```

真实使用时把 `fake_ocr` 换成项目里的 PaddleOCR 调用：

```python
from layer.ocr.engine import ocr_image

def paddle_ocr(image_bytes: bytes) -> list[dict]:
    return ocr_image(image_bytes)
```

## 跳过目录

默认跳过隐藏目录与 `.fx-cache`、`.git`、`__pycache__`。
回收站等业务目录由宿主通过 `ScanOptions.skip_dir_paths` 追加。

## 状态

| 状态 | 含义 |
|------|------|
| `已过期` | 到期日早于今天 |
| `即将过期` | 剩余天数 ≤ 提醒阈值（各规则可单独设置） |
| `有效` | 剩余天数大于阈值 |
| `永久有效` | 命中 `PERMANENT` 规则或文中出现「长期/永久」 |
| `未识别` | 没找到可用日期 |
| `识别失败` | OCR 或读文件抛错 |
