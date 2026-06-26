"""LLM 切题和页级路由的提示词构造。"""

import json
import re

from app.pipeline.markdown_splitter import QuestionCandidate
from app.pipeline.splitting.types import SplitChunk

_SYSTEM_PROMPT = """你是数学 OCR 文档切题专家。请把 MinerU 输出的 Markdown 切分为独立数学题。

必须遵守：
1. 只使用原文，不要补写原文没有的答案、解析或选项。
2. 一道题的题干、选项、答案、解析必须归到同一个对象。
3. 不要把“学习目标、知识总结、思维导图、出门测标题、章节标题、页眉页脚”当题目。
4. 选择题选项横排时也要拆成 A/B/C/D。
5. 填空线保留为 ____，不要输出 \\_\\_\\_\\_。
6. LaTeX 和 Markdown 图片路径尽量原样保留。
7. 只输出 JSON，不要解释。

输出格式：
{
  "questions": [
    {
      "question_no": 1,
      "raw_markdown": "原文题目片段",
      "stem_text": "题干",
      "options_json": {"A": "...", "B": "..."},
      "answer_text": null,
      "solution_text": null,
      "question_type": "choice | fill_blank | subjective | proof | unknown"
    }
  ]
}
"""

_ROUTER_SYSTEM_PROMPT = """你是高中数学资料页面路由器。请判断页面是否需要进入高精度切题。

只输出 JSON，不要解释。输出格式：
{
  "has_questions": true,
  "risk_level": "low | high",
  "likely_cross_page": false,
  "image_dense": false,
  "reason": "一句话原因"
}
"""


def _rule_summary(candidates: list[QuestionCandidate]) -> str:
    """把规则切题结果压缩为提示词参考摘要。

    参数:
    candidates: 规则切题产出的候选题列表。

    返回:
    JSON 字符串，包含候选序号、题号、题型和题干预览。
    """
    rows = []
    for idx, candidate in enumerate(candidates[:80], start=1):
        stem = re.sub(r"\s+", " ", candidate.stem_text or candidate.raw_markdown)
        rows.append(
            {
                "idx": idx,
                "question_no": candidate.question_no,
                "type": candidate.question_type,
                "stem_preview": stem[:160],
            }
        )
    return json.dumps(rows, ensure_ascii=False)


def _build_prompt(markdown_text: str, rule_candidates: list[QuestionCandidate]) -> str:
    """构造整篇 Markdown 切题提示词。

    参数:
    markdown_text: MinerU 产出的完整 Markdown。
    rule_candidates: 规则切题候选结果，作为提示词参考。

    返回:
    发送给大模型的用户提示词。
    """
    return f"""下面是 MinerU full.md 原文，请重新切题。

规则切题的参考结果如下，可能有错，只能作为参考：
{_rule_summary(rule_candidates)}

MinerU Markdown 原文：
===MARKDOWN_START===
{markdown_text}
===MARKDOWN_END===

请严格按系统消息的 JSON 格式输出。"""


def _build_page_prompt(
    *,
    page_no: int,
    current_page: str,
    next_page: str,
    rule_candidates: list[QuestionCandidate],
) -> str:
    """构造单页切题提示词。

    参数:
    page_no: 当前页码。
    current_page: 当前页 Markdown。
    next_page: 下一页 Markdown，用于判断跨页续题。
    rule_candidates: 当前页规则切题候选结果。

    返回:
    只要求输出当前页起题的切题提示词。
    """
    next_part = next_page.strip() or "（无下一页）"
    return f"""请对第 {page_no} 页切题。下一页内容只作为跨页续题上下文。

关键要求：
1. 只输出“题目起点在第 {page_no} 页”的题。
2. 如果某题从第 {page_no} 页开始、延续到下一页，请把下一页的续写内容并入该题。
3. 如果某题起点在下一页，不要输出，留给下一页处理。
4. 不要输出学习目标、章节标题、页眉页脚、知识总结等非题目内容。

规则切题参考如下，可能有错：
{_rule_summary(rule_candidates)}

===CURRENT_PAGE_START===
{current_page}
===CURRENT_PAGE_END===

===NEXT_PAGE_CONTEXT_START===
{next_part}
===NEXT_PAGE_CONTEXT_END===

请严格按系统消息的 JSON 格式输出。"""


def _build_router_prompt(*, page_no: int, current_page: str, next_page: str) -> str:
    """构造页级路由判断提示词。

    参数:
    page_no: 当前页码。
    current_page: 当前页 Markdown。
    next_page: 下一页 Markdown，用于判断跨页风险。

    返回:
    要求模型输出页面风险 JSON 的提示词。
    """
    next_part = next_page.strip()[:1200] or "（无下一页）"
    return f"""请判断第 {page_no} 页是否包含高中数学题，以及切题风险。

判断标准：
1. 教学目标、知识总结、目录、页眉页脚、纯讲义说明不是题目。
2. 有题号、例题、变式、选择/填空/解答题，视为包含题目。
3. 如果本页题目延续到下一页，likely_cross_page=true。
4. 图片/表格占主要信息、OCR 明显乱码、题号混乱，risk_level=high。

===CURRENT_PAGE_START===
{current_page}
===CURRENT_PAGE_END===

===NEXT_PAGE_CONTEXT_START===
{next_part}
===NEXT_PAGE_CONTEXT_END===

请输出严格 JSON。"""


def _build_chunk_prompt(chunk: SplitChunk, rule_candidates: list[QuestionCandidate]) -> str:
    """构造页面分块切题提示词。

    参数:
    chunk: 要切题的页面分块。
    rule_candidates: 分块内规则切题候选结果。

    返回:
    要求模型输出分块内题目的提示词。
    """
    page_numbers = [page_no for page_no, _ in chunk.pages]
    return f"""请对页码范围 {page_numbers} 做高精度切题。

关键要求：
1. 只输出题目起点在这些页内的题。
2. 如果题目跨页，请合并完整题干、选项、答案和解析。
3. 不要输出学习目标、章节标题、页眉页脚、知识总结等非题目内容。
4. 保留 Markdown 图片和 LaTeX 原文。

规则切题参考如下，可能有错：
{_rule_summary(rule_candidates)}

===CHUNK_MARKDOWN_START===
{chunk.markdown}
===CHUNK_MARKDOWN_END===

请严格按系统消息的 JSON 格式输出。"""

