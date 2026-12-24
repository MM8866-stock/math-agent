"""独立当前模型审核恢复（仅审核）的独立验收。

本轮合同（独立当前模型审核恢复）：
- 原冻结审核模型不可用（或模型调用失败）后，管理员可用**当前绑定**显式恢复，
  但只审核：不重提取、不重算向量、不查重、不路由、不发布。
- 候选须为未人工触碰/未批准/未发布、记录失败且问题码全部属于
  {ai_review_model_unavailable, ai_review_call_failed}；其它失败码一律拒绝。
- 原 job 的 succeeded 待审可见性在恢复期间保留，failed job 不因此获得审批权限；
  人工编辑与历史审计保留，人工终审原子废止恢复且不被迟到还原覆盖。
- 同一 operation 幂等、并发只接纳一个、非管理员 403、快照被篡改失败安全。
- 重复/迟到消息不能推进原下游管线；取消、接管、重开裁剪审核后不得被旧 marker 截获。

``_confirmed_candidates`` 会真实执行 MinerU/定位/识别同步阶段，不能在事件循环里跑，
因此准备数据的异步用例统一用 ``_build`` 在线程中建库。
"""

from __future__ import annotations

import asyncio
import copy
import json
import threading
import time
import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from app.models import (
    AuditEvent,
    ImportBatch,
    ImportBatchItem,
    ImportBatchItemStatus,
    ImportJob,
    ImportJobStage,
    ImportJobStatus,
    ImportJobType,
    ModelBinding,
    ModelBindingStatus,
    ModelProvider,
    ModelProviderModel,
    ModelProviderRevision,
    Paper,
    PaperQuestion,
    QuestionCandidate,
)
from app.models.question_embedding import QuestionEmbedding
from app.models.process_policy import ProcessPolicy
from app.services.imports.ai_review import current_ai_review_passed, is_ai_review_retryable, run_ai_review
from app.services.imports.ai_review_recovery import (
    RECOVERY_STATE,
    recover_with_current_model,
    recovery_pipeline_state,
)
from app.services.imports.batch_execution import sync_item_from_job
from app.services.imports.embedding_snapshot import freeze_embedding_binding_snapshot_sync
from app.services.imports.ai_review_contract import _nonblank, canonical_hash
from app.services.imports.ai_review_transcription_v6 import TRANSCRIPTION_V6_SCHEMA
from app.services.imports.ai_review_config import REVIEW_PURPOSE
from app.services.settings.model_bindings import _chat_version_lock
from app.models.model_purpose_control import ModelPurposeControl
from app.services.imports.stages.prepare_pdf import ImportStageError
from app.services.questions.review import candidate_for_mutation, candidate_for_read
from app.services.questions.source_review import _store_question_review
from app.utils.errors import BusinessError, ErrorCode
from tests import conftest
from tests.committed_support import (  # noqa: F401
    committed_case as _committed_case,
    committed_module_baseline,
)
from tests.conftest import TEST_DB_SYNC_URL, TestSessionLocal, USER_ID
from tests.mineru_region_fixtures import ADMIN
from tests.test_ai_review_engine import (
    _confirmed_candidates,
    _seed_review_binding,
)


@pytest.fixture
def sessions(committed_case):
    """提供复用测试库引擎的同步 sessionmaker，供各提交态用例隔离执行并在用例后清理。"""
    return conftest._get_sync_session_factory()
RECOVER_URL = "/api/v1/imports/{job_id}/ai-review/recover-current-model"
MODEL_UNAVAILABLE = "ai_review_model_unavailable"
CALL_FAILED = "ai_review_call_failed"


# ------------------------------------------------------------------ 数据准备


def _set_issues(session, candidate_id, codes) -> None:
    """只改审核记录的问题码，保持记录与候选仍匹配（用于构造真实失败形态）。"""

    candidate = session.get(QuestionCandidate, candidate_id, populate_existing=True)
    evidence = dict(candidate.split_evidence or {})
    record = dict(evidence.get("ai_review") or {})
    record["status"] = "failed"
    record["issues"] = [{"code": code, "message": code} for code in codes]
    evidence["ai_review"] = record
    candidate.split_evidence = evidence
    session.flush()


def _mark_embedding_failed(session, job_id, *, code="EMBEDDING_FAILED") -> None:
    job = session.get(ImportJob, job_id, populate_existing=True)
    states = dict(job.stage_states or {})
    states["embedding"] = {
        "status": "failed", "finished_at": "2026-10-15T00:00:00+00:00",
        "error": {"code": code, "message": "题目向量生成失败", "retryable": True},
    }
    job.stage_states = states
    job.status = ImportJobStatus.failed
    job.current_stage = ImportJobStage.embedding
    job.error_code = code
    job.error_detail = {"message": "题目向量生成失败", "retryable": True}
    session.commit()


def _mark_awaiting_review(session, job_id) -> None:
    """生产形态：原任务 succeeded/routing，待人工审核（review-only 的可见性基线）。"""

    job = session.get(ImportJob, job_id, populate_existing=True)
    now = "2026-10-15T00:00:00+00:00"
    states = dict(job.stage_states or {})
    states["embedding"] = {"status": "succeeded", "progress": 1.0, "finished_at": now}
    states["deduplicating"] = {"status": "succeeded", "progress": 1.0, "finished_at": now}
    states["routing"] = {"status": "succeeded", "progress": 1.0, "finished_at": now}
    states["question_review"] = {
        "status": "pending", "policy": "ai-exception-review-v1",
        "summary": "AI 已通过 0 题，2 题需人工审核", "pending_count": 2, "automatic_count": 0,
    }
    job.stage_states = states
    outputs = dict(job.stage_outputs or {})
    outputs["question_review"] = {
        "status": "pending", "policy": "ai-exception-review-v1",
        "summary": "AI 已通过 0 题，2 题需人工审核", "pending_count": 2, "automatic_count": 0,
    }
    job.stage_outputs = outputs
    job.status = ImportJobStatus.succeeded
    job.current_stage = ImportJobStage.routing
    job.finished_at = datetime(2026, 10, 15, tzinfo=UTC)
    job.error_code = None
    job.error_detail = None
    session.commit()


def _add_review_binding(session, *, model_name="test/question_review_b", config_version=9002,
                        commit=True) -> ModelBinding:
    provider = ModelProvider(
        display_name=f"ai-review-current-{uuid.uuid4()}",
        provider_type="custom",
        api_base_url="https://example.invalid/v1",
        api_key_ciphertext=b"fake-ciphertext",
        api_key_mask="***",
        is_enabled=True,
        version=1,
        created_by=USER_ID,
        updated_by=USER_ID,
    )
    session.add(provider)
    session.flush()
    revision = ModelProviderRevision(
        provider_id=provider.id,
        provider_version=provider.version,
        provider_type=provider.provider_type,
        api_base_url=provider.api_base_url,
        api_key_ciphertext=provider.api_key_ciphertext,
        api_key_mask=provider.api_key_mask,
        model_configs=[{
            "id": model_name, "supports_images": True,
            "supports_chat": True, "max_output_tokens": 32768,
        }],
        created_by=USER_ID,
    )
    session.add(revision)
    session.add(ModelProviderModel(
        provider_id=provider.id, model_id=model_name, display_name=model_name,
        context_window=128000, max_output_tokens=32768,
        supports_images=True, supports_chat=True,
    ))
    session.flush()
    binding = ModelBinding(
        purpose="question_review",
        provider_id=provider.id,
        provider_revision_id=revision.id,
        model_name=model_name,
        parameters={"timeout_seconds": 30, "supports_images": True, "max_output_tokens": 4096},
        config_version=config_version,
        status=ModelBindingStatus.active,
        is_enabled=True,
        created_by=USER_ID,
        updated_by=USER_ID,
    )
    session.add(binding)
    if commit:
        session.commit()
    else:
        session.flush()
    return binding


def _set_review_purpose_control(session, present: bool) -> None:
    """测试库截断后按迁移基线处理 question_review 用途控制行（生产缺失该行）。"""

    existing = session.scalar(
        select(ModelPurposeControl).where(ModelPurposeControl.purpose == REVIEW_PURPOSE)
    )
    if present and existing is None:
        session.add(ModelPurposeControl(purpose=REVIEW_PURPOSE, mode="legacy", generation=0, corpus_revision=0))
    elif not present and existing is not None:
        session.delete(existing)
    session.commit()


def _forbidden_reviewer(request):  # pragma: no cover - 触发即测试失败
    raise AssertionError("reviewer must not be called")


def _v6_response(request, *, corrections=(), issues=(), field_checks=None,
                 source_content=None, unresolved=(), content_checks=None) -> dict:
    """构造真实请求形状的 transcription-v6 响应（服务端默认协议）。"""

    candidate = request["candidate"]
    image_ids = [image["image_id"] for image in request["images"]]
    checks = {name: "not_applicable" for name in
              ("stem_text", "options_json", "answer_text", "solution_text", "figures", "notes_text", "formulas")}
    checks["stem_text"] = "ok"
    source = {"answer": "absent", "solution": "absent", "notes": "absent"}
    for source_key, field in (("answer", "answer_text"), ("solution", "solution_text"), ("notes", "notes_text")):
        if _nonblank(candidate.get(field)):
            source[source_key] = "present"
            checks[field] = "ok"
    if candidate.get("question_type") == "choice" or candidate.get("options_json"):
        checks["options_json"] = "ok"
    if candidate.get("formulas"):
        checks["formulas"] = "ok"
    figures_required = bool(candidate.get("figures")) or bool(request["bundle"].get("figure_assets")) or any(
        image.get("role", "").startswith("figure:") for image in request["images"]
    )
    if figures_required:
        checks["figures"] = "ok"
    content = {"source_completeness": "complete", "transcription": "consistent",
               "figure_correspondence": "consistent" if figures_required else "not_applicable"}
    checks.update(field_checks or {})
    source.update(source_content or {})
    content.update(content_checks or {})
    return {
        "schema_version": TRANSCRIPTION_V6_SCHEMA,
        "candidate_id": request["candidate_id"],
        "bundle_hash": request["bundle_hash"],
        "input_content_hash": request["input_content_hash"],
        "inspected_image_ids": image_ids,
        "content_checks": content,
        "source_content": source,
        "field_checks": checks,
        "corrections": list(corrections),
        "unresolved": list(unresolved),
        "source_conflicts": [],
        "issues": list(issues),
        "solution_regeneration": None,
    }


