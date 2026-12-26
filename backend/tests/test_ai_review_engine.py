"""逐题 AI 审核引擎的真实数据库验收：真图、真候选、真发布门禁。

只替换外部模型 HTTP（注入 ``reviewer``）；材料读取、候选持久化、门禁、发布与
来源记录全部走生产代码。``reviewer`` 只替换 HTTP 调用，引擎仍校验真实
``question_review`` 绑定行、内容/材料摘要与图片覆盖。
"""

from __future__ import annotations

import hashlib
import uuid
from copy import deepcopy

import httpx
import pytest
from sqlalchemy import select

from app.config import settings
from app.models import (
    AuditEvent,
    CandidateStatus,
    File,
    ImportJob,
    ImportJobStage,
    ImportJobStatus,
    ModelBinding,
    ModelBindingStatus,
    ModelProvider,
    ModelProviderModel,
    ModelProviderRevision,
    PaperQuestion,
    ProcessingArtifact,
    Question,
    QuestionCandidate,
)
from app.services.imports.ai_review import (
    ai_review_problem,
    current_ai_review_passed,
    run_ai_review,
)
from app.clients.split_constants import SECONDARY_REVIEW_PROMPT_VERSION, SECONDARY_REVIEW_PURPOSE
from app.services.imports.ai_review_config import (
    AI_REVIEW_PROMPT_VERSION,
    AI_REVIEW_SCHEMA,
    RECOGNITION_STRATEGY,
    REVIEW_POLICY,
)
from app.services.imports.ai_review_contract import CHECK_NAMES
from app.services.imports.ai_review_safeguards import POST_REPAIR_VERIFY_SCHEMA
from app.services.imports.ai_review_transcription_v6 import (
    TRANSCRIPTION_V6_CHECK_NAMES,
    TRANSCRIPTION_V6_SCHEMA,
)
from app.services.imports.region_review import confirm_regions, region_detail
from app.services.imports.stages.embed import run_embedding
from app.services.imports.stages.extract import run_extracting_questions
from app.services.imports.stages.layout import run_locating_questions
from app.services.imports.stages.mineru import run_mineru
from app.services.questions.source_review import content_hash_of
from tests import conftest
from tests.conftest import USER_ID
from tests.mineru_region_fixtures import (
    ADMIN,
    FakeMinerUClient,
    RecordingGateway,
    confirm_kwargs,
    install_gateway,
    mineru_result,
    seed_region_job,
)
from tests.snapshot_support import (
    DbStorageSnapshot,
    capture_db_and_storage_snapshot,
    restore_db_and_storage_snapshot,
)


@pytest.fixture
def sessions(clean_business_tables):
    """绑定测试库的同步会话工厂；复用会话级 NullPool 引擎，每次会话仍各持真实连接。"""

    del clean_business_tables
    return conftest._get_sync_session_factory()


# --------------------------------------------------------------- 环境搭建


def _seed_review_binding(session, job) -> dict:
    """写入真实 question_review 绑定并把新策略冻结进任务；返回冻结快照。"""

    provider = ModelProvider(
        display_name=f"ai-review-{uuid.uuid4()}",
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
            "id": "test/question_review", "supports_images": True,
            "supports_chat": True, "max_output_tokens": 32768,
        }],
        created_by=USER_ID,
    )
    session.add(revision)
    session.add(ModelProviderModel(
        provider_id=provider.id, model_id="test/question_review",
        display_name="test/question_review", context_window=128000,
        max_output_tokens=32768, supports_images=True, supports_chat=True,
    ))
    session.flush()
    binding = ModelBinding(
        purpose="question_review",
        provider_id=provider.id,
        provider_revision_id=revision.id,
        model_name="test/question_review",
        parameters={"timeout_seconds": 30, "supports_images": True, "max_output_tokens": 4096},
        config_version=9001,
        status=ModelBindingStatus.active,
        is_enabled=True,
        created_by=USER_ID,
        updated_by=USER_ID,
    )
    session.add(binding)
    session.flush()
    snapshot = {
        "binding_id": str(binding.id), "config_version": binding.config_version,
        "purpose": "question_review", "requested_purpose": "question_review",
        "model_name": binding.model_name, "supports_images": True, "shared_from": None,
        "provider_id": str(provider.id), "provider_version": provider.version,
        "process_policy_version": 1,
        "model_capabilities": {"supports_images": True, "max_output_tokens": 32768},
        "request_parameters": {
            "max_input_chars": 200000, "max_output_tokens": 4096, "max_attempts": 1,
            "timeout_seconds": 30, "response_format": "json_object",
            "prompt_version": AI_REVIEW_PROMPT_VERSION, "api_path": "/chat/completions",
            "temperature": 0.0, "top_p": 1.0,
        },
    }
    inputs = dict(job.stage_inputs or {})
    inputs.update({
        "recognition_strategy": RECOGNITION_STRATEGY,
        "review_policy": REVIEW_POLICY,
        "review_mode": "automatic",
        "ai_review": {
            "schema": AI_REVIEW_SCHEMA, "prompt_version": AI_REVIEW_PROMPT_VERSION,
            "binding": deepcopy(snapshot),
        },
    })
    job.stage_inputs = inputs
    session.commit()
    return snapshot


def _seed_secondary_review_binding(session, job) -> dict:
    """为涉及多核心字段修复的用例写入独立 question_secondary_review 绑定并冻结进任务。"""

    provider = ModelProvider(
        display_name=f"ai-secondary-review-{uuid.uuid4()}",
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
            "id": "test/question_secondary_review", "supports_images": True,
            "supports_chat": True, "max_output_tokens": 32768,
        }],
        created_by=USER_ID,
    )
    session.add(revision)
    session.add(ModelProviderModel(
        provider_id=provider.id, model_id="test/question_secondary_review",
        display_name="test/question_secondary_review", context_window=128000,
        max_output_tokens=32768, supports_images=True, supports_chat=True,
    ))
    session.flush()
    binding = ModelBinding(
        purpose=SECONDARY_REVIEW_PURPOSE,
        provider_id=provider.id,
        provider_revision_id=revision.id,
        model_name="test/question_secondary_review",
        parameters={"timeout_seconds": 30, "supports_images": True, "max_output_tokens": 4096},
        config_version=9002,
        status=ModelBindingStatus.active,
        is_enabled=True,
        created_by=USER_ID,
        updated_by=USER_ID,
    )
    session.add(binding)
    session.flush()
    snapshot = {
        "binding_id": str(binding.id), "config_version": binding.config_version,
        "purpose": SECONDARY_REVIEW_PURPOSE, "requested_purpose": SECONDARY_REVIEW_PURPOSE,
        "model_name": binding.model_name, "supports_images": True, "shared_from": None,
        "provider_id": str(provider.id), "provider_version": provider.version,
        "process_policy_version": 1,
        "model_capabilities": {"supports_images": True, "max_output_tokens": 32768},
        "request_parameters": {
            "max_input_chars": 200000, "max_output_tokens": 4096, "max_attempts": 1,
            "timeout_seconds": 30, "response_format": "json_object",
            "prompt_version": SECONDARY_REVIEW_PROMPT_VERSION, "api_path": "/chat/completions",
            "temperature": 0.0, "top_p": 1.0,
        },
    }
    inputs = deepcopy(dict(job.stage_inputs or {}))
    inputs["ai_review"]["secondary_review"] = deepcopy(snapshot)
    inputs["ai_review"]["secondary_review_skip_reason"] = None
    job.stage_inputs = inputs
    session.commit()
    return snapshot


