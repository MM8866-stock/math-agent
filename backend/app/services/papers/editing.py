"""试卷元数据编辑事务。"""

from sqlalchemy import select

from app.api.dependencies import Identity
from app.models import ImportJob, Paper, PaperQuestion
from app.services.audit import append_audit_event
from app.services.imports.query_contracts import active_import_job_clause
from app.services.subjects import (
    ENGLISH_HIGH_SCHOOL_GRADES,
    ENGLISH_SUBJECT,
    HIGH_SCHOOL_STAGE,
    SHANGHAI_REGION,
    is_english_subject,
    normalize_subject_code,
    same_subject,
)
from app.utils.errors import BusinessError, ErrorCode


def assert_version(paper: Paper, version: int) -> None:
    """校验试卷版本号，不一致时抛版本冲突。"""
    if paper.version != version:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "Paper version conflict")


async def _validate_paper_patch(db, paper: Paper, values: dict) -> dict:
    patched = dict(values)
    if "subject" in patched:
        if patched["subject"] is None or not str(patched["subject"]).strip():
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "subject must not be blank")
        normalized_subject = normalize_subject_code(patched["subject"])
        if is_english_subject(normalized_subject):
            patched["subject"] = ENGLISH_SUBJECT
        if not same_subject(paper.subject, patched["subject"]):
            has_linked_questions = (
                await db.scalar(
                    select(PaperQuestion.id).where(PaperQuestion.paper_id == paper.id).limit(1)
                )
                is not None
            )
            if has_linked_questions or paper.current_result_job_id is not None:
                raise BusinessError(
                    ErrorCode.VERSION_CONFLICT,
                    "已关联正式题目或已有生效导入结果的试卷不能单边修改学科",
                )
            has_active_job = (
                await db.scalar(
                    select(ImportJob.id)
                    .where(ImportJob.paper_id == paper.id, active_import_job_clause())
                    .limit(1)
                )
                is not None
            )
            if has_active_job:
                raise BusinessError(
                    ErrorCode.VERSION_CONFLICT,
                    "存在进行中导入任务的试卷不能修改学科",
                )

    effective_subject = patched.get("subject", paper.subject)
    if is_english_subject(effective_subject):
        switching_to_english = "subject" in patched and not same_subject(paper.subject, ENGLISH_SUBJECT)
        if "grade" in patched or switching_to_english:
            raw_grade = patched.get("grade", paper.grade)
            cleaned_grade = (raw_grade or "").strip() if isinstance(raw_grade, str) else ""
            if cleaned_grade not in ENGLISH_HIGH_SCHOOL_GRADES:
                raise BusinessError(
                    ErrorCode.VALIDATION_ERROR,
                    "上海高中英语试卷年级必须为高一、高二或高三",
                )
            patched["grade"] = cleaned_grade
        if "stage" in patched or switching_to_english:
            raw_stage = patched.get("stage", paper.stage)
            cleaned_stage = (raw_stage or "").strip() if isinstance(raw_stage, str) else ""
            if switching_to_english and not cleaned_stage:
                patched["stage"] = HIGH_SCHOOL_STAGE
            elif cleaned_stage in {"high_school", "高中"} or cleaned_stage.casefold() == "high_school":
                patched["stage"] = HIGH_SCHOOL_STAGE
            else:
                raise BusinessError(
                    ErrorCode.VALIDATION_ERROR,
                    "上海高中英语试卷学段必须为 high_school",
                )
        if "region" in patched or switching_to_english:
            raw_region = patched.get("region", paper.region)
            cleaned_region = (raw_region or "").strip() if isinstance(raw_region, str) else ""
            if switching_to_english and not cleaned_region:
                patched["region"] = SHANGHAI_REGION
            elif cleaned_region == "上海市":
                patched["region"] = SHANGHAI_REGION
            elif cleaned_region.startswith(SHANGHAI_REGION):
                patched["region"] = cleaned_region
            else:
                raise BusinessError(
                    ErrorCode.VALIDATION_ERROR,
                    "上海高中英语试卷地区必须为上海或上海各区",
                )
    return patched


async def update_paper(db, *, paper: Paper, values: dict, identity: Identity) -> Paper:
    """更新试卷字段并记录变更审计，返回更新后的试卷。"""
    values = await _validate_paper_patch(db, paper, values)
    changes = {}
    for field, value in values.items():
        old_value = getattr(paper, field)
        if old_value != value:
            changes[field] = {"old": old_value, "new": value}
            setattr(paper, field, value)
    await append_audit_event(
        db,
        entity_type="paper",
        entity_id=paper.id,
        action="paper.updated",
        actor=identity,
        changes=changes or None,
        context={"paper_id": paper.id},
    )
    await db.flush()
    return paper
