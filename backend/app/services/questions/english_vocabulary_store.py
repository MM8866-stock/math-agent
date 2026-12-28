"""英语正式题句子、逐次分词还原与固定搭配结果的幂等持久化、回填查询与事务提交后触发。"""

from __future__ import annotations

from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import re
from typing import Literal
import uuid

from sqlalchemy import ARRAY, Text, and_, bindparam, case, delete, event, func, literal, or_, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session, SessionTransaction, aliased

from app.clients.split_constants import ENGLISH_GRADING_VERSION
from app.models.english_vocabulary import (
    EnglishCollocationCount,
    EnglishCollocationGrade,
    ENGLISH_COLLOCATION_CATEGORIES,
    EnglishCollocationOccurrence,
    EnglishFamilyCount,
    EnglishQuestionSentence,
    EnglishQuestionVocabularyState,
    EnglishWordOccurrence,
)
from app.models.paper import Paper
from app.models.paper_question import PaperQuestion
from app.models.question import Question
from app.services.questions.english_curriculum import (
    ExcludeLevel,
    curriculum_entry,
)
from app.services.questions.english_vocabulary import (
    ANALYZER_VERSION,
    EXCLUDED_ENGLISH_VOCABULARY_KINDS,
    analyze_english_question_content,
    compute_vocabulary_text_hash,
    is_english_vocabulary_eligible,
)
from app.schemas.english_vocabulary import Source

_VERB_HEADED_CATEGORIES = ("verb_prep", "phrasal_verb", "verb_noun", "verb_nonfinite", "verb_adj")
_PENDING_VOCAB_DISPATCH_KEY = "pending_english_vocabulary_dispatches"

RefreshStatus = Literal["analyzed", "skipped", "cleared", "not_found"]
TopWordsSortBy = Literal["papers", "questions", "occurrences", "tested"]
TESTED_ROLES = ("option", "word_bank", "given_word")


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


@contextmanager
def vocabulary_session_lock(db: Session, key: int, *, blocking: bool = False):
    """跨批提交时 Session 会归还连接，故在独立的固定连接上持锁并结束锁事务。"""
    with db.get_bind().engine.connect() as conn:
        try:
            if blocking:
                conn.execute(select(func.pg_advisory_lock(key)))
                acquired = True
            else:
                acquired = bool(conn.scalar(select(func.pg_try_advisory_lock(key))))
            conn.commit()
        except BaseException:
            conn.invalidate()
            raise
        try:
            yield acquired
        except BaseException:
            db.rollback()
            raise
        finally:
            if acquired:
                try:
                    if not conn.scalar(select(func.pg_advisory_unlock(key))):
                        raise RuntimeError("英语词汇任务的会话锁已丢失")
                    conn.commit()
                except BaseException:
                    # 解锁失败的物理连接不能回到连接池。
                    conn.invalidate()
                    raise


def _question_vocabulary_lock_key(question_id: uuid.UUID) -> int:
    digest = hashlib.sha256(
        f"mathagent:english_vocabulary:{question_id}".encode("utf-8")
    ).digest()
    return int.from_bytes(digest[:8], byteorder="big", signed=True)


def effective_grade_clause(grade=EnglishCollocationGrade):
    """人工改判永久有效；模型分级仅当前提示词版本有效。"""
    return or_(grade.source == "manual", grade.prompt_version == ENGLISH_GRADING_VERSION)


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
    from app.services.questions import english_rank_counts

    english_rank_counts.clear(db, question_id)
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
    from app.services.questions import english_rank_counts

    english_rank_counts.rebuild(db, question.id)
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


def _ineligible_question_clause():
    return or_(
        Question.subject != "english",
        Question.merged_into_id.is_not(None),
        Question.english_question_kind.in_(tuple(EXCLUDED_ENGLISH_VOCABULARY_KINDS)),
    )