def _verify_ok(verify_request: dict) -> dict:
    """离线修后复核通过回执。"""

    return {
        "schema_version": POST_REPAIR_VERIFY_SCHEMA,
        "echo_token": verify_request["echo_token"],
        "inspected_image_ids": [image["image_id"] for image in verify_request["images"]],
        "verified": True,
        "issues": [],
    }


_CONFIRMED_SNAPSHOT_CACHE: dict[str, DbStorageSnapshot] = {}


def _confirmed_candidates(session, tmp_path, monkeypatch, *, fresh: bool = False):
    """走完 MinerU→定位→确认→识别，返回 (seeded, job_id, 候选行, 网关)。

    首次调用完整执行真实生产前置流水线并捕获库表与存储快照；同进程后续空白库用例直接
    重放该真实快照，消除上百次重复 PyMuPDF/Pillow 渲染与前置流水线开销。
    """
    gateway = RecordingGateway()
    install_gateway(monkeypatch, gateway)
    storage_root = tmp_path / "storage"
    monkeypatch.setattr(settings, "STORAGE_ROOT", storage_root)

    current_key = str(settings.MODEL_SECRET_ENCRYPTION_KEY or "")
    cached = None if fresh else _CONFIRMED_SNAPSHOT_CACHE.get(current_key)
    if (
        cached is not None
        and session.scalar(select(ImportJob.id).limit(1)) is None
        and session.scalar(select(ModelProvider.id).limit(1)) is None
    ):
        meta = restore_db_and_storage_snapshot(session, storage_root, cached)
        seeded = meta["seeded"]
        job_id = seeded["job_id"]
        candidates = list(
            session.scalars(
                select(QuestionCandidate)
                .where(QuestionCandidate.import_job_id == job_id)
                .order_by(QuestionCandidate.source_order)
            )
        )
        return seeded, job_id, candidates, gateway

    can_capture = (
        not fresh
        and current_key not in _CONFIRMED_SNAPSHOT_CACHE
        and session.scalar(select(ImportJob.id).limit(1)) is None
        and session.scalar(select(ModelProvider.id).limit(1)) is None
    )
    seeded = seed_region_job(session, settings.STORAGE_ROOT)
    job_id = seeded["job_id"]
    _make_job_newer_than(session, job_id, seeded["old_job_id"])
    run_mineru(session, job_id, client=FakeMinerUClient(mineru_result(tmp_path)))
    run_locating_questions(session, job_id)
    detail = region_detail(session, job_id, ADMIN)
    assert detail["hard_errors"] == [], detail["hard_errors"]
    accepted = list(detail.get("warning_tokens") or [])
    confirmed = confirm_regions(
        session, job_id, detail["revision"], accepted, ADMIN, **confirm_kwargs(detail)
    )
    assert confirmed["confirmed"] is True
    run_extracting_questions(session, job_id)
    job = session.get(ImportJob, job_id)
    session.refresh(job)
    assert job.status is not ImportJobStatus.failed, job.error_detail
    assert job.current_stage is ImportJobStage.embedding
    if can_capture:
        _CONFIRMED_SNAPSHOT_CACHE[current_key] = capture_db_and_storage_snapshot(
            session,
            storage_root,
            encryption_key=current_key,
            metadata={"seeded": seeded},
        )
    candidates = list(session.scalars(
        select(QuestionCandidate)
        .where(QuestionCandidate.import_job_id == job_id)
        .order_by(QuestionCandidate.source_order)
    ))
    return seeded, job_id, candidates, gateway


def _make_job_newer_than(session, job_id, older_job_id) -> None:
    """把 job_id 的 created_at 推到 older_job_id 之后，复原真实创建先后。"""

    from datetime import timedelta

    older = session.get(ImportJob, older_job_id)
    job = session.get(ImportJob, job_id)
    if older.created_at is not None and job.created_at <= older.created_at:
        job.created_at = older.created_at + timedelta(seconds=1)
        session.flush()


def _review_response(request: dict, **overrides) -> dict:
    """按引擎真实请求构造一份完整响应，图片覆盖全部来源图片。

    - 当请求未声明 ``response_schema``（历史 v1 重放用例）时返回 v1 形状；
    - 当请求使用现行 ``transcription-v6`` wire 时返回合法 v6 响应（默认单核心字段修复以兼容未配置二审的下游调用方；
      多核心字段同时修复时传 ``allow_multi_core=True`` 并配合 ``post_repair_verifier``）。
    """

    image_ids = [image["image_id"] for image in request["images"]]
    response_schema = request.get("response_schema")
    if response_schema is None:
        payload = {
            "schema": AI_REVIEW_SCHEMA,
            "candidate_id": request["candidate_id"],
            "bundle_hash": request["bundle_hash"],
            "input_content_hash": request["input_content_hash"],
            "status": "passed",
            "checks": {
                name: {"status": "passed", "evidence": f"{name} 已核对真图", "image_ids": image_ids}
                for name in CHECK_NAMES
            },
            "source_answer": "absent",
            "source_solution": "absent",
            "inspected_image_ids": image_ids,
            "generated_answer": None,
            "generated_solution": None,
            "issues": [],
        }
        payload.update(overrides)
        return payload

    status = overrides.pop("status", "passed")
    source_answer = overrides.pop("source_answer", None)
    source_solution = overrides.pop("source_solution", None)
    generated_answer = overrides.pop("generated_answer", None)
    generated_solution = overrides.pop("generated_solution", None)
    raw_issues = overrides.pop("issues", None)
    allow_multi_core = overrides.pop("allow_multi_core", False)

    candidate = request.get("candidate") or {}
    has_answer = bool((candidate.get("answer_text") or "").strip())
    has_solution = bool((candidate.get("solution_text") or "").strip())
    has_notes = bool((candidate.get("notes_text") or "").strip())
    has_options = bool(candidate.get("options_json"))
    has_figures = bool(candidate.get("figures"))
    has_formulas = bool(candidate.get("formulas"))
    evidence = {"image_ids": image_ids, "observation": "已核对真图"}

    content_checks = {
        "source_completeness": "complete",
        "transcription": "consistent",
        "figure_correspondence": "matched" if has_figures else "not_applicable",
    }
    source_content = {
        "answer": "present" if has_answer else "absent",
        "solution": "present" if has_solution else "absent",
        "notes": "present" if has_notes else "absent",
    }
    field_checks = {
        "stem_text": "ok",
        "options_json": "ok" if has_options else "not_applicable",
        "answer_text": "ok" if has_answer else "not_applicable",
        "solution_text": "ok" if has_solution else "not_applicable",
        "figures": "ok" if has_figures else "not_applicable",
        "notes_text": "ok" if has_notes else "not_applicable",
        "formulas": "ok" if has_formulas else "not_applicable",
    }
    corrections: list[dict] = []
    unresolved: list[dict] = []
    issues: list[dict] = []

    if status != "passed":
        content_checks["source_completeness"] = "incomplete"
        unresolved.append({
            "field": "source_completeness",
            "code": "source_incomplete",
            "message": "原图存在疑问，需人工核对",
            "evidence": evidence,
            "affected_fields": [],
        })
        for item in (raw_issues or [{"code": "ai_review_needs_review", "message": "需要人工核对"}]):
            issues.append({
                "code": item["code"],
                "field": "source_completeness",
                "certainty": "confirmed",
                "message": item["message"],
                "evidence": evidence,
                "affected_fields": [],
                "resolved_by": [],
            })
    elif source_answer == "present" and not has_answer:
        source_content["answer"] = "present"
        field_checks["answer_text"] = "missing"
        unresolved.append({
            "field": "answer_text",
            "code": "source_unreadable",
            "message": "原图答案缺失或无法安全转录，请人工核对",
            "evidence": evidence,
            "affected_fields": ["answer_text"],
        })
        issues.append({
            "code": "ai_review_missing_source_answer",
            "field": "answer_text",
            "certainty": "confirmed",
            "message": "原图含答案但候选缺失，请人工核对",
            "evidence": evidence,
            "affected_fields": ["answer_text"],
            "resolved_by": [],
        })
    elif source_solution == "present" and not has_solution and not generated_solution:
        source_content["solution"] = "present"
        field_checks["solution_text"] = "missing"
        unresolved.append({
            "field": "solution_text",
            "code": "source_unreadable",
            "message": "原图解析缺失或无法安全转录，请人工核对",
            "evidence": evidence,
            "affected_fields": ["solution_text"],
        })
        issues.append({
            "code": "ai_review_missing_source_solution",
            "field": "solution_text",
            "certainty": "confirmed",
            "message": "原图含解析但候选缺失，请人工核对",
            "evidence": evidence,
            "affected_fields": ["solution_text"],
            "resolved_by": [],
        })
    else:
        repairs: list[tuple[str, str, str]] = []
        if generated_answer and not has_answer:
            repairs.append(("answer_text", "answer", generated_answer))
        if generated_solution and not has_solution:
            if allow_multi_core or not repairs:
                repairs.append(("solution_text", "solution", generated_solution))
        for field_name, source_key, value in repairs:
            source_content[source_key] = "present"
            field_checks[field_name] = "missing"
            content_checks["transcription"] = "needs_correction"
            corrections.append({
                "field": field_name,
                "value": value,
                "source": "original",
                "certainty": "confirmed",
                "reason": "从原图补全缺失原文",
                "evidence": evidence,
            })

    payload = {
        "schema_version": response_schema,
        "candidate_id": request["candidate_id"],
        "bundle_hash": request["bundle_hash"],
        "input_content_hash": request["input_content_hash"],
        "inspected_image_ids": image_ids,
        "content_checks": content_checks,
        "source_content": source_content,
        "field_checks": field_checks,
        "corrections": corrections,
        "unresolved": unresolved,
        "source_conflicts": [],
        "issues": issues,
        "solution_regeneration": None,
        "confirmed_formula_figure_ids": [],
    }
    payload.update(overrides)
    return payload


