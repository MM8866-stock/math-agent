"""配置职责、历史兼容与只读契约回归；不调用真实供应商。"""

from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock
import uuid
import pytest

from app.schemas.settings import ModelBindingResponse, QuestionSplitParameters, ReviewPolicyUpdate
from app.services.imports import ai_review, execution_config, recognition
from app.services.settings import review_policy
from app.services.settings.model_capabilities import model_request_parameters
from app.services.questions.duplicate_matcher import decide_duplicate
from app.services.questions.publication import frozen_duplicate_detection_enabled
from app.services.questions.quality_router import ReviewPolicySnapshot
from app.utils.errors import BusinessError


def test_sparse_response_is_selected_by_purpose_not_timeout():
    for timeout in (120, 301):
        response = ModelBindingResponse(
            id=uuid.uuid4(),
            purpose="question_extract_vision",
            provider_id=uuid.uuid4(),
            model_name="test",
            parameters={"timeout_seconds": timeout},
            config_version=1,
            status="active",
            namespace_state="trusted",
            enabled=True,
            created_at=datetime.now(timezone.utc),
            updated_at=datetime.now(timezone.utc),
        )
        assert isinstance(response.parameters, QuestionSplitParameters)
        assert response.parameters.api_path == "/chat/completions"


def test_reasoning_does_not_enlarge_explicit_output_budget():
    assert (
        model_request_parameters({}, {"max_output_tokens": 4096, "supports_reasoning": True})["max_output_tokens"] == 4096
    )


def test_formal_dedup_uses_frozen_policy_thresholds():
    candidate = SimpleNamespace(
        stem_text="2+2", question_type="fill_blank", options_json={}, answer_text="4"
    )
    target = SimpleNamespace(id=uuid.uuid4(), **candidate.__dict__)
    policy = ReviewPolicySnapshot.from_state(
        {
            "version": 2,
            "auto_approve_enabled": True,
            "auto_approve_min_confidence": ".95",
            "provisional_min_confidence": ".8",
            "random_sample_rate": "0",
            "similar_candidate_threshold": ".80",
            "auto_duplicate_threshold": ".85",
        }
    )
    result = decide_duplicate(
        candidate,
        [{"question": target, "question_id": target.id, "score": 0.90}],
        policy=policy,
    )
    assert result.kind == "duplicate"
    assert policy.to_state()["auto_duplicate_threshold"] == "0.85"


def test_legacy_thresholds_are_historical_not_current():
    policy = ReviewPolicySnapshot.from_state(
        {
            "version": 1,
            "auto_approve_enabled": True,
            "auto_approve_min_confidence": ".95",
            "provisional_min_confidence": ".8",
            "random_sample_rate": "0",
        }
    )
    assert policy.duplicate_detection_enabled is True
    assert policy.similar_candidate_threshold == Decimal(".92")
    assert policy.auto_duplicate_threshold == Decimal(".98")


def test_disabled_duplicate_detection_treats_matches_as_new_without_clearing_thresholds():
    candidate = SimpleNamespace(
        stem_text="2+2", question_type="fill_blank", options_json={}, answer_text="4"
    )
    target = SimpleNamespace(id=uuid.uuid4(), **candidate.__dict__)
    conflict_target = SimpleNamespace(
        id=uuid.uuid4(), **{**candidate.__dict__, "answer_text": "5"}
    )
    policy = ReviewPolicySnapshot.from_state(
        {
            "version": 3,
            "auto_approve_enabled": True,
            "auto_approve_min_confidence": ".95",
            "provisional_min_confidence": ".8",
            "random_sample_rate": "0",
            "duplicate_detection_enabled": False,
            "similar_candidate_threshold": ".97",
            "auto_duplicate_threshold": ".98",
        }
    )
    for matches in (
        [{"question": target, "question_id": target.id, "score": 1.0}],
        [{"question": conflict_target, "question_id": conflict_target.id, "score": 1.0}],
    ):
        result = decide_duplicate(candidate, matches, policy=policy)
        assert result.kind == "new"
        assert result.question_id is None
        assert result.evidence is None
    assert policy.similar_candidate_threshold == Decimal(".97")
    assert policy.auto_duplicate_threshold == Decimal(".98")
    assert policy.to_state()["duplicate_detection_enabled"] is False


