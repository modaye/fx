"""生成证件有效期扫描的人工测试样本图。

生成的图片用于手动验证 fx 的「检查证件有效期…」功能，覆盖需求文档中的各类场景。
输出到项目根下的 ``_certscan_samples/``，便于导入工作区试用。
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

OUT_DIR = Path(__file__).resolve().parent / "_certscan_samples"

# 统一画布尺寸，模拟真实证件的横向比例
CANVAS = (1000, 700)
MARGIN_X = 90
TITLE_Y = 50
BODY_START_Y = 170
LINE_GAP = 62


def _font(size: int, *, bold: bool = False) -> ImageFont.FreeTypeFont:
    """优先用微软雅黑，缺失时退回系统默认字体。"""
    candidates = (
        r"C:\Windows\Fonts\msyhbd.ttc" if bold else r"C:\Windows\Fonts\msyh.ttc",
        r"C:\Windows\Fonts\simhei.ttf",
        r"C:\Windows\Fonts\simsun.ttc",
    )
    for path in candidates:
        if Path(path).is_file():
            return ImageFont.truetype(path, size)
    return ImageFont.load_default()


def _draw_cert(title: str, body: list[str], *, seal: str = "") -> Image.Image:
    """画一张模拟证件：标题居中，正文左对齐，可选的红色印章。"""
    img = Image.new("RGB", CANVAS, "white")
    draw = ImageDraw.Draw(img)

    # 外框，让图片更像证件
    draw.rectangle([30, 30, CANVAS[0] - 30, CANVAS[1] - 30], outline="#B0B0B0", width=3)

    title_font = _font(40, bold=True)
    title_w = draw.textlength(title, font=title_font)
    draw.text(((CANVAS[0] - title_w) / 2, TITLE_Y), title, fill="#1A1A1A", font=title_font)

    body_font = _font(28)
    y = BODY_START_Y
    for line in body:
        draw.text((MARGIN_X, y), line, fill="#333333", font=body_font)
        y += LINE_GAP

    if seal:
        _draw_seal(draw, seal)
    return img


def _draw_seal(draw: ImageDraw.ImageDraw, text: str) -> None:
    """画一个红色圆形印章，增加真实感（也是 OCR 的干扰项）。"""
    cx, cy, radius = CANVAS[0] - 220, CANVAS[1] - 190, 105
    draw.ellipse(
        [cx - radius, cy - radius, cx + radius, cy + radius],
        outline="#C62828",
        width=5,
    )
    font = _font(20, bold=True)
    text_w = draw.textlength(text, font=font)
    draw.text((cx - text_w / 2, cy - 12), text, fill="#C62828", font=font)


def _save(img: Image.Image, name: str) -> Path:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    path = OUT_DIR / name
    img.save(path)
    return path


# --------------------------------------------------------------------------- #
# 各场景样本
# --------------------------------------------------------------------------- #


def sample_explicit_expired() -> Path:
    """场景①：有「有效期」字样，已过期。"""
    return _save(
        _draw_cert(
            "安全生产管理资格证书",
            [
                "证书编号：AQ2024051233",
                "持证人：李国强",
                "发证日期：2019年05月18日",
                "有效期至：2024年12月31日",
                "发证机关：某某省应急管理厅",
            ],
            seal="应急管理厅",
        ),
        "01_有有效期_已过期.png",
    )


def sample_explicit_valid() -> Path:
    """场景①：有「有效期」字样，仍在有效期内。"""
    return _save(
        _draw_cert(
            "安全生产管理资格证书",
            [
                "证书编号：AQ2024099887",
                "持证人：王秀兰",
                "发证日期：2023年06月12日",
                "有效期至：2029年12月31日",
                "发证机关：某某省应急管理厅",
            ],
            seal="应急管理厅",
        ),
        "02_有有效期_有效.png",
    )


def sample_expiring_soon() -> Path:
    """场景①：剩余天数在提醒阈值内（相对 2026-11-07 约 24 天）。"""
    return _save(
        _draw_cert(
            "特种作业操作证",
            [
                "证号：TZ2023110045",
                "持证人：张建华",
                "初领日期：2018年09月20日",
                "有效期至：2026年12月01日",
                "作业类别：低压电工作业",
            ],
            seal="安全监督管理局",
        ),
        "03_即将过期_24天.png",
    )


def sample_engineer_permanent() -> Path:
    """场景②：无有效期字样，含「工程师」→ 规则判永久有效。"""
    return _save(
        _draw_cert(
            "专业技术职务任职资格证书",
            [
                "证书编号：ZJ2018043321",
                "姓名：陈志明",
                "专业：机电工程",
                "资格名称：高级工程师",
                "授予日期：2018年03月15日",
                "评审机关：某某省人力资源和社会保障厅",
            ],
            seal="人社厅",
        ),
        "04_工程师_应为永久有效.png",
    )


def sample_quality_inspector() -> Path:
    """场景③：含「质量检查员」，发证日 + 5 年 → 过期。"""
    return _save(
        _draw_cert(
            "建设工程质量检查员证书",
            [
                "证书编号：ZL2020051876",
                "姓名：刘海涛",
                "岗位：质量检查员",
                "发证日期：2020年05月01日",
                "发证单位：某某省建设教育协会",
            ],
            seal="建设教育协会",
        ),
        "05_质量检查员_发证日加5年.png",
    )


def sample_pension_insurance() -> Path:
    """场景④：含「基本养老保险」，纸面日期很远但按规则算今天 + 90 天。"""
    return _save(
        _draw_cert(
            "基本养老保险参保缴费证明",
            [
                "证明编号：YL2026010889",
                "姓名：赵敏",
                "参保状态：正常参保",
                "开具日期：2026年01月01日",
                "有效期至：2029年12月31日",
                "经办机构：某某市社会保险事业管理中心",
            ],
            seal="社保中心",
        ),
        "06_养老保险_按今天加90天.png",
    )


def sample_long_term() -> Path:
    """文中写「长期有效」，无需规则也应判永久。"""
    return _save(
        _draw_cert(
            "营业执照",
            [
                "统一社会信用代码：91330000MA2XXXXXXX",
                "名称：某某科技有限公司",
                "类型：有限责任公司",
                "成立日期：2015年08月20日",
                "营业期限：2015年08月20日至长期",
                "登记机关：某某市市场监督管理局",
            ],
            seal="市场监督管理局",
        ),
        "07_营业执照_长期有效.png",
    )


def sample_range_dates() -> Path:
    """「日期A 至 日期B」区间写法：应取右端为到期日。"""
    return _save(
        _draw_cert(
            "社会团体法人登记证书",
            [
                "登记证号：SH2020-0125",
                "社团名称：某某行业协会",
                "业务范围：行业自律、技术交流",
                "有效期限：2020年01月01日至2025年12月31日",
                "业务主管单位：某某市民政局",
            ],
            seal="民政局",
        ),
        "08_区间写法_取右端.png",
    )


def sample_no_date() -> Path:
    """无任何日期：应判「未识别」，便于验证异常路径。"""
    return _save(
        _draw_cert(
            "培训合格证明",
            [
                "证明编号：PX20240110",
                "姓名：孙立",
                "培训项目：安全生产知识",
                "培训机构：某某职业培训学校",
                "备注：本证明仅作培训记录",
            ],
            seal="职业培训学校",
        ),
        "09_无日期_应判未识别.png",
    )


def sample_split_run_date() -> Path:
    """日期被拆成多个文字块（模拟 OCR 分行），验证坐标打分。"""
    img = _draw_cert(
        "职业健康检查报告",
        [
            "报告编号：JK2023110233",
            "受检人：周文斌",
            "检查日期",
            "2023年11月08日",
            "有效期至",
            "2026年10月31日",
        ],
        seal="职业病防治院",
    )
    return _save(img, "10_日期分行_坐标打分.png")


def sample_noisy_low_quality() -> Path:
    """低质量图：缩小 + 加噪点，验证识别鲁棒性（可能判未识别）。"""
    from PIL import ImageFilter

    base = _draw_cert(
        "健康证",
        [
            "证件编号：JK2025070123",
            "姓名：吴小燕",
            "体检日期：2025年08月12日",
            "有效期至：2026年08月11日",
            "发证机构：某某市疾病预防控制中心",
        ],
        seal="疾控中心",
    )
    small = base.resize((520, 364), Image.Resampling.BILINEAR)
    noisy = small.filter(ImageFilter.GaussianBlur(radius=1.1))
    return _save(noisy, "11_低质量_模糊小图.png")


SAMPLES = (
    sample_explicit_expired,
    sample_explicit_valid,
    sample_expiring_soon,
    sample_engineer_permanent,
    sample_quality_inspector,
    sample_pension_insurance,
    sample_long_term,
    sample_range_dates,
    sample_no_date,
    sample_split_run_date,
    sample_noisy_low_quality,
)


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    print(f"输出目录: {OUT_DIR}\n")
    for builder in SAMPLES:
        path = builder()
        print(f"  {path.name:34s} {path.stat().st_size:>8,} bytes")
    print(f"\n共生成 {len(SAMPLES)} 张样本图。")


if __name__ == "__main__":
    main()