def _request_images(request: dict) -> list[bytes]:
    return [image["data"] for image in request["images"]]


# ------------------------------------------------------------------ B 正常路径


def test_real_question_images_fill_missing_answer_and_solution(sessions, tmp_path, monkeypatch):
    """缺答案与解析时自动补全，来源记为 AI 生成且绑定真实模型与内容摘要。"""

    seen: list[dict] = []

    with sessions() as session:
        seeded, job_id, candidates, _gateway = _confirmed_candidates(session, tmp_path, monkeypatch)
        snapshot = _seed_review_binding(session, session.get(ImportJob, job_id))
        _seed_secondary_review_binding(session, session.get(ImportJob, job_id))
        before = [(row.answer_text, row.solution_text) for row in candidates]
        assert all(not (answer or "").strip() and not (solution or "").strip() for answer, solution in before)

        def reviewer(request):
            seen.append(request)
            return _review_response(
                request, generated_answer="42", generated_solution="因为 6×7=42",
                allow_multi_core=True,
            )

        run_ai_review(session, job_id, reviewer=reviewer, post_repair_verifier=_verify_ok)
        session.expire_all()
        job = session.get(ImportJob, job_id)
        rows = list(session.scalars(
            select(QuestionCandidate)
            .where(QuestionCandidate.import_job_id == job_id)
            .order_by(QuestionCandidate.source_order)
        ))
        # 两道题都逐题审核，且都真实读到图片字节。
        assert len(seen) == len(rows) == 2
        for request in seen:
            assert request["source_context"]["pipeline_version"] == "mineru-region-v1"
            images = _request_images(request)
            assert images and all(data.startswith(b"\x89PNG") for data in images)
            # 请求是纯值：没有 ORM 对象或 Session。
            assert not hasattr(request, "query")
            assert set(request["bundle"]) >= {"parts", "answer_state", "solution_state"}
            assert request["model"]["purpose"] == "question_review"
            assert request["model"]["binding_id"] == snapshot["binding_id"]
        for row in rows:
            assert row.answer_text == "42" and row.solution_text == "因为 6×7=42"
            evidence = row.split_evidence
            record = evidence["ai_review"]
            assert record["status"] == "passed" and record["issues"] == []
            assert record["schema"] == AI_REVIEW_SCHEMA
            assert record["response_schema"] == TRANSCRIPTION_V6_SCHEMA
            assert record["bundle_hash"] == evidence["bundle_hash"]
            assert record["model"]["binding_id"] == snapshot["binding_id"]
            assert set(record["checks"]) == set(TRANSCRIPTION_V6_CHECK_NAMES)
            provenance = evidence["content_provenance"]
            assert provenance["answer"]["source"] == "original"
            assert provenance["solution"]["source"] == "original"
            for field, value in (("answer", "42"), ("solution", "因为 6×7=42")):
                entry = provenance[field]
                assert entry["content_hash"] == hashlib.sha256(value.encode()).hexdigest()
            # 内容 hash 与补全后的候选一致，审核结论可复验。
            assert evidence["content_hash"] == content_hash_of(row)
            assert current_ai_review_passed(row, job) is True
            assert ai_review_problem(row, job) is None
        state = job.stage_states["ai_review"]
        assert state["status"] == "succeeded"
        assert state["passed_count"] == 2 and state["finished_count"] == 2
        assert state["attempt_owner"] is None


def test_existing_answer_is_never_overwritten(sessions, tmp_path, monkeypatch):
    """已有答案逐字保留；只补缺失的解析。"""

    with sessions() as session:
        seeded, job_id, candidates, _gateway = _confirmed_candidates(session, tmp_path, monkeypatch)
        _seed_review_binding(session, session.get(ImportJob, job_id))
        target = candidates[0]
        target.answer_text = "原答案 7"
        target.split_evidence = {**target.split_evidence, "content_hash": content_hash_of(target)}
        session.commit()
        original_answer = target.answer_text

        def reviewer(request):
            if request["candidate_id"] == str(target.id):
                return _review_response(
                    request, source_answer="present", generated_solution="推导过程"
                )
            return _review_response(request, generated_answer="9", generated_solution="推导过程")

        run_ai_review(session, job_id, reviewer=reviewer)
        session.expire_all()
        row = session.get(QuestionCandidate, target.id)
        assert row.answer_text == original_answer
        assert row.solution_text == "推导过程"
        provenance = row.split_evidence["content_provenance"]
        # 已有原文答案保持 original，绝不能被覆盖。
        assert provenance["answer"]["source"] == "original"
        assert provenance["answer"]["content_hash"] == hashlib.sha256(
            original_answer.encode()
        ).hexdigest()
        assert provenance["solution"]["source"] == "original"
        assert provenance["solution"]["content_hash"] == hashlib.sha256("推导过程".encode()).hexdigest()