def _v6_pass(request) -> dict:
    return _v6_response(request)


def _v6_correction(request, *, field="stem_text", value="（模型建议的题干内容）") -> dict:
    """模型建议修改正文：应被降级交人工，绝不应用到候选。"""

    return _v6_response(
        request,
        field_checks={field: "incorrect"},
        corrections=[{
            "field": field, "value": value, "source": "original", "certainty": "confirmed",
            "reason": "原图印刷内容与候选不一致",
            "evidence": {"image_ids": [request["images"][0]["image_id"]], "observation": "原图与候选不一致"},
        }],
    )


def _build(session, tmp_path, monkeypatch, *, variant="succeeded",
           codes=(MODEL_UNAVAILABLE,), human_touched=False, system_approval=False,
           seed_control=True):
    """构造「原审核模型不可用、待人工审核」的真实任务，并切换当前绑定。

    variant="succeeded" 对应生产（原任务 succeeded/routing、question_review pending）；
    variant="failed" 对应向量阶段失败的任务。返回跨会话可用的纯值。
    """

    _set_review_purpose_control(session, seed_control)
    seeded, job_id, candidates, _gateway = _confirmed_candidates(session, tmp_path, monkeypatch)
    _seed_review_binding(session, session.get(ImportJob, job_id))
    job = session.get(ImportJob, job_id, populate_existing=True)
    inputs = dict(job.stage_inputs or {})
    if not inputs.get("embedding_binding_snapshot"):
        inputs["embedding_binding_snapshot"] = freeze_embedding_binding_snapshot_sync(session)
        job.stage_inputs = inputs
        session.commit()

    run_ai_review(session, job_id, reviewer=lambda request: (_ for _ in ()).throw(OSError("injected transport failure")))
    session.expire_all()
    job = session.get(ImportJob, job_id, populate_existing=True)
    old_snapshot = dict(job.stage_inputs["ai_review"]["binding"])
    old_binding = session.get(ModelBinding, uuid.UUID(old_snapshot["binding_id"]))
    old_model_name = old_binding.model_name

    for row in candidates:
        _set_issues(session, row.id, codes)
    if human_touched:
        target = session.get(QuestionCandidate, candidates[0].id)
        evidence = dict(target.split_evidence or {})
        evidence["human_content_edited"] = True
        target.split_evidence = evidence
    if system_approval:
        target = session.get(QuestionCandidate, candidates[1].id)
        evidence = dict(target.split_evidence or {})
        evidence["system_approval"] = {"at": "2026-10-15T00:00:00+00:00"}
        target.split_evidence = evidence

    old_binding.is_enabled = False
    old_binding.status = ModelBindingStatus.retired
    if variant == "failed":
        _mark_embedding_failed(session, job_id)
    else:
        _mark_awaiting_review(session, job_id)
    current = _add_review_binding(session)
    session.commit()

    job = session.get(ImportJob, job_id, populate_existing=True)
    original = {
        "status": job.status.value,
        "current_stage": job.current_stage.value,
        "progress": job.progress,
        "finished_at": job.finished_at,
        "error_code": job.error_code,
        "error_detail": copy.deepcopy(job.error_detail),
        "celery_task_id": job.celery_task_id,
    }
    return {
        "job_id": job_id,
        "paper_id": job.paper_id,
        "old_job_id": seeded["old_job_id"],
        "candidate_ids": [row.id for row in candidates],
        "filled_id": candidates[0].id,
        "blank_id": candidates[1].id,
        "old_binding_id": uuid.UUID(old_snapshot["binding_id"]),
        "old_model_name": old_model_name,
        "new_binding_id": current.id,
        "new_model_name": current.model_name,
        "new_config_version": current.config_version,
        "inputs_text": json.dumps(job.stage_inputs, sort_keys=True, default=str),
        "embedding_snapshot_text": json.dumps(job.stage_inputs.get("embedding_binding_snapshot"), sort_keys=True, default=str),
        "original": original,
        "variant": variant,
    }


async def _prepare(tmp_path, monkeypatch, **kwargs):
    def build():
        engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
        try:
            with sessionmaker(bind=engine, expire_on_commit=False)() as session:
                return _build(session, tmp_path, monkeypatch, **kwargs)
        finally:
            engine.dispose()

    return await asyncio.to_thread(build)


async def _submit(job_id, operation, *, identity=ADMIN):
    async with TestSessionLocal() as db:
        return await recover_with_current_model(db, job_id=job_id, operation_id=operation, identity=identity)


async def _execute(job_id, reviewer, *, expect_error=None):
    """在线程里跑真实 run_ai_review；返回捕获的异常（如有）。"""

    def run():
        engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
        try:
            with sessionmaker(bind=engine, expire_on_commit=False)() as session:
                try:
                    run_ai_review(session, job_id, reviewer=reviewer)
                except Exception as exc:  # noqa: BLE001 - 测试需要拿到真实异常类型
                    session.rollback()
                    return exc
                return None
        finally:
            engine.dispose()

    error = await asyncio.to_thread(run)
    if expect_error is None:
        assert error is None, error
    else:
        assert isinstance(error, expect_error), error
    return error


def _read(job_id):
    engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
    try:
        with sessionmaker(bind=engine, expire_on_commit=False)() as session:
            job = session.get(ImportJob, job_id, populate_existing=True)
            candidates = list(session.scalars(
                select(QuestionCandidate).where(QuestionCandidate.import_job_id == job_id)
                .order_by(QuestionCandidate.source_order)
            ))
            return job, candidates
    finally:
        engine.dispose()


def _marker(job_id) -> dict:
    job, _ = _read(job_id)
    return dict((job.stage_states or {}).get(RECOVERY_STATE) or {})


def _record(candidate) -> dict:
    return dict((candidate.split_evidence or {}).get("ai_review") or {})


def _issues(candidate) -> set[str]:
    return {issue.get("code") for issue in _record(candidate).get("issues") or []}


def _audit(job_id, action) -> list[AuditEvent]:
    engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
    try:
        with sessionmaker(bind=engine, expire_on_commit=False)() as session:
            return list(session.scalars(
                select(AuditEvent).where(AuditEvent.import_job_id == job_id, AuditEvent.action == action)
            ))
    finally:
        engine.dispose()


def _counts(job_id):
    engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
    try:
        with sessionmaker(bind=engine, expire_on_commit=False)() as session:
            job = session.get(ImportJob, job_id)
            return len([
                row for row in session.scalars(
                    select(QuestionCandidate).where(QuestionCandidate.import_job_id == job_id)
                )
                if is_ai_review_retryable(row, job, current_model=True)
            ]), len([
                row for row in session.scalars(
                    select(QuestionCandidate).where(QuestionCandidate.import_job_id == job_id)
                )
                if is_ai_review_retryable(row, job)
            ])
    finally:
        engine.dispose()


# ------------------------------------------------------------------ 准入与候选条件


def test_current_model_accepts_model_unavailable_and_call_failed(sessions, tmp_path, monkeypatch):
    """两类真实失败码都算可恢复。"""

    with sessions() as session:
        data = _build(session, tmp_path, monkeypatch, codes=(MODEL_UNAVAILABLE,))
        _set_issues(session, data["blank_id"], [CALL_FAILED])
        session.commit()
        current, technical = _counts(data["job_id"])
        assert current == 2, "两码都应被当前模型恢复接受"
        assert technical == 1, "普通技术重审只接受 call_failed 一题"


def test_system_approval_is_not_human_touch(sessions, tmp_path, monkeypatch):
    """系统凭证（system_approval）不构成人工触碰，不排除候选。"""

    with sessions() as session:
        data = _build(session, tmp_path, monkeypatch, codes=(MODEL_UNAVAILABLE,), system_approval=True)
        assert _counts(data["job_id"])[0] == 2


@pytest.mark.parametrize("code", [
    "ai_review_invalid_response",
    "ai_review_timeout",
    "ai_review_budget_exhausted",
    "ai_review_source_invalid",
    "ai_review_identity_mismatch",
    "ai_review_existing_answer",
    "ai_review_needs_review",
    "ai_review_config_invalid",
])
def test_other_failure_codes_are_never_accepted(sessions, tmp_path, monkeypatch, code):
    """语义、素材、身份、配置等失败不能借当前模型恢复绕过人工判断。"""

    with sessions() as session:
        data = _build(session, tmp_path, monkeypatch, codes=(MODEL_UNAVAILABLE, code))
        assert _counts(data["job_id"])[0] == 0


def test_human_touched_candidate_is_excluded_from_recovery(sessions, tmp_path, monkeypatch):
    with sessions() as session:
        data = _build(session, tmp_path, monkeypatch, human_touched=True)
        assert _counts(data["job_id"])[0] == 1
        job = session.get(ImportJob, data["job_id"], populate_existing=True)
        assert not is_ai_review_retryable(
            session.get(QuestionCandidate, data["filled_id"]), job, current_model=True
        )


def test_failed_job_recovery_gains_no_review_permission(sessions, tmp_path, monkeypatch):
    """failed 原任务可以重审，但不得因此获得原本没有的可见/发布资格。"""

    with sessions() as session:
        data = _build(session, tmp_path, monkeypatch, variant="failed")

    try:
        _job, created = asyncio.run(_submit(data["job_id"], uuid.uuid4()))
    except BusinessError as error:
        assert error.code is ErrorCode.TASK_NOT_RETRYABLE
    else:
        assert created is True
        marker = _marker(data["job_id"])
        assert marker["original_job"]["status"] == "failed"
        job, _ = _read(data["job_id"])
        assert job.status is ImportJobStatus.queued

    async def invisible():
        async with TestSessionLocal() as db:
            with pytest.raises(BusinessError) as error:
                await candidate_for_mutation(db, data["filled_id"], ADMIN)
            assert error.value.code is ErrorCode.DRAFT_NOT_PUBLISHABLE

    asyncio.run(invisible())


