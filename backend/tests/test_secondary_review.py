"""使用隔离数据库、合成图文与替身网关验证可选二审，不发送真实请求。"""
import json
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select

from app.clients.split_constants import REVIEW_PURPOSE, SECONDARY_REVIEW_PURPOSE
from app.models import ModelBinding
from app.models.process_policy import ProcessPolicy
from app.services.imports import ai_review, recognition
from app.services.imports.ai_review_config import ai_review_enabled
from app.services.imports.ai_review_safeguards import POST_REPAIR_VERIFY_SCHEMA
from app.utils.errors import BusinessError, ErrorCode
from tests.test_ai_review_config import _freeze, _patch_credentials, _seed_models
from tests.test_ai_review_native_transport import _messages
from tests.test_transcription_v4_contract import _request
from tests.test_transcription_v7_contract import repair, wire


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["unconfigured", "disabled", "unavailable", "enabled", "revoked"])
async def test_freeze_optional_role_independently(active_embedding_binding, db_session, monkeypatch, mode):
    await _seed_models(db_session, secondary=mode != "unconfigured")
    _patch_credentials(monkeypatch)
    row = await db_session.scalar(select(ProcessPolicy).where(ProcessPolicy.purpose == SECONDARY_REVIEW_PURPOSE))
    row.parameters = {"thinking_level": "off"}
    row.version = 8
    secondary = await db_session.scalar(select(ModelBinding).where(ModelBinding.purpose == SECONDARY_REVIEW_PURPOSE))
    if mode == "disabled":
        secondary.is_enabled = False
    if mode == "unavailable":
        secondary.model_name = "not-configured"
    await db_session.flush()
    frozen = await _freeze(db_session, None, version="zjw-question-llm-v1", source_edition="annotated")
    review = frozen["ai_review"]
    assert ai_review_enabled(frozen)
    assert review["binding"]["purpose"] == REVIEW_PURPOSE
    assert review["binding"]["request_parameters"]["thinking_level"] == "off"
    if mode in {"unconfigured", "disabled", "unavailable"}:
        assert review["secondary_review"] is None
        assert review["secondary_review_skip_reason"] == "secondary_review_" + mode
        del review["secondary_review_skip_reason"]
        with pytest.raises(BusinessError, match="缺少二次审核跳过原因"):
            ai_review_enabled(frozen)
        return
    binding = review["secondary_review"]
    assert review["secondary_review_skip_reason"] is None
    assert binding["binding_id"] == str(secondary.id) != review["binding"]["binding_id"]
    assert binding["process_policy_version"] == 8
    assert binding["request_parameters"]["max_attempts"] == 1
    assert binding["request_parameters"]["thinking_level"] == "off"
    mixed = deepcopy(frozen)
    mixed["ai_review"]["secondary_review"]["binding_id"] = review["binding"]["binding_id"]
    with pytest.raises(BusinessError, match="独立角色"):
        ai_review_enabled(mixed)
    row.parameters = {"thinking_level": "inherit"}
    row.version = 9
    if mode == "revoked":
        secondary.is_enabled = False
    await db_session.flush()

    def load(db):
        return recognition.load_frozen_model(db, binding, purpose=SECONDARY_REVIEW_PURPOSE, images=True)

    if mode == "revoked":
        with pytest.raises(BusinessError, match="停用"):
            await db_session.run_sync(load)
    else:
        actual = await db_session.run_sync(load)
        # 4befb1b1 热切换契约：load_frozen_model 实时读取最新 ProcessPolicy（inherit -> None）。
        assert actual.binding_id == secondary.id and actual.thinking_level is None