def test_source_present_but_missing_is_human_review(sessions, tmp_path, monkeypatch):
    """模型报原图含答案而候选为空时只转人工，不生成掩盖。"""

    with sessions() as session:
        seeded, job_id, candidates, _gateway = _confirmed_candidates(session, tmp_path, monkeypatch)
        _seed_review_binding(session, session.get(ImportJob, job_id))

        def reviewer(request):
            return _review_response(request, source_answer="present", generated_answer="42")

        run_ai_review(session, job_id, reviewer=reviewer)
        session.expire_all()
        for row in candidates:
            assert row.answer_text in (None, "")
            assert row.status is CandidateStatus.review_required
            record = row.split_evidence["ai_review"]
            assert record["status"] == "needs_review"
            assert "ai_review_missing_source_answer" in {i["code"] for i in record["issues"]}
            assert ai_review_problem(row, session.get(ImportJob, job_id)) == "ai_review_needs_review"


# ------------------------------------------------------------------ C 失败关闭


@pytest.mark.parametrize(
    "raw",
    [
        "not json",
        {"status": "passed"},
        None,
        12345,
    ],
)
def test_invalid_or_truncated_response_fails_closed(sessions, tmp_path, monkeypatch, raw):
    """畸形/截断响应按失败关闭，不假装通过。"""

    with sessions() as session:
        seeded, job_id, candidates, _gateway = _confirmed_candidates(session, tmp_path, monkeypatch)
        _seed_review_binding(session, session.get(ImportJob, job_id))
        run_ai_review(session, job_id, reviewer=lambda request: raw)
        session.expire_all()
        for row in candidates:
            assert row.answer_text in (None, "")
            assert row.status is CandidateStatus.review_required
            record = row.split_evidence["ai_review"]
            assert record["status"] == "failed"
            assert {i["code"] for i in record["issues"]} == {"ai_review_invalid_response"}
            assert current_ai_review_passed(row, session.get(ImportJob, job_id)) is False


def _timeout_reviewer(broken_ids):
    def reviewer(request):
        if request["candidate_id"] in broken_ids:
            raise TimeoutError("simulated timeout")
        return _review_response(request, generated_answer="1", generated_solution="2")

    return reviewer


def test_minor_review_failure_is_isolated_and_job_continues(sessions, tmp_path, monkeypatch):
    """少数题审核报错：该题留待人工且可重审，任务整体成功并可进入向量化，不拖住同卷已通过的题。"""
    from app.services.imports.ai_review import is_ai_review_retryable

    with sessions() as session:
        _seeded, job_id, candidates, _gateway = _confirmed_candidates(session, tmp_path, monkeypatch)
        _seed_review_binding(session, session.get(ImportJob, job_id))
        broken = candidates[0].id

        run_ai_review(session, job_id, reviewer=_timeout_reviewer({str(broken)}))
        session.expire_all()
        job = session.get(ImportJob, job_id)
        state = job.stage_states["ai_review"]
        assert job.status is not ImportJobStatus.failed and job.error_code is None
        assert state["status"] == "succeeded"
        assert (state["isolated_failed_count"], state["failed_count"], state["passed_count"]) == (1, 0, 1)
        failed = session.get(QuestionCandidate, broken)
        assert failed.status is CandidateStatus.review_required
        assert failed.split_evidence["ai_review"]["status"] == "failed"
        assert is_ai_review_retryable(failed, job)
        assert session.get(QuestionCandidate, candidates[1].id).split_evidence["ai_review"]["status"] == "passed"
        audit = session.scalar(select(AuditEvent).where(
            AuditEvent.import_job_id == job_id, AuditEvent.action == "import.ai_review_failure_isolated"))
        assert audit.evidence["failures"] == [{"candidate_id": str(broken), "code": "ai_review_timeout"}]


def test_upstream_rate_limit_fails_the_job_with_the_batch_pausing_code(sessions, tmp_path, monkeypatch):
    """限流换一份试卷也会失败，任务用单独的错误码让批量导入暂停。"""
    def reviewer(_request):
        req = httpx.Request("POST", "https://example.invalid")
        raise httpx.HTTPStatusError(
            "429", request=req, response=httpx.Response(429, headers={"retry-after": "120"}, request=req))

    with sessions() as session:
        _seeded, job_id, _candidates, _gateway = _confirmed_candidates(session, tmp_path, monkeypatch)
        _seed_review_binding(session, session.get(ImportJob, job_id))

        run_ai_review(session, job_id, reviewer=reviewer)
        session.expire_all()
        job = session.get(ImportJob, job_id)
        assert job.status is ImportJobStatus.failed and job.error_code == "MODEL_UPSTREAM_UNAVAILABLE"
        assert job.stage_states["ai_review"]["error"]["code"] == "MODEL_UPSTREAM_UNAVAILABLE"


def test_majority_review_failure_still_fails_the_job(sessions, tmp_path, monkeypatch):
    """超过一半的题报错视为系统性故障，任务仍整体失败，不把整卷服务中断变成一整卷待人工。"""
    with sessions() as session:
        _seeded, job_id, candidates, _gateway = _confirmed_candidates(session, tmp_path, monkeypatch)
        _seed_review_binding(session, session.get(ImportJob, job_id))

        run_ai_review(session, job_id, reviewer=_timeout_reviewer({str(row.id) for row in candidates}))
        session.expire_all()
        job = session.get(ImportJob, job_id)
        assert job.status is ImportJobStatus.failed and job.error_code == "AI_REVIEW_FAILED"
        assert "isolated_failed_count" not in job.stage_states["ai_review"]


def test_pipeline_reentry_does_not_reclaim_an_isolated_question(sessions, tmp_path, monkeypatch):
    """向量化阶段失败后重跑会再进审核：已隔离的题保持原失败原因，不再调用模型。"""
    with sessions() as session:
        _seeded, job_id, candidates, _gateway = _confirmed_candidates(session, tmp_path, monkeypatch)
        _seed_review_binding(session, session.get(ImportJob, job_id))
        broken = candidates[0].id
        run_ai_review(session, job_id, reviewer=_timeout_reviewer({str(broken)}))
        session.expire_all()
        calls: list[str] = []
        run_ai_review(session, job_id, reviewer=lambda request: calls.append(request["candidate_id"]))
        session.expire_all()
        record = session.get(QuestionCandidate, broken).split_evidence["ai_review"]
        assert calls == []
        assert {issue["code"] for issue in record["issues"]} == {"ai_review_timeout"}
        assert session.get(ImportJob, job_id).stage_states["ai_review"]["status"] == "succeeded"


