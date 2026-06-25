"""把切题候选结果绑定到 MinerU OCR 块。

绑定分由文本相似度、词元重合度、阅读顺序接近度和页位置先验加权得到：
binding_score = 0.40 * 文本相似度 + 0.25 * 词元重合度 + 0.20 * 阅读顺序接近度 + 0.15 * 页位置先验。

全局绑定阈值:
0.85 及以上为成功，0.60 到 0.85 为低置信度，低于 0.60 为失败。

如果候选题来自按页 LLM 切题并带有页码范围，则只在该页窗内找 OCR 块，
避免重复题型或相似文字跨页误绑定。
"""

import logging
import re
from dataclasses import dataclass, field
from typing import Any

from app.pipeline.markdown_splitter import QuestionCandidate

logger = logging.getLogger(__name__)


@dataclass
class BindingResult:
    """单个候选题与 OCR 块的绑定结果。

    字段说明:
    candidate_id: 候选题编号。
    source_block_ids: 命中的 OCR 块编号列表。
    source_bbox: 主要来源区域。
    source_pages: 来源页码和区域列表。
    figures: 绑定到的图片资源路径。
    formulas: 绑定到的公式块信息。
    binding_score: 绑定综合分。
    binding_status: 绑定状态，取 success、low_confidence 或 failed。
    binding_detail: 调试和审核用的分数明细。
    """
    candidate_id: str
    source_block_ids: list[str] = field(default_factory=list)
    source_bbox: dict[str, Any] | None = None
    source_pages: list[dict[str, Any]] = field(default_factory=list)
    figures: list[str] = field(default_factory=list)
    formulas: list[dict[str, Any]] = field(default_factory=list)
    binding_score: float = 0.0
    binding_status: str = "failed"  # success / low_confidence / failed
    binding_detail: dict[str, Any] = field(default_factory=dict)


def _normalize_text(text: str) -> str:
    """归一化用于相似度比较的文本。

    参数:
    text: OCR 块文本或候选题文本。

    返回:
    去掉 LaTeX 片段、压缩空白并统一大小写后的文本。
    """
    text = re.sub(r"\$[^$]*\$", "", text)  # 公式内容变化大，文本相似度里先忽略。
    text = re.sub(r"\s+", " ", text).strip().lower()
    return text


def _tokenize(text: str) -> set[str]:
    """把中英文混合文本拆成用于重合度计算的词元。

    参数:
    text: 待拆分文本。

    返回:
    中文按字、英文和数字按词归并后的词元集合。
    """
    normalized = _normalize_text(text)
    tokens = set(re.findall(r"[\u4e00-\u9fff]|[a-z0-9]+", normalized))
    return tokens


def _text_similarity(a: str, b: str) -> float:
    """计算两个文本的字符二元组相似度。

    参数:
    a: 候选题文本。
    b: OCR 块文本。

    返回:
    0 到 1 之间的相似度，越大表示文本越接近。
    """
    na, nb = _normalize_text(a), _normalize_text(b)
    if not na or not nb:
        return 0.0
    longer = max(len(na), len(nb))
    if longer == 0:
        return 0.0
    def bigrams(s):
        """生成文本的字符二元组集合。

        参数:
        s: 已归一化文本。

        返回:
        相邻两个字符组成的集合。
        """
        return set(s[i:i+2] for i in range(len(s) - 1))
    bg_a, bg_b = bigrams(na), bigrams(nb)
    if not bg_a or not bg_b:
        return 0.0
    intersection = bg_a & bg_b
    union = bg_a | bg_b
    return len(intersection) / len(union) if union else 0.0


def _token_overlap(a: str, b: str) -> float:
    """计算两个文本的词元重合比例。

    参数:
    a: 候选题文本。
    b: OCR 块文本。

    返回:
    0 到 1 之间的重合比例。
    """
    tokens_a = _tokenize(a)
    tokens_b = _tokenize(b)
    if not tokens_a or not tokens_b:
        return 0.0
    intersection = tokens_a & tokens_b
    return len(intersection) / max(len(tokens_a), len(tokens_b))