def test_provisional_is_refused_at_both_automatic_gates(monkeypatch):
    from app.services.questions import automatic_review, publishing

    candidate = SimpleNamespace(
        split_evidence={"content_hash": "same"}, hard_gate_failed=False
    )
    duplicate, quality = (
        SimpleNamespace(kind="new"),
        SimpleNamespace(kind="provisional"),
    )
    monkeypatch.setattr(automatic_review, "approval_blockers", lambda _: [])
    monkeypatch.setattr(automatic_review, "content_hash_of", lambda _: "same")
    assert (
        automatic_review.automatic_candidate_problem(candidate, duplicate, quality)
        == "quality_requires_review"
    )
    monkeypatch.setattr(publishing, "automatic_review_enabled", lambda _: True)
    monkeypatch.setattr(publishing, "approval_blockers", lambda _: [])
    monkeypatch.setattr(publishing, "route_quality", lambda *_: quality)
    job = SimpleNamespace(
        stage_inputs={
            "review_policy_snapshot": {
                "version": 1,
                "auto_approve_enabled": True,
                "auto_approve_min_confidence": ".95",
                "provisional_min_confidence": ".8",
                "random_sample_rate": "0",
            }
        }
    )
    approval = {
        "actor_role": "system",
        "policy": publishing.RULES_POLICY,
        "decision": "approve",
        "review_policy_version": 1,
    }
    with pytest.raises(publishing.PublishingError, match="manual quality review"):
        publishing._require_system_approval(job, candidate, "active", approval)


def test_page_configuration_can_only_tighten_the_hard_limit():
    from app.config import Settings
    from pydantic import ValidationError

    with pytest.raises(ValidationError, match="MAX_PAGES"):
        Settings(MAX_PAGES=41)
    assert Settings(MAX_PAGES=20).MAX_PAGES == 20


@pytest.mark.asyncio
@pytest.mark.parametrize("pipeline", ["mineru-region-v1", "zjw-question-llm-v1"])
async def test_current_without_explicit_new_pdf_selection_preserves_parent_route(
    pipeline, monkeypatch
):
    freeze = AsyncMock(return_value={"pipeline_version": pipeline})
    monkeypatch.setattr(recognition, "freeze_region_selection", freeze)
    monkeypatch.setattr(execution_config, "inherit_config", AsyncMock())
    with pytest.raises(BusinessError, match="显式选择"):
        await execution_config.current_config(
            None, {"recognition_mode": recognition.MODE_VISION, "source_edition": "annotated"}, pipeline
        )
    freeze.assert_not_called()


# ------------------------------------------------------- 审核策略与模型热切换纯回归


def _policy_payload(**overrides):
    payload = {
        "version": 3,
        "auto_approve_enabled": True,
        "auto_approve_min_confidence": 0.95,
        "provisional_min_confidence": 0.80,
        "random_sample_rate": 0.10,
        "similar_candidate_threshold": 0.92,
        "auto_duplicate_threshold": 0.98,
    }
    payload.update(overrides)
    return payload


def test_review_policy_update_omitted_duplicate_detection_parses_as_none():
    body = ReviewPolicyUpdate.model_validate(_policy_payload())

    assert body.duplicate_detection_enabled is None


def test_review_policy_update_explicit_flag_is_preserved():
    body = ReviewPolicyUpdate.model_validate(
        _policy_payload(duplicate_detection_enabled=False)
    )

    assert body.duplicate_detection_enabled is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("current_exists", "overrides", "expected_flag"),
    [(True, {}, False), (True, {"duplicate_detection_enabled": True}, True), (False, {}, True)],
)
async def test_update_review_policy_resolves_duplicate_detection(
    monkeypatch, current_exists, overrides, expected_flag,
):
    version = 3 if current_exists else 1
    current = None
    if current_exists:
        values = review_policy.DEFAULT_REVIEW_POLICY.model_dump()
        values["duplicate_detection_enabled"] = False
        current = SimpleNamespace(version=version, is_current=True, retired_at=None, **values)

    async def _noop(*_args, **_kwargs):
        return None

    async def _select_current(_db, *, for_update=False):
        return current

    monkeypatch.setattr(review_policy, "lock_question_embedding_purpose", lambda _db: None)
    monkeypatch.setattr(review_policy, "_lock_policy_scope", _noop)
    monkeypatch.setattr(review_policy, "_select_current", _select_current)
    monkeypatch.setattr(review_policy, "append_audit_event", _noop)

    session = SimpleNamespace(
        run_sync=_noop,
        flush=_noop,
        add=lambda _policy: None,
    )
    body = ReviewPolicyUpdate.model_validate(_policy_payload(version=version, **overrides))
    policy = await review_policy.update_review_policy(
        session, body=body, actor=SimpleNamespace(user_id=uuid.uuid4())
    )

    assert policy.version == version + 1
    assert policy.duplicate_detection_enabled is expected_flag


def test_frozen_duplicate_detection_enabled_prefers_job_snapshot():
    job = SimpleNamespace(
        stage_inputs={"review_policy_snapshot": {"duplicate_detection_enabled": False}}
    )
    policy = SimpleNamespace(duplicate_detection_enabled=True)

    assert frozen_duplicate_detection_enabled(job, policy) is False


