"""把 OCR 文本框整理成阅读顺序，并拼回被拆开的标签。

证件排版有两类情况，按「整行字符串」取标签都会漏：

- 字间距很大，「姓」「名：张三」被检测成两个框；
- 同一行左右两列，值在标签右侧（或略高一点），不在下一行。

这里先按纵坐标聚成行，再只合并「还没写完的标签」。值框保持独立，
交给字段抽取到右侧去取。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

from fx_certscan.types import OcrLine, Rect

__all__ = ["ArrangedText", "arrange_lines"]

_OCR_LABEL_REPLACEMENTS: dict[str, str] = {
    "佳址": "住址",
    "佳址:": "住址:",
    "佳址：": "住址：",
}
"""整行就是这些词时才替换。住址常被识别成「佳址」，不能改句子中间的字。"""


@dataclass(frozen=True, slots=True)
class ArrangedText:
    """阅读顺序下的文本框，以及每个框属于哪一行。"""

    lines: tuple[OcrLine, ...]
    row_ids: tuple[int, ...]

    def mates_to_the_right(self, line: OcrLine) -> tuple[OcrLine, ...]:
        """同一行里位于该框右侧的其他框，从左到右。

        编号和号码常有重叠：号码框的左缘落在「号」字里面，但整体还在标签右边。
        这种框也算右侧的值。
        """
        index = self._index_of(line)
        if index < 0:
            return ()
        row = self.row_ids[index]
        anchor = self.lines[index]
        limit = anchor.rect.right - 8.0
        mates = [
            other
            for other, row_id in zip(self.lines, self.row_ids, strict=True)
            if row_id == row
            and other is not anchor
            and other.rect.center_x > anchor.rect.center_x
            and (other.rect.left >= limit or other.rect.right > anchor.rect.right + 8.0)
        ]
        return tuple(sorted(mates, key=lambda item: item.rect.left))

    def _index_of(self, line: OcrLine) -> int:
        for index, item in enumerate(self.lines):
            if item is line:
                return index
        return -1


def arrange_lines(lines: Sequence[OcrLine], labels: Sequence[str]) -> ArrangedText:
    """
    整理 OCR 框。

    Args:
        lines: 已经做过文本归一化的框。
        labels: 已注册标签（含同义词），用于判断两个框是不是同一个标签的前后半段。
    """
    prepared = [_repair_label_line(line) for line in lines if line.text.strip()]
    rows = _cluster_rows(prepared)
    merged_lines: list[OcrLine] = []
    row_ids: list[int] = []
    for row_index, row in enumerate(rows):
        for line in _merge_split_labels(row, labels):
            merged_lines.append(line)
            row_ids.append(row_index)
    return ArrangedText(lines=tuple(merged_lines), row_ids=tuple(row_ids))


def _repair_label_line(line: OcrLine) -> OcrLine:
    """把整行标签的常见错字改回来。"""
    squashed = "".join(line.text.split())
    replacement = _OCR_LABEL_REPLACEMENTS.get(squashed)
    if replacement is None or replacement == line.text:
        return line
    return OcrLine(text=replacement, score=line.score, rect=line.rect)


def _cluster_rows(lines: Sequence[OcrLine]) -> list[list[OcrLine]]:
    """按垂直中心聚成行。阈值跟着字高走，避免把表格上下两行粘在一起。"""
    rows: list[list[OcrLine]] = []
    centers: list[float] = []
    for line in sorted(lines, key=lambda item: (item.rect.center_y, item.rect.left)):
        height = max(line.rect.height, 16.0)
        placed = False
        for index, center in enumerate(centers):
            if abs(line.rect.center_y - center) <= height * 0.6:
                rows[index].append(line)
                centers[index] = sum(item.rect.center_y for item in rows[index]) / len(rows[index])
                placed = True
                break
        if not placed:
            rows.append([line])
            centers.append(line.rect.center_y)
    for row in rows:
        row.sort(key=lambda item: item.rect.left)
    return rows


def _merge_split_labels(row: Sequence[OcrLine], labels: Sequence[str]) -> list[OcrLine]:
    """同一行内，把「姓」+「名：张三」这种被拆开的标签合回去。"""
    if not row:
        return []
    merged: list[OcrLine] = [row[0]]
    for line in row[1:]:
        previous = merged[-1]
        gap = line.rect.left - previous.rect.right
        height = max(previous.rect.height, line.rect.height, 12.0)
        # 后半段常压在前半段上几个像素，仍是同一个标签；整框错位才放弃。
        if gap < -height or gap > height * 4.0:
            merged.append(line)
            continue
        combined = _merge_label_text(previous.text, line.text, labels)
        if combined is None:
            merged.append(line)
            continue
        merged[-1] = OcrLine(
            text=combined,
            score=min(previous.score, line.score),
            rect=_union_rect(previous.rect, line.rect),
        )
    return merged


def _merge_label_text(left: str, right: str, labels: Sequence[str]) -> str | None:
    """
    右侧文本若把左侧未写完的标签补全，返回合并后的原文。

    「企业名」+「名称：某某」会去掉重叠的「名」，得到「企业名称：某某」。
    左侧已经是完整标签时不合并，避免把右侧的值吞进标签。
    """
    left_head = _label_head(_squash(left))
    if not _is_open_prefix(left_head, labels):
        return None
    right_squash = _squash(right)
    overlap = _overlap_size(left_head, right_squash)
    added = right_squash[overlap:]
    combined_head = _label_head(left_head + added)
    if not _extends_label(left_head, combined_head, labels):
        return None
    return left + _drop_chars(right, overlap)


def _is_open_prefix(head: str, labels: Sequence[str]) -> bool:
    """``head`` 是某个标签的真前缀，说明这个标签还没写完。"""
    return any(label.startswith(head) and len(label) > len(head) for label in labels if head)


def _extends_label(left_head: str, combined_head: str, labels: Sequence[str]) -> bool:
    """合并结果仍沿着「以 left_head 开头的那个标签」在增长。"""
    if len(combined_head) <= len(left_head):
        return False
    for label in labels:
        if not label.startswith(left_head) or len(label) <= len(left_head):
            continue
        if label.startswith(combined_head) or combined_head.startswith(label):
            return True
    return False


def _overlap_size(left: str, right: str) -> int:
    """右侧开头与左侧结尾重合的字数，例如「企业名」与「名称」重合「名」。"""
    limit = min(len(left), len(right))
    for size in range(limit, 0, -1):
        if left.endswith(right[:size]):
            return size
    return 0


def _drop_chars(text: str, count: int) -> str:
    """丢掉原文开头的 ``count`` 个非空白字符，空格保留在剩余部分之前的不留。"""
    if count <= 0:
        return text
    seen = 0
    for index, char in enumerate(text):
        if char.isspace():
            continue
        seen += 1
        if seen >= count:
            return text[index + 1 :]
    return ""


def _squash(text: str) -> str:
    return "".join(char for char in text if not char.isspace())


def _label_head(text: str) -> str:
    """冒号之前的部分。没有冒号时整段都算标签头。"""
    for separator in (":", "："):
        if separator in text:
            return text.split(separator, 1)[0]
    return text


def _union_rect(left: Rect, right: Rect) -> Rect:
    return Rect(
        min(left.left, right.left),
        min(left.top, right.top),
        max(left.right, right.right),
        max(left.bottom, right.bottom),
    )