def _reading_order_proximity(
    candidate_lines: tuple[int, int],
    block_order: int,
    total_blocks: int,
) -> float:
    """计算候选题位置与 OCR 块阅读顺序的接近度。

    参数:
    candidate_lines: 候选题在 Markdown 中的起止行。
    block_order: OCR 块在页面中的阅读顺序。
    total_blocks: 当前候选范围内的 OCR 块总数。

    返回:
    0 到 1 之间的接近度，越大表示顺序越接近。
    """
    if total_blocks <= 0:
        return 0.5
    mid_line = (candidate_lines[0] + candidate_lines[1]) / 2
    # 把行位置和块顺序都归一到 0 到 1，便于比较距离。
    norm_block = block_order / total_blocks if total_blocks > 1 else 0.5
    norm_line = mid_line / (candidate_lines[1] + 1) if candidate_lines[1] > 0 else 0.5
    diff = abs(norm_block - norm_line)
    return max(0.0, 1.0 - diff * 2)


def _page_position_prior(page_no: int, total_pages: int) -> float:
    """计算页码位置先验分。

    参数:
    page_no: OCR 块所在页码。
    total_pages: 文档总页数。

    返回:
    0 到 1 之间的位置先验分，中间页默认更可能包含正文题目。
    """
    if total_pages <= 1:
        return 1.0
    # 简化钟形曲线：越靠近文档中段，先验分越高。
    normalized = page_no / total_pages
    return max(0.0, 1.0 - abs(normalized - 0.5) * 1.5)


def _candidate_page_window(candidate: QuestionCandidate, total_pages: int) -> set[int] | None:
    """计算候选题允许匹配的页码窗口。

    参数:
    candidate: 切题阶段产出的候选题。
    total_pages: 文档总页数。

    返回:
    候选题起止页组成的页码集合；没有页信息时返回 None。
    """
    # LLM 页切题会带 source_page_start/end；有页信息时绑定只在该页窗内找块。
    if candidate.source_page_start is None:
        return None
    start = max(1, candidate.source_page_start)
    end = candidate.source_page_end if candidate.source_page_end is not None else start
    end = min(max(start, end), max(total_pages, start))
    return set(range(start, end + 1))


def bind_questions(
    candidates: list[QuestionCandidate],
    ocr_blocks: list[dict[str, Any]],
    total_pages: int = 1,
) -> list[BindingResult]:
    """把一组候选题绑定到 OCR 块。

    参数:
    candidates: Markdown 或 LLM 切题阶段产出的候选题列表。
    ocr_blocks: MinerU 解析出的 OCR 块字典列表，包含编号、页码、文本、区域、顺序和资源路径。
    total_pages: 文档总页数。

    返回:
    与候选题一一对应的绑定结果列表。
    """
    # 绑定失败不代表题目不可用，它主要影响源文档定位、置信度和审核优先级。
    if not ocr_blocks:
        # 没有 OCR 块时无法定位来源，但仍返回每道候选题的失败结果，便于后续审核。
        return [
            BindingResult(
                candidate_id=c.candidate_id,
                binding_status="failed",
                binding_score=0.0,
            )
            for c in candidates
        ]

    total_blocks = len(ocr_blocks)
    results: list[BindingResult] = []

    for candidate in candidates:
        result = _bind_single(candidate, ocr_blocks, total_blocks, total_pages)
        results.append(result)

    logger.info(
        "Bound %d candidates: %d success, %d low_confidence, %d failed",
        len(results),
        sum(1 for r in results if r.binding_status == "success"),
        sum(1 for r in results if r.binding_status == "low_confidence"),
        sum(1 for r in results if r.binding_status == "failed"),
    )
    return results


