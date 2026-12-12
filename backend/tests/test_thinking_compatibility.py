"""验证思考强度从最高上限向下兼容、/models 发现保留未知状态，以及识别/审核门禁校验。"""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import httpx
import pytest

from app.clients.split_constants import REVIEW_PURPOSE, VISION_PURPOSE
from app.schemas.settings import ModelProviderModelInput, thinking_levels_up_to
from app.services.imports import recognition
from app.services.imports.recognition import PIPELINE_MINERU_REGION, PIPELINE_ZJW_QUESTION
from app.services.settings.model_providers import ModelProviderHttpGateway, _to_models_response


class _LocalResolver:
    async def resolve(self, hostname: str, port: int) -> tuple[str, ...]:
        return ("127.0.0.1",)


def test_thinking_levels_up_to_builds_downward_range():
    """最高档位向下生成兼容列表，可选是否包含 off。"""
    assert thinking_levels_up_to("off") == ["off"]
    assert thinking_levels_up_to("high") == ["off", "minimal", "low", "medium", "high"]
    assert thinking_levels_up_to("xhigh") == ["off", "minimal", "low", "medium", "high", "xhigh"]
    assert thinking_levels_up_to("high", allow_off=False) == ["minimal", "low", "medium", "high"]


@pytest.mark.parametrize(
    ("model_id", "expected_reasoning", "expected_levels", "expected_default"),
    [
        ("gpt-6.2-astra", True, ["off", "minimal", "low", "medium", "high", "xhigh"], None),
        ("codex-aeon/gpt-6.2-astra", True, ["off", "minimal", "low", "medium", "high", "xhigh"], None),
        ("global:deepseek-v4.1-flash", True, ["off", "minimal", "low", "medium", "high"], None),
        ("gemini-2.5-pro", True, ["minimal", "low", "medium", "high"], None),
        ("my-custom-chat", False, ["off"], "off"),
    ],
)
def test_model_input_fills_downward_family_thinking_defaults(
    model_id, expected_reasoning, expected_levels, expected_default
):
    """未显式指定推理范围时按模型族预设从上限向下兼容。"""
    parsed = ModelProviderModelInput(id=model_id)
    assert parsed.supports_reasoning is expected_reasoning
    assert parsed.thinking_levels == expected_levels
    assert parsed.default_thinking_level == expected_default


def test_model_input_derives_downward_levels_and_respects_explicit_disable():
    """显式关闭推理优先于模型族默认；仅指定默认档位时从该档位向下补全。"""
    disabled = ModelProviderModelInput(id="gpt-6.2-astra", supports_reasoning=False)
    assert disabled.supports_reasoning is False
    assert disabled.thinking_levels == ["off"]
    assert disabled.default_thinking_level == "off"

    derived = ModelProviderModelInput(
        id="my-custom-chat",
        supports_reasoning=True,
        default_thinking_level="high",
    )
    assert derived.thinking_levels == ["off", "minimal", "low", "medium", "high"]

    ordered = ModelProviderModelInput(
        id="my-custom-chat",
        supports_reasoning=True,
        thinking_levels=["high", "off", "low"],
        default_thinking_level="low",
    )
    assert ordered.thinking_levels == ["off", "low", "high"]


async def test_discover_models_preserves_unknown_reasoning_and_parses_declared_fields():
    """上游 /models 未声明推理元数据保持 None，显式声明时原样透传。"""
    payload = {
        "data": [
            {"id": "codex-aeon/gpt-6.2-astra", "owned_by": "workbuddy"},
            {
                "id": "explicit-reasoner",
                "supports_reasoning": True,
                "thinking_levels": ["off", "low", "medium"],
                "default_thinking_level": "low",
            },
        ]
    }
    gateway = ModelProviderHttpGateway(
        resolver=_LocalResolver(),
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json=payload)),
    )
    result = await gateway.list_models(
        api_url="http://127.0.0.1:3123/v1",
        api_key="sk-test-key",
    )
    response = _to_models_response(result)
    by_id = {item.id: item for item in response.models}

    assert by_id["codex-aeon/gpt-6.2-astra"].supports_reasoning is None
    assert by_id["codex-aeon/gpt-6.2-astra"].thinking_levels is None
    assert by_id["codex-aeon/gpt-6.2-astra"].default_thinking_level is None

    assert by_id["explicit-reasoner"].supports_reasoning is True
    assert by_id["explicit-reasoner"].thinking_levels == ["off", "low", "medium"]
    assert by_id["explicit-reasoner"].default_thinking_level == "low"


