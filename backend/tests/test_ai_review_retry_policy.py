"""逐题 AI 审核重试与思考强度策略纯契约：参数 5/10/120、分源思考强度与迁移链。

纯参数/请求协议与静态 Alembic 版本链检查，不连接数据库（0044/0053/0054 的历史
临时库演练因 0056 已移除 process_policies.is_current/retired_at 列而退役）。
"""

from __future__ import annotations

from datetime import datetime, timezone
import importlib.util
from pathlib import Path
from types import SimpleNamespace
from typing import get_args

from alembic.config import Config
from alembic.script import ScriptDirectory
import pytest

from app.clients.split_constants import (
    CHAT_CHANNEL_PURPOSES,
    METADATA_REVIEW_PURPOSE,
    REVIEW_PURPOSE,
    SECONDARY_REVIEW_PURPOSE,
    VISION_PURPOSE,
)
from app.schemas.process_policy import parameter_defaults, validate_parameters
from app.schemas.settings import PolicyThinkingLevel, QuestionReviewParameters
from app.services.settings.model_providers import _apply_thinking_level
from app.services.settings.process_policies import _effective_parameters, to_dto
from app.utils.errors import BusinessError, ErrorCode

BACKEND_ROOT = Path(__file__).resolve().parents[1]
MIGRATION_PATH = BACKEND_ROOT / "alembic/versions/0044_question_review_retry_policy.py"
REVISION = "0044_question_review_retry"
PARENT = "0043_question_review_policy"
THINKING_REVISION = "0053_review_thinking_off"
THINKING_PARENT = "0052_review_dup_toggle"
SPLIT_THINKING_REVISION = "0054_review_split_thinking"
# alembic_version.version_num 是 VARCHAR(32)：标识必须装得下。
VERSION_COLUMN_WIDTH = 32
SOURCE_LEVELS = {"pdf_thinking_level": "minimal", "zjw_thinking_level": "off"}


