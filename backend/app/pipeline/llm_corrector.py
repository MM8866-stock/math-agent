"""LLMQuestionCorrector — suggestion mode LLM correction.

Key design:
  - LLM only auto-overwrites fields NOT yet human-edited.
  - Fields in human_edited_fields → LLM output goes to llm_suggestions JSONB.
  - Prompt uses data isolation (user data as `data` field, not in system prompt).
  - Output validated against JSON schema; retry once on failure.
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
    """Call the LLM API and return parsed JSON response."""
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
        content = content.split("\n", 1)[-1]  # remove first line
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
    """Validate LLM output against expected schema."""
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
    """Run LLM correction for a question draft.

    Args:
        raw_markdown: Original markdown snippet.
        rule_result: Rule-based splitting result (JSON).
        prev_context: Previous question stem summary (<=200 chars).
        next_context: Next question stem summary (<=200 chars).
        human_edited_fields: List of fields already edited by human.

    Returns:
        Dict with keys:
          - llm_output: Full LLM output dict
          - auto_apply: Fields to auto-apply (not in human_edited_fields)
          - suggestions: Fields to suggest (in human_edited_fields)
          - audit: Audit metadata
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
