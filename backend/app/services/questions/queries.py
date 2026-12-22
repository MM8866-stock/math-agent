"""共享题库题目查询投影。"""

import re
import uuid
from typing import Literal

from sqlalchemy import Text, and_, case, cast, column, exists, func, literal_column, or_, select, union
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import InstrumentedAttribute
from sqlalchemy.sql.elements import ColumnElement

from app.models import (
    AuditEvent,
    ImportJob,
    ModelBinding,
    ModelBindingStatus,
    Paper,
    PaperQuestion,
    Question,
    QuestionCandidate,
    QuestionEmbedding,
)
from app.services.questions.embeddings import (
    QUESTION_EMBEDDING_PURPOSE,
    TRUSTED_EMBEDDING_NAMESPACE,
)
from app.services.papers.queries import source_citation
from app.services.questions.content_provenance import question_content_provenance
from app.services.questions.english_group import with_english_group
from app.services.questions.english_passage import (
    READING, ReadingPassage, formal_reading_passages, passage_filter, question_passage_fields,
)
from app.services.questions.figure_references import question_figure_values
from app.services.questions.normalization import strip_original_question_no
from app.services.subjects import (
    SHANGHAI_ROLLOUT_SUBJECTS,
    shanghai_rollout_subject_code,
    subject_zh_name,
)
from app.utils.errors import BusinessError, ErrorCode
from app.schemas.textbook import TextbookScope, TextbookState
from app.services.textbooks.queries import textbook_counts, textbook_predicate, textbook_views, unlinked
from app.models.question_metadata import QuestionMetadataAssessment
from app.models.question_processing import QuestionProcessingResult, QuestionProcessingRun
from app.services.question_processing.search import (
    current_protocol,
    in_retrieval_space,
    latest_status,
    processing_status_predicate,
    semantic_query,
)


TextPresence = Literal["present", "missing"]
MetadataState = Literal["ai_current", "confirmed_current", "pending_review", "stale", "unrecorded"]

# Match Python str.strip() whitespace (including U+3000) independently of the PostgreSQL locale.
_TEXT_WHITESPACE = (
    "\t\n\v\f\r\x1c\x1d\x1e\x1f \x85\xa0\u1680"
    "\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a"
    "\u2028\u2029\u202f\u205f\u3000"
)


def _has_text(column: InstrumentedAttribute[str | None]) -> ColumnElement[bool]:
    return func.coalesce(func.length(func.btrim(column, _TEXT_WHITESPACE)), 0) > 0


def _metadata_state_predicate(
    state: MetadataState,
    review_status: InstrumentedAttribute[str | None],
    applicability: InstrumentedAttribute[str | None],
    assessment_id: InstrumentedAttribute[uuid.UUID | None],
) -> ColumnElement[bool]:
    if state == "ai_current":
        return and_(
            applicability == "current",
            review_status.in_(("suggested", "needs_review")),
            exists(select(QuestionMetadataAssessment.id).where(
                QuestionMetadataAssessment.id == assessment_id,
                QuestionMetadataAssessment.question_id == Question.id,
                QuestionMetadataAssessment.source == "model",
            )),
        )
    if state == "confirmed_current":
        return and_(review_status == "confirmed", applicability == "current")
    if state == "pending_review":
        return and_(review_status.in_(("suggested", "needs_review")), applicability == "current")
    if state == "stale":
        return applicability == "stale"
    if state == "unrecorded":
        return and_(review_status.is_(None), applicability.is_(None))
    raise BusinessError(ErrorCode.VALIDATION_ERROR, "Invalid question metadata state")


_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]{2,}")


def _extract_cjk_bigrams(value: str) -> list[str]:
    """抽取查询词中全部长度 >= 2 的连续中文双字词元，用于命中 GIN 数组倒排索引。"""
    seen: set[str] = set()
    bigrams: list[str] = []
    for run in _CJK_RUN_RE.findall(value):
        for idx in range(len(run) - 1):
            token = run[idx : idx + 2]
            if token not in seen:
                seen.add(token)
                bigrams.append(token)
    return bigrams