@pytest.mark.parametrize("concurrent", [False, True])
@pytest.mark.parametrize("mode", ["clean", "accepted", "rejected", "unconfigured", "disabled", "unavailable", "uncertain"])
def test_optional_review_transport_and_decision(monkeypatch, concurrent, mode):
    req = _request(stem_text="原图题干")
    req["messages"] = _messages(req)
    data = wire(req)
    if mode == "uncertain":
        data["fields"]["stem_text"] = {"problem": "ambiguous", "evidence": {
            "image_ids": ["part:p1"], "observation": "原图模糊",
        }}
    elif mode != "clean":
        data["fields"]["solution_text"] = {
            **repair("原图的解析文字。" * 9),
            "issue_type": "text_missing",
            "action": "add",
        }
    missing = mode in {"unconfigured", "disabled", "unavailable"}
    reason = "secondary_review_" + mode if missing else None
    binding = {**req["model"], "request_parameters": {"timeout_seconds": 9, "max_attempts": 1}}
    secondary = {**binding, "binding_id": str(uuid4()), "purpose": SECONDARY_REVIEW_PURPOSE,
                 "model_name": "secondary", "request_parameters": {"max_input_chars": 64000, "timeout_seconds": 7}}
    claim = SimpleNamespace(candidate_id=UUID(req["candidate_id"]), blockers=(), original=req["candidate"])
    run = ai_review._Run(uuid4(), "token", None, "fixture", "config", "source", binding, (claim.candidate_id,),
                         secondary_review=None if missing else secondary, secondary_review_skip_reason=reason)
    model = SimpleNamespace(api_url="https://example.invalid", api_key="fake", api_style="chat_completions",
                            api_path="/chat/completions", custom_headers=None, temperature=0, top_p=1,
                            model_name=binding["model_name"], default_thinking_level="off", timeout_seconds=9,
                            binding_id=UUID(binding["binding_id"]), config_version=binding["config_version"],
                            max_input_chars=64000, max_output_tokens=512, provider_id=uuid4(),
                            revision_id=uuid4())
    other = SimpleNamespace(**{**vars(model), "binding_id": UUID(secondary["binding_id"]),
                               "model_name": "secondary", "timeout_seconds": 7})
    calls = []

    async def chat(**kwargs):
        calls.append(kwargs)
        response = data
        if len(calls) > 1:
            user_content = kwargs["messages"][0]["content"]
            descriptor = json.loads(user_content[1]["text"].split("\n", 1)[1])
            response = {
                "schema_version": POST_REPAIR_VERIFY_SCHEMA,
                "echo_token": descriptor["echo_token"], "inspected_image_ids": ["part:p1"],
                "verified": mode != "rejected",
                "issues": [{"field": "solution_text", "message": "漏字"}] if mode == "rejected" else [],
            }
        return {"choices": [{"finish_reason": "stop", "message": {"content": response}}]}

    transport = Mock(wraps=ai_review._network_review)
    monkeypatch.setattr(ai_review, "_network_review", transport)
    save = Mock()
    load = Mock(
        side_effect=BusinessError(ErrorCode.MODEL_NOT_CONFIGURED, "二次审核模型不可用")
        if missing
        else None,
        return_value=other,
    )
    monkeypatch.setattr(ai_review, "_claim_candidate", lambda *args: claim)
    monkeypatch.setattr(ai_review, "_prepare", lambda *args, **kwargs: (req, model))
    monkeypatch.setattr(ai_review, "_reserve", Mock(side_effect=[(1, uuid4()), (2, uuid4())]))
    monkeypatch.setattr(ai_review, "_note_attempt", Mock())
    monkeypatch.setattr(ai_review, "_save", save)
    monkeypatch.setattr(ai_review, "load_frozen_model", load)
    monkeypatch.setattr(ai_review, "get_model_http_gateway", lambda: SimpleNamespace(chat=chat))
    db = Mock()
    if concurrent:
        ai_review._run_candidates_concurrently(db, run, concurrency=1)
    else:
        ai_review._run_candidate(db, run, claim, None)
    decision, attempts = save.call_args.args[-2:]
    meta = save.call_args.kwargs["post_repair_verification"]
    assert calls[0]["context"].role == REVIEW_PURPOSE and calls[0]["timeout_seconds"] == 9
    assert len(calls) == len(attempts) == (1 if missing or mode == "clean" else 2)
    if missing or mode == "clean":
        if missing:
            # 4befb1b1 热切换契约：冻结为空时仍实时查询当前二审绑定，不可用则回落冻结 skip_reason。
            load.assert_called_once()
            assert load.call_args.kwargs == {"purpose": SECONDARY_REVIEW_PURPOSE, "images": True}
            assert meta["skip_reason"] == reason and not meta["verified"]
        else:
            load.assert_not_called()
            assert meta is None
    else:
        load.assert_called_once_with(db, secondary, purpose=SECONDARY_REVIEW_PURPOSE, images=True)
        assert calls[1]["model"] == "secondary" and calls[1]["timeout_seconds"] == 7
        assert calls[1]["context"].role == calls[1]["context"].purpose == SECONDARY_REVIEW_PURPOSE
        assert calls[1]["messages"][0]["content"][2:] == req["messages"][1]["content"][1:]
        assert meta["verified"] == (mode != "rejected")
        assert meta["thinking_level"] == "off"
        identifier = transport.call_args.args[2]["model"]
        assert identifier["purpose"] == SECONDARY_REVIEW_PURPOSE
        assert identifier["binding_id"] == secondary["binding_id"]
        assert "api_key" not in identifier and "request_parameters" not in identifier
    assert decision.status == ("passed" if mode in {"accepted", "clean"} else "needs_review")
    assert bool(decision.corrections) == (mode == "accepted")