def test_reviewer_exception_is_isolated_per_candidate(sessions, tmp_path, monkeypatch):
    """关闭隔离后，单题调用报错保留同卷已通过题进度，直接阻断任务进入向量化并支持重试续跑。"""
    import asyncio

    monkeypatch.setattr("app.services.imports.ai_review.ISOLATED_FAILURE_MAX_RATIO", 0)

    from app.services.imports.control import retry_job
    from app.services.imports.stages.embed import run_embedding
    from app.services.imports.stages.prepare_pdf import ImportStageFailurePersisted
    from tests.conftest import TestSessionLocal

    with sessions() as session:
        seeded, job_id, candidates, _gateway = _confirmed_candidates(session, tmp_path, monkeypatch)
        _seed_review_binding(session, session.get(ImportJob, job_id))
        broken = candidates[0].id

        def reviewer(request):
            if request["candidate_id"] == str(broken):
                raise TimeoutError("simulated timeout")
            return _review_response(request, generated_answer="1", generated_solution="2")

        run_ai_review(session, job_id, reviewer=reviewer)
        session.expire_all()
        job = session.get(ImportJob, job_id)
        failed = session.get(QuestionCandidate, broken)
        assert failed.split_evidence["ai_review"]["status"] == "failed"
        assert {i["code"] for i in failed.split_evidence["ai_review"]["issues"]} == {"ai_review_timeout"}
        assert failed.status is CandidateStatus.review_required
        other = session.get(QuestionCandidate, candidates[1].id)
        assert other.split_evidence["ai_review"]["status"] == "passed"
        assert other.answer_text == "1"
        assert job.status is ImportJobStatus.failed
        assert job.error_code == "AI_REVIEW_FAILED"
        assert job.stage_states["ai_review"]["status"] == "failed"
        assert job.stage_states["ai_review"]["finished_count"] == 1
        assert job.stage_states["ai_review"]["failed_count"] == 1
        assert job.stage_states["ai_review"]["passed_count"] == 1
        assert "独立 AI 审核报错" in job.stage_states["ai_review"]["error"]["message"]

        with pytest.raises(ImportStageFailurePersisted) as blocked:
            run_embedding(session, job_id, client_factory=_FakeEmbeddingClient)
        assert blocked.value.code == "AI_REVIEW_FAILED"

    async def request_retry():
        async with TestSessionLocal() as async_db:
            await retry_job(async_db, job_id=job_id, identity=ADMIN)

    asyncio.run(request_retry())
    retried_calls: list[str] = []
    with sessions() as session:
        run_ai_review(
            session,
            job_id,
            reviewer=lambda req: retried_calls.append(req["candidate_id"])
            or _review_response(req, generated_answer="9", generated_solution="10"),
        )
        session.expire_all()
        assert retried_calls == [str(broken)], "重试失败阶段必须复用已通过题，仅重跑报错题"
        job = session.get(ImportJob, job_id)
        assert job.stage_states["ai_review"]["status"] == "succeeded"
        assert job.stage_states["ai_review"]["passed_count"] == 2


def test_wrong_image_id_in_evidence_fails_closed(sessions, tmp_path, monkeypatch):
    """证据引用未知图片 ID 时不通过。"""

    with sessions() as session:
        seeded, job_id, candidates, _gateway = _confirmed_candidates(session, tmp_path, monkeypatch)
        _seed_review_binding(session, session.get(ImportJob, job_id))

        def reviewer(request):
            response = _review_response(request, generated_answer="1")
            response["corrections"][0]["evidence"]["image_ids"] = ["part:ghost"]
            return response

        run_ai_review(session, job_id, reviewer=reviewer)
        session.expire_all()
        for row in candidates:
            assert row.split_evidence["ai_review"]["status"] == "failed"
            assert "ai_review_image_coverage" in {
                i["code"] for i in row.split_evidence["ai_review"]["issues"]
            }
            assert row.answer_text in (None, "")


def test_unknown_image_id_in_coverage_fails_closed(sessions, tmp_path, monkeypatch):
    """`inspected_image_ids` 出现不存在的来源图片时不通过。

    真正「漏图」（来源有 2 张、只核对其中 1 张）的断言在
    `test_ai_review_contract.py::test_missing_or_extra_image_is_rejected` 与
    `::test_checks_must_collectively_cover_every_image`：本夹具每题只有 1 张来源图，
    截断后集合不变，无法在此构造「留 1 缺 1」，故不重复。
    """

    with sessions() as session:
        seeded, job_id, candidates, _gateway = _confirmed_candidates(session, tmp_path, monkeypatch)
        _seed_review_binding(session, session.get(ImportJob, job_id))

        def reviewer(request):
            response = _review_response(request, generated_answer="1", generated_solution="2")
            # 多报一个并不存在的来源图片：集合不等，必须失败关闭。
            response["inspected_image_ids"] = [*response["inspected_image_ids"], "part:not-delivered"]
            return response

        run_ai_review(session, job_id, reviewer=reviewer)
        session.expire_all()
        for row in candidates:
            assert row.split_evidence["ai_review"]["status"] == "failed"
            assert "ai_review_image_coverage" in {
                i["code"] for i in row.split_evidence["ai_review"]["issues"]
            }
            assert row.answer_text in (None, "")


def test_identity_mismatch_fails_closed(sessions, tmp_path, monkeypatch):
    """响应身份与当前候选/材料不符时不保存、不推进。"""

    with sessions() as session:
        seeded, job_id, candidates, _gateway = _confirmed_candidates(session, tmp_path, monkeypatch)
        _seed_review_binding(session, session.get(ImportJob, job_id))

        def reviewer(request):
            return _review_response(request, candidate_id="other-candidate", generated_answer="1")

        run_ai_review(session, job_id, reviewer=reviewer)
        session.expire_all()
        for row in candidates:
            assert row.split_evidence["ai_review"]["status"] == "failed"
            assert {i["code"] for i in row.split_evidence["ai_review"]["issues"]} == {
                "ai_review_identity_mismatch"
            }


def test_tampered_source_image_blocks_passed_decision(sessions, tmp_path, monkeypatch):
    """审核期间来源图片被改动时，通过结论不落库。"""

    with sessions() as session:
        seeded, job_id, candidates, _gateway = _confirmed_candidates(session, tmp_path, monkeypatch)
        _seed_review_binding(session, session.get(ImportJob, job_id))
        target = candidates[0]

        def reviewer(request):
            if request["candidate_id"] == str(target.id):
                # 在“模型思考”期间篡改真实材料字节。
                artifact_id = _artifact_id_for(session, job_id, request["question_key"])
                path = _artifact_path(session, artifact_id)
                path.write_bytes(path.read_bytes() + b"tamper")
            return _review_response(request, generated_answer="1", generated_solution="2")

        run_ai_review(session, job_id, reviewer=reviewer)
        session.expire_all()
        row = session.get(QuestionCandidate, target.id)
        assert row.answer_text in (None, "")
        assert row.split_evidence["ai_review"]["status"] == "failed"
        assert current_ai_review_passed(row, session.get(ImportJob, job_id)) is False


def test_missing_review_binding_blocks_run_and_keeps_candidates_human(sessions, tmp_path, monkeypatch):
    """缺少独立审核绑定行时不得凭冻结字典放行。"""

    with sessions() as session:
        seeded, job_id, candidates, _gateway = _confirmed_candidates(session, tmp_path, monkeypatch)
        snapshot = _seed_review_binding(session, session.get(ImportJob, job_id))
        # 冻结快照仍在，但真实绑定行被移除：注入模式同样必须校验真实绑定。
        binding = session.get(ModelBinding, uuid.UUID(snapshot["binding_id"]))
        session.delete(binding)
        session.commit()
        calls = []
        run_ai_review(session, job_id, reviewer=lambda request: calls.append(request) or _review_response(request))
        session.expire_all()
        assert calls == [], "真实绑定缺失时不得调用模型"
        for row in candidates:
            record = row.split_evidence["ai_review"]
            assert record["status"] == "failed"
            # 绑定行不存在即模型不可用；无论归为哪一类，都必须是失败关闭而非放行。
            assert {i["code"] for i in record["issues"]} <= {
                "ai_review_model_unavailable", "ai_review_model_mismatch",
                "ai_review_source_invalid",
            }
            assert row.answer_text in (None, "")