def _question_cjk_bigrams_expr():
    """与迁移 0078 中 idx_questions_cjk_bigrams 函数索引定义保持完全一致的表达式。"""
    empty = literal_column("''::text")
    sep = literal_column("chr(31)")
    return func.cjk_bigrams(
        func.coalesce(Question.stem_text, empty)
        .op("||")(sep)
        .op("||")(func.coalesce(Question.answer_text, empty))
        .op("||")(sep)
        .op("||")(func.coalesce(Question.options_search_text, empty))
    )


def _keyword_match_predicate(q: str) -> ColumnElement[bool]:
    """将多路关键词检索拆为独立可走索引的 UNION CTE，兼顾 2 字中文与 3+ 字三元组检索。"""
    pattern = _literal_substring_pattern(q)
    bigrams = _extract_cjk_bigrams(q)
    branches = []
    if bigrams:
        bigram_array = cast(bigrams, ARRAY(Text))
        branches.append(
            select(Question.id.label("question_id")).where(
                Question.merged_into_id.is_(None),
                _question_cjk_bigrams_expr().op("@>")(bigram_array),
                or_(
                    Question.stem_text.ilike(pattern, escape="\\"),
                    Question.answer_text.ilike(pattern, escape="\\"),
                    _options_text_ilike(pattern),
                ),
            )
        )
        branches.append(
            select(QuestionProcessingResult.question_id.label("question_id"))
            .join(QuestionProcessingRun, QuestionProcessingRun.id == QuestionProcessingResult.run_id)
            .where(
                QuestionProcessingResult.valid,
                current_protocol(),
                func.cjk_bigrams(QuestionProcessingResult.search_text).op("@>")(bigram_array),
                QuestionProcessingResult.search_text.ilike(pattern, escape="\\"),
            )
        )
    else:
        branches.extend(
            [
                select(Question.id.label("question_id")).where(
                    Question.merged_into_id.is_(None),
                    Question.stem_text.ilike(pattern, escape="\\"),
                ),
                select(Question.id.label("question_id")).where(
                    Question.merged_into_id.is_(None),
                    Question.answer_text.ilike(pattern, escape="\\"),
                ),
                select(Question.id.label("question_id")).where(
                    Question.merged_into_id.is_(None),
                    _options_text_ilike(pattern),
                ),
                select(QuestionProcessingResult.question_id.label("question_id"))
                .join(
                    QuestionProcessingRun,
                    QuestionProcessingRun.id == QuestionProcessingResult.run_id,
                )
                .where(
                    QuestionProcessingResult.valid,
                    current_protocol(),
                    QuestionProcessingResult.search_text.ilike(pattern, escape="\\"),
                ),
            ]
        )
    if q.isdigit():
        original = Question.__table__.alias("original_question")
        branches.append(
            select(
                func.coalesce(original.c.merged_into_id, original.c.id).label("question_id")
            ).where(original.c.question_number == int(q))
        )
    kw_cte = union(*branches).cte("keyword_matches").prefix_with("MATERIALIZED")
    return Question.id.in_(select(kw_cte.c.question_id))


