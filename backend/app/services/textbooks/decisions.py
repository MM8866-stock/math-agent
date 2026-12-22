"""Atomic corrections and validated AI writes use the same current revision ledger."""

import uuid
from collections import Counter

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import Identity
from app.models.question import Question, QuestionQuality
from app.models.question_textbook import QuestionTextbookLink as Link, QuestionTextbookRevision as Revision
from app.schemas.textbook import LinkInput, TextbookDecision, TextbookView
from app.services.audit import append_audit_event
from app.services.textbooks.catalog import CATALOG_KEY, CATALOG_VERSION, LEAF_TYPES, load_catalog
from app.services.textbooks.queries import current_revision, project_textbook_revision
from app.utils.errors import BusinessError, ErrorCode


def validate_links(links: list[LinkInput]) -> None:
    catalog = load_catalog()
    entries = set()
    primaries: Counter[str] = Counter()
    for link in links:
        node = catalog.by_id.get(link.node_id)
        if node is None or node.type not in LEAF_TYPES:
            raise BusinessError(ErrorCode.TEXTBOOK_ASSOCIATION_INVALID, "关联只能使用目录末级的节或活动")
        key = (link.scope_key, link.node_id)
        if key in entries:
            raise BusinessError(ErrorCode.TEXTBOOK_ASSOCIATION_INVALID, "同一小问不能重复关联同一章节")
        entries.add(key)
        if link.role == "primary":
            primaries[link.scope_key] += 1
    if any(primaries[scope] != 1 for scope, _ in entries):
        raise BusinessError(ErrorCode.TEXTBOOK_ASSOCIATION_INVALID, "每个小问或整题必须有且仅有一个主考章节")
    if len(primaries) > 1 and "whole" in primaries:
        raise BusinessError(ErrorCode.TEXTBOOK_ASSOCIATION_INVALID, "整题和小问标注不能同时存在")


async def apply_decision(
    db: AsyncSession,
    question_id: uuid.UUID,
    body: TextbookDecision,
    identity: Identity | None,
    *,
    trusted_ai: bool = False,
    locked_question: Question | None = None,
) -> TextbookView:
    if (identity is None) != trusted_ai or (trusted_ai and body.action != "replace"):
        raise ValueError("textbook write requires manual identity or validated AI result")
    question = locked_question
    if question is None:
        question = await db.scalar(
            select(Question).where(Question.id == question_id).with_for_update().execution_options(populate_existing=True),
        )
    elif question.id != question_id:
        raise ValueError("textbook write does not own the locked question")
    if question is None or question.quality_status != QuestionQuality.active or question.subject != "math":
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "未找到可关联教材的正式数学题")
    current = await db.scalar(
        select(Revision).where(Revision.question_id == question_id, *current_revision()),
    )
    current_number = current.revision if current else 0
    if body.catalog_version != CATALOG_VERSION:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "教材目录已变化，请刷新后再保存")
    if body.version != question.version or body.revision != current_number:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "题目或教材关联已更新，请刷新后再保存")
    if trusted_ai and current and current.source == "manual":
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "人工关联或跳过不能被模型覆盖")
    if body.links:
        validate_links(body.links)
    if current is not None:
        current.is_current = False
        await db.flush()
    revision = Revision(
        question_id=question_id, textbook_key=CATALOG_KEY, catalog_version=CATALOG_VERSION,
        revision=current_number + 1, question_version=question.version,
        content_fingerprint=question.content_fingerprint, is_current=True,
        state="skipped" if body.action == "skip" else "linked",
        source="ai" if trusted_ai else "manual", actor_id=identity.user_id if identity else None,
        reason=body.reason,
    )
    db.add(revision)
    await db.flush()
    links = [Link(revision_id=revision.id, **entry.model_dump()) for entry in body.links]
    db.add_all(links)
    await append_audit_event(
        db, entity_type="question", entity_id=question_id, action=f"textbook.{body.action}",
        actor=identity, context={"question_id": question_id},
        summary={"textbook_revision": revision.revision, "source": revision.source,
                 "state": revision.state, "node_ids": sorted({link.node_id for link in links})},
    )
    return project_textbook_revision(revision, links)
