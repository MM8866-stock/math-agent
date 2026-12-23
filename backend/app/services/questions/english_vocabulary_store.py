"""英语正式题句子、逐次分词还原与固定搭配结果的幂等持久化、回填查询与事务提交后触发。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
from typing import Literal
import uuid

from sqlalchemy import and_, case, delete, desc, event, func, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session, SessionTransaction

from app.clients.split_constants import ENGLISH_GRADING_VERSION
from app.models.english_vocabulary import (
    EnglishCollocationGrade,
    ENGLISH_COLLOCATION_CATEGORIES,
    EnglishCollocationOccurrence,
    EnglishQuestionSentence,
    EnglishQuestionVocabularyState,
    EnglishWordOccurrence,
)
from app.models.paper_question import PaperQuestion
from app.models.question import Question
from app.services.questions.english_vocabulary import (
    ANALYZER_VERSION,
    EXCLUDED_ENGLISH_VOCABULARY_KINDS,
    analyze_english_question_content,
    compute_vocabulary_text_hash,
    is_english_vocabulary_eligible,
)

_VERB_HEADED_CATEGORIES = ("verb_prep", "phrasal_verb", "verb_noun", "verb_nonfinite", "verb_adj")
_PENDING_VOCAB_DISPATCH_KEY = "pending_english_vocabulary_dispatches"

RefreshStatus = Literal["analyzed", "skipped", "cleared", "not_found"]
TopWordsSortBy = Literal["papers", "questions", "occurrences"]


@dataclass(frozen=True)
class VocabularyRefreshResult:
    """单题英语词汇与固定搭配统计刷新结果。"""

    question_id: uuid.UUID
    status: RefreshStatus
    sentence_count: int = 0
    word_count: int = 0
    total_occurrences: int = 0
    collocation_count: int = 0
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
    deleted_collocs = (
        db.execute(
            delete(EnglishCollocationOccurrence).where(
                EnglishCollocationOccurrence.question_id == question_id
            )
        ).rowcount
        or 0
    )
    deleted_words = (
        db.execute(
            delete(EnglishWordOccurrence).where(
                EnglishWordOccurrence.question_id == question_id
            )
        ).rowcount
        or 0
    )
    deleted_sentences = (
        db.execute(
            delete(EnglishQuestionSentence).where(
                EnglishQuestionSentence.question_id == question_id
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
    return deleted_collocs + deleted_words + deleted_sentences + deleted_state


def refresh_question_english_vocabulary(
    db: Session,
    question_id: uuid.UUID,
    *,
    force: bool = False,
) -> VocabularyRefreshResult:
    """在单题事务级咨询锁保护下幂等重算或清空英语句子、逐次分词与固定搭配统计。"""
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

    text_hash = compute_vocabulary_text_hash(
        question.stem_text,
        question.options_json,
        english_question_kind=question.english_question_kind,
    )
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

    analysis = analyze_english_question_content(
        question.stem_text,
        options_json=question.options_json,
        english_question_kind=question.english_question_kind,
    )
    db.execute(
        delete(EnglishCollocationOccurrence).where(
            EnglishCollocationOccurrence.question_id == question.id
        )
    )
    db.execute(
        delete(EnglishWordOccurrence).where(
            EnglishWordOccurrence.question_id == question.id
        )
    )
    db.execute(
        delete(EnglishQuestionSentence).where(
            EnglishQuestionSentence.question_id == question.id
        )
    )

    if analysis.sentences:
        db.execute(
            pg_insert(EnglishQuestionSentence).values(
                [
                    {
                        "question_id": question.id,
                        "sentence_index": sent.sentence_index,
                        "segment_role": sent.segment_role,
                        "text": sent.text,
                    }
                    for sent in analysis.sentences
                ]
            )
        )
    if analysis.word_occurrences:
        db.execute(
            pg_insert(EnglishWordOccurrence).values(
                [
                    {
                        "question_id": question.id,
                        "sentence_index": occ.sentence_index,
                        "char_start": occ.char_start,
                        "char_end": occ.char_end,
                        "lemma": occ.lemma,
                        "pos": occ.pos,
                        "surface": occ.surface,
                        "segment_role": occ.segment_role,
                        "glossed": occ.glossed,
                        "gloss_text": occ.gloss_text,
                    }
                    for occ in analysis.word_occurrences
                ]
            )
        )
    if analysis.collocation_occurrences:
        db.execute(
            pg_insert(EnglishCollocationOccurrence).values(
                [
                    {
                        "question_id": question.id,
                        "collocation_key": col.collocation_key,
                        "display": col.display,
                        "category": col.category,
                        "sources": list(col.sources),
                        "sentence_index": col.sentence_index,
                        "char_start": col.char_start,
                        "char_end": col.char_end,
                        "matched_text": col.matched_text,
                        "segment_role": col.segment_role,
                    }
                    for col in analysis.collocation_occurrences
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
    distinct_words = len(
        {(occ.lemma, occ.pos) for occ in analysis.word_occurrences}
    )
    return VocabularyRefreshResult(
        question_id=question.id,
        status="analyzed",
        sentence_count=len(analysis.sentences),
        word_count=distinct_words,
        total_occurrences=len(analysis.word_occurrences),
        collocation_count=len(analysis.collocation_occurrences),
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
    stale_ids: set[uuid.UUID] = set()
    for table_qid_col in (
        EnglishQuestionVocabularyState.question_id,
        EnglishQuestionSentence.question_id,
        EnglishWordOccurrence.question_id,
        EnglishCollocationOccurrence.question_id,
    ):
        stale_ids.update(
            db.scalars(
                select(table_qid_col)
                .distinct()
                .join(Question, Question.id == table_qid_col)
                .where(ineligible_clause)
                .execution_options(include_merged_questions=True)
            ).all()
        )

    cleared = 0
    pending_in_batch = 0
    for stale_id in sorted(stale_ids):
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
    """只读聚合当前有效英语正式题的高频词前 N（含关联出现卷数）。"""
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

    word_stats = (
        select(
            EnglishWordOccurrence.lemma.label("lemma"),
            EnglishWordOccurrence.pos.label("pos"),
            func.count(func.distinct(EnglishWordOccurrence.question_id)).label(
                "question_count"
            ),
            func.count().label("total_count"),
            func.array_agg(func.distinct(EnglishWordOccurrence.surface)).label(
                "surface_forms"
            ),
        )
        .join(Question, Question.id == EnglishWordOccurrence.question_id)
        .where(*_eligible_question_clause())
        .group_by(EnglishWordOccurrence.lemma, EnglishWordOccurrence.pos)
        .subquery("word_stats")
    )

    distinct_q_words = (
        select(
            EnglishWordOccurrence.question_id.label("question_id"),
            EnglishWordOccurrence.lemma.label("lemma"),
            EnglishWordOccurrence.pos.label("pos"),
        )
        .join(Question, Question.id == EnglishWordOccurrence.question_id)
        .where(*_eligible_question_clause())
        .distinct()
        .subquery("distinct_q_words")
    )
    paper_stats = (
        select(
            distinct_q_words.c.lemma.label("lemma"),
            distinct_q_words.c.pos.label("pos"),
            func.count(func.distinct(PaperQuestion.paper_id)).label("paper_count"),
        )
        .select_from(distinct_q_words)
        .outerjoin(
            PaperQuestion,
            PaperQuestion.question_id == distinct_q_words.c.question_id,
        )
        .group_by(distinct_q_words.c.lemma, distinct_q_words.c.pos)
        .subquery("paper_stats")
    )

    paper_count_col = func.coalesce(paper_stats.c.paper_count, 0).label(
        "paper_count"
    )
    if sort_by == "papers":
        order_cols = (
            desc(paper_count_col),
            desc(word_stats.c.question_count),
            desc(word_stats.c.total_count),
            word_stats.c.lemma.asc(),
            word_stats.c.pos.asc(),
        )
    elif sort_by == "occurrences":
        order_cols = (
            desc(word_stats.c.total_count),
            desc(word_stats.c.question_count),
            desc(paper_count_col),
            word_stats.c.lemma.asc(),
            word_stats.c.pos.asc(),
        )
    else:
        order_cols = (
            desc(word_stats.c.question_count),
            desc(paper_count_col),
            desc(word_stats.c.total_count),
            word_stats.c.lemma.asc(),
            word_stats.c.pos.asc(),
        )

    rows = db.execute(
        select(
            word_stats.c.lemma,
            word_stats.c.pos,
            paper_count_col,
            word_stats.c.question_count,
            word_stats.c.total_count,
            word_stats.c.surface_forms,
        )
        .select_from(word_stats)
        .outerjoin(
            paper_stats,
            (paper_stats.c.lemma == word_stats.c.lemma)
            & (paper_stats.c.pos == word_stats.c.pos),
        )
        .order_by(*order_cols)
        .limit(safe_limit)
    ).all()

    items = [
        {
            "lemma": row.lemma,
            "pos": row.pos,
            "paper_count": int(row.paper_count or 0),
            "question_count": int(row.question_count),
            "total_count": int(row.total_count),
            "surface_forms": sorted(
                {form for form in (row.surface_forms or []) if isinstance(form, str)}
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


def collocation_display_expression():
    occ = EnglishCollocationOccurrence
    # 动词类搭配统一显示原形键（depend on，而不是词典里作介词的 depending on）；
    # 含占位的句型和词典原词本身就是规范展示；只有非动词类且展示仍是原形拼接
    # （thousand of、year ago）时，才改用库内最常见的原文写法。
    return case(
        (occ.category.in_(_VERB_HEADED_CATEGORIES), occ.collocation_key),
        # be likely to 这类系表结构的原形键即规范写法，不显示 are more likely to。
        (and_(occ.display == occ.collocation_key, occ.collocation_key.startswith("be ")),
         occ.collocation_key),
        (and_(occ.display == occ.collocation_key,
              ~occ.display.op("~")(r"\m(sb|sth|oneself|one's|doing|do)\M")),
         func.lower(occ.matched_text)),
        else_=occ.display,
    )


def query_top_english_collocations(
    db: Session,
    *,
    limit: int = 50,
    include: str = "gaokao",
    category: str | None = None,
    sort_by: TopWordsSortBy = "questions",
) -> dict[str, object]:
    """只读聚合当前有效英语正式题的高频固定搭配前 N（支持按 category 过滤及三种排序）。"""
    safe_limit = max(1, int(limit))
    if category is not None and category not in ENGLISH_COLLOCATION_CATEGORIES:
        raise ValueError(f"unsupported collocation category: {category}")

    analyzed_questions = int(
        db.scalar(
            select(func.count())
            .select_from(EnglishQuestionVocabularyState)
            .join(Question, Question.id == EnglishQuestionVocabularyState.question_id)
            .where(*_eligible_question_clause())
        )
        or 0
    )

    filter_clauses = list(_eligible_question_clause())
    if category is not None:
        filter_clauses.append(EnglishCollocationOccurrence.category == category)

    if include not in {"gaokao", "rare", "ungraded"}:
        raise ValueError(f"unsupported verdict: {include}")
    occ = EnglishCollocationOccurrence
    grade = EnglishCollocationGrade
    current = select(grade.verdict).where(
        grade.collocation_key == occ.collocation_key,
        grade.prompt_version == ENGLISH_GRADING_VERSION,
    )
    ungraded = db.scalar(
        select(func.count(func.distinct(occ.collocation_key)))
        .join(Question, Question.id == occ.question_id)
        .where(*filter_clauses, ~current.exists())
    )
    filter_clauses.append(~current.exists() if include == "ungraded"
                          else current.where(grade.verdict == include).exists())
    # 先聚合出现次数，再连接试卷，避免一题多卷放大词频。
    display = collocation_display_expression()
    colloc_stats = (
        select(
            occ.collocation_key, occ.category,
            func.mode().within_group(display).label("display"),
            func.count(func.distinct(occ.question_id)).label("question_count"),
            func.count().label("total_count"),
        )
        .join(Question, Question.id == occ.question_id)
        .where(*filter_clauses)
        .group_by(occ.collocation_key, occ.category)
        .subquery("colloc_stats")
    )
    distinct_collocations = db.scalar(select(func.count()).select_from(colloc_stats))
    paper_stats = (
        select(occ.collocation_key, occ.category,
               func.count(func.distinct(PaperQuestion.paper_id)).label("paper_count"))
        .join(Question, Question.id == occ.question_id)
        .join(PaperQuestion, PaperQuestion.question_id == occ.question_id)
        .where(*filter_clauses)
        .group_by(occ.collocation_key, occ.category)
        .subquery("paper_stats")
    )

    paper_count_col = func.coalesce(paper_stats.c.paper_count, 0).label(
        "paper_count"
    )
    if sort_by == "papers":
        order_cols = (
            desc(paper_count_col),
            desc(colloc_stats.c.question_count),
            desc(colloc_stats.c.total_count),
            colloc_stats.c.display.asc(),
            colloc_stats.c.collocation_key.asc(),
        )
    elif sort_by == "occurrences":
        order_cols = (
            desc(colloc_stats.c.total_count),
            desc(colloc_stats.c.question_count),
            desc(paper_count_col),
            colloc_stats.c.display.asc(),
            colloc_stats.c.collocation_key.asc(),
        )
    else:
        order_cols = (
            desc(colloc_stats.c.question_count),
            desc(paper_count_col),
            desc(colloc_stats.c.total_count),
            colloc_stats.c.display.asc(),
            colloc_stats.c.collocation_key.asc(),
        )

    rows = db.execute(
        select(
            colloc_stats.c.collocation_key,
            colloc_stats.c.display,
            colloc_stats.c.category,
            paper_count_col,
            colloc_stats.c.question_count,
            colloc_stats.c.total_count,
        )
        .select_from(colloc_stats)
        .outerjoin(
            paper_stats,
            (paper_stats.c.collocation_key == colloc_stats.c.collocation_key)
            & (paper_stats.c.category == colloc_stats.c.category),
        )
        .order_by(*order_cols, colloc_stats.c.category)
        .limit(safe_limit)
    ).all()

    items = [
        {
            "collocation_key": row.collocation_key,
            "display": row.display,
            "category": row.category,
            "paper_count": int(row.paper_count or 0),
            "question_count": int(row.question_count),
            "total_count": int(row.total_count),
        }
        for row in rows
    ]
    return {
        "analyzer_version": ANALYZER_VERSION,
        "analyzed_questions": analyzed_questions,
        "category": category,
        "include": include,
        "ungraded_count": ungraded,
        "distinct_collocations": distinct_collocations,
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