def test_missing_review_purpose_binding_is_rejected(sessions, tmp_path, monkeypatch):
    """当前审核用途没有可用绑定时拒绝恢复，不借用其它用途或旧模型。"""

    with sessions() as session:
        data = _build(session, tmp_path, monkeypatch)
        session.execute(
            ModelBinding.__table__.update().where(ModelBinding.id == data["new_binding_id"]).values(is_enabled=False)
        )
        session.commit()
        with pytest.raises(BusinessError) as error:
            asyncio.run(_submit(data["job_id"], uuid.uuid4()))
        assert error.value.code is ErrorCode.RECOGNITION_MODEL_UNAVAILABLE
        assert _marker(data["job_id"]) == {}


# ------------------------------------------------------------------ 提交、幂等与并发


def _set_review_source_levels(session, *, pdf, zjw):
    policy = session.scalar(select(ProcessPolicy).where(
        ProcessPolicy.purpose == REVIEW_PURPOSE,
    ))
    policy.parameters = {**policy.parameters, "pdf_thinking_level": pdf, "zjw_thinking_level": zjw}
    session.commit()


def test_submit_freezes_current_binding_without_reextracting(sessions, tmp_path, monkeypatch):
    """提交把当前绑定冻结进 marker，不重提取、不改原输入与向量快照。"""

    with sessions() as session:
        data = _build(session, tmp_path, monkeypatch)
        _set_review_source_levels(session, pdf="medium", zjw="off")

    job, created = asyncio.run(_submit(data["job_id"], uuid.uuid4()))
    assert created is True

    job, candidates = _read(data["job_id"])
    marker = _marker(data["job_id"])
    assert marker["mode"] == "current_model_review_only"
    assert marker["status"] == "pending"
    assert marker["binding"]["binding_id"] == str(data["new_binding_id"])
    assert marker["binding"]["model_name"] == data["new_model_name"]
    params = marker["binding"]["request_parameters"]
    assert params["thinking_level"] == "medium"
    assert {"pdf_thinking_level", "zjw_thinking_level"}.isdisjoint(params)
    assert marker["binding_fingerprint"] == canonical_hash(marker["binding"])
    assert marker["request_parameters"] == {"max_attempts": 5, "retry_delay_seconds": 10}
    assert sorted(marker["candidate_ids"]) == sorted(str(cid) for cid in data["candidate_ids"])
    assert marker["original_job"]["status"] == "succeeded"
    assert marker["original_job"]["current_stage"] == "routing"
    assert marker["input_fingerprint"] == canonical_hash(job.stage_inputs)
    assert job.status is ImportJobStatus.queued
    assert job.current_stage is ImportJobStage.embedding
    assert job.error_code is None
    assert json.dumps(job.stage_inputs, sort_keys=True, default=str) == data["inputs_text"], "原输入必须逐字节不变"
    assert json.dumps(job.stage_inputs.get("embedding_binding_snapshot"), sort_keys=True, default=str) == data["embedding_snapshot_text"]
    states = job.stage_states
    for stage in ("embedding", "deduplicating", "routing"):
        assert states[stage]["status"] == "succeeded", "仅审核恢复不得重置下游阶段"
        assert "recovery_operation_id" not in states[stage]
    assert states["ai_review"]["status"] == "pending"
    assert states["extracting_questions"]["status"] == "succeeded", "不得重跑抽取"
    for candidate in candidates:
        assert _record(candidate)["status"] == "failed", "提交本身不改审核记录"
        assert _record(candidate)["model"]["binding_id"] == str(data["old_binding_id"])
    old_binding = _read(data["job_id"])[0].stage_inputs["ai_review"]["binding"]
    assert old_binding["binding_id"] == str(data["old_binding_id"]), "冻结的原快照不能被覆盖"


def test_current_model_recovery_uses_zjw_level_and_preserves_old_snapshot(sessions, tmp_path, monkeypatch):
    from app.config import settings
    from tests.test_ai_review_zjw_flow import _extract_zjw, _zjw_v6_response

    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path)
    with sessions() as session:
        job, _paper, candidates = _extract_zjw(session, monkeypatch, question_count=2)
        job_id = job.id
        old_binding = _seed_review_binding(session, job)
        original = copy.deepcopy(job.stage_inputs)
        original["ai_review"]["binding"]["request_parameters"]["thinking_level"] = "high"
        job.stage_inputs = copy.deepcopy(original)
        session.commit()

        def unavailable(_request):
            raise OSError("injected transport failure")

        run_ai_review(session, job_id, reviewer=unavailable)
        for row in candidates:
            assert _issues(row) == {CALL_FAILED}
        retiring = session.get(ModelBinding, uuid.UUID(old_binding["binding_id"]))
        retiring.status = ModelBindingStatus.retired
        retiring.is_enabled = False
        _mark_awaiting_review(session, job_id)
        current = _add_review_binding(session)
        _set_review_source_levels(session, pdf="medium", zjw="off")

    submitted, created = asyncio.run(_submit(job_id, uuid.uuid4()))
    assert created is True
    assert submitted.stage_inputs == original
    binding = _marker(job_id)["binding"]
    assert binding["binding_id"] == str(current.id)
    assert binding["request_parameters"]["thinking_level"] == "off"
    assert {"pdf_thinking_level", "zjw_thinking_level"}.isdisjoint(binding["request_parameters"])

    asyncio.run(_execute(job_id, _zjw_v6_response))
    reloaded, reviewed = _read(job_id)
    assert reloaded.stage_inputs == original
    assert _marker(job_id)["status"] == "succeeded"
    assert len(reviewed) == 2
    assert all(current_ai_review_passed(row, reloaded) for row in reviewed)


def test_same_operation_is_idempotent(sessions, tmp_path, monkeypatch):
    with sessions() as session:
        data = _build(session, tmp_path, monkeypatch)

    operation = uuid.uuid4()
    _job, first = asyncio.run(_submit(data["job_id"], operation))
    marker_first = _marker(data["job_id"])
    _job, second = asyncio.run(_submit(data["job_id"], operation))
    assert first is True and second is False
    assert _marker(data["job_id"]) == marker_first


def test_different_operation_while_active_conflicts(sessions, tmp_path, monkeypatch):
    with sessions() as session:
        data = _build(session, tmp_path, monkeypatch)

    asyncio.run(_submit(data["job_id"], uuid.uuid4()))
    with pytest.raises(BusinessError) as error:
        asyncio.run(_submit(data["job_id"], uuid.uuid4()))
    assert error.value.code is ErrorCode.IDEMPOTENCY_CONFLICT


def test_concurrent_submissions_accept_exactly_one(sessions, tmp_path, monkeypatch):
    with sessions() as session:
        data = _build(session, tmp_path, monkeypatch)

    first, second = uuid.uuid4(), uuid.uuid4()

    async def race():
        results = await asyncio.gather(
            _submit(data["job_id"], first), _submit(data["job_id"], second), return_exceptions=True
        )
        return results

    results = asyncio.run(race())
    accepted = [item for item in results if isinstance(item, tuple) and item[1] is True]
    conflicts = [item for item in results if isinstance(item, BusinessError)]
    assert len(accepted) == 1 and len(conflicts) == 1
    assert conflicts[0].code is ErrorCode.IDEMPOTENCY_CONFLICT
    assert _marker(data["job_id"])["status"] == "pending"


def test_old_operation_stays_idempotent_after_new_round(sessions, tmp_path, monkeypatch):
    """旧 operation 永久幂等：新一 operations 结束后重放旧请求不写状态。"""

    with sessions() as session:
        data = _build(session, tmp_path, monkeypatch)

    old_operation = uuid.uuid4()
    asyncio.run(_submit(data["job_id"], old_operation))

    # 让本轮失败退出，再用新 operation 发起下一轮。
    engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
    try:
        with sessionmaker(bind=engine, expire_on_commit=False)() as session:
            job = session.get(ImportJob, data["job_id"], populate_existing=True)
            states = dict(job.stage_states)
            marker = dict(states[RECOVERY_STATE])
            marker.update(status="failed", pipeline_finished_at="2026-10-15T00:00:00+00:00",
                          stop_reason="execution_failed", finished_at="2026-10-15T00:00:00+00:00")
            states[RECOVERY_STATE] = marker
            job.stage_states = states
            job.status = ImportJobStatus.succeeded
            job.current_stage = ImportJobStage.routing
            session.commit()
    finally:
        engine.dispose()

    new_operation = uuid.uuid4()
    _job, created = asyncio.run(_submit(data["job_id"], new_operation))
    assert created is True
    marker_new = _marker(data["job_id"])
    assert marker_new["operation_id"] == str(new_operation)
    assert marker_new["_history"][-1]["operation_id"] == str(old_operation)

    _job, replay = asyncio.run(_submit(data["job_id"], old_operation))
    assert replay is False
    assert _marker(data["job_id"]) == marker_new, "旧 operation 重放不能改写当前 marker"


# ------------------------------------------------------------------ 仅审核执行


