"""PDF 内容块：保留图形、统一显示坐标，不把截断的输入当成完整试卷。"""

from __future__ import annotations

import re

import pymupdf

from app.services.imports.limits import MAX_LAYOUT_BLOCKS, MAX_PDF_PAGES
from app.services.imports.stages.prepare_pdf import ImportStageError

MAX_PAGES = MAX_PDF_PAGES
QUESTION_START = re.compile(r"^\s*(?:\d{1,3}\s*[.．、)）]|[【\[]?例\s*\d+|第\s*\d+\s*题|Example\s+\d+)", re.I)
FOOTER = re.compile(r"第\s*\d+\s*页|共\s*\d+\s*页|^\s*[-–]?\s*\d+\s*[-–]?\s*$|about:blank")


def is_text(block: dict) -> bool:
    """判断块是否为含非空文本的纯文本块（非图片块）。"""
    return not block.get("image") and block.get("kind", "text") == "text" and bool(str(block.get("text") or "").strip())


def normalized_rect(page: pymupdf.Page, box) -> list[float]:
    # get_text/get_drawings/get_image_info 返回未旋转、相对可见 CropBox 的坐标。
    # rotation_matrix 同时处理旋转后的平移；不能再手工减一次 cropbox 原点。
    """把页面坐标按旋转后的显示范围换算成 0-1000 的归一化矩形。"""
    displayed = pymupdf.Rect(box) * page.rotation_matrix
    bounds = page.rect
    return [
        round(max(0.0, (displayed.x0 - bounds.x0) / bounds.width * 1000), 2),
        round(max(0.0, (displayed.y0 - bounds.y0) / bounds.height * 1000), 2),
        round(min(1000.0, (displayed.x1 - bounds.x0) / bounds.width * 1000), 2),
        round(min(1000.0, (displayed.y1 - bounds.y0) / bounds.height * 1000), 2),
    ]


def _too_large(message: str) -> ImportStageError:
    return ImportStageError("REGION_LAYOUT_TOO_LARGE", message, retryable=False)


def extract_blocks(
    pdf_bytes: bytes, *, max_blocks: int = MAX_LAYOUT_BLOCKS, max_page_elements: int = 120,
    page_states: list[dict] | None = None,
) -> list[dict]:
    """解析 PDF 各页文本与图形块，生成千分制归一化坐标并按阅读顺序返回。"""
    blocks: list[dict] = []
    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as document:
        if not 1 <= document.page_count <= MAX_PAGES:
            raise _too_large(f"PDF 页数超出可校对范围（最多 {MAX_PAGES} 页）")
        for page_no, page in enumerate(document, 1):
            page_blocks: list[dict] = []
            # 不提取嵌入图片字节；图片边界由 get_image_info 单独取得，避免重复与大内存。
            text = page.get_text("dict", flags=pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES)
            for index, source in enumerate(text["blocks"], 1):
                if source.get("type") != 0:
                    continue
                lines = [
                    {"text": "".join(span["text"] for span in line["spans"]).strip(), "bbox": line["bbox"]}
                    for line in source.get("lines", [])
                ]
                lines = [line for line in lines if line["text"]]
                if not lines:
                    continue
                # 大块中有多个起点时按真实行边界拆分；绝不均分矩形猜行高。
                starts = [i for i, line in enumerate(lines) if QUESTION_START.match(line["text"])]
                cuts = sorted({0, *starts, len(lines)}) if len(starts) > 1 or (starts and starts[0] > 0) else [0, len(lines)]
                for part, (start, end) in enumerate(zip(cuts, cuts[1:]), 1):
                    selected = lines[start:end]
                    box = pymupdf.Rect(selected[0]["bbox"])
                    for line in selected[1:]:
                        box |= pymupdf.Rect(line["bbox"])
                    rect = normalized_rect(page, box)
                    if rect[0] >= rect[2] or rect[1] >= rect[3]:
                        continue
                    page_blocks.append({
                        "id": f"p{page_no}b{index}" + (f"s{part}" if len(cuts) > 2 else ""),
                        "page_no": page_no, "rect": rect, "kind": "text", "image": False,
                        "text": " ".join(line["text"] for line in selected),
                    })

            images = page.get_image_info()
            drawings = page.get_drawings()
            excluded: list[dict] = []
            elements: list[dict] = []
            for kind, sources in (("image", images), ("vector", drawings)):
                seen: set[tuple] = set()
                for index, source in enumerate(sources, 1):
                    raw = source.get("bbox") if kind == "image" else source.get("rect")
                    if raw is None:
                        continue
                    box = pymupdf.Rect(raw)
                    if kind == "vector":
                        half_stroke = max(float(source.get("width") or 0) / 2, 0.2)
                        box = pymupdf.Rect(box.x0 - half_stroke, box.y0 - half_stroke, box.x1 + half_stroke, box.y1 + half_stroke)
                    rect = normalized_rect(page, box)
                    if rect[0] >= rect[2] or rect[1] >= rect[3]:
                        continue
                    key = tuple(rect)
                    if key in seen:
                        continue
                    seen.add(key)
                    element = {
                        "id": f"p{page_no}{'e' if kind == 'image' else 'g'}{index}",
                        "page_no": page_no, "rect": rect, "text": "", "image": True,
                        "kind": "answer_line" if kind == "vector" and rect[2] - rect[0] >= 40 and rect[3] - rect[1] <= 6 else kind,
                    }
                    # 仅排除明确的整页背景；页边图形仍交给标签判定，不只因靠边就删。
                    if rect[2] - rect[0] > 900 and rect[3] - rect[1] > 500:
                        excluded.append({**element, "reason": "page_background"})
                    else:
                        elements.append(element)
            raw_element_count = len(elements)
            elements = _bundle_elements(page_blocks, elements, page.rect.width, page.rect.height)
            if len(elements) > max_page_elements:
                raise _too_large(f"第 {page_no} 页图形超过 {max_page_elements} 个，未截断定位")
            page_blocks.extend(elements)
            if len(blocks) + len(page_blocks) > max_blocks:
                raise _too_large(f"PDF 内容块超过 {max_blocks} 个，未截断定位")
            if page_states is not None:
                page_states.append({
                    "page_no": page_no, "width": page.rect.width, "height": page.rect.height,
                    "rotation": page.rotation, "cropbox": list(page.cropbox),
                    "text_layer": "has_text" if any(is_text(b) for b in page_blocks) else ("no_text" if images or drawings else "blank"),
                    "excluded_elements": excluded,
                    "raw_element_count": raw_element_count,
                    "element_block_count": len(elements),
                })
            blocks.extend(page_blocks)
    return reading_order(blocks)