@pytest.mark.asyncio
async def test_resolve_binding_rejects_unsupported_thinking_level_for_review_and_vision(monkeypatch):
    """审核与视觉角色各自校验绑定模型是否支持策略设定的非 inherit 思考强度。"""
    provider_id = uuid.uuid4()
    binding_id = uuid.uuid4()

    class _FakeDb:
        async def scalar(self, _stmt):
            return SimpleNamespace(
                id=binding_id,
                provider_id=provider_id,
                config_version=3,
                model_name="codex-aeon/gpt-6.2-astra",
                is_enabled=True,
                parameters={},
            )

        async def get(self, _model, _key):
            return SimpleNamespace(
                id=provider_id,
                version=2,
                is_enabled=True,
                api_key_ciphertext=b"cipher",
                api_base_url="https://example.invalid/v1",
            )

    policy_params = {
        "temperature": 0,
        "top_p": 1,
        "timeout_seconds": 120,
        "max_attempts": 1,
        "max_input_chars": 64_000,
        "response_format": "json_object",
        "prompt_version": "v1",
    }

    async def _fake_policy(_db, role, operation=None):
        del _db, operation
        if role == REVIEW_PURPOSE:
            return SimpleNamespace(
                version=8,
                parameters={**policy_params, "pdf_thinking_level": "minimal", "zjw_thinking_level": "off"},
            )
        return SimpleNamespace(version=7, parameters={**policy_params, "thinking_level": "high"})

    monkeypatch.setattr(recognition, "current_policy", _fake_policy)

    async def _off_only_capabilities(_db, _binding):
        return {
            "supports_images": True,
            "supports_reasoning": False,
            "thinking_levels": ["off"],
            "default_thinking_level": "off",
            "max_output_tokens": 128_000,
        }

    monkeypatch.setattr(recognition, "current_capabilities", _off_only_capabilities)

    frozen, reason = await recognition._resolve_binding(
        _FakeDb(), REVIEW_PURPOSE, images=True, review_pipeline=PIPELINE_MINERU_REGION
    )
    assert frozen is None
    assert reason == "审核模型不支持 PDF 审核思考强度 minimal，请调整对应流程设置"

    frozen_zjw, reason_zjw = await recognition._resolve_binding(
        _FakeDb(), REVIEW_PURPOSE, images=True, review_pipeline=PIPELINE_ZJW_QUESTION
    )
    assert frozen_zjw is not None and reason_zjw is None

    frozen_vision, reason_vision = await recognition._resolve_binding(
        _FakeDb(), VISION_PURPOSE, images=True
    )
    assert frozen_vision is None
    assert reason_vision == "视觉识别模型不支持思考强度 high，请调整对应流程设置"

    async def _reasoning_capabilities(_db, _binding):
        return {
            "supports_images": True,
            "supports_reasoning": True,
            "thinking_levels": ["off", "minimal", "low", "medium", "high"],
            "default_thinking_level": None,
            "max_output_tokens": 128_000,
        }

    monkeypatch.setattr(recognition, "current_capabilities", _reasoning_capabilities)
    ok_pdf, err_pdf = await recognition._resolve_binding(
        _FakeDb(), REVIEW_PURPOSE, images=True, review_pipeline=PIPELINE_MINERU_REGION
    )
    ok_vision, err_vision = await recognition._resolve_binding(
        _FakeDb(), VISION_PURPOSE, images=True
    )
    assert ok_pdf is not None and err_pdf is None
    assert ok_vision is not None and err_vision is None