def test_review_only_run_updates_status_without_publishing_or_touching_content(sessions, tmp_path, monkeypatch):
    """真实执行：审核结果更新状态，但不发布、不覆盖正文、不触发下游。"""

    with sessions() as session:
        data = _build(session, tmp_path, monkeypatch)

    before_job, before_candidates = _read(data["job_id"])
    before_inputs = json.dumps(before_job.stage_inputs, sort_keys=True, default=str)
    before_outputs = json.dumps(before_job.stage_outputs, sort_keys=True, default=str)
    before_contents = {
        row.id: (row.answer_text, row.solution_text, (row.split_evidence or {}).get("content_hash"))
        for row in before_candidates
    }
    asyncio.run(_submit(data["job_id"], uuid.uuid4()))

    models: list[dict] = []

    def reviewer(request):
        models.append(copy.deepcopy(request.get("model") or {}))
        return _v6_pass(request)

    asyncio.run(_execute(data["job_id"], reviewer))

    job, candidates = _read(data["job_id"])
    marker = _marker(data["job_id"])
    assert marker["status"] == "succeeded"
    assert marker["pipeline_finished_at"]
    assert marker["results"]
    assert recovery_pipeline_state(job) is None
    assert job.status is ImportJobStatus(before_job.status)
    assert job.current_stage is ImportJobStage(before_job.current_stage)
    assert job.finished_at == before_job.finished_at
    assert job.error_code == before_job.error_code
    assert job.progress == before_job.progress
    assert json.dumps(job.stage_inputs, sort_keys=True, default=str) == before_inputs, "仅审核不得改写冻结输入"
    assert json.dumps(job.stage_outputs, sort_keys=True, default=str) == before_outputs, "仅审核不得产出下游结果"
    assert all(model["binding_id"] == str(data["new_binding_id"]) for model in models)
    assert all(model["model_name"] == data["new_model_name"] for model in models)

    for row in candidates:
        assert _record(row)["status"] == "passed", _record(row)["issues"]
        assert _issues(row) == set()
        assert _record(row)["_history"][-1]["status"] == "failed"
        assert _record(row)["_history"][-1]["model"]["binding_id"] == str(data["old_binding_id"])
        assert _record(row)["model"]["binding_id"] == str(data["new_binding_id"])
    for row in candidates:
        answer, solution, evidence_hash = before_contents[row.id]
        assert (row.answer_text, row.solution_text) == (answer, solution)
        assert (row.split_evidence or {}).get("content_hash") == evidence_hash
        assert row.status is not None and row.status.value != "approved", "仅审核不能批准候选"
        assert (row.split_evidence or {}).get("published_question_id") in (None, "")
    assert job.stage_states["ai_review"]["status"] == "succeeded"
    assert job.stage_states["ai_review"]["passed_count"] == 2
    assert job.stage_states["ai_review"]["failed_count"] == 0

    finished = _audit(data["job_id"], "import.ai_review_current_model_recovery_finished")
    assert len(finished) == 1 and finished[0].actor_role == "system"
    requested = _audit(data["job_id"], "import.ai_review_current_model_recovery_requested")
    assert len(requested) == 1 and requested[0].actor_user_id == ADMIN.user_id

    # 下游一律未执行：没有向量、没有正式题/试卷关系、没有查重或路由结果。
    engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
    try:
        with sessionmaker(bind=engine, expire_on_commit=False)() as session:
            assert session.scalar(
                select(func.count()).select_from(QuestionEmbedding).where(
                    QuestionEmbedding.candidate_id.in_([row.id for row in candidates])
                )
            ) == 0
            assert session.scalar(
                select(func.count()).select_from(PaperQuestion).where(
                    PaperQuestion.candidate_id.in_([row.id for row in candidates])
                )
            ) == 0
    finally:
        engine.dispose()


def test_review_only_downgrades_content_changes_to_human(sessions, tmp_path, monkeypatch):
    """模型建议改正文时降级 needs_review 交人工，不应用建议内容。"""

    with sessions() as session:
        data = _build(session, tmp_path, monkeypatch)

    _job, before_candidates = _read(data["job_id"])
    before = {row.id: (row.answer_text, row.solution_text) for row in before_candidates}
    asyncio.run(_submit(data["job_id"], uuid.uuid4()))

    asyncio.run(_execute(data["job_id"], _v6_correction))

    _job, candidates = _read(data["job_id"])
    assert candidates
    for row in candidates:
        assert _record(row)["status"] == "needs_review", _record(row)["issues"]
        assert "ai_review_correction_requires_human" in _issues(row)
        answer, solution = before[row.id]
        assert (row.answer_text, row.solution_text) == (answer, solution)
        assert row.split_evidence.get("published_question_id") in (None, "")


def test_review_only_protects_human_edits_and_audit_history(sessions, tmp_path, monkeypatch):
    """人工编辑/已发布候选不进范围，恢复后内容与历史审计保持不变。"""

    with sessions() as session:
        data = _build(session, tmp_path, monkeypatch, human_touched=True)

    before_job, before_candidates = _read(data["job_id"])
    edited_before = {
        row.id: json.dumps(row.split_evidence, sort_keys=True, default=str) for row in before_candidates
    }
    asyncio.run(_submit(data["job_id"], uuid.uuid4()))
    marker = _marker(data["job_id"])
    assert str(data["filled_id"]) not in marker["candidate_ids"], "人工编辑候选不得被重审"
    assert str(data["blank_id"]) in marker["candidate_ids"]

    asyncio.run(_execute(data["job_id"], _v6_pass))

    _job, after_candidates = _read(data["job_id"])
    for row in after_candidates:
        if row.id == data["filled_id"]:
            assert json.dumps(row.split_evidence, sort_keys=True, default=str) == edited_before[row.id]
        else:
            assert _record(row)["status"] == "passed", _record(row)["issues"]
    requested = _audit(data["job_id"], "import.ai_review_current_model_recovery_requested")
    assert requested and requested[0].actor_role == "admin"


def test_review_only_retries_with_frozen_budget(sessions, tmp_path, monkeypatch):
    """冻结预算 5 次、延迟 10 秒；基础设施失败按冻结预算重试，不刷新原快照。"""

    with sessions() as session:
        data = _build(session, tmp_path, monkeypatch)

    sleeps: list[float] = []
    monkeypatch.setattr(time, "sleep", lambda seconds: sleeps.append(seconds))
    asyncio.run(_submit(data["job_id"], uuid.uuid4()))

    calls = {"n": 0}

    def reviewer(request):
        calls["n"] += 1
        if calls["n"] == 1:
            raise OSError("injected transport failure")
        return _v6_pass(request)

    asyncio.run(_execute(data["job_id"], reviewer))

    _job, candidates = _read(data["job_id"])
    filled = next(row for row in candidates if row.id == data["filled_id"])
    assert calls["n"] >= 2
    assert _record(filled)["status"] == "passed", _record(filled)["issues"]
    assert _record(filled)["model_calls"] == 2
    assert _record(filled)["_effective_request_parameters"]["max_attempts"] == 5
    assert _record(filled)["_effective_request_parameters"]["retry_delay_seconds"] == 10
    assert sleeps and 0 < sleeps[0] <= 10


def test_review_only_budget_exhaustion_fails_safely(sessions, tmp_path, monkeypatch):
    """持续基础设施失败耗尽预算后安全失败，任务恢复原状态、不写正文。"""

    with sessions() as session:
        data = _build(session, tmp_path, monkeypatch)

    sleeps: list[float] = []
    monkeypatch.setattr(time, "sleep", lambda seconds: sleeps.append(seconds))
    asyncio.run(_submit(data["job_id"], uuid.uuid4()))
    _before_job, before_candidates = _read(data["job_id"])
    before = {row.id: (row.answer_text, row.solution_text) for row in before_candidates}

    asyncio.run(_execute(data["job_id"], lambda request: (_ for _ in ()).throw(OSError("transport down"))))

    job, candidates = _read(data["job_id"])
    marker = _marker(data["job_id"])
    assert marker["status"] == "failed"
    assert marker["error"]["code"] == "AI_REVIEW_FAILED"
    assert marker["pipeline_finished_at"]
    assert job.status is ImportJobStatus(data["original"]["status"])
    assert job.current_stage is ImportJobStage(data["original"]["current_stage"])
    assert sleeps, "重试之间必须等待冻结的退避时间"
    for row in candidates:
        assert _record(row)["status"] == "failed"
        assert CALL_FAILED in _issues(row)
        assert _record(row)["model_calls"] == 5
        assert (row.answer_text, row.solution_text) == before[row.id]


def test_review_only_fails_safe_when_current_binding_disabled(sessions, tmp_path, monkeypatch):
    """执行前当前绑定被停用：安全失败，不回落旧模型、不写通过结果。"""

    with sessions() as session:
        data = _build(session, tmp_path, monkeypatch)

    asyncio.run(_submit(data["job_id"], uuid.uuid4()))
    engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
    try:
        with sessionmaker(bind=engine, expire_on_commit=False)() as session:
            binding = session.get(ModelBinding, data["new_binding_id"])
            binding.is_enabled = False
            session.commit()
    finally:
        engine.dispose()

    asyncio.run(_execute(data["job_id"], _forbidden_reviewer))

    job, candidates = _read(data["job_id"])
    marker = _marker(data["job_id"])
    assert marker["status"] == "failed"
    assert marker["error"]["code"] == "AI_REVIEW_FAILED"
    assert marker["pipeline_finished_at"]
    assert job.status is ImportJobStatus(data["original"]["status"])
    for row in candidates:
        assert _record(row)["status"] == "failed"
        assert MODEL_UNAVAILABLE in _issues(row)
        assert _record(row)["model"]["binding_id"] == str(data["new_binding_id"])


def test_review_only_hot_swaps_when_active_binding_switched(sessions, tmp_path, monkeypatch):
    """4befb1b1 热切换契约：快照冻结后切换当前启用审核绑定，执行阶段实时热切换新绑定。"""

    from app.services.imports import ai_review as ai_review_module

    with sessions() as session:
        data = _build(session, tmp_path, monkeypatch)

    asyncio.run(_submit(data["job_id"], uuid.uuid4()))
    with sessions() as session:
        old = session.get(ModelBinding, data["new_binding_id"])
        old.is_enabled = False
        old.status = ModelBindingStatus.retired
        switched = _add_review_binding(
            session,
            model_name="test/question_review_switched",
            config_version=data["new_config_version"] + 1,
        )
        switched_id = switched.id

    seen_calls: list[tuple[uuid.UUID, str, dict]] = []

    def fake_network(_run, model, request, _logical_id, **_kwargs):
        seen_calls.append((model.binding_id, model.model_name, dict(request["model"])))
        return _v6_pass(request)

    monkeypatch.setattr("app.services.imports.recognition._decrypt_text", lambda _: "fake-key")
    monkeypatch.setattr("app.services.imports.recognition._decrypt_headers", lambda _: {})
    monkeypatch.setattr(ai_review_module, "_network_review", fake_network)

    def run_live():
        with sessions() as session:
            run_ai_review(session, data["job_id"])

    asyncio.run(asyncio.to_thread(run_live))

    assert len(seen_calls) == len(data["candidate_ids"])
    assert all(
        binding_id == switched_id
        and model_name == "test/question_review_switched"
        and req_model["binding_id"] == str(switched_id)
        and req_model["model_name"] == "test/question_review_switched"
        for binding_id, model_name, req_model in seen_calls
    )
    job, candidates = _read(data["job_id"])
    assert _marker(data["job_id"])["status"] == "succeeded"
    assert job.status is ImportJobStatus(data["original"]["status"])
    for row in candidates:
        assert _record(row)["status"] == "passed", _record(row)["issues"]