def test_frozen_binding_must_stay_current_and_enabled(sessions, tmp_path, monkeypatch):
    """冻结审核绑定被停用或版本漂移时失败关闭，不静默换模型。"""

    with sessions() as session:
        seeded, job_id, candidates, _gateway = _confirmed_candidates(session, tmp_path, monkeypatch)
        snapshot = _seed_review_binding(session, session.get(ImportJob, job_id))
        binding = session.get(ModelBinding, uuid.UUID(snapshot["binding_id"]))
        binding.is_enabled = False
        session.commit()
        calls = []
        run_ai_review(session, job_id, reviewer=lambda request: calls.append(request) or _review_response(request))
        session.expire_all()
        assert calls == []
        for row in candidates:
            assert row.split_evidence["ai_review"]["status"] == "failed"


# --------------------------------------------------------- 门禁与发布（B/C）


def test_ai_system_approval_credentials_survive_publish_and_reject_tampering(
    sessions, tmp_path, monkeypatch
):
    """真实发布后系统凭证有效；篡改版本/凭证即失效。

    复用真实发布 fixture（注入 reviewer，不 mock 批准函数）：
    发布把候选版本从 N 推到 N+1，凭证同时记录 candidate_version=N、result_version=N+1；
    随后任何版本漂移或凭证字段改动都必须判为无效。
    """

    from app.services.imports.stages.embed import run_embedding
    from app.services.imports.stages.route import run_route
    from app.services.questions.automatic_review import valid_system_decision
    from app.tasks.import_pipeline.dispatcher import run_import_job

    with sessions() as session:
        seeded, job_id, candidates, _gateway = _confirmed_candidates(session, tmp_path, monkeypatch)
        _seed_review_binding(session, session.get(ImportJob, job_id))
        run_ai_review(
            session, job_id,
            reviewer=lambda request: _review_response(request, generated_solution="2"),
        )
        run_embedding(session, job_id, client_factory=_FakeEmbeddingClient)
        assert run_import_job(session, job_id) is True
        session.expire_all()
        run_route(session, job_id)
        session.expire_all()

        job = session.get(ImportJob, job_id)
        row = session.get(QuestionCandidate, candidates[0].id)
        assert row.status is CandidateStatus.approved
        approval = row.split_evidence["system_approval"]
        # N→N+1：输入版本与批准结果版本严格相差 1，且当前版本等于结果版本。
        assert type(approval["candidate_version"]) is int
        assert approval["result_version"] == approval["candidate_version"] + 1
        assert row.version == approval["result_version"]
        assert approval["policy"] == REVIEW_POLICY
        relation = session.scalar(select(PaperQuestion).where(PaperQuestion.candidate_id == row.id))
        assert relation is not None and session.get(Question, relation.question_id) is not None
        assert valid_system_decision(row, job) is True

        # 版本漂移：把结果版本改成不再等于输入版本 +1 即失效。
        # 注意候选使用 version_id_col，flush 会自动升版，因此这里只在内存里改并直接判定。
        tampered = dict(row.split_evidence)
        tampered["system_approval"] = {**approval, "result_version": approval["result_version"] + 1}
        row.split_evidence = tampered
        assert valid_system_decision(row, job) is False

        # 篡改内容摘要同样失效。
        tampered["system_approval"] = {**approval, "content_hash": "0" * 64}
        row.split_evidence = tampered
        assert valid_system_decision(row, job) is False

        # 篡改审核快照 hash（AI 结论已变）也失效。
        tampered["system_approval"] = {**approval, "ai_review_hash": "0" * 64}
        row.split_evidence = tampered
        assert valid_system_decision(row, job) is False

        # 篡改审核绑定/策略 hash 同样失效。
        for key in ("review_binding_hash", "review_policy_hash"):
            tampered["system_approval"] = {**approval, key: "0" * 64}
            row.split_evidence = tampered
            assert valid_system_decision(row, job) is False

        # 凭证自称非 system 或 decision 非 approve 也不能冒充。
        for key, value in (("actor_role", "user"), ("decision", "reject"), ("policy", "rules-v1")):
            tampered["system_approval"] = {**approval, key: value}
            row.split_evidence = tampered
            assert valid_system_decision(row, job) is False

        # 发布后凭证绑定的是批准结果版本；候选版本漂移即失效。
        tampered["system_approval"] = approval
        row.split_evidence = tampered
        row.version = approval["result_version"] + 1
        assert valid_system_decision(row, job) is False

        # 复原后仍然有效，证明前面每次失效都来自被篡改的那一项。
        row.version = approval["result_version"]
        assert valid_system_decision(row, job) is True


def test_passed_review_is_required_for_automatic_publish(sessions, tmp_path, monkeypatch):
    """真实向量化+路由后，无疑问题自动批准并保留来源，有疑问的题留人工且整卷定稿前不提前建题。"""

    from app.services.imports.stages.route import run_route
    from app.services.imports.stages.embed import run_embedding
    from app.services.questions.automatic_review import recorded_ai_system_decision
    from app.tasks.import_pipeline.dispatcher import run_import_job

    with sessions() as session:
        seeded, job_id, candidates, gateway = _confirmed_candidates(session, tmp_path, monkeypatch)
        _seed_review_binding(session, session.get(ImportJob, job_id))
        _seed_secondary_review_binding(session, session.get(ImportJob, job_id))
        mixed = candidates[0].id

        def reviewer(request):
            if request["candidate_id"] == str(mixed):
                return _review_response(request, status="needs_review", generated_answer="1",
                                        generated_solution="2",
                                        issues=[{"code": "stem_truncated", "message": "题干被裁断"}])
            return _review_response(
                request, generated_answer="1", generated_solution="2", allow_multi_core=True,
            )

        run_ai_review(session, job_id, reviewer=reviewer, post_repair_verifier=_verify_ok)
        run_embedding(session, job_id, client_factory=_FakeEmbeddingClient)
        # 向量化后阶段停在 deduplicating；走真实调度器把它推进到 routing，
        # 而不是手工改 current_stage（那会绕过生产阶段推进）。
        assert run_import_job(session, job_id) is True
        session.refresh(session.get(ImportJob, job_id))
        assert session.get(ImportJob, job_id).current_stage is ImportJobStage.routing
        run_route(session, job_id)
        session.expire_all()
        job = session.get(ImportJob, job_id)
        rows = list(session.scalars(
            select(QuestionCandidate)
            .where(QuestionCandidate.import_job_id == job_id)
            .order_by(QuestionCandidate.source_order)
        ))
        good = next(row for row in rows if row.id != mixed)
        bad = next(row for row in rows if row.id == mixed)
        # 无疑问题先记录系统批准并保留原文补全来源；整卷仍有待审题时不提前建正式题。
        assert good.status is CandidateStatus.approved
        assert recorded_ai_system_decision(good, job) is True
        assert good.answer_text == "1" and good.solution_text == "2"
        assert good.split_evidence["content_provenance"]["answer"]["source"] == "original"
        assert good.split_evidence["content_provenance"]["solution"]["source"] == "original"
        assert session.scalar(select(Question).where(Question.created_by_job_id == job_id)) is None
        # 异常题只自己进人工，其余继续。
        assert bad.status is CandidateStatus.review_required
        review = job.stage_outputs["question_review"]
        assert review["status"] == "pending"
        assert review["policy"] == REVIEW_POLICY
        assert review["pending_count"] == 1
        assert review["automatic_count"] == 1
        assert "AI" in review["summary"]
        assert job.stage_states["question_review"]["status"] == "pending"