def _literal_substring_pattern(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _options_text_ilike(pattern: str) -> ColumnElement[bool]:
    options_array = case(
        (
            and_(
                func.jsonb_typeof(Question.options_json) == "object",
                func.jsonb_typeof(Question.options_json["options"]) == "array",
            ),
            Question.options_json["options"],
        ),
        (
            func.jsonb_typeof(Question.options_json) == "array",
            Question.options_json,
        ),
        else_=func.jsonb_build_array(),
    )
    elements = func.jsonb_array_elements(options_array).table_valued(
        column("value", JSONB)
    )
    option_text = case(
        (
            func.jsonb_typeof(elements.c.value) == "object",
            elements.c.value["text"].astext,
        ),
        (
            func.jsonb_typeof(elements.c.value) == "string",
            elements.c.value[()].astext,
        ),
        else_=None,
    )
    return and_(
        Question.options_search_text.is_not(None),
        Question.options_search_text.ilike(pattern, escape="\\"),
        exists(
            select(1)
            .select_from(elements)
            .where(option_text.ilike(pattern, escape="\\"))
        ),
    )


async def question_or_404(db, question_id: uuid.UUID, *, for_update=False, follow_merge=False) -> Question:
    """只有显式读取可以跟随旧题号，写请求仍须提供当前题 ID 和版本。"""
    statement = select(Question)
    if follow_merge:
        original = Question.__table__.alias("original_question")
        target = select(func.coalesce(original.c.merged_into_id, original.c.id)).where(
            original.c.id == question_id
        ).scalar_subquery()
        statement = statement.where(Question.id == target)
    else:
        statement = statement.where(Question.id == question_id)
    if for_update:
        statement = statement.with_for_update()
    question = await db.scalar(statement)
    if question is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Question not found")
    return question


async def list_questions(
    db,
    *,
    q=None,
    subject=None,
    question_type=None,
    english_question_kind=None,
    english_reading_passage: ReadingPassage | None = None,
    grade=None,
    semester=None,
    exam_year=None,
    exam_year_max=None,
    region=None,
    school=None,
    exam_type=None,
    source_title: str | None = None,
    answer_text_status: TextPresence | None = None,
    solution_text_status: TextPresence | None = None,
    knowledge_state: MetadataState | None = None,
    difficulty_state: MetadataState | None = None,
    quality_status=None,
    processing_status=None,
    textbook_node: list[str] | None = None,
    textbook_scope: TextbookScope = "primary",
    textbook_state: TextbookState | None = None,
    include_textbook_counts: bool = False,
    search_mode="keyword",
    sort_by: Literal["name", "created_at"] = "created_at",
    sort_order: Literal["asc", "desc"] = "desc",
    page=1,
    page_size=20,
):
    """筛选、排序并分页查询正式题，附带试卷数、展示题号与来源列表。"""
    sort_columns = {"name": Question.stem_text, "created_at": Question.created_at}
    sort_column = sort_columns.get(sort_by)
    if sort_column is None or sort_order not in ("asc", "desc"):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "Invalid question sort parameters")
    ordering = (
        (sort_column.asc(), Question.id.asc())
        if sort_order == "asc"
        else (sort_column.desc(), Question.id.desc())
    )
    paper_count = (
        select(func.count(PaperQuestion.id))
        .where(PaperQuestion.question_id == Question.id)
        .correlate(Question)
        .scalar_subquery()
    )
    processing = func.coalesce(latest_status(Question.id), "pending")
    has_answer_text = Question.has_answer_text
    has_solution_text = Question.has_solution_text
    chapter_filter = textbook_predicate(textbook_node or [], textbook_scope, textbook_state)
    # 分页总数及教材统计将查询嵌入 Core 子查询，必须在嵌入前限定有效题。
    statement = select(Question).where(Question.merged_into_id.is_(None))
    if processing_status:
        statement = statement.where(processing_status_predicate(processing_status))
    if english_reading_passage is not None:
        if english_question_kind not in (None, READING) or question_type not in (None, "subjective"):
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "英语阅读篇别仅限阅读理解题组")
        english_question_kind = READING
    if english_question_kind is not None:
        if subject is not None and shanghai_rollout_subject_code(subject) != "english":
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "英语笔试题型仅限英语学科")
        subject = "english"
        statement = statement.where(Question.english_question_kind == english_question_kind)
    rollout_subject = shanghai_rollout_subject_code(subject)
    rollout_filter = rollout_subject is not None
    if search_mode not in ("keyword", "semantic"):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "检索模式不受支持")
    if search_mode == "semantic":
        if rollout_filter:
            raise BusinessError(
                ErrorCode.METADATA_SCOPE_UNSUPPORTED,
                f"{subject_zh_name(rollout_subject)}题库暂未开放依赖数学初加工的语义检索，请使用关键词检索",
            )
        if not q or not q.strip():
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "语义检索需要输入查询内容")
        vector, space = await semantic_query(db, q)
        statement = statement.join(
            QuestionProcessingResult, QuestionProcessingResult.question_id == Question.id,
        ).where(in_retrieval_space(space))
        ordering = (QuestionProcessingResult.embedding.cosine_distance(vector).asc(), Question.id.asc())
    elif q:
        statement = statement.where(_keyword_match_predicate(q))
    if subject is not None:
        statement = statement.where(
            Question.subject == (rollout_subject if rollout_subject is not None else subject)
        )
    if question_type is not None:
        statement = statement.where(Question.question_type == question_type)
    if quality_status is not None:
        statement = statement.where(Question.quality_status == quality_status)
    for status, has_text in (
        (answer_text_status, has_answer_text),
        (solution_text_status, has_solution_text),
    ):
        if status is not None:
            statement = statement.where(
                has_text.is_(True) if status == "present" else has_text.is_(False)
            )
    if knowledge_state is not None:
        statement = statement.where(
            _metadata_state_predicate(
                knowledge_state, Question.knowledge_review_status, Question.knowledge_applicability,
                Question.current_knowledge_assessment_id,
            )
        )
    if difficulty_state is not None:
        statement = statement.where(
            _metadata_state_predicate(
                difficulty_state, Question.difficulty_review_status, Question.difficulty_applicability,
                Question.current_difficulty_assessment_id,
            )
        )
    from app.services.papers.queries import paper_source_predicates

    source_predicates = paper_source_predicates(
        grade=grade if rollout_filter else None,
        semester=semester,
        exam_year=exam_year,
        exam_year_max=exam_year_max,
        region=region,
        school=school,
        exam_type=exam_type,
    )
    if grade is not None and not rollout_filter:
        source_predicates.append(
            or_(
                Paper.grade == grade,
                and_(Question.subject.notin_(tuple(SHANGHAI_ROLLOUT_SUBJECTS)), Question.grade == grade),
            )
        )
    source_title = source_title.strip() if source_title else None
    if source_title:
        source_predicates.append(
            Paper.paper_title.ilike(_literal_substring_pattern(source_title), escape="\\")
        )
    if source_predicates:
        if rollout_subject is not None:
            source_predicates.append(Paper.subject == rollout_subject)
        statement = statement.where(
            exists(
                select(PaperQuestion.id)
                .join(Paper, Paper.id == PaperQuestion.paper_id)
                .where(
                    PaperQuestion.question_id == Question.id,
                    *source_predicates,
                )
            )
        )
    passages = None
    if english_reading_passage is not None:
        # 先缩小到符合其余筛选条件的阅读题，再按完整来源卷核对篇别，最后计数、分页。
        reading_ids = list(await db.scalars(statement.with_only_columns(Question.id)))
        passages = await formal_reading_passages(db, reading_ids)
        statement = statement.where(passage_filter(passages, english_reading_passage))
    counts = None
    if include_textbook_counts:
        state_filter = textbook_predicate([], textbook_scope, textbook_state)
        count_base = statement.where(state_filter) if state_filter is not None else statement
        counts = await textbook_counts(db, count_base, textbook_scope)
    if chapter_filter is not None:
        statement = statement.where(chapter_filter)
    total = await db.scalar(select(func.count()).select_from(statement.subquery()))
    rows = (
        await db.execute(
            statement.add_columns(
                paper_count.label("paper_count"),
                processing.label("processing_status"),
                has_answer_text.label("has_answer_text"),
                has_solution_text.label("has_solution_text"),
            )
            .order_by(*ordering)
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    ).all()
    question_ids = [row[0].id for row in rows]
    display_numbers = await _paper_numbers(db, question_ids)
    sources = await _paper_sources(db, question_ids)
    if passages is None:
        passages = await formal_reading_passages(db, [row[0].id for row in rows if row[0].english_question_kind == READING])
    textbook = await textbook_views(db, question_ids, summary=True)
    return {
        "items": [
            {
                **serialize_question(
                    question,
                    paper_count=count,
                    summary=True,
                    question_no=display_numbers.get(question.id),
                ),
                "sources": sources.get(question.id, []),
                "processing_status": state,
                **({"english_reading_passage": passages[question.id]} if question.id in passages else {}),
                "textbook": textbook.get(question.id) or unlinked(),
                "has_answer_text": has_answer,
                "has_solution_text": has_solution,
            }
            for question, count, state, has_answer, has_solution in rows
        ],
        "total": total or 0,
        "search_mode": search_mode,
        **({"textbook_counts": counts} if counts is not None else {}),
    }


async def question_detail(db, question_id: uuid.UUID, *, paper_id: uuid.UUID | None = None):
    # Keep the question row stable while the projection reads its related
    # paper count and normalized figure references.
    """返回正式题详情：配图、试卷数与展示题号。"""
    question = await question_or_404(db, question_id, for_update=True, follow_merge=True)
    paper_count = await db.scalar(
        select(func.count(PaperQuestion.id)).where(
            PaperQuestion.question_id == question.id
        )
    )
    figures = await question_figure_values(db, question.id)
    display_numbers = await _paper_numbers(db, [question.id])
    textbook = (await textbook_views(db, [question.id])).get(question.id) or unlinked()
    return {
        **await question_passage_fields(db, question, paper_id=paper_id),
        **serialize_question(question, paper_count=paper_count or 0, figures=figures,
                             question_no=display_numbers.get(question.id)),
        "textbook": textbook,
        **({"merged_from_id": question_id} if question.id != question_id else {}),
    }


async def paper_original(db, question_id: uuid.UUID, paper_id: uuid.UUID, source_order: int):
    """按试卷题次的原始建题凭证取答解，归档记录不参与当前 AI 结果与难度展示。"""
    source = await db.scalar(
        select(Question).select_from(PaperQuestion)
        .join(AuditEvent, and_(
            AuditEvent.entity_type == "question_candidate", AuditEvent.action == "question.published",
            AuditEvent.entity_id == PaperQuestion.candidate_id, AuditEvent.candidate_id == PaperQuestion.candidate_id,
            AuditEvent.paper_id == PaperQuestion.paper_id, AuditEvent.import_job_id == PaperQuestion.linked_by_job_id,
        ))
        .join(Question, and_(Question.id == AuditEvent.question_id,
                             Question.created_by_job_id == PaperQuestion.linked_by_job_id))
        .where(PaperQuestion.question_id == question_id, PaperQuestion.paper_id == paper_id,
               PaperQuestion.source_order == source_order, Question.merged_into_id == question_id)
        .execution_options(include_merged_questions=True)
    )
    if source is None:
        return None
    provenance = question_content_provenance(source)
    original = {"id": source.id, "figures": source.figures, "content_provenance": provenance,
                "stem_text": source.stem_text, "options_json": source.options_json}
    for name in ("answer", "analysis", "solution", "key_point"):
        field = name + "_text"
        original[field] = None if (provenance.get(name) or {}).get("source") == "ai_generated" else getattr(source, field)
    return original


async def question_papers(db, question_id: uuid.UUID):
    """返回引用该题的试卷列表。"""
    question_id = (await question_or_404(db, question_id, follow_merge=True)).id
    rows = (
        await db.execute(
            select(PaperQuestion, Paper)
            .join(Paper, Paper.id == PaperQuestion.paper_id)
            .where(PaperQuestion.question_id == question_id)
            .order_by(Paper.exam_year.desc().nullslast(), Paper.created_at.desc())
        )
    ).all()
    return {
        "items": [
            {
                "paper_id": paper.id,
                "paper_title": paper.paper_title,
                "source_order": relation.source_order,
                "question_no": relation.question_no,
                "source_citation": source_citation(paper),
                "exam_year": paper.exam_year,
                "region": paper.region,
                "school": paper.school,
                "exam_type": paper.exam_type,
            }
            for relation, paper in rows
        ]
    }


async def duplicate_candidates(db, question_id: uuid.UUID):
    """返回被判为重复于该题的候选题列表。"""
    question_id = (await question_or_404(db, question_id, follow_merge=True)).id
    rows = (
        await db.execute(
            select(QuestionCandidate, Paper)
            .join(ImportJob, ImportJob.id == QuestionCandidate.import_job_id)
            .join(Paper, Paper.id == ImportJob.paper_id)
            .where(QuestionCandidate.duplicate_of_question_id == question_id)
            .order_by(QuestionCandidate.created_at.desc(), QuestionCandidate.id.desc())
        )
    ).all()
    return {
        "items": [
            {
                "id": candidate.id,
                "paper_id": paper.id,
                "paper_title": paper.paper_title,
                "question_no": candidate.question_no,
                "question_type": candidate.question_type.value,
                "stem_text": candidate.stem_text,
                "status": candidate.status.value,
                "duplicate_similarity": (
                    float(candidate.duplicate_similarity)
                    if candidate.duplicate_similarity is not None
                    else None
                ),
                "duplicate_evidence": candidate.duplicate_evidence,
                "created_at": candidate.created_at,
            }
            for candidate, paper in rows
        ]
    }


async def similar_questions(db, question_id: uuid.UUID, *, limit=10):
    """按向量检索与正式题相似的其它题目，绑定不可用时返回空列表。"""
    source_question = await question_or_404(db, question_id, follow_merge=True)
    question_id = source_question.id
    namespace_owner = await db.scalar(
        select(ModelBinding).where(
            ModelBinding.purpose == QUESTION_EMBEDDING_PURPOSE,
            ModelBinding.status == ModelBindingStatus.active,
        )
    )
    if namespace_owner is None:
        raise BusinessError(
            ErrorCode.MODEL_NOT_CONFIGURED,
            "Active embedding binding is unavailable",
        )
    if namespace_owner.embedding_namespace_state != TRUSTED_EMBEDDING_NAMESPACE:
        raise BusinessError(
            ErrorCode.EMBEDDING_NAMESPACE_QUARANTINED,
            "Embedding namespace is quarantined; retry after repair completes",
            details={"retryable": False, "reprocess_required": True},
        )
    source_embedding = await db.scalar(
        select(QuestionEmbedding).where(
            QuestionEmbedding.question_id == question_id,
            QuestionEmbedding.embedding_version
            == namespace_owner.embedding_version,
        )
    )
    if source_embedding is None:
        return {"items": [], "embedding_version": None}
    distance = QuestionEmbedding.embedding.cosine_distance(
        source_embedding.embedding
    ).label("distance")
    rows = (
        await db.execute(
            select(Question, distance)
            .join(QuestionEmbedding, QuestionEmbedding.question_id == Question.id)
            .where(
                Question.id != question_id,
                Question.subject == source_question.subject,
                QuestionEmbedding.embedding_version
                == source_embedding.embedding_version,
            )
            .order_by(distance, Question.id)
            .limit(limit)
        )
    ).all()
    return {
        "items": [
            {
                **serialize_question(question, summary=True),
                "similarity": max(0.0, min(1.0, 1.0 - float(row_distance))),
                "structural_match": (
                    question.question_type is source_question.question_type
                ),
                "differences": {
                    "question_type": (
                        None
                        if question.question_type is source_question.question_type
                        else {
                            "source": source_question.question_type.value,
                            "target": question.question_type.value,
                        }
                    ),
                    "has_options": bool(question.options_json)
                    != bool(source_question.options_json),
                },
            }
            for question, row_distance in rows
        ],
        "embedding_version": source_embedding.embedding_version,
    }


async def question_audit_events(db, question_id: uuid.UUID):
    """返回与正式题相关的审计事件列表。"""
    question_id = (await question_or_404(db, question_id, follow_merge=True)).id
    events = (
        await db.scalars(
            select(AuditEvent)
            .where(
                or_(
                    AuditEvent.question_id == question_id,
                    (AuditEvent.entity_type == "question")
                    & (AuditEvent.entity_id == question_id),
                )
            )
            .order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc())
        )
    ).all()
    return {
        "items": [
            {
                "id": event.id,
                "action": event.action,
                "actor_user_id": event.actor_user_id,
                "actor_role": event.actor_role,
                "changes": event.changes,
                "reason": event.reason,
                "evidence": event.evidence,
                "created_at": event.created_at,
            }
            for event in events
        ]
    }