def edge_block_ids(blocks: list[dict]) -> set[str]:
    """返回跨页重复出现的页眉页脚类文本块 ID，供后续剔除。"""
    groups: dict[tuple, list[dict]] = {}
    for block in blocks:
        if not is_text(block):
            continue
        rect = block["rect"]
        if rect[1] >= 60 and rect[3] <= 940:
            continue
        # 页边真实题号不能仅因每页结构相似就被排除。
        if QUESTION_START.match(block["text"]):
            continue
        masked = re.sub(r"\d+", "#", " ".join(block["text"].split()))
        groups.setdefault((round(rect[1] / 5), round(rect[3] / 5), masked), []).append(block)
    return {
        b["id"] for group in groups.values() if len({b["page_no"] for b in group}) > 1 for b in group
    }


def is_footer(block: dict) -> bool:
    """判断文本块是否位于页面上下边缘并匹配页脚文本模式。"""
    rect = block["rect"]
    return is_text(block) and (rect[1] < 60 or rect[3] > 900) and bool(FOOTER.search(block["text"]))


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


def _outer(rects: list[list[float]]) -> list[float]:
    return [min(r[0] for r in rects), min(r[1] for r in rects), max(r[2] for r in rects), max(r[3] for r in rects)]


def _bundle_elements(texts: list[dict], elements: list[dict], width: float, height: float) -> list[dict]:
    """聚合公式字形路径；保留每个子元素，不以小尺寸为由丢掉内容。"""
    if len(elements) > 4000:
        raise _too_large("单页矢量子元素超过安全上限，未截断定位")
    originals = [(text, list(text["rect"])) for text in texts]
    remaining: list[dict] = []
    for element in elements:
        rect = element["rect"]
        owners = [
            text for text, box in originals
            if element["kind"] != "image" and box[0] <= rect[0] + 1 and box[1] <= rect[1] + 1
            and box[2] >= rect[2] - 1 and box[3] >= rect[3] - 1
        ]
        if len(owners) == 1:
            owner = owners[0]
            owner.setdefault("source_elements", []).append({"id": element["id"], "rect": rect})
            owner["rect"] = _outer([owner["rect"], rect])
        else:
            remaining.append(element)
    # 只连接原子元素本来就相邻的边，不能用已经扩大的矩形反复吞并。
    parent = list(range(len(remaining)))
    bounds = [list(e["rect"]) for e in remaining]
    anchors = [box for text, box in originals if QUESTION_START.match(text["text"])]
    dx, dy = 2000 / width, 2000 / height  # 显示空间约 2pt 的局部连通容差。

    def root(index):
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    for i, left in enumerate(remaining):
        if left["kind"] == "image":
            continue
        a = left["rect"]
        for j in range(i + 1, len(remaining)):
            right = remaining[j]
            if right["kind"] == "image":
                continue
            b = right["rect"]
            if a[2] + dx < b[0] or b[2] + dx < a[0] or a[3] + dy < b[1] or b[3] + dy < a[1]:
                continue
            ra, rb = root(i), root(j)
            if ra == rb:
                continue
            merged = _outer([bounds[ra], bounds[rb]])
            # 不允许聚合的外沿穿过题目起点；原本跨界的单个元素留给标签/校对。
            if any(merged[1] < anchor[1] < merged[3] and min(merged[2], anchor[2]) > max(merged[0], anchor[0]) for anchor in anchors):
                continue
            parent[rb] = ra
            bounds[ra] = merged
    groups: dict[int, list[dict]] = {}
    for i, element in enumerate(remaining):
        groups.setdefault(root(i), []).append(element)
    result = []
    for members in groups.values():
        result.append({
            **members[0], "rect": _outer([e["rect"] for e in members]),
            "source_elements": [{"id": e["id"], "rect": e["rect"]} for e in members],
        })
    return result
