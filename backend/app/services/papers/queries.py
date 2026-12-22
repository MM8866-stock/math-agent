"""试卷资源查询投影。"""

import uuid
from datetime import datetime
from typing import Literal

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import load_only

from app.models import (
    AuditEvent,
    ImportJob,
    Paper,
    PaperQuestion,
    Question,
    QuestionCandidate,
    QuestionSolutionSource,
)
from app.services.papers.metadata_inference import resolve_school_search_terms
from app.services.questions.english_group import with_english_group
from app.services.questions.english_passage import READING, formal_reading_passages
from app.services.questions.normalization import strip_original_question_no
from app.services.questions.solution_sources import annotated_job_clause, published_target_clause
from app.utils.errors import BusinessError, ErrorCode


async def paper_or_404(db, paper_id: uuid.UUID, *, for_update: bool = False) -> Paper:
    """按 ID 取试卷，不存在抛 404；可选加行锁。"""
    statement = select(Paper).where(Paper.id == paper_id)
    if for_update:
        statement = statement.with_for_update()
    paper = await db.scalar(statement)
    if paper is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Paper not found")
    return paper


def paper_source_predicates(
    *,
    grade=None,
    semester=None,
    exam_year=None,
    exam_year_max=None,
    region=None,
    school=None,
    exam_type=None,
) -> list:
    """构造试卷维度通用筛选条件；选「上海」时同时匹配精确到区的「上海*区」。"""
    predicates: list = []
    if grade is not None:
        predicates.append(Paper.grade == grade)
    if semester is not None:
        predicates.append(Paper.semester == semester)
    if exam_year is not None:
        predicates.append(Paper.exam_year == exam_year)
    if exam_year_max is not None:
        predicates.append(Paper.exam_year <= exam_year_max)
    if region is not None:
        if region == "上海":
            predicates.append(Paper.region.startswith("上海"))
        else:
            predicates.append(Paper.region == region)
    school_terms = resolve_school_search_terms(school)
    if school_terms:
        school_clauses = []
        for term in school_terms:
            escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            school_clauses.append(Paper.school.ilike(f"%{escaped}%", escape="\\"))
        predicates.append(school_clauses[0] if len(school_clauses) == 1 else or_(*school_clauses))
    if exam_type is not None:
        predicates.append(Paper.exam_type == exam_type)
    return predicates