def _load_migration():
    spec = importlib.util.spec_from_file_location("migration_0044_retry", MIGRATION_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _script_directory():
    config = Config()
    config.set_main_option("script_location", str(BACKEND_ROOT / "alembic"))
    return ScriptDirectory.from_config(config)


# ------------------------------------------------------- 纯参数判据（无数据库）


def test_question_review_defaults_are_five_ten_one_twenty():
    """审核默认最多 5 次（含首次）、失败间隔 10 秒，单次超时仍是 120 秒。"""

    defaults = parameter_defaults(REVIEW_PURPOSE)
    assert defaults["max_attempts"] == 5
    assert defaults["retry_delay_seconds"] == 10
    assert defaults["timeout_seconds"] == 120
    # 走真实 DTO 路径：这三个键都必须可由设置页编辑，且默认值原样回读。
    dto = to_dto(
        SimpleNamespace(
            purpose=REVIEW_PURPOSE,
            version=3,
            parameters=defaults,
            initialization_source="approved-ai-review-retry-2026-10-15:5/10",
            created_at=datetime.now(timezone.utc),
        )
    )
    assert dto.parameters == defaults
    assert {"max_attempts", "retry_delay_seconds", "timeout_seconds"} <= set(dto.fixed_parameters)
    assert validate_parameters(REVIEW_PURPOSE, defaults) == defaults


@pytest.mark.parametrize("attempts", [1, 2, 3, 4, 5])
def test_max_attempts_accepts_one_to_five(attempts):
    """含首次在内 1..5 次都可显式配置。"""

    assert validate_parameters(REVIEW_PURPOSE, {"max_attempts": attempts})[
        "max_attempts"
    ] == attempts


@pytest.mark.parametrize("attempts", [0, 6, -1, True, False, 2.0, 2.5, "3", None])
def test_max_attempts_rejects_out_of_range_and_non_integer(attempts):
    """越界、布尔与小数/字符串都不冒充调用次数。"""

    with pytest.raises(BusinessError) as error:
        validate_parameters(REVIEW_PURPOSE, {"max_attempts": attempts})
    assert error.value.code == ErrorCode.PROCESS_POLICY_INVALID


@pytest.mark.parametrize("delay", [0, 1, 10, 59, 60])
def test_retry_delay_accepts_zero_to_sixty(delay):
    """0 秒（不等待）到 60 秒都是合法失败间隔。"""

    assert validate_parameters(REVIEW_PURPOSE, {"retry_delay_seconds": delay})[
        "retry_delay_seconds"
    ] == delay


@pytest.mark.parametrize("delay", [-1, 61, True, False, 0.0, 10.0, 0.5, "10", None])
def test_retry_delay_rejects_out_of_range_and_non_integer(delay):
    """间隔必须是 0..60 的整数：布尔与小数/字符串都不能被当作秒数。"""

    with pytest.raises(BusinessError) as error:
        validate_parameters(REVIEW_PURPOSE, {"retry_delay_seconds": delay})
    assert error.value.code == ErrorCode.PROCESS_POLICY_INVALID


@pytest.mark.parametrize(
    "purpose", [purpose for purpose in CHAT_CHANNEL_PURPOSES if purpose != REVIEW_PURPOSE]
)
def test_other_purposes_cannot_configure_retry_delay(purpose):
    """失败重试间隔只属于逐题审核用途，其他用途既无默认值也不接受该键。"""

    assert "retry_delay_seconds" not in parameter_defaults(purpose)
    with pytest.raises(BusinessError) as error:
        validate_parameters(
            purpose, {**parameter_defaults(purpose), "retry_delay_seconds": 10}
        )
    assert error.value.code == ErrorCode.PROCESS_POLICY_INVALID


def test_review_timeout_stays_editable_and_defaults_to_one_twenty():
    """单次调用超时不被重试改造影响：默认 120，仍可显式调整。"""

    changed = validate_parameters(REVIEW_PURPOSE, {"timeout_seconds": 240})
    assert changed["timeout_seconds"] == 240
    assert changed["max_attempts"] == 5 and changed["retry_delay_seconds"] == 10


@pytest.mark.parametrize(("pipeline", "original", "expected"), [
    ("mineru-region-v1", 120, 300),
    ("mineru-region-v1", 480, 480),
    ("zjw-question-llm-v1", 120, 120),
])
def test_review_snapshot_timeout_by_pipeline(pipeline, original, expected):
    from app.services.imports.recognition import _build_binding_snapshot

    policy = SimpleNamespace(version=3, parameters={**parameter_defaults(REVIEW_PURPOSE), "timeout_seconds": original})
    snapshot, reason = _build_binding_snapshot(
        SimpleNamespace(id="binding", config_version=1, model_name="model", parameters={}),
        SimpleNamespace(id="provider", version=1), {"supports_images": True, "max_output_tokens": 8192},
        policy, purpose=REVIEW_PURPOSE, role=REVIEW_PURPOSE, review_pipeline=pipeline,
    )
    assert reason is None
    params = snapshot["request_parameters"]
    assert params["timeout_seconds"] == expected
    assert params["max_attempts"] == 5 and params["retry_delay_seconds"] == 10
    assert policy.parameters["timeout_seconds"] == original
    assert params["thinking_level"] == policy.parameters[
        "pdf_thinking_level" if pipeline == "mineru-region-v1" else "zjw_thinking_level"
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(("pipeline", "original", "expected"), [
    ("mineru-region-v1", 300, 600),
    ("zjw-question-llm-v1", 120, 120),
])
async def test_explicit_recovery_timeout_is_scoped_to_pdf(monkeypatch, pipeline, original, expected):
    from app.services.imports import recognition
    from app.services.imports.ai_review_recovery import _freeze_recovery_binding

    policy = SimpleNamespace(version=3, parameters={**parameter_defaults(REVIEW_PURPOSE), "timeout_seconds": original})

    async def freeze(db, purpose, *, images, review_pipeline):
        assert purpose == REVIEW_PURPOSE and images and review_pipeline == pipeline
        snapshot, reason = recognition._build_binding_snapshot(
            SimpleNamespace(id="b1df15a2-2186-43f8-b8d8-d058cc680fa7", config_version=1, model_name="model", parameters={}),
            SimpleNamespace(id="b1df15a2-2186-43f8-b8d8-d058cc680fa8", version=1), {"supports_images": True, "max_output_tokens": 8192},
            policy, purpose=purpose, role=purpose, review_pipeline=review_pipeline,
        )
        assert reason is None
        return snapshot

    monkeypatch.setattr(recognition, "_freeze_binding", freeze)
    result = await _freeze_recovery_binding(None, pipeline)
    params = result["request_parameters"]
    assert params["timeout_seconds"] == expected
    assert params["max_attempts"] == 5 and params["retry_delay_seconds"] == 10
    assert policy.parameters["timeout_seconds"] == original


def test_secondary_question_review_timeout_does_not_change_metadata_or_first_review():
    row = SimpleNamespace(purpose=SECONDARY_REVIEW_PURPOSE, parameters={"thinking_level": "max"})
    secondary = _effective_parameters(SECONDARY_REVIEW_PURPOSE, row)
    metadata = _effective_parameters(METADATA_REVIEW_PURPOSE, row)
    assert secondary["timeout_seconds"] == 180
    assert validate_parameters(SECONDARY_REVIEW_PURPOSE, secondary)["timeout_seconds"] == 180
    assert metadata["timeout_seconds"] == 120
    assert metadata["prompt_version"] == parameter_defaults(METADATA_REVIEW_PURPOSE)["prompt_version"]
    assert secondary["thinking_level"] == metadata["thinking_level"] == "max"
    assert secondary["max_attempts"] == metadata["max_attempts"] == 1
    assert parameter_defaults(REVIEW_PURPOSE)["timeout_seconds"] == 120
    assert parameter_defaults(VISION_PURPOSE)["timeout_seconds"] == 120


# --------------------------------------------------------- 分源思考强度与协议


def test_review_thinking_defaults_and_public_parameters_are_source_specific():
    defaults = parameter_defaults(REVIEW_PURPOSE)
    schema = QuestionReviewParameters().model_dump()
    assert "thinking_level" not in schema and "thinking_level" not in defaults
    for field, value in SOURCE_LEVELS.items():
        assert schema[field] == defaults[field] == value
    assert validate_parameters(REVIEW_PURPOSE, {}) == defaults
    for field in SOURCE_LEVELS:
        for value in get_args(PolicyThinkingLevel):
            assert validate_parameters(REVIEW_PURPOSE, {field: value}) == {**defaults, field: value}


@pytest.mark.parametrize(
    "parameters",
    [
        {"thinking_level": "low"},
        {"pdf_thinking_level": "turbo"}, {"zjw_thinking_level": "turbo"},
        {"pdf_thinking_level": None}, {"zjw_thinking_level": 0},
    ],
)
def test_review_parameters_reject_legacy_field_writes_and_invalid_source_levels(parameters):
    with pytest.raises(BusinessError) as error:
        validate_parameters(REVIEW_PURPOSE, parameters)
    assert error.value.code is ErrorCode.PROCESS_POLICY_INVALID


def test_review_default_disables_workbuddy_reasoning_and_respects_native_gemini():
    defaults = parameter_defaults(REVIEW_PURPOSE)
    level = defaults["zjw_thinking_level"]
    assert level == "off"
    payload = {}
    _apply_thinking_level(payload, "chat_completions", level, hostname="127.0.0.1", explicit_override=True,
                          supports_reasoning=True, model="global:deepseek-v4.1-flash")
    assert payload == {"reasoning_effort": "none"}

    payload = {}
    _apply_thinking_level(payload, "chat_completions", defaults["pdf_thinking_level"], hostname="127.0.0.1",
                          explicit_override=True, supports_reasoning=True, model="global:deepseek-v4.1-flash")
    assert payload == {"reasoning_effort": "minimal"}

    payload = {}
    _apply_thinking_level(payload, "google_generative_ai", level, explicit_override=True,
                          supports_reasoning=True, model="models/gemini-2.5-flash")
    assert payload == {"generationConfig": {"thinkingConfig": {"thinkingBudget": 0}}}
    with pytest.raises(BusinessError, match="不支持显式关闭思考"):
        _apply_thinking_level({}, "google_generative_ai", level, explicit_override=True,
                              supports_reasoning=True, model="models/gemini-2.5-pro")


# ------------------------------------------------------------ 静态迁移链契约


def test_0044_revision_identifier_fits_version_column_and_chains_to_0043():
    """标识必须装进 VARCHAR(32)，且链上紧接 0043。"""

    module = _load_migration()
    assert module.revision == REVISION
    assert len(module.revision) <= VERSION_COLUMN_WIDTH
    assert module.down_revision == PARENT

    scripts = _script_directory()
    assert scripts.get_revision(REVISION).down_revision == PARENT
    assert scripts.get_revision(PARENT).revision == PARENT
    # 0043 之后只有 0044 这一条后继，没有别的版本被插队。
    assert set(scripts.get_revision(PARENT).nextrev) == {REVISION}


def test_0053_chains_after_review_duplicate_toggle():
    scripts = _script_directory()
    assert len(THINKING_REVISION) <= VERSION_COLUMN_WIDTH
    assert scripts.get_revision(THINKING_REVISION).down_revision == THINKING_PARENT
    assert scripts.get_revision(THINKING_REVISION).revision == THINKING_REVISION
    assert len(scripts.get_heads()) == 1
    assert SPLIT_THINKING_REVISION in {rev.revision for rev in scripts.walk_revisions()}
    assert scripts.get_revision(SPLIT_THINKING_REVISION).down_revision == THINKING_REVISION
    assert len(SPLIT_THINKING_REVISION) <= VERSION_COLUMN_WIDTH