# ruff: noqa: S608
def _find_stale_ineligible_ids(
    db: Session, *, limit: int | None = None,
) -> list[uuid.UUID]:
    """从状态表反向查失格题，再用三张投影表的递归索引跳跃扫描补孤立残留。"""
    state = EnglishQuestionVocabularyState
    first = (
        select(state.question_id)
        .join(Question, Question.id == state.question_id)
        .where(_ineligible_question_clause())
        .order_by(state.question_id)
        .execution_options(include_merged_questions=True)
    )
    if limit is not None:
        first = first.limit(limit)
    ids = list(db.scalars(first))
    if limit is not None and len(ids) >= limit:
        return sorted(set(ids))[:limit]
    remaining = None if limit is None else limit - len(ids)

    sentence_table = EnglishQuestionSentence.__tablename__
    family_table = EnglishFamilyCount.__tablename__
    collocation_table = EnglishCollocationCount.__tablename__
    table_ctes = []
    for index, table_name in enumerate((sentence_table, family_table, collocation_table)):
        alias = f"d{index}"
        table_ctes.append(  # noqa: S608 - table names come from mapped model constants
            f"""{alias}(question_id) AS (
                (SELECT question_id FROM {table_name} ORDER BY question_id LIMIT 1)
                UNION ALL
                SELECT nxt.question_id
                FROM {alias} AS d
                CROSS JOIN LATERAL (
                    SELECT t.question_id FROM {table_name} AS t
                    WHERE t.question_id > d.question_id
                    ORDER BY t.question_id LIMIT 1
                ) AS nxt
            )"""
        )
    limit_sql = "" if remaining is None else " LIMIT :remaining"
    statement = text(  # noqa: S608 - table names come from mapped model constants
        "WITH RECURSIVE "
        + ", ".join(table_ctes)
        + f""", residual(question_id) AS (
            SELECT question_id FROM d0
            UNION
            SELECT question_id FROM d1
            UNION
            SELECT question_id FROM d2
        )
        SELECT residual.question_id
        FROM residual
        LEFT JOIN {EnglishQuestionVocabularyState.__tablename__} AS s
          ON s.question_id = residual.question_id
        JOIN {Question.__tablename__} AS q ON q.id = residual.question_id
        WHERE s.question_id IS NULL
          AND (
            q.subject <> 'english'
            OR q.merged_into_id IS NOT NULL
            OR q.english_question_kind = ANY(:excluded_kinds)
          )
        ORDER BY residual.question_id{limit_sql}"""
    ).bindparams(bindparam("excluded_kinds", type_=ARRAY(Text)))
    params: dict[str, object] = {"excluded_kinds": list(EXCLUDED_ENGLISH_VOCABULARY_KINDS)}
    if remaining is not None:
        params["remaining"] = remaining
    ids.extend(db.scalars(statement, params).all())
    return sorted(set(ids))[:limit] if limit is not None else sorted(set(ids))


def _pending_analysis():
    # 外连接中，状态缺失和版本过时都需要补跑。答案编辑时间不参与判定。
    return EnglishQuestionVocabularyState.analyzer_version.is_distinct_from(ANALYZER_VERSION)


def find_reconcile_english_vocabulary_ids(
    db: Session, *, limit: int = 30,
) -> tuple[list[uuid.UUID], list[uuid.UUID]]:
    if limit <= 0:
        return [], []
    stale = _find_stale_ineligible_ids(db, limit=limit)
    if len(stale) == limit:
        return stale, []
    state = EnglishQuestionVocabularyState
    pending = (
        select(Question.id)
        .outerjoin(state, state.question_id == Question.id)
        .where(*_eligible_question_clause(), _pending_analysis())
        .order_by(Question.question_number, Question.id)
        .limit(limit - len(stale))
    )
    return stale, list(db.scalars(pending))


def backfill_english_vocabulary(
    db: Session,
    *,
    force: bool = False,
    commit_batch_size: int | None = None,
) -> dict[str, int]:
    """回填全部符合统计范围的英语正式题，并清理失格题目的残留记录。"""
    cleared = 0
    pending_in_batch = 0
    for stale_id in _find_stale_ineligible_ids(db):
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


@dataclass(frozen=True)
class RankingFilters:
    year_from: int | None = None
    year_to: int | None = None
    english_question_kind: str | None = None
    tested_only: bool = False
    prefix: str | None = None


def _scope(filters: RankingFilters):
    # 年份先于编号筛选，保留每题全部符合条件的卷。无年份条件时保留无卷题。
    stmt = (
        select(
            Question.id.label("qid"),
            Paper.id.label("paper_id"),
            Paper.exam_year,
            func.row_number()
            .over(partition_by=Question.id, order_by=PaperQuestion.id)
            .label("rn"),
        )
        .select_from(Question)
        .outerjoin(PaperQuestion, PaperQuestion.question_id == Question.id)
        .outerjoin(Paper, Paper.id == PaperQuestion.paper_id)
        .where(*_eligible_question_clause())
    )
    if filters.year_from is not None:
        stmt = stmt.where(Paper.exam_year >= filters.year_from)
    if filters.year_to is not None:
        stmt = stmt.where(Paper.exam_year <= filters.year_to)
    if filters.english_question_kind:
        stmt = stmt.where(
            Question.english_question_kind == filters.english_question_kind
        )
    return stmt.subquery("scope")