def test_review_only_fails_safe_when_active_binding_missing(sessions, tmp_path, monkeypatch):
    """执行前当前启用审核绑定被删除：安全失败关闭，不得调用模型或写入通过结果。"""

    from app.services.imports import ai_review as ai_review_module

    with sessions() as session:
        data = _build(session, tmp_path, monkeypatch)

    asyncio.run(_submit(data["job_id"], uuid.uuid4()))
    with sessions() as session:
        binding = session.get(ModelBinding, data["new_binding_id"])
        session.delete(binding)
        session.commit()

    monkeypatch.setattr(
        ai_review_module,
        "_network_review",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("network must not be called")),
    )

    def run_live():
        with sessions() as session:
            run_ai_review(session, data["job_id"])

    asyncio.run(asyncio.to_thread(run_live))

    job, candidates = _read(data["job_id"])
    marker = _marker(data["job_id"])
    assert marker["status"] == "failed"
    assert marker["error"]["code"] == "AI_REVIEW_FAILED"
    assert marker["pipeline_finished_at"]
    assert job.status is ImportJobStatus(data["original"]["status"])
    for row in candidates:
        assert _record(row)["status"] == "failed"
        assert MODEL_UNAVAILABLE in _issues(row)


def test_tampered_marker_binding_is_rejected(sessions, tmp_path, monkeypatch):
    """marker 的绑定/指纹被篡改时拒绝执行，且不改任务或审核记录。"""

    with sessions() as session:
        data = _build(session, tmp_path, monkeypatch)

    asyncio.run(_submit(data["job_id"], uuid.uuid4()))
    engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
    try:
        with sessionmaker(bind=engine, expire_on_commit=False)() as session:
            job = session.get(ImportJob, data["job_id"], populate_existing=True)
            states = copy.deepcopy(job.stage_states)
            marker = dict(states[RECOVERY_STATE])
            binding = dict(marker["binding"])
            binding["model_name"] = "tampered/model"
            marker["binding"] = binding
            states[RECOVERY_STATE] = marker
            job.stage_states = states
            session.commit()
    finally:
        engine.dispose()

    before = {row.id: _record(row) for row in _read(data["job_id"])[1]}
    error = asyncio.run(_execute(data["job_id"], _forbidden_reviewer, expect_error=ImportStageError))
    assert error.code == "AI_REVIEW_RECOVERY_INVALID"
    job, candidates = _read(data["job_id"])
    assert job.status is ImportJobStatus.queued
    assert _marker(data["job_id"])["status"] == "pending"
    assert {row.id: _record(row) for row in candidates} == before


# ------------------------------------------------------------------ HTTP 端点


async def test_http_endpoint_accepts_and_dispatches_once(sessions, tmp_path, monkeypatch, client):
    data = await _prepare(tmp_path, monkeypatch)

    operation = uuid.uuid4()
    dispatched: list[str] = []
    monkeypatch.setattr(
        "app.api.imports.dispatch_import_job",
        type("D", (), {"delay": staticmethod(lambda job_id: dispatched.append(str(job_id)))})(),
    )
    response = await client.post(RECOVER_URL.format(job_id=data["job_id"]), json={"operation_id": str(operation)})
    assert response.status_code == 202, response.text
    body = response.json()
    assert body["id"] == str(data["job_id"])
    assert body["status"] == "queued"
    assert body["stage"] == "embedding"
    assert body["ai_review_retryable_count"] == 0
    assert dispatched == [str(data["job_id"])]

    replay = await client.post(RECOVER_URL.format(job_id=data["job_id"]), json={"operation_id": str(operation)})
    assert replay.status_code == 202
    assert dispatched == [str(data["job_id"])], "重复 operation 不得再次派发"
    assert _marker(data["job_id"])["status"] == "pending"


async def test_http_endpoint_requires_admin(sessions, tmp_path, monkeypatch, client, unauthenticated_client):
    data = await _prepare(tmp_path, monkeypatch)

    from app.api.dependencies import Identity, UserRole, get_current_identity
    from app.main import app

    original = app.dependency_overrides[get_current_identity]
    app.dependency_overrides[get_current_identity] = lambda: Identity(
        user_id=USER_ID, role=UserRole.user
    )
    try:
        response = await client.post(
            RECOVER_URL.format(job_id=data["job_id"]), json={"operation_id": str(uuid.uuid4())}
        )
    finally:
        app.dependency_overrides[get_current_identity] = original
    assert response.status_code == 403, response.text
    assert _marker(data["job_id"]) == {}

    from app.main import app as main_app

    saved = main_app.dependency_overrides.pop(get_current_identity, None)
    try:
        anonymous = await unauthenticated_client.post(
            RECOVER_URL.format(job_id=data["job_id"]), json={"operation_id": str(uuid.uuid4())}
        )
    finally:
        if saved is not None:
            main_app.dependency_overrides[get_current_identity] = saved
    assert anonymous.status_code == 401


@pytest.mark.parametrize("body", [{}, {"operation_id": "not-a-uuid"}, {"operation_id": str(uuid.uuid4()), "extra": 1}])
async def test_http_body_validation(sessions, tmp_path, monkeypatch, client, body):
    data = await _prepare(tmp_path, monkeypatch)
    response = await client.post(RECOVER_URL.format(job_id=data["job_id"]), json=body)
    assert response.status_code == 422
    assert _marker(data["job_id"]) == {}


# ------------------------------------------------------------------ 调度：接管、取消、迟到消息


def _patch_dispatch(monkeypatch):
    """把 dispatch 的会话与下游都替换成记录器，只观察路由。"""

    engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    from app.tasks import parse_tasks

    monkeypatch.setattr(parse_tasks, "SyncSessionLocal", factory)
    calls = {"pipeline": [], "review": []}
    monkeypatch.setattr(parse_tasks, "run_import_job", lambda session, job_id: calls["pipeline"].append(job_id) or False)
    monkeypatch.setattr(
        "app.services.imports.ai_review.run_ai_review",
        lambda session, job_id: calls["review"].append(job_id),
    )
    monkeypatch.setattr("app.tasks.batch_tasks.try_dispatch_import_job", lambda *args, **kwargs: None)
    monkeypatch.setattr("app.tasks.batch_tasks.try_advance_batch", lambda *args, **kwargs: None)
    return engine, calls


def test_dispatch_review_only_never_runs_downstream_pipeline(sessions, tmp_path, monkeypatch):
    with sessions() as session:
        data = _build(session, tmp_path, monkeypatch)
    asyncio.run(_submit(data["job_id"], uuid.uuid4()))

    engine, calls = _patch_dispatch(monkeypatch)
    try:
        from app.tasks import parse_tasks

        parse_tasks.dispatch_import_job(str(data["job_id"]))
    finally:
        engine.dispose()
    assert [str(item) for item in calls["review"]] == [str(data["job_id"])]
    assert calls["pipeline"] == [], "仅审核恢复不能推进原下游管线"


def test_dispatch_duplicate_after_finish_is_noop(sessions, tmp_path, monkeypatch):
    """本轮结束后迟到的重复消息不得推进原管线或改写结果。"""

    with sessions() as session:
        data = _build(session, tmp_path, monkeypatch)
    asyncio.run(_submit(data["job_id"], uuid.uuid4()))
    asyncio.run(_execute(data["job_id"], _v6_pass))
    marker_done = _marker(data["job_id"])

    engine, calls = _patch_dispatch(monkeypatch)
    try:
        from app.tasks import parse_tasks

        parse_tasks.dispatch_import_job(str(data["job_id"]))
    finally:
        engine.dispose()
    assert calls["pipeline"] == [] and calls["review"] == []
    assert _marker(data["job_id"]) == marker_done
    job, _ = _read(data["job_id"])
    assert job.status is ImportJobStatus(data["original"]["status"])


def test_dispatch_cancel_restores_original_and_never_runs_review(sessions, tmp_path, monkeypatch):
    """取消后取消标记、恢复原任务状态，不跑审核也不推进管线。"""

    with sessions() as session:
        data = _build(session, tmp_path, monkeypatch)
    asyncio.run(_submit(data["job_id"], uuid.uuid4()))
    engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
    try:
        with sessionmaker(bind=engine, expire_on_commit=False)() as session:
            job = session.get(ImportJob, data["job_id"], populate_existing=True)
            job.cancel_requested = True
            session.commit()
    finally:
        engine.dispose()

    engine, calls = _patch_dispatch(monkeypatch)
    try:
        from app.tasks import parse_tasks

        parse_tasks.dispatch_import_job(str(data["job_id"]))
    finally:
        engine.dispose()
    assert calls["review"] == [] and calls["pipeline"] == []
    job, _ = _read(data["job_id"])
    marker = _marker(data["job_id"])
    assert marker["status"] == "failed"
    assert marker["stop_reason"] in {"manifest_changed", "recovery_stale"}
    assert marker["pipeline_finished_at"]
    assert job.cancel_requested is False
    assert job.status is ImportJobStatus(data["original"]["status"])