def test_frozen_duplicate_detection_enabled_falls_back_to_current_policy():
    job = SimpleNamespace(stage_inputs={})
    policy = SimpleNamespace(duplicate_detection_enabled=False)

    assert frozen_duplicate_detection_enabled(job, policy) is False
    assert frozen_duplicate_detection_enabled(SimpleNamespace(stage_inputs=None), None) is True


def test_p2_relocate_does_not_require_mineru_token_in_recognition_guard(monkeypatch):
    """P2-8: 重新定位复用已有 MinerU 产物，移除 MINERU_TOKEN 时不阻塞校验；新建/重解析仍强校验。"""
    from app.config import settings
    from app.services.imports.recognition import _require_mineru_region

    monkeypatch.setattr(settings, "MINERU_REGION_ENABLED", True)
    monkeypatch.setattr(settings, "MINERU_TOKEN", "")
    assert _require_mineru_region(require_token=False) is None
    with pytest.raises(BusinessError):
        _require_mineru_region(require_token=True)


def test_load_frozen_model_follows_active_binding_for_hot_swap(monkeypatch):
    """验证 load_frozen_model 按用途实时读取当前启用的模型与最新版本，并兼容降级 thinking_level。"""
    from app.models import ModelBindingStatus, ModelProvider
    from app.utils.errors import ErrorCode

    old_binding_id = uuid.uuid4()
    active_binding_id = uuid.uuid4()
    provider_id = uuid.uuid4()
    revision_id = uuid.uuid4()
    active_binding = SimpleNamespace(
        id=active_binding_id,
        purpose="question_extract_vision",
        status=ModelBindingStatus.active,
        is_enabled=True,
        config_version=9,
        provider_id=provider_id,
        model_name="hot-swapped-vision-v2",
        parameters={"api_path": "/chat/completions"},
    )
    provider = SimpleNamespace(id=provider_id, version=3, is_enabled=True)
    revision = SimpleNamespace(
        id=revision_id,
        provider_id=provider_id,
        provider_version=3,
        revoked_at=None,
        api_key_ciphertext=b"cipher",
        api_base_url="https://hot.example/v1",
        api_style="chat_completions",
        headers_ciphertext=None,
        model_configs=[{
            "id": "hot-swapped-vision-v2",
            "supports_images": True,
            "supports_reasoning": True,
            "thinking_levels": ["minimal", "medium"],
            "max_output_tokens": 8192,
            "context_window": 128000,
        }],
    )
    policy = SimpleNamespace(
        parameters={"thinking_level": "xhigh", "temperature": 0.0, "max_attempts": 1}
    )

    class FakeDb:
        def scalar(self, stmt):
            sql = str(stmt)
            if "model_bindings" in sql:
                return active_binding
            if "model_provider_revisions" in sql:
                return revision
            return None

        def get(self, model, ident):
            if model is ModelProvider and ident == provider_id:
                return provider
            return None

    monkeypatch.setattr(recognition, "_decrypt_text", lambda _c: "plain-key")
    monkeypatch.setattr(recognition, "_decrypt_headers", lambda _h: {})
    monkeypatch.setattr(recognition, "current_policy_sync", lambda *_a, **_kw: policy)
    monkeypatch.setattr(
        recognition,
        "runtime_capabilities_sync",
        lambda *_a, **_kw: {
            "supports_images": True,
            "supports_reasoning": True,
            "thinking_levels": ["minimal", "medium"],
            "max_output_tokens": 8192,
            "context_window": 128000,
            "supports_temperature": True,
            "default_thinking_level": None,
        },
    )

    old_snapshot = {
        "binding_id": str(old_binding_id),
        "config_version": 1,
        "purpose": "question_extract_vision",
        "requested_purpose": "question_extract_vision",
        "provider_version": 1,
        "process_policy_version": 1,
        "request_parameters": {},
    }
    loaded = recognition.load_frozen_model(FakeDb(), old_snapshot, purpose="question_extract_vision", images=True)
    assert loaded.binding_id == active_binding_id
    assert loaded.config_version == 9
    assert loaded.model_name == "hot-swapped-vision-v2"
    assert loaded.api_url == "https://hot.example/v1"
    assert loaded.api_key == "plain-key"
    assert loaded.revision_id == revision_id
    assert loaded.thinking_level is None

    # 旧任务的绑定已删除，定位应与实际调用使用同一份新版本能力。
    layout_snapshot = {**old_snapshot, "requested_purpose": "question_layout"}
    assert recognition.frozen_binding_images_ok(FakeDb(), layout_snapshot) == (True, None)
    assert recognition.frozen_binding_images_ok(FakeDb(), old_snapshot)[0] is False
    revision.model_configs[0]["supports_images"] = False
    assert recognition.frozen_binding_images_ok(FakeDb(), layout_snapshot) == (False, "当前启用的模型未开启图片能力")
    with pytest.raises(BusinessError, match="图片能力"):
        recognition.load_frozen_model(FakeDb(), layout_snapshot, purpose="question_layout", images=True)
    revision.model_configs[0]["supports_images"] = True

    # 停用用途时仍按 MODEL_NOT_CONFIGURED 拦截
    active_binding.is_enabled = False
    assert recognition.frozen_binding_images_ok(FakeDb(), layout_snapshot)[0] is False
    with pytest.raises(BusinessError) as disabled_exc:
        recognition.load_frozen_model(FakeDb(), old_snapshot, purpose="question_extract_vision", images=True)
    assert disabled_exc.value.code == ErrorCode.MODEL_NOT_CONFIGURED

    # 凭证吊销时仍按 MODEL_NOT_CONFIGURED 拦截
    active_binding.is_enabled = True
    revision.revoked_at = "2026-12-15T16:00:00+00:00"
    assert recognition.frozen_binding_images_ok(FakeDb(), layout_snapshot)[0] is False
    with pytest.raises(BusinessError) as revoked_exc:
        recognition.load_frozen_model(FakeDb(), old_snapshot, purpose="question_extract_vision", images=True)
    assert revoked_exc.value.code == ErrorCode.MODEL_NOT_CONFIGURED