def in_values(values):
    # 一个绑定数组供 PostgreSQL 作半连接，不为数千个原形分别生成占位符。
    return select(func.unnest(literal(list(values), type_=ARRAY(Text))))


def vocabulary_summary(
    db: Session,
    filters: RankingFilters = RankingFilters(),
    *,
    exclude_level: ExcludeLevel = "none",
    pos: str | None = None,
):

    scope = _scope(filters)
    state = EnglishQuestionVocabularyState
    analyzed = state.question_id.is_not(None)
    papers, questions, years, versions, pending = db.execute(
        select(
            func.count(func.distinct(scope.c.paper_id)).filter(analyzed),
            func.count(func.distinct(scope.c.qid)).filter(analyzed),
            func.array_agg(func.distinct(scope.c.exam_year)).filter(analyzed),
            func.array_agg(func.distinct(state.analyzer_version)).filter(analyzed),
            func.count(func.distinct(scope.c.qid)).filter(_pending_analysis()),
        )
        .select_from(scope)
        .outerjoin(state, state.question_id == scope.c.qid)
    ).one()
    occ = EnglishCollocationOccurrence
    grade = EnglishCollocationGrade
    ungraded = db.scalar(
        select(func.count(func.distinct(occ.collocation_key)))
        .join(scope, scope.c.qid == occ.question_id)
        .where(
            scope.c.rn == 1,
            ~select(1).where(
                grade.collocation_key == occ.collocation_key,
                effective_grade_clause(grade),
            ).exists(),
        )
    )
    unclassified_question_count = db.scalar(
        select(func.count(func.distinct(scope.c.qid)))
        .select_from(scope)
        .where(
            scope.c.rn == 1,
            select(1)
            .where(
                EnglishQuestionSentence.question_id == scope.c.qid,
                EnglishQuestionSentence.segment_role == "unclassified",
            )
            .exists(),
        )
    )
    excluded_count = 0
    if exclude_level != "none":
        from app.services.questions import english_families as families

        excluded = families.excluded_lemmas(exclude_level, families.resolve_families(db))
        word = EnglishWordOccurrence
        removed = (
            select(word.lemma, word.pos)
            .distinct()
            .join(scope, scope.c.qid == word.question_id)
            .where(word.lemma.in_(in_values(excluded)))
        )
        if pos:
            removed = removed.where(word.pos == pos)
        if filters.prefix:
            removed = removed.where(
                word.lemma.startswith(filters.prefix, autoescape=True)
            )
        if filters.tested_only:
            removed = removed.where(word.segment_role.in_(TESTED_ROLES))
        excluded_count = db.scalar(select(func.count()).select_from(removed.subquery()))
    return {
        "excluded_count": excluded_count,
        "pending_question_count": pending,
        "ungraded_collocation_count": ungraded,
        "unclassified_question_count": unclassified_question_count or 0,
        "paper_count": papers,
        "question_count": questions,
        "years": sorted((y for y in years or [] if y is not None), reverse=True),
        "versions": sorted(versions or []),
        "analyzer_version": ANALYZER_VERSION,
    }