def test_takeover_by_newer_result_stops_recovery_without_overwrite(sessions, tmp_path, monkeypatch):
    """被更新任务接管后：迟到执行被拒，停止只回滚本轮且不改写接管结果。"""

    with sessions() as session:
        data = _build(session, tmp_path, monkeypatch)
    asyncio.run(_submit(data["job_id"], uuid.uuid4()))
    engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
    try:
        with sessionmaker(bind=engine, expire_on_commit=False)() as session:
            paper = session.get(Paper, data["paper_id"])
            paper.current_result_job_id = data["job_id"]
            session.commit()
    finally:
        engine.dispose()

    from app.services.imports.stages.prepare_pdf import ImportStageSuperseded

    before = {row.id: _record(row) for row in _read(data["job_id"])[1]}
    asyncio.run(_execute(data["job_id"], _forbidden_reviewer, expect_error=ImportStageSuperseded))
    _job, after = _read(data["job_id"])
    assert {row.id: _record(row) for row in after} == before, "接管后不得写任何审核记录"

    from app.services.imports.ai_review_recovery import stop_review_only

    marker = _marker(data["job_id"])

    def stop():
        engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
        try:
            with sessionmaker(bind=engine, expire_on_commit=False)() as session:
                stop_review_only(session, data["job_id"], marker["operation_id"],
                                 reason="recovery_stale", invalid_only=True)
                session.commit()
        finally:
            engine.dispose()

    asyncio.run(asyncio.to_thread(stop))
    job, _ = _read(data["job_id"])
    marker_after = _marker(data["job_id"])
    assert marker_after["status"] == "failed"
    assert marker_after["stop_reason"] == "recovery_stale"
    assert marker_after["pipeline_finished_at"]
    assert job.status is ImportJobStatus(data["original"]["status"])
    assert job.current_stage is ImportJobStage(data["original"]["current_stage"])
    engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
    try:
        with sessionmaker(bind=engine, expire_on_commit=False)() as session:
            assert session.get(Paper, data["paper_id"]).current_result_job_id == data["job_id"], "接管结果不能被还原覆盖"
    finally:
        engine.dispose()


def test_old_retry_cannot_advance_review_only_job(sessions, tmp_path, monkeypatch):
    """旧的普通 retry 不能在仅审核恢复期间推进原管线。"""

    with sessions() as session:
        data = _build(session, tmp_path, monkeypatch)
    asyncio.run(_submit(data["job_id"], uuid.uuid4()))

    from app.services.imports.control import retry_job

    async def attempt():
        async with TestSessionLocal() as db:
            return await retry_job(db, job_id=data["job_id"], identity=ADMIN)

    with pytest.raises(BusinessError) as error:
        asyncio.run(attempt())
    assert error.value.code is ErrorCode.TASK_NOT_RETRYABLE
    assert _marker(data["job_id"])["status"] == "pending"


# ------------------------------------------------------------------ 可见性与人工终审


async def test_pending_review_only_keeps_candidates_visible_and_editable(sessions, tmp_path, monkeypatch, client):
    """succeeded 待审任务在恢复期间保持可见、可编辑；结束后仍可见。"""

    data = await _prepare(tmp_path, monkeypatch)

    async def visible():
        async with TestSessionLocal() as db:
            await candidate_for_read(db, data["filled_id"], ADMIN)
            await candidate_for_mutation(db, data["filled_id"], ADMIN)

    await visible()
    await _submit(data["job_id"], uuid.uuid4())
    await visible()

    listed = await client.get("/api/v1/reviews", params={"paper_id": str(data["paper_id"])})
    assert listed.status_code == 200, listed.text
    ids = {item["id"] for item in listed.json()["items"]}
    assert {str(cid) for cid in data["candidate_ids"]} <= ids

    await _execute(data["job_id"], _v6_pass)
    await visible()


def test_failed_job_does_not_gain_review_permission(sessions, tmp_path, monkeypatch):
    """failed 原任务即使临时 queued，也不能因此获得审批权限。"""

    with sessions() as session:
        data = _build(session, tmp_path, monkeypatch, variant="failed")

    async def invisible():
        async with TestSessionLocal() as db:
            with pytest.raises(BusinessError) as error:
                await candidate_for_mutation(db, data["filled_id"], ADMIN)
            assert error.value.code is ErrorCode.DRAFT_NOT_PUBLISHABLE

    asyncio.run(invisible())
    asyncio.run(_submit(data["job_id"], uuid.uuid4()))
    asyncio.run(invisible())


def test_human_finalize_invalidates_recovery_and_is_not_overwritten(sessions, tmp_path, monkeypatch):
    """人工终审原子废止恢复；迟到的还原/消息不得覆盖人工定稿。"""

    with sessions() as session:
        data = _build(session, tmp_path, monkeypatch)
    asyncio.run(_submit(data["job_id"], uuid.uuid4()))

    engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
    try:
        with sessionmaker(bind=engine, expire_on_commit=False)() as session:
            job = session.get(ImportJob, data["job_id"], with_for_update=True, populate_existing=True)
            _store_question_review(job, {
                "status": "finalized", "published_count": 0, "rejected_count": 0,
                "automatic_count": 0, "partial": False,
            })
            session.commit()
    finally:
        engine.dispose()

    job, candidates = _read(data["job_id"])
    marker = _marker(data["job_id"])
    assert marker["status"] == "failed"
    assert marker["stop_reason"] == "human_finalized"
    assert marker["pipeline_finished_at"]
    assert job.status is ImportJobStatus(data["original"]["status"])
    assert job.current_stage is ImportJobStage(data["original"]["current_stage"])
    assert (job.stage_outputs or {})["question_review"]["status"] == "finalized"

    engine, calls = _patch_dispatch(monkeypatch)
    try:
        from app.tasks import parse_tasks

        parse_tasks.dispatch_import_job(str(data["job_id"]))
    finally:
        engine.dispose()
    assert calls["review"] == [] and calls["pipeline"] == []

    from app.services.imports.stages.prepare_pdf import ImportStageSuperseded

    asyncio.run(_execute(data["job_id"], _forbidden_reviewer, expect_error=ImportStageSuperseded))
    job, _ = _read(data["job_id"])
    assert (job.stage_outputs or {})["question_review"]["status"] == "finalized", "迟到的还原不能覆盖人工定稿"
    assert job.status is ImportJobStatus(data["original"]["status"])


def test_reopen_regions_invalidates_recovery_and_new_pipeline_proceeds(sessions, tmp_path, monkeypatch):
    """恢复期间真实重开裁剪审核 → 真实重确认后的新主任务不能被旧 marker 截获。"""

    with sessions() as session:
        data = _build(session, tmp_path, monkeypatch)
    asyncio.run(_submit(data["job_id"], uuid.uuid4()))

    engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
    try:
        with sessionmaker(bind=engine, expire_on_commit=False)() as session:
            from app.services.imports.region_review import reopen_regions

            job = session.get(ImportJob, data["job_id"], populate_existing=True)
            revision = (job.stage_outputs or {})["regions"]["revision"]
            reopen_regions(session, data["job_id"], revision, ADMIN)
            session.commit()
    finally:
        engine.dispose()

    job, _ = _read(data["job_id"])
    marker = _marker(data["job_id"])
    assert job.status is ImportJobStatus.awaiting_region_review
    assert marker["pipeline_finished_at"], "重开裁剪审核必须让恢复失效，不能继续截获调度"
    assert marker["stop_reason"] == "region_review_reopened"
    assert marker["recrop_handoff"]["status"] == "active"

    # 真实重确认：任务回到 queued/extracting_questions，调度必须走新的主任务。
    engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
    try:
        with sessionmaker(bind=engine, expire_on_commit=False)() as session:
            from app.services.imports.region_review import confirm_regions, region_detail
            from tests.mineru_region_fixtures import confirm_kwargs

            detail = region_detail(session, data["job_id"], ADMIN)
            accepted = list(detail.get("warning_tokens") or [])
            confirmed = confirm_regions(
                session, data["job_id"], detail["revision"], accepted, ADMIN, **confirm_kwargs(detail)
            )
            assert confirmed["dispatched"] is True
            session.commit()
    finally:
        engine.dispose()

    job, _ = _read(data["job_id"])
    assert job.status is ImportJobStatus.queued
    assert job.current_stage is ImportJobStage.extracting_questions

    engine, calls = _patch_dispatch(monkeypatch)
    try:
        from app.tasks import parse_tasks

        parse_tasks.dispatch_import_job(str(data["job_id"]))
    finally:
        engine.dispose()
    assert calls["review"] == [], "重确认后的新任务不能被旧 marker 截获"
    assert [str(item) for item in calls["pipeline"]] == [str(data["job_id"])]

    # 迟到消息同样不得回写人工编辑。
    _job, candidates = _read(data["job_id"])
    human = {
        row.id: json.dumps(row.split_evidence, sort_keys=True, default=str)
        for row in candidates
    }
    engine, calls = _patch_dispatch(monkeypatch)
    try:
        from app.tasks import parse_tasks

        parse_tasks.dispatch_import_job(str(data["job_id"]))
    finally:
        engine.dispose()
    assert calls["review"] == []
    _job, after = _read(data["job_id"])
    assert {
        row.id: json.dumps(row.split_evidence, sort_keys=True, default=str) for row in after
    } == human


# ------------------------------------------------------------------ manifest 接管准入与旧技术重审的批次同步


def _attach_manifest_item(session, job_id, *, status, link_job=True, link_paper=True):
    """把任务变成 manifest 初次导入，并建一条指向它的批次项。"""

    job = session.get(ImportJob, job_id, populate_existing=True)
    if job.batch_id is None:
        batch = ImportBatch(created_by=ADMIN.user_id, source="zjw", input_payload={})
        session.add(batch)
        session.flush()
        job.batch_id = batch.id
    job.job_type = ImportJobType.initial_import
    paper_id = job.paper_id
    if not link_paper:
        other_paper = Paper(paper_title="同批其他项", subject="math", source_provider="local_upload")
        session.add(other_paper)
        session.flush()
        paper_id = other_paper.id
    item = ImportBatchItem(
        batch_id=job.batch_id,
        paper_id=paper_id,
        job_id=job.id if link_job else None,
        source_order=1,
        source_url="https://example.invalid/1",
        status=status,
        error_code="EMBEDDING_FAILED" if status is ImportBatchItemStatus.failed else None,
    )
    session.add(item)
    session.commit()
    return item.id


