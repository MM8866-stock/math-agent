"""题目分类服务的兼容导出入口。"""

import json
import logging
import uuid
from typing import Any

import httpx
from sqlalchemy.orm import Session

from app.config import settings
from app.models.question_draft import QuestionDraft
from app.services.classification import applicator
from app.services.classification import llm_gateway
from app.services.classification.difficulty import (
    score_difficulty,
)
from app.services.classification.errors import ClassificationError
from app.services.classification.prompts import (
    build_batch_classification_prompt,
    build_classification_prompt,
)
from app.services.classification.suggestions import (
    accept_metadata_for_draft,
    skip_metadata_for_draft,
)
from app.services.classification.taxonomy import (
    ensure_default_taxonomy,
    load_active_rubric,
    load_topics,
)
from app.services.classification.topic_matching import select_candidate_topics

logger = logging.getLogger(__name__)

__all__ = [
    "ClassificationError",
    "accept_metadata_for_draft",
    "apply_classification_batch",
    "apply_classification_to_draft",
    "build_batch_classification_prompt",
    "build_classification_prompt",
    "ensure_default_taxonomy",
    "load_active_rubric",
    "load_topics",
    "score_difficulty",
    "select_candidate_topics",
    "skip_metadata_for_draft",
]

PROMPT_VERSION = "classification-v1"
BATCH_PROMPT_VERSION = "classification-batch-v1"
LABEL_SOURCE_VERSION = "source-label-v1"
LLM_MAX_ATTEMPTS = llm_gateway.LLM_MAX_ATTEMPTS
LLM_RETRY_DELAYS_SECONDS = llm_gateway.LLM_RETRY_DELAYS_SECONDS
LLM_RETRY_STATUS_CODES = llm_gateway.LLM_RETRY_STATUS_CODES
LLM_FAST_FAIL_STATUS_CODES = llm_gateway.LLM_FAST_FAIL_STATUS_CODES


def _call_classification_llm(
    prompt: str,
    *,
    file_id: uuid.UUID | None,
    task_id: uuid.UUID | None,
    session: Session,
    model: str | None,
    prompt_version: str,
    usage_extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """调用分类 LLM，并兼容旧测试桩函数签名。

    参数:
    prompt: 分类提示词。
    file_id: 来源文件编号。
    task_id: 处理任务编号。
    session: 同步数据库会话。
    model: 调用模型名。
    prompt_version: 提示词版本。
    usage_extra: 额外用量上下文。

    返回:
    解析后的分类 JSON。
    """
    try:
        return _call_llm(
            prompt,
            file_id=file_id,
            task_id=task_id,
            session=session,
            model=model,
            prompt_version=prompt_version,
            usage_extra=usage_extra,
        )
    except TypeError as exc:
        if "unexpected keyword" not in str(exc):
            raise
        return _call_llm(prompt, file_id=file_id, task_id=task_id, session=session)


def _call_llm(
    prompt: str,
    *,
    file_id: uuid.UUID | None,
    task_id: uuid.UUID | None,
    session: Session,
    model: str | None = None,
    prompt_version: str = PROMPT_VERSION,
    usage_extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """兼容旧模块入口并转发到分类 LLM 网关。

    参数:
        prompt: 分类提示词。
        file_id: 来源文件编号，用于日志关联。
        task_id: 处理任务编号，用于日志关联。
        session: 同步数据库会话。
        model: 可选的覆盖模型名。
        prompt_version: 提示词版本。
        usage_extra: 写入 usage_json 的额外业务上下文。

    返回:
        解析后的分类 JSON 对象。
    """

    llm_gateway.LLM_MAX_ATTEMPTS = LLM_MAX_ATTEMPTS
    llm_gateway.LLM_RETRY_DELAYS_SECONDS = LLM_RETRY_DELAYS_SECONDS
    llm_gateway.LLM_RETRY_STATUS_CODES = LLM_RETRY_STATUS_CODES
    llm_gateway.LLM_FAST_FAIL_STATUS_CODES = LLM_FAST_FAIL_STATUS_CODES
    llm_gateway.httpx = httpx
    llm_gateway.json = json
    llm_gateway.settings = settings
    return llm_gateway.call_llm(
        prompt,
        file_id=file_id,
        task_id=task_id,
        session=session,
        model=model,
        prompt_version=prompt_version,
        usage_extra=usage_extra,
    )


def apply_classification_batch(
    session: Session,
    drafts: list[QuestionDraft],
    *,
    file_id: uuid.UUID | None = None,
    task_id: uuid.UUID | None = None,
    force_llm: bool = False,
) -> tuple[int, list[tuple[uuid.UUID, str]]]:
    """批量应用知识点分类和难度评分。

    参数:
        session: 同步数据库会话。
        drafts: 待分类草稿列表。
        file_id: 来源文件编号，用于 LLM 日志关联。
        task_id: 处理任务编号，用于 LLM 日志关联。
        force_llm: 是否跳过原文标签规则，强制使用 LLM。

    返回:
        成功数量，以及失败草稿编号和错误消息列表。
    """

    return applicator.apply_classification_batch(
        session,
        drafts,
        call_classification_llm=_call_classification_llm,
        file_id=file_id,
        task_id=task_id,
        force_llm=force_llm,
    )


def apply_classification_to_draft(
    session: Session,
    draft: QuestionDraft,
    *,
    file_id: uuid.UUID | None = None,
    task_id: uuid.UUID | None = None,
    force_llm: bool = False,
) -> QuestionDraft:
    """对单个草稿应用知识点分类和难度评分。

    参数:
    session: 同步数据库会话。
    draft: 待分类草稿。
    file_id: 来源文件编号，用于 LLM 日志关联。
    task_id: 处理任务编号，用于 LLM 日志关联。
    force_llm: 是否跳过原文标签规则，强制使用 LLM。

    返回:
    分类后的草稿。

    异常:
    ClassificationError: 单题分类失败或没有更新草稿。
    """
    succeeded, failed = apply_classification_batch(
        session,
        [draft],
        file_id=file_id,
        task_id=task_id,
        force_llm=force_llm,
    )
    if failed:
        message = failed[0][1]
        logger.warning("Classification failed for draft %s: %s", draft.id, message)
        raise ClassificationError(message)
    if succeeded != 1:
        raise ClassificationError("classification did not update draft")
    session.flush()
    return draft