def _bind_single(
    candidate: QuestionCandidate,
    blocks: list[dict[str, Any]],
    total_blocks: int,
    total_pages: int,
) -> BindingResult:
    """把单个候选题绑定到最相关的 OCR 块。

    参数:
    candidate: 待绑定的候选题。
    blocks: 可匹配的 OCR 块列表。
    total_blocks: 全文 OCR 块数量。
    total_pages: 文档总页数。

    返回:
    单题绑定结果，包含命中块、页码、区域和置信状态。
    """
    # 单题绑定先按综合分找最相关 OCR 块，再聚合 bbox、页码、图片和公式来源。
    candidate_text = candidate.raw_markdown
    candidate_lines = (candidate.source_line_start, candidate.source_line_end)
    page_window = _candidate_page_window(candidate, total_pages)
    candidate_blocks = (
        [block for block in blocks if block.get("page_no") in page_window]
        if page_window
        else blocks
    )
    if not candidate_blocks:
        candidate_blocks = blocks
    local_total_blocks = len(candidate_blocks)

    # 对候选页窗内每个块打分，再按综合分挑选最相关来源。
    scored_blocks: list[tuple[float, dict]] = []
    for block in candidate_blocks:
        block_text = block.get("text", "") or block.get("markdown_text", "") or ""

        text_sim = _text_similarity(candidate_text, block_text)
        tok_overlap = _token_overlap(candidate_text, block_text)
        order_prox = _reading_order_proximity(
            candidate_lines,
            block.get("reading_order", 0),
            local_total_blocks,
        )
        pos_prior = 1.0 if page_window else _page_position_prior(block.get("page_no", 1), total_pages)

        composite = (
            0.40 * text_sim
            + 0.25 * tok_overlap
            + 0.20 * order_prox
            + 0.15 * pos_prior
        )
        scored_blocks.append((composite, block))

    # 高分块排在前面，后续聚合只取前若干个块。
    scored_blocks.sort(key=lambda x: x[0], reverse=True)

    # 只保留最低相关度以上的块，避免无关页眉页脚进入来源定位。
    matching_blocks = []
    for score, block in scored_blocks:
        # 低于 0.1 的块基本没有文本关系，继续纳入只会污染来源定位。
        if score < 0.1:
            break
        matching_blocks.append((score, block))

    if not matching_blocks:
        return BindingResult(
            candidate_id=candidate.candidate_id,
            binding_status="failed",
            binding_score=0.0,
        )

    # 聚合命中块的编号、区域、图片和公式，供审核页展示。
    top_limit = 8 if page_window else 5
    block_ids = [str(b.get("id", "")) for _, b in matching_blocks[:top_limit]]
    bboxes = [b.get("bbox") for _, b in matching_blocks[:top_limit] if b.get("bbox")]

    # 非页约束模式使用前几块均分，页约束模式更看重最佳命中块。
    top_scores = [s for s, _ in matching_blocks[:top_limit]]
    avg_score = sum(top_scores[:5]) / min(len(top_scores), 5) if top_scores else 0.0
    best_score = top_scores[0] if top_scores else 0.0

    # 题目中的图和公式块单独收集，正式题发布时会继承这些来源信息。
    figures = []
    formulas = []
    for _, b in matching_blocks[:top_limit]:
        bt = b.get("block_type", "")
        if bt == "image" and b.get("asset_path"):
            figures.append(b["asset_path"])
        elif bt == "formula":
            formulas.append({
                "block_id": str(b.get("id", "")),
                "text": b.get("text", ""),
                "asset_path": b.get("asset_path"),
            })

    # 主区域用最高分块的区域，避免多个块合并后框过大。
    source_bbox = bboxes[0] if bboxes else None

    # 来源页按页码去重，保留每页一个代表区域。
    pages_seen: dict[int, dict] = {}
    for _, b in matching_blocks[:top_limit]:
        pn = b.get("page_no", 1)
        if pn not in pages_seen:
            pages_seen[pn] = {"page_no": pn, "bbox": b.get("bbox")}
    source_pages = list(pages_seen.values())

    # 分数明细用于排查绑定失败和审核页风险提示。
    detail = {
        "top_score": best_score,
        "avg_score": avg_score,
        "num_matching_blocks": len(matching_blocks),
        "page_constrained": bool(page_window),
        "candidate_page_start": candidate.source_page_start,
        "candidate_page_end": candidate.source_page_end,
        "text_similarity": _text_similarity(
            candidate_text, matching_blocks[0][1].get("text", "")
        ) if matching_blocks else 0.0,
        "token_overlap": _token_overlap(
            candidate_text, matching_blocks[0][1].get("text", "")
        ) if matching_blocks else 0.0,
    }

    if page_window:
        # 页约束绑定的目标是“定位在正确页附近”，阈值比全局绑定更宽松。
        # 中等最佳块分数即可保留页码和区域，避免相似题干导致整体绑定失败。
        if best_score >= 0.35 or avg_score >= 0.30:
            status = "success"
        elif best_score >= 0.18:
            status = "low_confidence"
        else:
            status = "failed"
    else:
        if avg_score >= 0.85:
            status = "success"
        elif avg_score >= 0.60:
            status = "low_confidence"
        else:
            status = "failed"

    return BindingResult(
        candidate_id=candidate.candidate_id,
        source_block_ids=block_ids,
        source_bbox=source_bbox,
        source_pages=source_pages,
        figures=figures,
        formulas=formulas,
        binding_score=round(best_score if page_window else avg_score, 4),
        binding_status=status,
        binding_detail=detail,
    )