def _manifest_item(job_id, item_id):
    engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
    try:
        with sessionmaker(bind=engine, expire_on_commit=False)() as session:
            return session.get(ImportBatchItem, item_id, populate_existing=True)
    finally:
        engine.dispose()


@pytest.mark.parametrize("status", [ImportBatchItemStatus.failed, ImportBatchItemStatus.awaiting_review])
def test_review_only_manifest_item_awaiting_or_failed_admits(sessions, tmp_path, monkeypatch, status):
    """manifest 项仍是 failed/awaiting_review 时，原 job 可被接管准入，且不改 item。"""

    with sessions() as session:
        data = _build(session, tmp_path, monkeypatch)
        item_id = _attach_manifest_item(session, data["job_id"], status=status)
    asyncio.run(_submit(data["job_id"], uuid.uuid4()))

    engine, calls = _patch_dispatch(monkeypatch)
    try:
        from app.tasks import parse_tasks

        parse_tasks.dispatch_import_job(str(data["job_id"]))
    finally:
        engine.dispose()
    assert [str(item) for item in calls["review"]] == [str(data["job_id"])]
    assert calls["pipeline"] == [], "仅审核恢复不能推进整批"
    assert _manifest_item(data["job_id"], item_id).status is status
    assert _marker(data["job_id"])["status"] == "pending"


@pytest.mark.parametrize("status", [ImportBatchItemStatus.queued, ImportBatchItemStatus.skipped])
def test_review_only_manifest_item_other_states_are_not_admitted(sessions, tmp_path, monkeypatch, status):
    """提交后 item 状态变化不属于接管准入：不跑审核、不推进管线。"""

    with sessions() as session:
        data = _build(session, tmp_path, monkeypatch)
        item_id = _attach_manifest_item(session, data["job_id"], status=ImportBatchItemStatus.failed)
    asyncio.run(_submit(data["job_id"], uuid.uuid4()))
    engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
    try:
        with sessionmaker(bind=engine, expire_on_commit=False)() as session:
            session.get(ImportBatchItem, item_id, populate_existing=True).status = status
            session.commit()
    finally:
        engine.dispose()

    engine, calls = _patch_dispatch(monkeypatch)
    try:
        from app.tasks import parse_tasks

        parse_tasks.dispatch_import_job(str(data["job_id"]))
    finally:
        engine.dispose()
    assert calls["review"] == [] and calls["pipeline"] == []
    marker = _marker(data["job_id"])
    assert marker["status"] == "failed", "item 已不属于当前来源时必须停止本轮"
    assert marker["pipeline_finished_at"]


def test_review_only_manifest_item_of_other_job_is_not_admitted(sessions, tmp_path, monkeypatch):
    """提交后同批项的 job_id 不再匹配：不接管，恢复被判来源失效。"""

    with sessions() as session:
        data = _build(session, tmp_path, monkeypatch)
        item_id = _attach_manifest_item(session, data["job_id"], status=ImportBatchItemStatus.failed)
    asyncio.run(_submit(data["job_id"], uuid.uuid4()))
    engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
    try:
        with sessionmaker(bind=engine, expire_on_commit=False)() as session:
            session.get(ImportBatchItem, item_id, populate_existing=True).job_id = None
            session.commit()
    finally:
        engine.dispose()

    engine, calls = _patch_dispatch(monkeypatch)
    try:
        from app.tasks import parse_tasks

        parse_tasks.dispatch_import_job(str(data["job_id"]))
    finally:
        engine.dispose()
    assert calls["review"] == [] and calls["pipeline"] == []
    marker = _marker(data["job_id"])
    assert marker["status"] == "failed"
    assert marker["pipeline_finished_at"]
    assert marker["stop_reason"] in {"manifest_changed", "recovery_stale"}


def test_review_only_manifest_item_of_other_paper_is_not_admitted(sessions, tmp_path, monkeypatch):
    """提交后同批项的 paper 不再匹配：不接管，恢复被判来源失效。"""

    with sessions() as session:
        data = _build(session, tmp_path, monkeypatch)
        item_id = _attach_manifest_item(session, data["job_id"], status=ImportBatchItemStatus.failed)
        other_paper = Paper(paper_title="另一张试卷", subject="math", source_provider="local_upload")
        session.add(other_paper)
        session.commit()
        other_paper_id = other_paper.id
    asyncio.run(_submit(data["job_id"], uuid.uuid4()))
    engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
    try:
        with sessionmaker(bind=engine, expire_on_commit=False)() as session:
            session.get(ImportBatchItem, item_id, populate_existing=True).paper_id = other_paper_id
            session.commit()
    finally:
        engine.dispose()

    engine, calls = _patch_dispatch(monkeypatch)
    try:
        from app.tasks import parse_tasks

        parse_tasks.dispatch_import_job(str(data["job_id"]))
    finally:
        engine.dispose()
    assert calls["review"] == [] and calls["pipeline"] == []
    marker = _marker(data["job_id"])
    assert marker["status"] == "failed"
    assert marker["pipeline_finished_at"]


def test_recrop_handoff_requires_marker_item_and_rejects_changed_source(sessions, tmp_path, monkeypatch):
    """重开裁剪审核只能交接到 marker 明确绑定的那一项。"""

    from app.services.imports.ai_review_recovery import handoff_review_only_for_recrop

    with sessions() as session:
        data = _build(session, tmp_path, monkeypatch)
    asyncio.run(_submit(data["job_id"], uuid.uuid4()))
    with sessions() as session:
        _attach_manifest_item(session, data["job_id"], status=ImportBatchItemStatus.failed)
        job = session.get(ImportJob, data["job_id"], populate_existing=True)
        with pytest.raises(BusinessError) as error:
            handoff_review_only_for_recrop(session, job, ADMIN)
        assert error.value.code is ErrorCode.VERSION_CONFLICT
        assert _marker(data["job_id"])["status"] == "pending", "交接失败不得静默废止恢复"


def test_recrop_handoff_stale_inputs_block_dispatch(sessions, tmp_path, monkeypatch):
    """交接后来源指纹变化时，迟到调度不得再推进任何管线。"""

    from app.services.imports.ai_review_recovery import handoff_review_only_for_recrop

    with sessions() as session:
        data = _build(session, tmp_path, monkeypatch)
    asyncio.run(_submit(data["job_id"], uuid.uuid4()))
    engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
    try:
        with sessionmaker(bind=engine, expire_on_commit=False)() as session:
            job = session.get(ImportJob, data["job_id"], populate_existing=True)
            handoff_review_only_for_recrop(session, job, ADMIN)
            inputs = dict(job.stage_inputs or {})
            inputs["review_mode"] = "manual"
            job.stage_inputs = inputs
            session.commit()
    finally:
        engine.dispose()
    marker = _marker(data["job_id"])
    assert marker["recrop_handoff"]["status"] == "active"

    engine, calls = _patch_dispatch(monkeypatch)
    try:
        from app.tasks import parse_tasks

        parse_tasks.dispatch_import_job(str(data["job_id"]))
    finally:
        engine.dispose()
    assert calls["review"] == [] and calls["pipeline"] == []
    assert _marker(data["job_id"]) == marker


def test_technical_retry_syncs_only_its_manifest_item_on_success(sessions, tmp_path, monkeypatch):
    """旧技术重审的 marker（无 mode）成功后只同步自己那一项。"""

    with sessions() as session:
        data = _build(session, tmp_path, monkeypatch, codes=(CALL_FAILED,))
        item_id = _attach_manifest_item(session, data["job_id"], status=ImportBatchItemStatus.failed)
        other = ImportBatchItem(
            batch_id=session.get(ImportJob, data["job_id"]).batch_id,
            paper_id=data["paper_id"],
            job_id=None,
            source_order=2,
            source_url="https://example.invalid/2",
            status=ImportBatchItemStatus.failed,
            error_code="OTHER_ITEM_FAILED",
        )
        session.add(other)
        session.commit()
        other_id = other.id
    asyncio.run(_submit(data["job_id"], uuid.uuid4()))
    asyncio.run(_execute(data["job_id"], _v6_pass))

    engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
    try:
        with sessionmaker(bind=engine, expire_on_commit=False)() as session:
            job = session.get(ImportJob, data["job_id"], populate_existing=True)
            job.status = ImportJobStatus.succeeded
            session.commit()
            batch_id, should_advance = sync_item_from_job(session, job)
            session.commit()
            assert batch_id == job.batch_id
            assert should_advance is False, "重审不得推进整批"
            item = session.get(ImportBatchItem, item_id, populate_existing=True)
            assert item.status is ImportBatchItemStatus.awaiting_review
            assert item.error_code is None
            other = session.get(ImportBatchItem, other_id, populate_existing=True)
            assert other.status is ImportBatchItemStatus.failed
            assert other.error_code == "OTHER_ITEM_FAILED"
    finally:
        engine.dispose()


