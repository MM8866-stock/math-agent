"""逐题 AI 审核重试策略契约：参数 5/10/120 与 0044 只增一版、保留历史。

纯参数判据不连接数据库；迁移演练在当前测试事务内直接调用 ``0044.upgrade()``：
不建库、不执行 alembic command、不改 ``alembic_version``，结束一律回滚。
"""

from __future__ import annotations

from datetime import datetime, timezone
import importlib.util
import uuid
from pathlib import Path
from types import SimpleNamespace

from alembic.config import Config
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
import pytest
from sqlalchemy import MetaData, Table, text

from app.clients.split_constants import (
    CHAT_CHANNEL_PURPOSES, METADATA_REVIEW_PURPOSE, REVIEW_PURPOSE,
    SECONDARY_REVIEW_PURPOSE, VISION_PURPOSE,
)
from app.models import (
    ImportBatch,
    ImportJob,
    ImportJobStatus,
    ImportJobType,
    ModelBinding,
    ModelProvider,
    ModelProviderRevision,
    Paper,
)
from app.schemas.process_policy import parameter_defaults, validate_parameters
from app.services.settings.process_policies import _effective_parameters, to_dto
from app.utils.errors import BusinessError, ErrorCode
from tests.conftest import USER_ID

BACKEND_ROOT = Path(__file__).resolve().parents[1]
MIGRATION_PATH = BACKEND_ROOT / "alembic/versions/0044_question_review_retry_policy.py"
REVISION = "0044_question_review_retry"
PARENT = "0043_question_review_policy"
# alembic_version.version_num 是 VARCHAR(32)：标识必须装得下。
VERSION_COLUMN_WIDTH = 32

# 0043 发布时写下的参数；刻意使用自定义超时，证明 0044 只覆盖两个键。
CURRENT_0043_PARAMETERS = {
    "temperature": 0.0,
    "top_p": 1.0,
    "timeout_seconds": 333,
    "max_attempts": 2,
    "max_input_chars": 48000,
    "response_format": "json_object",
    "prompt_version": "question-ai-review-v1",
}
RETIRED_0043_PARAMETERS = {
    "temperature": 0.0,
    "top_p": 1.0,
    "timeout_seconds": 300,
    "max_attempts": 1,
    "max_input_chars": 64000,
    "response_format": "json_object",
    "prompt_version": "question-ai-review-v1",
}
# 冻结在任务上的输入快照：迁移不得改写，逐字节比较。
STAGE_INPUTS = {
    "pipeline_version": "mineru-region-v1",
    "review_policy_snapshot": {"version": 1, "auto_approve_enabled": True},
    "ai_review": {
        "schema": "question-ai-review-v1",
        "prompt_version": "question-ai-review-v1",
        "binding": {"timeout_seconds": 333, "max_attempts": 2},
    },
}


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


# ------------------------------------------------------------ 0044 静态契约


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


# ------------------------------------------------ 0044 事务演练（真实数据库）


@pytest.fixture(scope="module")
def policy_db():
    from tests.test_metadata_migration import _temporary_database

    with _temporary_database("old_policy", upgrade_to="0054_review_split_thinking") as (_, engine):
        yield engine


def _seed_0043_state(connection) -> dict:
    """在调用方事务内还原 0043 结束时的状态：审核两版历史、绑定与任务快照。"""

    policies = Table("process_policies", MetaData(), autoload_with=connection)
    connection.execute(policies.delete().where(policies.c.purpose == REVIEW_PURPOSE))
    retired_id, current_id = uuid.uuid4(), uuid.uuid4()
    connection.execute(
        policies.insert(),
        [
            {
                "id": retired_id,
                "purpose": REVIEW_PURPOSE,
                "version": 1,
                "parameters": RETIRED_0043_PARAMETERS,
                "is_current": False,
                "retired_at": datetime(2026, 10, 15, tzinfo=timezone.utc),
                "initialization_source": "approved-ai-review-2026-10-15:64000/120/1",
            },
            {
                "id": current_id,
                "purpose": REVIEW_PURPOSE,
                "version": 2,
                "parameters": CURRENT_0043_PARAMETERS,
                "is_current": True,
                "retired_at": None,
                "initialization_source": "approved-ai-review-2026-10-15:64000/120/1",
            },
        ],
    )

    provider_id, revision_id, binding_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    connection.execute(
        ModelProvider.__table__.insert().values(
            id=provider_id,
            display_name=f"policy-contract-{uuid.uuid4()}",
            provider_type="custom",
            api_base_url="https://example.invalid/v1",
            api_key_ciphertext=b"fake-ciphertext",
            api_key_mask="***",
            is_enabled=True,
            version=1,
            created_by=USER_ID,
            updated_by=USER_ID,
        )
    )
    connection.execute(
        ModelProviderRevision.__table__.insert().values(
            id=revision_id,
            provider_id=provider_id,
            provider_version=1,
            provider_type="custom",
            api_base_url="https://example.invalid/v1",
            api_key_ciphertext=b"fake-ciphertext",
            api_key_mask="***",
            model_configs=[{"id": "test/question_review", "supports_images": True}],
            created_by=USER_ID,
        )
    )
    connection.execute(
        ModelBinding.__table__.insert().values(
            id=binding_id,
            purpose=REVIEW_PURPOSE,
            provider_id=provider_id,
            provider_revision_id=revision_id,
            model_name="test/question_review",
            parameters={"timeout_seconds": 333, "supports_images": True},
            config_version=9001,
            status="active",
            is_enabled=True,
            created_by=USER_ID,
            updated_by=USER_ID,
        )
    )

    batch_id, paper_id, job_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    connection.execute(
        ImportBatch.__table__.insert().values(
            id=batch_id,
            created_by=USER_ID,
            source="local_upload",
            input_payload={},
        )
    )
    connection.execute(
        Paper.__table__.insert().values(
            id=paper_id,
            paper_title="旧正式卷",
            source_provider="local_upload",
            content_hash=uuid.uuid4().hex,
        )
    )
    connection.execute(
        ImportJob.__table__.insert().values(
            id=job_id,
            batch_id=batch_id,
            paper_id=paper_id,
            job_type=ImportJobType.reparse,
            status=ImportJobStatus.succeeded,
            stage_inputs=STAGE_INPUTS,
            stage_states={"question_review": {"status": "failed"}},
            stage_outputs={},
        )
    )
    return {
        "retired_id": retired_id,
        "current_id": current_id,
        "binding_id": binding_id,
        "job_id": job_id,
    }