def test_publish_requires_current_ai_review(sessions, tmp_path, monkeypatch):
    """内容变化后旧审核结论失效，不能继续作为自动批准依据。"""

    with sessions() as session:
        seeded, job_id, candidates, _gateway = _confirmed_candidates(session, tmp_path, monkeypatch)
        _seed_review_binding(session, session.get(ImportJob, job_id))
        run_ai_review(
            session, job_id,
            reviewer=lambda request: _review_response(request, generated_solution="2"),
        )
        run_embedding(session, job_id, client_factory=_FakeEmbeddingClient)
        session.expire_all()
        job = session.get(ImportJob, job_id)
        row = session.get(QuestionCandidate, candidates[0].id)
        assert current_ai_review_passed(row, job) is True
        # 人工改动内容后 AI 结论必须失效。
        from app.services.questions.source_review import revoke_content_approval

        row.stem_text = "人工改写题干"
        revoke_content_approval(row)
        session.commit()
        session.expire_all()
        row = session.get(QuestionCandidate, candidates[0].id)
        assert current_ai_review_passed(row, job) is False
        assert ai_review_problem(row, job) == "ai_review_stale"
        assert row.split_evidence["ai_review"]["status"] == "stale"


def test_fill_clears_expected_missing_and_recomputes_hard_gate(sessions, tmp_path, monkeypatch):
    """只有缺失码时补空成功：移除该码并重算硬门禁。"""

    with sessions() as session:
        seeded, job_id, candidates, _gateway = _confirmed_candidates(session, tmp_path, monkeypatch)
        _seed_review_binding(session, session.get(ImportJob, job_id))
        target = candidates[0]
        # 生产形态：材料预期含解析但识别没产出，候选字段仍为空 → 可交审核裁决。
        evidence = dict(target.split_evidence)
        evidence["problems"] = ["solution_expected_missing"]
        evidence["content_hash"] = content_hash_of(target)
        target.split_evidence = evidence
        target.hard_gate_failed = True
        session.commit()

        run_ai_review(
            session, job_id,
            reviewer=lambda request: _review_response(request, generated_solution="2"),
        )
        session.expire_all()
        row = session.get(QuestionCandidate, target.id)
        assert row.solution_text == "2", "允许补的缺失字段应被补上"
        problems = row.split_evidence.get("problems") or []
        assert "solution_expected_missing" not in problems, "补上后该缺失码必须移除"
        assert row.hard_gate_failed is False, "缺失码是唯一问题时硬门禁应重算复位"


def test_real_problem_is_never_cleared_by_fill(sessions, tmp_path, monkeypatch):
    """真实结构问题（来源引用缺失）存在时不得补写，且该码必须保留。

    非缺失码进入 `_blockers` 后结论为 needs_review，因此根本不会发生补写；
    这里同时验证「不补写」与「真实问题保留、硬门禁不复位」两件事。
    """

    with sessions() as session:
        seeded, job_id, candidates, _gateway = _confirmed_candidates(session, tmp_path, monkeypatch)
        _seed_review_binding(session, session.get(ImportJob, job_id))
        target = candidates[0]
        evidence = dict(target.split_evidence)
        evidence["problems"] = ["solution_expected_missing", "solution_source_ref_missing"]
        evidence["content_hash"] = content_hash_of(target)
        target.split_evidence = evidence
        target.hard_gate_failed = True
        session.commit()

        run_ai_review(
            session, job_id,
            reviewer=lambda request: _review_response(request, generated_solution="2"),
        )
        session.expire_all()
        row = session.get(QuestionCandidate, target.id)
        assert row.solution_text in (None, ""), "仍有真实结构问题时不得补写"
        problems = row.split_evidence.get("problems") or []
        assert "solution_source_ref_missing" in problems, "真实结构问题不能因补解析被清除"
        assert "solution_expected_missing" in problems, "未发生补写时缺失码也必须保留"
        assert row.hard_gate_failed is True, "仍有真实结构问题，硬门禁不能复位"
        assert row.split_evidence["ai_review"]["status"] == "needs_review"


def test_expected_missing_without_fill_stays_blocking(sessions, tmp_path, monkeypatch):
    """模型没补该字段时，expected_missing 必须保留并继续阻止通过。"""

    with sessions() as session:
        seeded, job_id, candidates, _gateway = _confirmed_candidates(session, tmp_path, monkeypatch)
        _seed_review_binding(session, session.get(ImportJob, job_id))
        target = candidates[0]
        evidence = dict(target.split_evidence)
        evidence["problems"] = ["solution_expected_missing"]
        evidence["content_hash"] = content_hash_of(target)
        target.split_evidence = evidence
        session.commit()

        # 模型报原图存在解析但未给出安全补全：不得通过，也不得清掉缺失码。
        run_ai_review(
            session, job_id,
            reviewer=lambda request: _review_response(request, source_solution="present", generated_solution=None),
        )
        session.expire_all()
        row = session.get(QuestionCandidate, target.id)
        assert row.solution_text in (None, "")
        assert row.split_evidence["ai_review"]["status"] == "needs_review"
        assert "solution_expected_missing" in (row.split_evidence.get("problems") or [])


def test_expected_missing_with_nonempty_field_stays_blocking(sessions, tmp_path, monkeypatch):
    """字段已非空却残留 expected_missing 时仍失败关闭，不被当成可补缺失。"""

    with sessions() as session:
        seeded, job_id, candidates, _gateway = _confirmed_candidates(session, tmp_path, monkeypatch)
        _seed_review_binding(session, session.get(ImportJob, job_id))
        target = candidates[0]
        evidence = dict(target.split_evidence)
        evidence["problems"] = ["answer_expected_missing"]
        target.answer_text = "已识别到的原答案"
        evidence["content_hash"] = content_hash_of(target)
        target.split_evidence = evidence
        target.hard_gate_failed = True
        session.commit()

        run_ai_review(
            session, job_id,
            reviewer=lambda request: _review_response(request, generated_solution="2"),
        )
        session.expire_all()
        row = session.get(QuestionCandidate, target.id)
        assert row.answer_text == "已识别到的原答案", "已有内容不得被覆盖"
        assert row.split_evidence["ai_review"]["status"] == "needs_review"
        assert "answer_expected_missing" in (row.split_evidence.get("problems") or []), (
            "字段非空说明该缺失码与实际不符，必须保留并转人工"
        )