def list_unclassified_english_questions(
    db: Session,
    filters: RankingFilters = RankingFilters(),
    *,
    page: int = 1,
    page_size: int = 20,
) -> dict[str, object]:
    """列出题面含未分类片段的英语题，并批量组装其原卷出处。"""
    if page < 1 or page_size < 1:
        raise ValueError("page and page_size must be positive")

    def unclassified_exists(scope_query):
        return select(1).where(
            EnglishQuestionSentence.question_id == scope_query.c.qid,
            EnglishQuestionSentence.segment_role == "unclassified",
        ).exists()

    kind_scope = _scope(RankingFilters(filters.year_from, filters.year_to))
    kind_rows = db.execute(
        select(
            Question.english_question_kind,
            func.count(func.distinct(kind_scope.c.qid)),
        )
        .join(kind_scope, kind_scope.c.qid == Question.id)
        .where(unclassified_exists(kind_scope))
        .group_by(Question.english_question_kind)
    ).all()
    by_kind = {
        (kind or "unknown"): int(count)
        for kind, count in kind_rows
    }

    scope = _scope(filters)
    ids = (
        select(scope.c.qid)
        .where(unclassified_exists(scope))
        .distinct()
        .subquery("unclassified_ids")
    )
    total = int(db.scalar(select(func.count()).select_from(ids)) or 0)
    rows = db.execute(
        select(Question)
        .join(ids, ids.c.qid == Question.id)
        .order_by(Question.question_number.desc(), Question.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).scalars().all()

    question_ids = [question.id for question in rows]
    source_by_question: dict[uuid.UUID, list[Source]] = {qid: [] for qid in question_ids}
    if question_ids:
        source_stmt = (
            select(
                PaperQuestion.question_id,
                PaperQuestion.paper_id,
                Paper.paper_title,
                Paper.exam_year,
                Paper.exam_type,
                Paper.region,
                PaperQuestion.question_no,
                PaperQuestion.source_order,
            )
            .join(Paper, Paper.id == PaperQuestion.paper_id)
            .where(PaperQuestion.question_id.in_(question_ids))
            .order_by(Paper.paper_title, Paper.id, PaperQuestion.source_order)
        )
        if filters.year_from is not None:
            source_stmt = source_stmt.where(Paper.exam_year >= filters.year_from)
        if filters.year_to is not None:
            source_stmt = source_stmt.where(Paper.exam_year <= filters.year_to)
        for source in db.execute(source_stmt).mappings():
            source_by_question[source["question_id"]].append(Source.model_validate(source))

    def preview(value: str | None) -> str:
        compact = re.sub(r"\s+", " ", value or "").strip()
        return compact if len(compact) <= 240 else compact[:239].rstrip() + "…"

    return {
        "items": [
            {
                "question_id": question.id,
                "question_number": question.question_number,
                "english_question_kind": question.english_question_kind,
                "stem_preview": preview(question.stem_text),
                "sources": source_by_question[question.id],
            }
            for question in rows
        ],
        "total": total,
        "page": page,
        "page_size": page_size,
        "by_kind": by_kind,
    }


def frequency_order(c, sort_by: TopWordsSortBy):
    primary = {
        "papers": c.paper_count,
        "questions": c.question_count,
        "occurrences": c.total_count,
        "tested": c.tested_count,
    }[sort_by]
    return [
        primary,
        *(
            x
            for x in (c.question_count, c.paper_count, c.total_count)
            if x is not primary
        ),
    ]


def _ranking(
    db: Session,
    *,
    words: bool,
    filters: RankingFilters,
    sort_by: TopWordsSortBy,
    limit: int | None,
    offset: int,
    group: str | None,
    include: str,
    exclude_level: ExcludeLevel = "none",
    family: tuple[str, ...] | None = None,
):
    scope = _scope(filters)
    if words:
        from app.services.questions import english_families as families

        resolved = families.resolve_families(db)
    occ = EnglishWordOccurrence if words else EnglishCollocationOccurrence
    clauses = []
    if family:
        clauses.append(
            occ.lemma.in_(family)
            if words
            else func.string_to_array(occ.collocation_key, " ").bool_op("&&")(
                literal(list(family), type_=ARRAY(Text))
            )
        )
    if words and exclude_level != "none":
        clauses.append(
            occ.lemma.not_in(in_values(families.excluded_lemmas(exclude_level, resolved)))
        )
    if group:
        clauses.append((occ.pos if words else occ.category) == group)
    if filters.tested_only:
        clauses.append(occ.segment_role.in_(TESTED_ROLES))
    if words and (filters.prefix or family):
        # 让词族或前缀匹配只扫描一次索引，避免每道题都重复构造同一份位图。
        matched = select(occ).where(*clauses)
        if filters.prefix:
            matched = matched.where(occ.lemma.startswith(filters.prefix, autoescape=True))
        clauses = []
        occ = aliased(occ, matched.cte("matched").prefix_with("MATERIALIZED"))
    if words:
        key, bucket = occ.lemma.collate("C").label("lemma"), occ.pos
    else:
        key, bucket = occ.collocation_key, occ.category
    # 仅卷数使用所有关联。其余聚合只取每题首个关联，含无卷题的空关联。
    first = scope.c.rn == 1
    tested = occ.segment_role.in_(TESTED_ROLES)
    detail = (
        func.array_agg(occ.surface).filter(first).label("forms")
        if words
        else func.mode()
        .within_group(collocation_display_expression())
        .filter(first)
        .label("display")
    )
    stmt = (
        select(
            key,
            bucket,
            detail,
            func.count(func.distinct(scope.c.paper_id)).label("paper_count"),
            func.count(func.distinct(occ.question_id)).label("question_count"),
            func.count().filter(first).label("total_count"),
            func.count().filter(and_(first, tested)).label("tested_count"),
        )
        .select_from(occ)
        .join(scope, scope.c.qid == occ.question_id)
        .where(*clauses)
        .group_by(key, bucket)
    )
    if filters.prefix and not words:
        stmt = stmt.having(
            or_(
                key.startswith(filters.prefix, autoescape=True),
                detail.startswith(filters.prefix, autoescape=True),
            )
        )
    stats = stmt.subquery("stats")
    c = stats.c
    ungraded = 0
    query = select(stats, func.count().over().label("matches"))
    if not words:
        grade = EnglishCollocationGrade
        graded = and_(
            grade.collocation_key == c.collocation_key,
            effective_grade_clause(grade),
        )
        query = (
            select(
                stats,
                func.count().over().label("matches"),
                grade.verdict.label("verdict"),
                grade.source.label("grade_source"),
            )
            .outerjoin(grade, graded)
        )
        if not family:
            ungraded = db.scalar(
                select(func.count(func.distinct(c.collocation_key)))
                .select_from(stats)
                .outerjoin(grade, graded)
                .where(grade.verdict.is_(None))
            )
            if include != "all":
                query = query.where(
                    grade.verdict.is_(None)
                    if include == "ungraded"
                    else grade.verdict == include
                )
    ties = (
        (c.lemma.collate("default"), c.pos)
        if words
        else (c.display, c.collocation_key, c.category)
    )
    order = frequency_order(c, sort_by)
    rows = (
        db.execute(
            query.order_by(*(x.desc() for x in order), *ties)
            .offset(offset)
            .limit(limit)
        )
        .mappings()
        .all()
    )
    total = rows[0]["matches"] if rows else 0
    if offset and not rows:
        total = db.scalar(select(func.count()).select_from(query.subquery()))
    items = []
    for row in rows:
        item = dict(row)
        item.pop("matches")
        if words:
            lemma = item["lemma"]
            item["curriculum_level"] = families.member_level(lemma, resolved)
            item["curriculum_source"] = families.member_level_source(lemma, resolved)
            item["derived_from"] = curriculum_entry(lemma, resolved.curriculum_overrides)[1]
            counts = Counter(item.pop("forms"))
            item["surface_forms"] = sorted(counts, key=lambda x: (-counts[x], x))
        items.append(item)
    if family:
        return items
    summary = vocabulary_summary(
        db, filters, exclude_level=exclude_level, pos=group if words else None
    )
    result = {
        "analyzer_version": ANALYZER_VERSION,
        "analyzed_questions": summary["question_count"],
        "sort_by": sort_by,
        "limit": limit,
        "items": items,
    }
    if words:
        result.update(
            distinct_words=total,
            exclude_level=exclude_level,
            excluded_count=summary["excluded_count"],
        )
    else:
        result.update(
            category=group,
            include=include,
            ungraded_count=ungraded,
            distinct_collocations=total,
        )
    return result


def query_top_english_words(
    db: Session,
    *,
    limit: int | None = 50,
    offset: int = 0,
    pos: str | None = None,
    exclude_level: ExcludeLevel = "none",
    sort_by: TopWordsSortBy = "questions",
    filters: RankingFilters = RankingFilters(),
) -> dict[str, object]:
    """按原形和词性聚合。仅完整导出时传 limit=None。"""
    return _ranking(
        db,
        words=True,
        exclude_level=exclude_level,
        filters=filters,
        sort_by=sort_by,
        group=pos,
        include="all",
        limit=None if limit is None else max(1, limit),
        offset=offset,
    )


def query_top_english_collocations(
    db: Session,
    *,
    limit: int | None = 50,
    offset: int = 0,
    include: str = "gaokao",
    category: str | None = None,
    sort_by: TopWordsSortBy = "questions",
    filters: RankingFilters = RankingFilters(),
) -> dict[str, object]:
    """按搭配键和实际类别聚合。CLI 保留默认高考常见口径。"""
    if category is not None and category not in ENGLISH_COLLOCATION_CATEGORIES:
        raise ValueError(f"unsupported collocation category: {category}")
    if include not in {"all", "gaokao", "rare", "ungraded"}:
        raise ValueError(f"unsupported verdict: {include}")
    return _ranking(
        db,
        words=False,
        filters=filters,
        sort_by=sort_by,
        group=category,
        include=include,
        limit=None if limit is None else max(1, limit),
        offset=offset,
    )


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