def test_technical_retry_syncs_only_its_manifest_item_on_failure(sessions, tmp_path, monkeypatch):
    """旧技术重审失败时把失败码同步到 marker 项，不动同批其他项。"""

    with sessions() as session:
        data = _build(session, tmp_path, monkeypatch, codes=(CALL_FAILED,))
        item_id = _attach_manifest_item(session, data["job_id"], status=ImportBatchItemStatus.failed)
        other = ImportBatchItem(
            batch_id=session.get(ImportJob, data["job_id"]).batch_id,
            paper_id=data["paper_id"],
            job_id=None,
            source_order=2,
            source_url="https://example.invalid/2",
            status=ImportBatchItemStatus.failed,
            error_code="OTHER_ITEM_FAILED",
        )
        session.add(other)
        session.commit()

    sleeps: list[float] = []
    monkeypatch.setattr(time, "sleep", lambda seconds: sleeps.append(seconds))
    asyncio.run(_submit(data["job_id"], uuid.uuid4()))
    asyncio.run(_execute(data["job_id"], lambda request: (_ for _ in ()).throw(OSError("transport down"))))

    _job, candidates = _read(data["job_id"])
    filled = next(row for row in candidates if row.id == data["filled_id"])
    assert sleeps and 0 < sleeps[0] <= 10
    assert len(sleeps) == 4 * len(candidates)
    assert all(0 < delay <= 10 for delay in sleeps)
    assert _record(filled)["_effective_request_parameters"]["max_attempts"] == 5
    assert _record(filled)["model_calls"] == 5

    engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
    try:
        with sessionmaker(bind=engine, expire_on_commit=False)() as session:
            job = session.get(ImportJob, data["job_id"], populate_existing=True)
            other_items_before = [
                (row.id, row.status, row.error_code, row.error_detail)
                for row in session.scalars(
                    select(ImportBatchItem)
                    .where(ImportBatchItem.batch_id == job.batch_id, ImportBatchItem.id != item_id)
                    .order_by(ImportBatchItem.source_order)
                    .execution_options(populate_existing=True)
                )
            ]
            assert other_items_before
            job.status = ImportJobStatus.failed
            job.error_code = CALL_FAILED
            job.error_detail = {"message": "模型调用失败", "retryable": True}
            session.commit()
            batch_id, should_advance = sync_item_from_job(session, job)
            session.commit()
            assert batch_id == job.batch_id and should_advance is False
            item = session.get(ImportBatchItem, item_id, populate_existing=True)
            assert item.status is ImportBatchItemStatus.failed
            assert item.error_code == CALL_FAILED
            other_items_after = [
                (row.id, row.status, row.error_code, row.error_detail)
                for row in session.scalars(
                    select(ImportBatchItem)
                    .where(ImportBatchItem.batch_id == job.batch_id, ImportBatchItem.id != item_id)
                    .order_by(ImportBatchItem.source_order)
                    .execution_options(populate_existing=True)
                )
            ]
            assert other_items_after == other_items_before
    finally:
        engine.dispose()


# ------------------------------------------------------------------ 配置锁串行（生产无 control 行）


def _advisory_session():
    """开一个持有 question_review 咨询锁的事务会话（模拟配置切换/停用）。"""

    engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
    session = sessionmaker(bind=engine, expire_on_commit=False)()
    key = _chat_version_lock(REVIEW_PURPOSE)
    assert session.scalar(text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": key}) is True
    return engine, session


def _start_submit(job_id, operation):
    result: dict = {}

    def run():
        try:
            result["value"] = asyncio.run(_submit(job_id, operation))
        except BaseException as exc:  # noqa: BLE001 - 需要观察真实异常
            result["error"] = exc

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread, result


def _wait_blocked(thread, *, seconds=2.5):
    """通过 PostgreSQL 锁等待队列实时确认恢复线程已被目标锁阻塞，避免盲等固定 2.5 秒。"""
    deadline = time.monotonic() + seconds
    factory = conftest._get_sync_session_factory()
    while time.monotonic() < deadline:
        if not thread.is_alive():
            break
        with factory() as probe:
            waiting = probe.scalar(
                text(
                    "SELECT EXISTS ("
                    "  SELECT 1 FROM pg_catalog.pg_stat_activity"
                    "  WHERE datname = current_database()"
                    "    AND pid <> pg_backend_pid()"
                    "    AND wait_event_type = 'Lock'"
                    ")"
                )
            )
        if waiting:
            thread.join(0.05)
            assert thread.is_alive(), "恢复请求未被预期的锁阻塞，锁未生效"
            return
        thread.join(0.02)
    assert thread.is_alive(), "恢复请求未被预期的锁阻塞，锁未生效"


def test_recovery_freezes_active_binding_without_purpose_control_row(sessions, tmp_path, monkeypatch):
    """生产真实基线：question_review 无 model_purpose_controls 行也要能冻结现有绑定。"""

    with sessions() as session:
        data = _build(session, tmp_path, monkeypatch, seed_control=False)
        assert session.scalar(
            select(func.count()).select_from(ModelPurposeControl)
            .where(ModelPurposeControl.purpose == REVIEW_PURPOSE)
        ) == 0

    job, dispatch = asyncio.run(_submit(data["job_id"], uuid.uuid4()))
    assert dispatch is True
    assert job.status is ImportJobStatus.queued and job.current_stage is ImportJobStage.embedding
    marker = _marker(data["job_id"])
    assert marker["status"] == "pending"
    assert marker["binding"]["binding_id"] == str(data["new_binding_id"])
    assert marker["binding"]["config_version"] == data["new_config_version"]
    assert marker["binding"]["model_name"] == data["new_model_name"]
    assert marker["binding_fingerprint"] == canonical_hash(marker["binding"])
    assert _audit(data["job_id"], "import.ai_review_current_model_recovery_requested")


def test_recovery_takes_same_advisory_lock_as_binding_activation(sessions, tmp_path, monkeypatch):
    """配置切换持咨询锁期间，恢复请求必须等待同一把锁，不能读到半切换状态。"""

    with sessions() as session:
        data = _build(session, tmp_path, monkeypatch, seed_control=False)

    engine, holder = _advisory_session()
    thread = None
    try:
        thread, result = _start_submit(data["job_id"], uuid.uuid4())
        _wait_blocked(thread)
        assert _marker(data["job_id"]).get("status") != "pending", "阻塞期间不得先写 marker"
    finally:
        holder.rollback()
        holder.close()
        engine.dispose()
    thread.join(90)
    assert not thread.is_alive()
    assert "error" not in result, result.get("error")
    assert _marker(data["job_id"])["status"] == "pending"


def test_recovery_after_switch_freezes_new_active_binding(sessions, tmp_path, monkeypatch):
    """切换竞态：恢复等到配置事务提交后，必须冻结切换后的新 active 绑定。"""

    with sessions() as session:
        data = _build(session, tmp_path, monkeypatch, seed_control=False)

    engine, holder = _advisory_session()
    thread = None
    new_binding = None
    try:
        thread, result = _start_submit(data["job_id"], uuid.uuid4())
        _wait_blocked(thread)
        old = holder.get(ModelBinding, data["new_binding_id"], populate_existing=True)
        old.status = ModelBindingStatus.retired
        old.is_enabled = False
        holder.flush()
        new_binding = _add_review_binding(
            holder, model_name="test/question_review_c", config_version=9003, commit=False,
        )
        holder.commit()
    finally:
        if thread is not None and thread.is_alive():
            holder.rollback()
        holder.close()
        engine.dispose()
    thread.join(90)
    assert "error" not in result, result.get("error")
    marker = _marker(data["job_id"])
    assert marker["status"] == "pending"
    assert marker["binding"]["binding_id"] == str(new_binding.id)
    assert marker["binding"]["config_version"] == 9003


def test_recovery_after_disable_fails_safe(sessions, tmp_path, monkeypatch):
    """停用竞态：配置事务提交停用后，恢复必须安全失败，不得回落旧模型或写 marker。"""

    with sessions() as session:
        data = _build(session, tmp_path, monkeypatch, seed_control=False)
    before = _marker(data["job_id"])
    _job, before_candidates = _read(data["job_id"])

    engine, holder = _advisory_session()
    thread = None
    try:
        thread, result = _start_submit(data["job_id"], uuid.uuid4())
        _wait_blocked(thread)
        active = holder.get(ModelBinding, data["new_binding_id"], populate_existing=True)
        active.status = ModelBindingStatus.retired
        active.is_enabled = False
        holder.commit()
    finally:
        if thread is not None and thread.is_alive():
            holder.rollback()
        holder.close()
        engine.dispose()
    thread.join(90)
    error = result.get("error")
    assert isinstance(error, BusinessError), error
    assert error.code is ErrorCode.RECOGNITION_MODEL_UNAVAILABLE, error.code
    assert _marker(data["job_id"]) == before
    job, candidates = _read(data["job_id"])
    assert job.status is ImportJobStatus(data["original"]["status"])
    assert not _audit(data["job_id"], "import.ai_review_current_model_recovery_requested")
    assert [(row.id, row.answer_text) for row in candidates] == [
        (row.id, row.answer_text) for row in before_candidates
    ]


def test_recovery_waits_for_binding_row_lock_delete(sessions, tmp_path, monkeypatch):
    """删除只锁 binding 行：删除事务未提交时恢复必须等待行锁，回滚后可正常冻结。"""

    with sessions() as session:
        data = _build(session, tmp_path, monkeypatch, seed_control=False)

    engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
    connection = engine.connect()
    transaction = connection.begin()
    connection.execute(
        text("SELECT id FROM model_bindings WHERE id = :id FOR UPDATE"),
        {"id": data["new_binding_id"]},
    )
    thread = None
    try:
        thread, result = _start_submit(data["job_id"], uuid.uuid4())
        _wait_blocked(thread)
    finally:
        transaction.rollback()
        connection.close()
        engine.dispose()
    thread.join(90)
    assert "error" not in result, result.get("error")
    marker = _marker(data["job_id"])
    assert marker["status"] == "pending"
    assert marker["binding"]["binding_id"] == str(data["new_binding_id"])


def test_recovery_after_binding_delete_fails_safe(sessions, tmp_path, monkeypatch):
    """删除提交后：恢复必须安全失败，不冻结已删除绑定、不写 marker。"""

    with sessions() as session:
        data = _build(session, tmp_path, monkeypatch, seed_control=False)
    before = _marker(data["job_id"])

    engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
    connection = engine.connect()
    transaction = connection.begin()
    connection.execute(
        text("DELETE FROM model_bindings WHERE id = :id"), {"id": data["new_binding_id"]},
    )
    thread = None
    try:
        thread, result = _start_submit(data["job_id"], uuid.uuid4())
        _wait_blocked(thread)
        transaction.commit()
    finally:
        if transaction.is_active:
            transaction.rollback()
        connection.close()
        engine.dispose()
    thread.join(90)
    error = result.get("error")
    assert isinstance(error, BusinessError), error
    assert error.code is ErrorCode.RECOGNITION_MODEL_UNAVAILABLE, error.code
    assert _marker(data["job_id"]) == before
    assert not _audit(data["job_id"], "import.ai_review_current_model_recovery_requested")