async def _paper_sources(
    db, question_ids: list[uuid.UUID]
) -> dict[uuid.UUID, list[dict[str, uuid.UUID | str]]]:
    """批量读取当前页题目的来源；同题同卷去重，按试卷 ID 稳定排序。"""
    if not question_ids:
        return {}
    rows = (
        await db.execute(
            select(
                PaperQuestion.question_id,
                Paper.id,
                Paper.paper_title,
                Paper.source_provider,
                Paper.exam_year,
                Paper.region,
                Paper.school,
                Paper.grade,
                Paper.semester,
                Paper.exam_type,
            )
            .join(Paper, Paper.id == PaperQuestion.paper_id)
            .where(PaperQuestion.question_id.in_(question_ids))
            .distinct()
            .order_by(PaperQuestion.question_id, Paper.exam_year.desc().nullslast(), Paper.id)
        )
    ).all()
    grouped: dict[uuid.UUID, list[dict[str, uuid.UUID | str | int | None]]] = {}
    for question_id, paper_id, paper_title, source_provider, exam_year, region, school, grade, semester, exam_type in rows:
        grouped.setdefault(question_id, []).append(
            {
                "paper_id": paper_id,
                "paper_title": paper_title,
                "source_provider": source_provider,
                "exam_year": exam_year,
                "region": region,
                "school": school,
                "grade": grade,
                "semester": semester,
                "exam_type": exam_type,
            }
        )
    return grouped