async def list_papers(
    db,
    *,
    q=None,
    subject=None,
    grade=None,
    semester=None,
    exam_year=None,
    exam_year_max=None,
    region=None,
    school=None,
    exam_type=None,
    source=None,
    created_from: datetime | None = None,
    created_to: datetime | None = None,
    sort_by: Literal["name", "created_at"] = "created_at",
    sort_order: Literal["asc", "desc"] = "desc",
    page=1,
    page_size=20,
):
    """按筛选与排序分页查询已入库试卷，时间范围含起点、不含终点。"""
    for field_name, value in (("created_from", created_from), ("created_to", created_to)):
        if value is not None and value.utcoffset() is None:
            raise BusinessError(
                ErrorCode.VALIDATION_ERROR, f"{field_name} must be timezone-aware"
            )
    if created_from is not None and created_to is not None and created_from >= created_to:
        raise BusinessError(
            ErrorCode.VALIDATION_ERROR, "created_from must be earlier than created_to"
        )
    sort_columns = {"name": Paper.paper_title, "created_at": Paper.created_at}
    sort_column = sort_columns.get(sort_by)
    if sort_column is None or sort_order not in ("asc", "desc"):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "Invalid paper sort parameters")
    ordering = (
        (sort_column.asc(), Paper.id.asc())
        if sort_order == "asc"
        else (sort_column.desc(), Paper.id.desc())
    )
    # 试卷库只收录已经导入成功的试卷。成功收尾时才会写入 current_result_job_id。
    statement = select(Paper).where(Paper.current_result_job_id.is_not(None))
    if q:
        escaped = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        pattern = f"%{escaped}%"
        statement = statement.where(
            or_(
                Paper.paper_title.ilike(pattern, escape="\\"),
                Paper.source_title.ilike(pattern, escape="\\"),
                Paper.original_filename.ilike(pattern, escape="\\"),
            )
        )
    for column, value in ((Paper.subject, subject), (Paper.source_provider, source)):
        if value is not None:
            statement = statement.where(column == value)
    for predicate in paper_source_predicates(
        grade=grade,
        semester=semester,
        exam_year=exam_year,
        exam_year_max=exam_year_max,
        region=region,
        school=school,
        exam_type=exam_type,
    ):
        statement = statement.where(predicate)
    if created_from is not None:
        statement = statement.where(Paper.created_at >= created_from)
    if created_to is not None:
        statement = statement.where(Paper.created_at < created_to)
    total = await db.scalar(select(func.count()).select_from(statement.subquery()))
    question_count = (
        select(func.count(PaperQuestion.id))
        .where(PaperQuestion.paper_id == Paper.id)
        .correlate(Paper)
        .scalar_subquery()
    )
    rows = (
        await db.execute(
            statement.add_columns(question_count)
            .order_by(*ordering)
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    ).all()
    return {
        "items": [serialize_paper(paper, question_count=count or 0) for paper, count in rows],
        "total": total or 0,
    }


async def paper_detail(db, paper_id: uuid.UUID):
    """返回试卷详情（含题目数量）。"""
    paper = await paper_or_404(db, paper_id)
    question_count = await db.scalar(
        select(func.count(PaperQuestion.id)).where(PaperQuestion.paper_id == paper.id)
    )
    return serialize_paper(paper, detail=True, question_count=question_count or 0)


async def paper_questions(db, paper_id: uuid.UUID):
    """返回试卷的题目列表及其与候选题的关联。"""
    await paper_or_404(db, paper_id)
    rows = (
        await db.execute(
            select(PaperQuestion, Question, QuestionCandidate, ImportJob.id, QuestionSolutionSource.id)
            .options(
                load_only(PaperQuestion.source_order, PaperQuestion.question_no),
                load_only(Question.question_number, Question.question_type, Question.stem_text,
                          Question.english_question_kind, Question.quality_status),
                load_only(QuestionCandidate.status, QuestionCandidate.duplicate_of_question_id),
            )
            .join(Question, Question.id == PaperQuestion.question_id)
            .join(Paper, Paper.id == PaperQuestion.paper_id)
            .outerjoin(
                QuestionCandidate,
                QuestionCandidate.id == PaperQuestion.candidate_id,
            )
            .outerjoin(
                ImportJob,
                and_(
                    ImportJob.id == func.coalesce(PaperQuestion.linked_by_job_id, QuestionCandidate.import_job_id),
                    annotated_job_clause(),
                ),
            )
            .outerjoin(
                QuestionSolutionSource,
                and_(
                    QuestionSolutionSource.question_id == PaperQuestion.question_id,
                    QuestionSolutionSource.candidate_id == PaperQuestion.candidate_id,
                    QuestionCandidate.import_job_id == ImportJob.id,
                    published_target_clause(),
                ),
            )
            .where(PaperQuestion.paper_id == paper_id)
            .order_by(PaperQuestion.source_order, PaperQuestion.id)
        )
    ).all()
    passages = await formal_reading_passages(
        db, [row[1].id for row in rows if row[1].english_question_kind == READING], paper_id=paper_id,
    )
    return {
        "items": [
            with_english_group({
                **({"english_reading_passage": passages[question.id]} if question.id in passages else {}),
                "question_id": question.id,
                "question_number": question.question_number,
                "source_order": relation.source_order,
                "question_no": relation.question_no,
                "has_zjw_annotated_source": annotated_job_id is not None,
                "solution_source_id": source_id,
                "question_type": question.question_type.value,
                "stem_text": strip_original_question_no(question.stem_text, relation.question_no),
                **({"english_question_kind": question.english_question_kind} if question.english_question_kind else {}),
                "quality_status": question.quality_status.value,
                "candidate_id": candidate.id if candidate is not None else None,
                "candidate_status": (
                    candidate.status.value if candidate is not None else None
                ),
                "duplicate_of_question_id": (
                    candidate.duplicate_of_question_id
                    if candidate is not None
                    else None
                ),
            })
            for relation, question, candidate, annotated_job_id, source_id in rows
        ]
    }


async def processing_history(db, paper_id: uuid.UUID):
    """返回试卷的导入任务处理历史。"""
    paper = await paper_or_404(db, paper_id)
    jobs = (
        await db.scalars(
            select(ImportJob)
            .where(ImportJob.paper_id == paper.id)
            .order_by(ImportJob.created_at.desc(), ImportJob.id.desc())
        )
    ).all()
    return {
        "items": [
            {
                "id": job.id,
                "job_type": job.job_type.value,
                "status": job.status.value,
                "stage": job.current_stage.value if job.current_stage else None,
                "progress": float(job.progress),
                "error_code": job.error_code,
                "parent_job_id": job.parent_job_id,
                "is_current_result": job.id == paper.current_result_job_id,
                "started_at": job.started_at,
                "finished_at": job.finished_at,
                "created_at": job.created_at,
            }
            for job in jobs
        ]
    }


async def paper_audit_events(db, paper_id: uuid.UUID):
    """返回与试卷相关的审计事件列表。"""
    await paper_or_404(db, paper_id)
    events = (
        await db.scalars(
            select(AuditEvent)
            .where(
                or_(
                    AuditEvent.paper_id == paper_id,
                    (AuditEvent.entity_type == "paper")
                    & (AuditEvent.entity_id == paper_id),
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


def serialize_paper(paper: Paper, *, detail=False, question_count=0):
    """把试卷序列化为接口返回结构，可选附带详情字段。"""
    result = {
        "id": paper.id,
        "paper_title": paper.paper_title,
        "source_provider": paper.source_provider,
        "source_title": paper.source_title,
        "original_filename": paper.original_filename,
        "subject": paper.subject,
        "stage": paper.stage,
        "grade": paper.grade,
        "semester": paper.semester,
        "exam_year": paper.exam_year,
        "region": paper.region,
        "school": paper.school,
        "exam_type": paper.exam_type,
        "source_citation": source_citation(paper),
        "question_count": question_count,
        "current_result_job_id": paper.current_result_job_id,
        "version": paper.version,
        "created_at": paper.created_at,
        "updated_at": paper.updated_at,
    }
    if detail:
        result["source_info"] = {
            "source_external_id": paper.source_external_id,
            "source_title": paper.source_title,
            "original_filename": paper.original_filename,
            "source_url": paper.source_url,
            "canonical_url": paper.canonical_url,
            "standard_file_id": paper.standard_file_id,
            "content_hash": paper.content_hash,
        }
    return result


def source_citation(paper: Paper) -> str | None:
    """由年份、地区与考试类型拼出试卷来源说明，无内容时返回 None。"""
    parts = []
    if paper.exam_year is not None:
        parts.append(f"{paper.exam_year}年")
    if paper.region:
        parts.append(paper.region)
    if paper.exam_type:
        parts.append(paper.exam_type)
    return "".join(parts) or None
