"""题目草稿的大模型纠错建议工具。

核心设计:
1. 大模型只自动覆盖尚未被人工编辑过的字段。
2. 人工编辑过的字段只进入建议区，不直接覆盖草稿。
3. 用户题面放在 data 区，系统提示词只写规则，降低提示词注入影响。
4. 模型输出必须通过 JSON 结构校验，失败时最多重试一次。
"""

import hashlib
import json
import logging
import os
import time
from typing import Any

import httpx

from app.config import settings
from app.utils.errors import BusinessError, ErrorCode

logger = logging.getLogger(__name__)

PROMPT_VERSION = "1.0"

_SYSTEM_PROMPT = """你是一个数学题目结构化专家。你的任务是将 OCR 识别的原始 Markdown 文本整理为标准化的题目格式。

规则：
1. 不得补写原文没有的答案或解析
2. 缺失字段置空字符串或 null
3. 选择题选项必须标注 A/B/C/D
4. 输出必须为合法 JSON
5. 疑似不完整时设置 is_complete=false 并说明 problems

输出 JSON schema:
{
  "question_no": "",
  "stem_text": "",
  "options_json": {"A":"", "B":"", "C":"", "D":""},
  "answer_text": "",
  "solution_text": "",
  "question_type": "choice | fill_blank | subjective | proof | unknown",
  "is_complete": true,
  "problems": [],
  "confidence": 0.0
}
"""

_DATA_TEMPLATE = """===DATA_START===
原始 Markdown 片段:
{raw_markdown}

规则切题结果:
{rule_result}

前一题摘要:
{prev_context}

后一题摘要:
{next_context}
===DATA_END===

请输出 JSON 格式的结构化题目数据。"""


async def _call_llm(prompt: str) -> dict[str, Any]:
    """调用纠错大模型并解析 JSON 响应。

    参数:
    prompt: 已包含原文、规则结果和前后文的用户提示词。

    返回:
    模型输出的结构化题目字典。

    异常:
    BusinessError: 未配置 LLM、响应结构不符合预期或输出不是合法 JSON。
    """
    if os.environ.get("E2E_TEST"):
        # E2E 测试只验证纠错链路和字段落库，不依赖真实外部 LLM 服务。
        logger.info("E2E_TEST: Mocking LLM output")
        return {
            "question_no": "1",
            "stem_text": "Mock LLM corrected stem",
            "options_json": {"A": "1", "B": "2", "C": "3", "D": "4"},
            "answer_text": "A",
            "solution_text": "Mock LLM solution",
            "question_type": "choice",
            "is_complete": True,
            "problems": [],
            "confidence": 0.95
        }

    if not settings.LLM_API_URL:
        # 未配置 LLM 时显式返回业务错误，避免审核页误以为是题目本身不可纠。
        raise BusinessError(
            ErrorCode.LLM_SERVICE_UNAVAILABLE,
            "LLM_API_URL not configured",
        )

    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {settings.LLM_API_KEY}",
    }

    payload = {
        # 用户题面只放在 user message 的 data 区，system prompt 只保留规则，降低 prompt 注入影响。
        "model": settings.LLM_MODEL,
        "messages": [
            {"role": "system", "content": _SYSTEM_PROMPT},
            {"role": "user", "content": prompt},
        ],
        "temperature": settings.LLM_TEMPERATURE,
        "max_tokens": settings.LLM_MAX_TOKENS,
    }

    async with httpx.AsyncClient(timeout=settings.LLM_TIMEOUT) as client:
        resp = await client.post(settings.LLM_API_URL, headers=headers, json=payload)
        resp.raise_for_status()
        body = resp.json()

    # 兼容 OpenAI 风格响应；缺少 content 说明供应商返回结构不满足纠错契约。
    try:
        content = body["choices"][0]["message"]["content"]
    except (KeyError, IndexError):
        raise BusinessError(
            ErrorCode.LLM_SCHEMA_INVALID,
            "LLM response missing choices[0].message.content",
        )

    # 部分模型会把 JSON 包进 Markdown code block，解析前先剥掉外层围栏。
    content = content.strip()
    if content.startswith("```"):
        content = content.split("\n", 1)[-1]  # 移除代码块第一行语言标记。
        if content.endswith("```"):
            content = content[:-3]
        content = content.strip()

    try:
        return json.loads(content)
    except json.JSONDecodeError:
        raise BusinessError(
            ErrorCode.LLM_SCHEMA_INVALID,
            f"LLM output is not valid JSON: {content[:200]}",
        )