def test_record_model_valid_accepts_live_hot_swap_and_rejects_tampering():
    """热切换审核模型后常规记录允许新公开模型标识，指定恢复记录与非法结构仍严格拒绝。"""
    frozen_id = str(uuid.uuid4())
    live_id = str(uuid.uuid4())
    provider_id = str(uuid.uuid4())
    candidate = SimpleNamespace(id=uuid.uuid4())
    frozen_binding = {
        "purpose": "question_review",
        "binding_id": frozen_id,
        "config_version": 13,
        "model_name": "global:deepseek-v4.1-flash",
        "provider_id": provider_id,
        "provider_version": 22,
        "process_policy_version": 14,
    }
    job = SimpleNamespace(
        stage_inputs={"ai_review": {"binding": frozen_binding}},
        stage_states={},
    )
    live_model = {
        **frozen_binding,
        "binding_id": live_id,
        "config_version": 15,
        "model_name": "cn:deepseek-v4.1-flash",
    }

    assert ai_review._record_model_valid(candidate, job, {"model": frozen_binding}) is True
    assert ai_review._record_model_valid(candidate, job, {"model": live_model}) is True
    # 显式指定模型的恢复记录不得偏离恢复绑定快照
    assert ai_review._record_model_valid(
        candidate, job, {"model": live_model, "_recovery_operation_id": "op-1"}
    ) is False
    # 含敏感或额外字段、非法 UUID、错误 purpose 或空模型名均须拒绝
    assert ai_review._record_model_valid(
        candidate, job, {"model": {**live_model, "api_key": "secret"}}
    ) is False
    assert ai_review._record_model_valid(
        candidate, job, {"model": {**live_model, "purpose": "question_extract_vision"}}
    ) is False
    assert ai_review._record_model_valid(
        candidate, job, {"model": {**live_model, "binding_id": "not-a-uuid"}}
    ) is False
    assert ai_review._record_model_valid(
        candidate, job, {"model": {**live_model, "model_name": "   "}}
    ) is False


def test_is_ai_review_retryable_accepts_passed_record_with_invalid_replay(monkeypatch):
    """历史已通过但回执重放失效（ai_review_invalid）且未受人工写保护的候选允许走 retry_ai_review。"""
    candidate = SimpleNamespace(
        id=uuid.uuid4(),
        split_evidence={"ai_review": {"status": "passed", "issues": []}},
    )
    job = SimpleNamespace(stage_inputs={"ai_review": {"binding": {}}})
    monkeypatch.setattr(ai_review, "ai_review_enabled", lambda _inputs: True)
    monkeypatch.setattr(ai_review, "_write_protected", lambda _cand: False)
    monkeypatch.setattr(ai_review, "_record_matches", lambda _c, _j, _r: True)

    monkeypatch.setattr(ai_review, "current_ai_review_passed", lambda _c, _j: True)
    assert ai_review.is_ai_review_retryable(candidate, job) is False

    monkeypatch.setattr(ai_review, "current_ai_review_passed", lambda _c, _j: False)
    assert ai_review.is_ai_review_retryable(candidate, job) is True
    assert ai_review.is_ai_review_retryable(candidate, job, current_model=True) is False
