"""重处理计划与全新子任务行为的测试。"""
import uuid
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select
from app.api.dependencies import Identity, UserRole
from app.models import ImportBatch, ImportJob, ImportJobStage, ImportJobStatus, ImportJobType, Paper, QuestionCandidate, CandidateStatus, QuestionType
from app.services.imports import execution_config, reprocessing
from app.services.imports.recognition import PIPELINE_ZJW_QUESTION
from app.utils.errors import BusinessError


@pytest.mark.parametrize("requested", [None, PIPELINE_ZJW_QUESTION])
def test_zjw_plan_always_fresh(requested):
    """校验重处理计划总是走逐题重新取材，不沿用父任务的识别产物。"""
    # 「全新」不再由计划里的 copy_parent_snapshot / freeze_new 标记表达（e0ef9259 已移除这两个
    # 字段），改由 _create_zjw_reprocess 的结构保证：子任务的 stage_states / stage_outputs 一律为空，
    # 由下方 test_fresh_child_without_pdf_preserves_parent_and_human_content 覆盖。
    assert reprocessing.reprocess_plan({"pipeline_version": PIPELINE_ZJW_QUESTION}, requested, "reparse") == {
        "pipeline_version": PIPELINE_ZJW_QUESTION}


@pytest.mark.parametrize("parent,requested,mode", [(PIPELINE_ZJW_QUESTION, None, "resplit"), ("legacy_markdown", PIPELINE_ZJW_QUESTION, "reparse"), (PIPELINE_ZJW_QUESTION, "legacy_markdown", "reparse")])
def test_no_implicit_pipeline_switch(parent, requested, mode):
    """校验不会隐式切换流水线版本。"""
    with pytest.raises(BusinessError): reprocessing.reprocess_plan({"pipeline_version": parent}, requested, mode)


@pytest.mark.asyncio
async def test_fresh_child_without_pdf_preserves_parent_and_human_content(clean_business_tables, db_session, monkeypatch):
    """校验无 PDF 的全新子任务保留父任务与人工内容。"""
    db = db_session
    owner = uuid.UUID("00000000-0000-0000-0000-000000000001")
    batch = ImportBatch(created_by=owner, source="zjw", input_payload={})
    paper = Paper(paper_title="reprocess", subject="math", source_provider="zjw", source_url="https://zujuan.xkw.com/11p123.html")
    db.add_all([batch, paper]); await db.flush()
    parent = ImportJob(batch_id=batch.id, paper_id=paper.id, job_type=ImportJobType.initial_import,
        current_stage=ImportJobStage.routing, status=ImportJobStatus.succeeded,
        stage_inputs={"pipeline_version": PIPELINE_ZJW_QUESTION, "source_edition": "student", "source_url": paper.source_url},
        stage_states={"extracting_questions": {"status": "succeeded"}}, stage_outputs={"zjw_questions": {"old": "cached"}})
    db.add(parent); await db.flush()
    candidate = QuestionCandidate(import_job_id=parent.id, source_order=1, question_type=QuestionType.subjective,
        stem_text="人工修订", content_fingerprint="a" * 64, status=CandidateStatus.review_required, split_evidence={"human_content_edited": True})
    db.add(candidate); await db.commit()
    frozen = {"pipeline_version": PIPELINE_ZJW_QUESTION, "source_edition": "student", "review_mode": "manual", "extract_binding": {"id": "new"}}
    freeze = AsyncMock(return_value=frozen)
    # create_reprocess_job 不再直接调用 freeze_region_selection：配置解析统一走
    # execution_config.inherit_config（在函数体内导入，所以补丁要打在定义模块上才生效）。
    monkeypatch.setattr(execution_config, "inherit_config", freeze)
    child = await reprocessing.create_reprocess_job(db, job_id=parent.id, mode="reparse", configuration_mode="inherit", identity=Identity(user_id=owner, role=UserRole.admin))
    assert child.parent_job_id == parent.id and child.current_stage == ImportJobStage.extracting_questions
    assert child.stage_outputs == {} and child.stage_states == {}
    assert child.stage_inputs["extract_binding"] == {"id": "new"}
    assert child.stage_inputs["source_edition"] == "student"
    await db.refresh(candidate); await db.refresh(parent); await db.refresh(paper)
    assert candidate.stem_text == "人工修订" and candidate.split_evidence == {"human_content_edited": True}
    assert parent.stage_outputs == {"zjw_questions": {"old": "cached"}}
    assert parent.status == ImportJobStatus.succeeded and paper.current_result_job_id is None
    assert list(await db.scalars(select(QuestionCandidate).where(QuestionCandidate.import_job_id == child.id))) == []
    freeze.assert_awaited_once()