def _state(connection) -> dict:
    """整库可观察状态快照：策略、绑定、任务输入与迁移版本号。"""

    return {
        "policies": [
            dict(row)
            for row in connection.execute(
                text(
                    "SELECT id, purpose, version, parameters, is_current, retired_at, "
                    "initialization_source FROM process_policies "
                    "ORDER BY purpose, version"
                )
            ).mappings()
        ],
        "bindings": [
            dict(row)
            for row in connection.execute(
                text(
                    "SELECT id, purpose, config_version, parameters, status, is_enabled "
                    "FROM model_bindings ORDER BY id"
                )
            ).mappings()
        ],
        "jobs": [
            dict(row)
            for row in connection.execute(
                text(
                    "SELECT id, status, stage_inputs::text AS stage_inputs, "
                    "stage_states::text AS stage_states FROM import_jobs ORDER BY id"
                )
            ).mappings()
        ],
        "alembic_version": connection.execute(
            text("SELECT version_num FROM alembic_version")
        ).scalars().all(),
    }


def _review_rows(state) -> dict:
    return {
        row["version"]: row
        for row in state["policies"]
        if row["purpose"] == REVIEW_PURPOSE
    }


def _other_purpose_rows(state) -> list:
    return [row for row in state["policies"] if row["purpose"] != REVIEW_PURPOSE]


def _apply_0044(connection) -> None:
    with Operations.context(MigrationContext.configure(connection)):
        _load_migration().upgrade()


def test_0044_creates_exactly_one_next_version_and_preserves_everything_else(policy_db):
    """升级只新增一版当前审核策略：其余键、旧行、其他用途、绑定与任务输入不变。"""

    connection = policy_db.connect()
    transaction = connection.begin()
    try:
        _seed_0043_state(connection)
        before = _state(connection)
        _apply_0044(connection)
        after = _state(connection)

        review = _review_rows(after)
        # 恰好新增一版：旧两版仍在，版本号取 max+1。
        assert sorted(review) == [1, 2, 3]
        current = [row for version, row in review.items() if row["is_current"]]
        assert len(current) == 1
        assert current[0]["version"] == 3
        assert current[0]["initialization_source"]

        # 只覆盖两个键，其余逐键沿用当前行（含自定义超时）。
        assert current[0]["parameters"] == {
            **CURRENT_0043_PARAMETERS,
            "max_attempts": 5,
            "retry_delay_seconds": 10,
        }
        assert current[0]["parameters"]["timeout_seconds"] == 333
        assert current[0]["parameters"]["max_input_chars"] == 48000
        assert current[0]["parameters"]["temperature"] == 0.0
        assert current[0]["parameters"]["top_p"] == 1.0
        assert current[0]["parameters"]["response_format"] == "json_object"
        assert current[0]["parameters"]["prompt_version"] == "question-ai-review-v1"

        before_review = _review_rows(before)
        # 旧 current 只退役：参数、版本、来源一字未改。
        retired_current = review[2]
        assert {
            key: value
            for key, value in retired_current.items()
            if key not in {"is_current", "retired_at"}
        } == {
            key: value
            for key, value in before_review[2].items()
            if key not in {"is_current", "retired_at"}
        }
        assert before_review[2]["is_current"] is True
        assert before_review[2]["retired_at"] is None
        assert retired_current["is_current"] is False
        assert retired_current["retired_at"] is not None
        # 更早的历史行连退役元数据都不动。
        assert review[1] == before_review[1]

        # 其他用途、绑定、任务冻结输入与 alembic_version 全部不变。
        assert _other_purpose_rows(after) == _other_purpose_rows(before)
        assert after["bindings"] == before["bindings"]
        assert after["jobs"] == before["jobs"]
        assert after["jobs"][0]["stage_inputs"]
        assert after["alembic_version"] == before["alembic_version"]
    finally:
        transaction.rollback()
        connection.close()


def test_0044_downgrade_is_irreversible_and_leaves_rows_untouched(policy_db):
    """不可逆降级必须以明确信息拒绝，且不删除历史或重新激活旧配置。"""

    connection = policy_db.connect()
    transaction = connection.begin()
    try:
        _seed_0043_state(connection)
        _apply_0044(connection)
        upgraded = _state(connection)

        with pytest.raises(NotImplementedError) as error:
            _load_migration().downgrade()

        message = str(error.value)
        assert message.strip()
        assert "irreversib" in message.lower()
        assert _state(connection) == upgraded
        assert sorted(_review_rows(upgraded)) == [1, 2, 3]
    finally:
        transaction.rollback()
        connection.close()