async def _paper_numbers(db, question_ids: list[uuid.UUID]) -> dict[uuid.UUID, str]:
    """只用同一正式题的全部试卷引用中一致的原卷题号作为展示依据。"""
    if not question_ids:
        return {}
    rows = (
        await db.execute(
            select(PaperQuestion.question_id, PaperQuestion.question_no).where(
                PaperQuestion.question_id.in_(question_ids)
            )
        )
    ).all()
    grouped: dict[uuid.UUID, set[str | None]] = {}
    for question_id, number in rows:
        grouped.setdefault(question_id, set()).add(number)
    return {
        key: next(iter(numbers))
        for key, numbers in grouped.items()
        if len(numbers) == 1 and None not in numbers
    }


_FIGURES_FROM_MODEL = object()


def serialize_question(
    question: Question,
    *,
    paper_count=0,
    summary=False,
    figures=_FIGURES_FROM_MODEL,
    question_no: str | None = None,
):
    """把正式题序列化为接口返回结构，可选摘要或详情字段。"""
    result = {
        "id": question.id,
        "question_number": question.question_number,
        "question_type": question.question_type.value,
        "english_question_kind": getattr(question, "english_question_kind", None),
        "stem_text": strip_original_question_no(question.stem_text, question_no),
        "quality_status": question.quality_status.value,
        "content_provenance": question_content_provenance(question),
        "subject": question.subject,
        "stage": question.stage,
        "grade": question.grade,
        "difficulty_score": question.difficulty_score,
        "knowledge_review_status": question.knowledge_review_status,
        "knowledge_applicability": question.knowledge_applicability,
        "difficulty_review_status": question.difficulty_review_status,
        "difficulty_applicability": question.difficulty_applicability,
        "difficulty_label": question.difficulty_label,
        "paper_count": paper_count,
        "version": question.version,
        "created_at": question.created_at,
        "updated_at": question.updated_at,
    }
    if summary:
        # 引文包含原始解析或答案；摘要绝不携带全文定位。
        result["content_provenance"].pop("presentation", None)
    else:
        result.update(
            {
                "options_json": question.options_json,
                "answer_text": question.answer_text,
                "analysis_text": question.analysis_text,
                "solution_text": question.solution_text,
                "key_point_text": question.key_point_text,
                "notes_text": question.notes_text,
                "formulas": question.formulas,
                "figures": (
                    question.figures
                    if figures is _FIGURES_FROM_MODEL
                    else figures or None
                ),
                "content_fingerprint": question.content_fingerprint,
                "knowledge_points": question.knowledge_points,
            }
        )
    return with_english_group(result)
