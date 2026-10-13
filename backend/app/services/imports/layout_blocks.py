"""MinerU 块与几何共用的阅读顺序和文本判定；坐标统一在显示空间，不重建原生 PDF 块。

旧 region-v1 的原生 PDF 块抽取、页眉页脚识别和公式字形聚合随旧定位执行退役而移除。
"""

from __future__ import annotations

import re

QUESTION_START = re.compile(r"^\s*(?:\d{1,3}\s*[.．、)）]|[【\[]?例\s*\d+|第\s*\d+\s*题|Example\s+\d+)", re.I)


def is_text(block: dict) -> bool:
    """判断块是否为含非空文本的纯文本块（非图片块）。"""
    return not block.get("image") and block.get("kind", "text") == "text" and bool(str(block.get("text") or "").strip())


def reading_order(blocks: list[dict], labels: dict[str, dict] | None = None) -> list[dict]:
    """明确的双栏按栏阅读；全宽结构标题分隔版面区。不修改来源块。"""
    labels = labels or {}
    pages: dict[int, list[dict]] = {}
    for block in blocks:
        pages.setdefault(block["page_no"], []).append(dict(block))
    ordered: list[dict] = []
    for page_no in sorted(pages):
        page = pages[page_no]
        separators = sorted({
            b["rect"][3] for b in page
            if labels.get(b["id"], {}).get("role") == "structure" and b["rect"][2] - b["rect"][0] > 600
        })
        zones: dict[int, list[dict]] = {}
        for block in page:
            zone = sum(block["rect"][1] > bottom for bottom in separators)
            zones.setdefault(zone, []).append(block)
        for zone, members in sorted(zones.items()):
            start_blocks = [
                b for b in members if labels.get(b["id"], {}).get("role") == "question_start"
                or (not labels and is_text(b) and QUESTION_START.match(b["text"]))
            ]
            intervals = sorted((b["rect"][0], b["rect"][2]) for b in start_blocks if b["rect"][2] - b["rect"][0] < 600)
            gaps: list[tuple[float, float]] = []
            if intervals:
                right = intervals[0][1]
                for left, end in intervals[1:]:
                    if left - right >= 30 and 250 <= (left + right) / 2 <= 750:
                        gaps.append((left - right, (left + right) / 2))
                    right = max(right, end)
            split = max(gaps)[1] if gaps else None
            for block in members:
                rect = block["rect"]
                column = 0 if split is None or rect[2] <= split else (1 if rect[0] >= split else -1)
                block["zone"] = zone
                block["column"] = column
                block["column_split"] = split
            ordered.extend(sorted(members, key=lambda b: (b["column"], b["rect"][1], b["rect"][0], b["id"])))
    for index, block in enumerate(ordered):
        block["reading_order"] = index
    return ordered
