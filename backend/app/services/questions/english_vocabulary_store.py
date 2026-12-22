"""英语正式题分词与词形还原结果的幂等持久化、回填查询与事务提交后触发。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
from typing import Literal
import uuid

from sqlalchemy import delete, desc, event, func, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session, SessionTransaction

from app.models.english_vocabulary import (
    EnglishQuestionVocabularyState,
    EnglishWordOccurrence,
)
from app.models.question import Question
from app.services.questions.english_vocabulary import (
    ANALYZER_VERSION,
    EXCLUDED_ENGLISH_VOCABULARY_KINDS,
    analyze_english_text,
    compute_vocabulary_text_hash,
    is_english_vocabulary_eligible,
)

_PENDING_VOCAB_DISPATCH_KEY = "pending_english_vocabulary_dispatches"

RefreshStatus = Literal["analyzed", "skipped", "cleared", "not_found"]
TopWordsSortBy = Literal["questions", "occurrences"]


@dataclass(frozen=True)
class VocabularyRefreshResult:
    """单题英语词汇统计刷新结果。"""

    question_id: uuid.UUID
    status: RefreshStatus
    word_count: int = 0
    total_occurrences: int = 0
    text_hash: str | None = None
    analyzer_version: int = ANALYZER_VERSION


def _question_vocabulary_lock_key(question_id: uuid.UUID) -> int:
    digest = hashlib.sha256(
        f"mathagent:english_vocabulary:{question_id}".encode("utf-8")
    ).digest()
    return int.from_bytes(digest[:8], byteorder="big", signed=True)


def _eligible_question_clause():
    return (
        Question.subject == "english",
        Question.merged_into_id.is_(None),
        or_(
            Question.english_question_kind.is_(None),
            Question.english_question_kind.notin_(
                tuple(EXCLUDED_ENGLISH_VOCABULARY_KINDS)
            ),
        ),
    )


def _clear_question_vocabulary(db: Session, question_id: uuid.UUID) -> int:
    deleted_words = (
        db.execute(
            delete(EnglishWordOccurrence).where(
                EnglishWordOccurrence.question_id == question_id
            )
        ).rowcount
        or 0
    )
    deleted_state = (
        db.execute(
            delete(EnglishQuestionVocabularyState).where(
                EnglishQuestionVocabularyState.question_id == question_id
            )
        ).rowcount
        or 0
    )
    db.flush()
    return deleted_words + deleted_state


def refresh_question_english_vocabulary(
    db: Session,
    question_id: uuid.UUID,
    *,
    force: bool = False,
) -> VocabularyRefreshResult:
    """在单题事务级咨询锁保护下幂等重算或清空英语词汇统计。"""
    db.execute(
        select(func.pg_advisory_xact_lock(_question_vocabulary_lock_key(question_id)))
    )
    question = db.scalar(
        select(Question)
        .where(Question.id == question_id)
        .execution_options(include_merged_questions=True, populate_existing=True)
    )
    if question is None:
        return VocabularyRefreshResult(question_id=question_id, status="not_found")

    if not is_english_vocabulary_eligible(
        subject=question.subject,
        english_question_kind=question.english_question_kind,
        merged_into_id=question.merged_into_id,
    ):
        _clear_question_vocabulary(db, question.id)
        return VocabularyRefreshResult(question_id=question.id, status="cleared")

    text_hash = compute_vocabulary_text_hash(question.stem_text, question.options_json)
    state = db.get(
        EnglishQuestionVocabularyState,
        question.id,
        populate_existing=True,
    )
    if (
        not force
        and state is not None
        and state.text_hash == text_hash
        and state.analyzer_version == ANALYZER_VERSION
    ):
        return VocabularyRefreshResult(
            question_id=question.id,
            status="skipped",
            text_hash=text_hash,
            analyzer_version=state.analyzer_version,
        )

    occurrences = analyze_english_text(
        question.stem_text,
        options_json=question.options_json,
    )
    db.execute(
        delete(EnglishWordOccurrence).where(
            EnglishWordOccurrence.question_id == question.id
        )
    )
    if occurrences:
        db.execute(
            pg_insert(EnglishWordOccurrence).values(
                [
                    {
                        "question_id": question.id,
                        "lemma": lemma,
                        "pos": pos,
                        "count": count,
                        "surface_forms": surface_forms,
                    }
                    for lemma, pos, surface_forms, count in occurrences
                ]
            )
        )

    now = datetime.now(timezone.utc)
    db.execute(
        pg_insert(EnglishQuestionVocabularyState)
        .values(
            question_id=question.id,
            text_hash=text_hash,
            analyzer_version=ANALYZER_VERSION,
            analyzed_at=now,
        )
        .on_conflict_do_update(
            index_elements=[EnglishQuestionVocabularyState.question_id],
            set_={
                "text_hash": text_hash,
                "analyzer_version": ANALYZER_VERSION,
                "analyzed_at": now,
            },
        )
    )
    db.flush()
    return VocabularyRefreshResult(
        question_id=question.id,
        status="analyzed",
        word_count=len(occurrences),
        total_occurrences=sum(item[3] for item in occurrences),
        text_hash=text_hash,
        analyzer_version=ANALYZER_VERSION,
    )


def backfill_english_vocabulary(
    db: Session,
    *,
    force: bool = False,
    commit_batch_size: int | None = None,
) -> dict[str, int]:
    """回填全部符合统计范围的英语正式题，并清理失格题目的残留记录。"""
    ineligible_clause = or_(
        Question.subject != "english",
        Question.merged_into_id.is_not(None),
        Question.english_question_kind.in_(tuple(EXCLUDED_ENGLISH_VOCABULARY_KINDS)),
    )
    stale_state_ids = set(
        db.scalars(
            select(EnglishQuestionVocabularyState.question_id)
            .join(Question, Question.id == EnglishQuestionVocabularyState.question_id)
            .where(ineligible_clause)
            .execution_options(include_merged_questions=True)
        ).all()
    )
    stale_occ_ids = set(
        db.scalars(
            select(EnglishWordOccurrence.question_id)
            .distinct()
            .join(Question, Question.id == EnglishWordOccurrence.question_id)
            .where(ineligible_clause)
            .execution_options(include_merged_questions=True)
        ).all()
    )
    cleared = 0
    pending_in_batch = 0
    for stale_id in sorted(stale_state_ids | stale_occ_ids):
        res = refresh_question_english_vocabulary(db, stale_id, force=force)
        if res.status == "cleared":
            cleared += 1
        pending_in_batch += 1
        if commit_batch_size and pending_in_batch >= commit_batch_size:
            db.commit()
            pending_in_batch = 0

    excluded_questions = int(
        db.scalar(
            select(func.count())
            .select_from(Question)
            .where(
                Question.subject == "english",
                Question.merged_into_id.is_(None),
                Question.english_question_kind.in_(
                    tuple(EXCLUDED_ENGLISH_VOCABULARY_KINDS)
                ),
            )
        )
        or 0
    )

    eligible_ids = list(
        db.scalars(
            select(Question.id)
            .where(*_eligible_question_clause())
            .order_by(Question.question_number, Question.id)
        ).all()
    )

    analyzed = 0
    skipped = 0
    for qid in eligible_ids:
        res = refresh_question_english_vocabulary(db, qid, force=force)
        if res.status == "analyzed":
            analyzed += 1
        elif res.status == "skipped":
            skipped += 1
        elif res.status == "cleared":
            cleared += 1
        pending_in_batch += 1
        if commit_batch_size and pending_in_batch >= commit_batch_size:
            db.commit()
            pending_in_batch = 0

    if commit_batch_size and pending_in_batch > 0:
        db.commit()

    return {
        "analyzer_version": ANALYZER_VERSION,
        "eligible_questions": len(eligible_ids),
        "excluded_questions": excluded_questions,
        "analyzed": analyzed,
        "skipped": skipped,
        "cleared": cleared,
    }


def query_top_english_words(
    db: Session,
    *,
    limit: int = 50,
    sort_by: TopWordsSortBy = "questions",
) -> dict[str, object]:
    """只读聚合当前有效英语正式题的高频词前 N。"""
    safe_limit = max(1, int(limit))
    analyzed_questions = int(
        db.scalar(
            select(func.count())
            .select_from(EnglishQuestionVocabularyState)
            .join(Question, Question.id == EnglishQuestionVocabularyState.question_id)
            .where(*_eligible_question_clause())
        )
        or 0
    )
    distinct_lemma_pos = int(
        db.scalar(
            select(
                func.count(
                    func.distinct(
                        func.row(
                            EnglishWordOccurrence.lemma,
                            EnglishWordOccurrence.pos,
                        )
                    )
                )
            )
            .select_from(EnglishWordOccurrence)
            .join(Question, Question.id == EnglishWordOccurrence.question_id)
            .where(*_eligible_question_clause())
        )
        or 0
    )

    question_count_col = func.count(EnglishWordOccurrence.question_id).label(
        "question_count"
    )
    total_count_col = func.sum(EnglishWordOccurrence.count).label("total_count")
    surfaces_agg_col = func.jsonb_agg(EnglishWordOccurrence.surface_forms).label(
        "raw_surfaces"
    )

    order_cols = (
        (
            desc(total_count_col),
            desc(question_count_col),
            EnglishWordOccurrence.lemma.asc(),
            EnglishWordOccurrence.pos.asc(),
        )
        if sort_by == "occurrences"
        else (
            desc(question_count_col),
            desc(total_count_col),
            EnglishWordOccurrence.lemma.asc(),
            EnglishWordOccurrence.pos.asc(),
        )
    )

    rows = db.execute(
        select(
            EnglishWordOccurrence.lemma,
            EnglishWordOccurrence.pos,
            question_count_col,
            total_count_col,
            surfaces_agg_col,
        )
        .join(Question, Question.id == EnglishWordOccurrence.question_id)
        .where(*_eligible_question_clause())
        .group_by(EnglishWordOccurrence.lemma, EnglishWordOccurrence.pos)
        .order_by(*order_cols)
        .limit(safe_limit)
    ).all()

    items = [
        {
            "lemma": row.lemma,
            "pos": row.pos,
            "question_count": int(row.question_count),
            "total_count": int(row.total_count),
            "surface_forms": sorted(
                {
                    form
                    for arr in (row.raw_surfaces or [])
                    if isinstance(arr, list)
                    for form in arr
                    if isinstance(form, str)
                }
            ),
        }
        for row in rows
    ]
    return {
        "analyzer_version": ANALYZER_VERSION,
        "analyzed_questions": analyzed_questions,
        "distinct_words": distinct_lemma_pos,
        "sort_by": sort_by,
        "limit": safe_limit,
        "items": items,
    }


def _enclosing_real_tx(session: Session) -> SessionTransaction | None:
    nested = session.get_nested_transaction()
    if nested is not None:
        return nested
    tx = session.get_transaction()
    while tx is not None and tx.parent is not None and not tx.nested:
        tx = tx.parent
    return tx


def _dispatch_after_commit(question_id: uuid.UUID, trace_id: str | None) -> bool:
    from app.tasks.english_vocabulary_tasks import (
        try_dispatch_english_vocabulary_refresh,
    )

    return try_dispatch_english_vocabulary_refresh(question_id, trace_id=trace_id)


def queue_english_vocabulary_refresh_on_commit(
    db: Session | AsyncSession,
    question_id: uuid.UUID,
    *,
    trace_id: str | None = None,
) -> None:
    """登记正式题 ID，仅在当前根数据库事务成功提交后异步投递 Celery 词汇刷新任务。"""
    sync_db = db.sync_session if isinstance(db, AsyncSession) else db
    tx = _enclosing_real_tx(sync_db)
    if tx is None:
        _dispatch_after_commit(question_id, trace_id)
        return
    buckets: dict[SessionTransaction, dict[uuid.UUID, str | None]] = (
        sync_db.info.setdefault(_PENDING_VOCAB_DISPATCH_KEY, {})
    )
    buckets.setdefault(tx, {})[question_id] = trace_id


@event.listens_for(Session, "after_soft_rollback")
def _discard_rolled_back_vocabulary_dispatches(
    session: Session,
    previous_transaction: SessionTransaction,
) -> None:
    buckets = session.info.get(_PENDING_VOCAB_DISPATCH_KEY)
    if not buckets:
        return
    for tx in list(buckets):
        current: SessionTransaction | None = tx
        while current is not None:
            if current is previous_transaction:
                buckets.pop(tx, None)
                break
            current = current.parent


@event.listens_for(Session, "after_commit")
def _flush_committed_vocabulary_dispatches(session: Session) -> None:
    buckets = session.info.get(_PENDING_VOCAB_DISPATCH_KEY)
    if not buckets:
        return
    nested = session.get_nested_transaction()
    if nested is not None and nested.parent is not None:
        target = nested.parent
        while target.parent is not None and not target.nested:
            target = target.parent
        committed = buckets.pop(nested, {})
        if committed:
            buckets.setdefault(target, {}).update(committed)
        return
    all_buckets: dict[SessionTransaction, dict[uuid.UUID, str | None]] = (
        session.info.pop(_PENDING_VOCAB_DISPATCH_KEY, {})
    )
    merged: dict[uuid.UUID, str | None] = {}
    for mapping in all_buckets.values():
        merged.update(mapping)
    for question_id, trace_id in merged.items():
        _dispatch_after_commit(question_id, trace_id)


@event.listens_for(Session, "after_transaction_end")
def _cleanup_vocabulary_dispatches_on_tx_end(
    session: Session,
    transaction: SessionTransaction,
) -> None:
    if transaction.parent is None:
        session.info.pop(_PENDING_VOCAB_DISPATCH_KEY, None)