def _validate_schema(data: dict[str, Any]) -> bool:
    """校验纠错模型输出是否包含最小必需字段。

    参数:
    data: 模型解析后的输出字典。

    返回:
    True 表示具备题干、题型和完整性字段，且题型取值合法。
    """
    # 只校验纠错流程必须依赖的最小 schema，避免模型补充字段导致整题失败。
    required_keys = {"stem_text", "question_type", "is_complete"}
    if not required_keys.issubset(data.keys()):
        return False
    if data.get("question_type") not in (
        "choice", "fill_blank", "subjective", "proof", "unknown"
    ):
        return False
    if not isinstance(data.get("is_complete"), bool):
        return False
    return True


async def correct_question(
    *,
    raw_markdown: str,
    rule_result: dict[str, Any] | None = None,
    prev_context: str = "",
    next_context: str = "",
    human_edited_fields: list[str] | None = None,
) -> dict[str, Any]:
    """对题目草稿运行大模型纠错。

    参数:
    raw_markdown: 原始 Markdown 题目片段。
    rule_result: 规则切题得到的结构化结果。
    prev_context: 前一题题干摘要，最多使用前 200 字符。
    next_context: 后一题题干摘要，最多使用前 200 字符。
    human_edited_fields: 已经被人工编辑过的字段名列表。

    返回:
    包含模型完整输出、可自动应用字段、仅建议字段和审计信息的字典。
    """
    # prompt 同时带规则切题结果和前后题摘要，帮助模型判断边界但不允许它凭空补答案。
    prompt = _DATA_TEMPLATE.format(
        raw_markdown=raw_markdown,
        rule_result=json.dumps(rule_result or {}, ensure_ascii=False),
        prev_context=prev_context[:200] or "(无前题)",
        next_context=next_context[:200] or "(无后题)",
    )

    input_hash = hashlib.sha256(prompt.encode()).hexdigest()
    start_time = time.time()
    error_code: str | None = None

    # schema 不合格时最多重试一次；再失败就返回审计信息，让人工审核继续进行。
    llm_output: dict[str, Any] | None = None
    for attempt in range(2):
        try:
            llm_output = await _call_llm(prompt)
            if _validate_schema(llm_output):
                break
            logger.warning("LLM output schema invalid (attempt %d)", attempt + 1)
            llm_output = None
        except Exception as exc:
            logger.warning("LLM call failed (attempt %d): %s", attempt + 1, exc)
            error_code = str(exc)

    latency_ms = int((time.time() - start_time) * 1000)

    if llm_output is None:
        # 纠错失败不阻断草稿审核，前端可展示失败原因并保留原始规则切题结果。
        return {
            "llm_output": None,
            "auto_apply": {},
            "suggestions": {},
            "audit": {
                "llm_model": settings.LLM_MODEL,
                "prompt_version": PROMPT_VERSION,
                "input_hash": input_hash,
                "latency_ms": latency_ms,
                "error_code": error_code or "LLM_SCHEMA_INVALID",
            },
        }

    # 人工改过的字段只给 suggestions，未编辑字段才允许 auto_apply，避免覆盖老师/审核员判断。
    edited = set(human_edited_fields or [])
    editable_keys = [
        "stem_text", "options_json", "answer_text",
        "solution_text", "question_type",
    ]

    auto_apply: dict[str, Any] = {}
    suggestions: dict[str, Any] = {}

    for key in editable_keys:
        if key in llm_output and llm_output[key]:
            if key in edited:
                suggestions[key] = llm_output[key]
            else:
                auto_apply[key] = llm_output[key]

    return {
        "llm_output": llm_output,
        "auto_apply": auto_apply,
        "suggestions": suggestions,
        "audit": {
            "llm_model": settings.LLM_MODEL,
            "prompt_version": PROMPT_VERSION,
            "input_hash": input_hash,
            "output_json": llm_output,
            "latency_ms": latency_ms,
            "error_code": None,
        },
    }