def test_repeat_run_does_not_consume_completed_review(sessions, tmp_path, monkeypatch):
    """重复 dispatch 不再消费已完成审核，也不重复调用模型。"""

    with sessions() as session:
        seeded, job_id, candidates, _gateway = _confirmed_candidates(session, tmp_path, monkeypatch)
        _seed_review_binding(session, session.get(ImportJob, job_id))
        calls = []

        def reviewer(request):
            calls.append(request["candidate_id"])
            return _review_response(request, generated_answer="1", generated_solution="2")

        run_ai_review(session, job_id, reviewer=reviewer)
        assert len(calls) == 2
        session.expire_all()
        job = session.get(ImportJob, job_id)
        state = job.stage_states["ai_review"]
        calls_after_first = state["questions"][str(candidates[0].id)]["model_calls"]
        run_ai_review(session, job_id, reviewer=reviewer)
        session.expire_all()
        assert len(calls) == 2, "已完成审核不应再次调用模型"
        job = session.get(ImportJob, job_id)
        state = job.stage_states["ai_review"]
        assert state["status"] == "succeeded"
        assert state["questions"][str(candidates[0].id)]["model_calls"] == calls_after_first


def test_active_owner_cannot_be_preempted_by_timeout(sessions, tmp_path, monkeypatch):
    """运行中的其他 owner 不能仅因超时被抢占，重复入口抛 Superseded。"""

    from app.services.imports.stages.prepare_pdf import ImportStageSuperseded

    with sessions() as session:
        seeded, job_id, candidates, _gateway = _confirmed_candidates(session, tmp_path, monkeypatch)
        _seed_review_binding(session, session.get(ImportJob, job_id))
        job = session.get(ImportJob, job_id)
        states = dict(job.stage_states)
        states["ai_review"] = {
            "schema": AI_REVIEW_SCHEMA, "status": "running", "attempt_token": str(uuid.uuid4()),
            "attempt_owner": str(uuid.uuid4()), "attempt_expires_at": "2000-01-01T00:00:00+00:00",
            "questions": {}, "finished_count": 0,
        }
        job.stage_states = states
        session.commit()
        with pytest.raises(ImportStageSuperseded):
            run_ai_review(session, job_id, reviewer=lambda request: _review_response(request))


def test_dead_owner_is_recovered_and_budget_is_preserved(sessions, tmp_path, monkeypatch):
    """本机已死亡 owner 可恢复，并保留 model_calls 与 logical_call_id。"""

    with sessions() as session:
        seeded, job_id, candidates, _gateway = _confirmed_candidates(session, tmp_path, monkeypatch)
        _seed_review_binding(session, session.get(ImportJob, job_id))
        job = session.get(ImportJob, job_id)
        dead_owner = str(uuid.uuid4())
        logical = str(uuid.uuid4())
        states = dict(job.stage_states)
        states["ai_review"] = {
            "schema": AI_REVIEW_SCHEMA, "status": "running", "attempt_token": str(uuid.uuid4()),
            "attempt_owner": dead_owner, "questions": {
                str(candidates[0].id): {
                    "status": "running", "attempt_token": "old", "model_calls": 1,
                    "logical_call_id": logical, "input_fingerprint": "stale",
                }
            },
            "finished_count": 0,
        }
        job.stage_states = states
        session.commit()
        monkeypatch.setattr("app.services.imports.ai_review.dead_instances", lambda *_: [dead_owner])
        seen: list[dict] = []
        run_ai_review(
            session, job_id,
            reviewer=lambda request: seen.append(request) or _review_response(
                request, generated_answer="1", generated_solution="2"
            ),
        )
        session.expire_all()
        assert len(seen) == 2
        job = session.get(ImportJob, job_id)
        assert job.stage_states["ai_review"]["status"] == "succeeded"
        assert job.stage_states["ai_review"]["passed_count"] == 2


def test_reopen_regions_invalidates_ai_review(sessions, tmp_path, monkeypatch):
    """重开裁剪使 AI 结论失效，且不把重裁记成人工正文编辑。"""

    from app.services.imports.region_review import reopen_regions

    with sessions() as session:
        seeded, job_id, candidates, _gateway = _confirmed_candidates(session, tmp_path, monkeypatch)
        _seed_review_binding(session, session.get(ImportJob, job_id))
        run_ai_review(
            session, job_id,
            reviewer=lambda request: _review_response(request, generated_solution="2"),
        )
        session.expire_all()
        job = session.get(ImportJob, job_id)
        revision = job.stage_outputs["regions"]["revision"]
        reopened = reopen_regions(session, job_id, revision, ADMIN)
        assert reopened["bundle_confirmation"]["active"] is False
        session.expire_all()
        for row in candidates:
            session.refresh(row)
            record = row.split_evidence["ai_review"]
            assert record["status"] == "stale"
            assert record["stale_reason"] == "region_review_reopened"
            assert not row.split_evidence.get("human_content_edited")
            assert row.embedding_status == "stale"
        job = session.get(ImportJob, job_id)
        assert job.stage_states["ai_review"]["status"] == "superseded"
        assert job.stage_states["ai_review"]["attempt_owner"] is None


def test_cancelled_job_does_not_run_review(sessions, tmp_path, monkeypatch):
    """取消后的任务不再执行审核。"""

    from app.services.imports.stages.prepare_pdf import ImportStageSuperseded

    with sessions() as session:
        seeded, job_id, candidates, _gateway = _confirmed_candidates(session, tmp_path, monkeypatch)
        _seed_review_binding(session, session.get(ImportJob, job_id))
        job = session.get(ImportJob, job_id)
        job.cancel_requested = True
        session.commit()
        calls = []
        with pytest.raises(ImportStageSuperseded):
            run_ai_review(session, job_id, reviewer=lambda request: calls.append(request))
        assert calls == []


def test_legacy_job_without_markers_skips_review(sessions, tmp_path, monkeypatch):
    """无新标记的历史任务不触发审核，也不改其既有语义。"""

    with sessions() as session:
        seeded, job_id, candidates, _gateway = _confirmed_candidates(session, tmp_path, monkeypatch)
        calls = []
        run_ai_review(session, job_id, reviewer=lambda request: calls.append(request))
        assert calls == []
        session.expire_all()
        job = session.get(ImportJob, job_id)
        assert "ai_review" not in (job.stage_states or {})
        for row in candidates:
            assert "ai_review" not in row.split_evidence


# ------------------------------------------------------------------ 测试辅助


class _FakeEmbeddingClient:
    """离线向量替身：只替代向量 HTTP，不联网；签名与生产 EmbeddingClient 一致。"""

    def __init__(self, config):
        self.config = config

    async def embed(self, inputs, **_kwargs):
        from app.clients.embedding_constants import EMBEDDING_DIMENSION

        vectors = []
        for index, _text in enumerate(inputs):
            vector = [0.0] * EMBEDDING_DIMENSION
            vector[index % EMBEDDING_DIMENSION] = 1.0
            vectors.append(vector)
        return vectors


def _artifact_id_for(session, job_id, question_key) -> str:
    job = session.get(ImportJob, job_id)
    entry = job.stage_outputs["regions"]["bundles"]["questions"][question_key]
    bundle = entry["bundle"]
    return bundle["parts"][0]["image_artifact_id"]


def _artifact_path(session, artifact_id):
    artifact = session.get(ProcessingArtifact, uuid.UUID(str(artifact_id)))
    file_rec = session.get(File, artifact.file_id)
    return settings.STORAGE_ROOT / file_rec.storage_key
