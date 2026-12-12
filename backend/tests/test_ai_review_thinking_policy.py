"""审核思考参数的迁移、版本保留与实际请求协议。"""
from copy import deepcopy
import uuid
from typing import get_args

import pytest
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext
import sqlalchemy as sa
from sqlalchemy import func

from app.models import ImportJob, ModelProviderModel, ModelProviderRevision
from app.schemas.process_policy import parameter_defaults, validate_parameters
from app.schemas.settings import PolicyThinkingLevel, QuestionReviewParameters
from app.services.settings.model_providers import _apply_thinking_level
from app.utils.errors import BusinessError, ErrorCode
from tests.conftest import USER_ID
from tests.test_ai_review_retry_policy import (
    CURRENT_0043_PARAMETERS, STAGE_INPUTS, _other_purpose_rows, _review_rows,
    _script_directory, _seed_0043_state, _state, policy_db as _policy_db,
)

policy_db = _policy_db
REVISION = "0053_review_thinking_off"
PARENT = "0052_review_dup_toggle"
SPLIT_REVISION = "0054_review_split_thinking"
OLD_OFF_SOURCE = "ai-review-thinking-2026-12-07:off"
REVIEW = "question_review"
SOURCE_LEVELS = {"pdf_thinking_level": "minimal", "zjw_thinking_level": "off"}


def test_review_thinking_defaults_and_public_parameters_are_source_specific():
    defaults = parameter_defaults(REVIEW)
    schema = QuestionReviewParameters().model_dump()
    assert "thinking_level" not in schema and "thinking_level" not in defaults
    for field, value in SOURCE_LEVELS.items():
        assert schema[field] == defaults[field] == value
    assert validate_parameters(REVIEW, {}) == defaults
    for field in SOURCE_LEVELS:
        for value in get_args(PolicyThinkingLevel):
            assert validate_parameters(REVIEW, {field: value}) == {**defaults, field: value}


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
        validate_parameters(REVIEW, parameters)
    assert error.value.code is ErrorCode.PROCESS_POLICY_INVALID


def test_review_default_disables_workbuddy_reasoning_and_respects_native_gemini():
    defaults = parameter_defaults(REVIEW)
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


def test_0053_chains_after_review_duplicate_toggle():
    scripts = _script_directory()
    assert len(REVISION) <= 32
    assert scripts.get_revision(REVISION).down_revision == PARENT
    assert scripts.get_revision(REVISION).revision == REVISION
    assert len(scripts.get_heads()) == 1
    assert SPLIT_REVISION in {rev.revision for rev in scripts.walk_revisions()}
    assert scripts.get_revision(SPLIT_REVISION).down_revision == REVISION
    assert len(SPLIT_REVISION) <= 32


@pytest.mark.parametrize(
    "old_level,binding_type,new_level",
    [
        ("low", "compatible", "off"), (None, "unbound", "off"), (None, "compatible", "inherit"),
        ("inherit", "compatible", None), ("medium", "compatible", None),
        ("high", "compatible", None), ("off", "compatible", None),
        ("low", "gemini_pro", None), (None, "gemini_pro", "inherit"), ("low", "no_off_capability", None),
    ],
)
def test_0053_versions_only_eligible_policy_and_preserves_snapshots(policy_db, old_level, binding_type, new_level):
    migration = _script_directory().get_revision(REVISION).module
    with policy_db.connect() as connection:
        transaction = connection.begin()
        try:
            seed = _seed_0043_state(connection)
            policies = sa.Table("process_policies", sa.MetaData(), autoload_with=connection)
            bindings = sa.Table("model_bindings", sa.MetaData(), autoload_with=connection)
            jobs = ImportJob.__table__
            parameters = {**CURRENT_0043_PARAMETERS, "max_attempts": 5, "retry_delay_seconds": 23}
            if old_level is not None:
                parameters["thinking_level"] = old_level
            connection.execute(policies.update().where(policies.c.id == seed["current_id"]).values(parameters=parameters))
            frozen_inputs = deepcopy(STAGE_INPUTS)
            frozen_inputs["ai_review"]["binding"]["request_parameters"] = {**parameters, "thinking_level": "low"}
            connection.execute(jobs.update().where(jobs.c.id == seed["job_id"]).values(stage_inputs=frozen_inputs))
            if binding_type == "unbound":
                connection.execute(bindings.delete().where(bindings.c.id == seed["binding_id"]))
            elif binding_type == "gemini_pro":
                revision_id = connection.execute(
                    bindings.update().where(bindings.c.id == seed["binding_id"])
                    .values(model_name="models/gemini-2.5-pro").returning(bindings.c.provider_revision_id)
                ).scalar_one()
                revisions = ModelProviderRevision.__table__
                connection.execute(revisions.update().where(revisions.c.id == revision_id)
                                   .values(api_style="google_generative_ai"))
            elif binding_type == "no_off_capability":
                model = connection.execute(
                    bindings.select().where(bindings.c.id == seed["binding_id"])
                ).mappings().one()
                connection.execute(ModelProviderModel.__table__.insert().values(
                    provider_id=model["provider_id"], model_id=model["model_name"],
                    display_name=model["model_name"], thinking_levels=["low", "high"],
                ))
            before = _state(connection)
            with Operations.context(MigrationContext.configure(connection)):
                migration.upgrade()
                after = _state(connection)
                migration.upgrade()
                assert _state(connection) == after
                with pytest.raises(NotImplementedError, match="irreversible"):
                    migration.downgrade()
                assert _state(connection) == after
            if new_level is None:
                assert after == before
                return
            review_before, review_after = _review_rows(before), _review_rows(after)
            assert sorted(review_after) == [1, 2, 3]
            assert review_after[1] == review_before[1]
            retired = review_after[2]
            assert retired["retired_at"] is not None
            assert retired == {**review_before[2], "is_current": False, "retired_at": retired["retired_at"]}
            assert review_after[3]["is_current"] is True
            assert review_after[3]["parameters"] == {**parameters, "thinking_level": new_level}
            assert review_after[3]["initialization_source"]
            assert _other_purpose_rows(after) == _other_purpose_rows(before)
            for key in ("bindings", "jobs", "alembic_version"):
                assert after[key] == before[key]
        finally:
            transaction.rollback()


@pytest.mark.parametrize(
    "stored,source,levels,expected",
    [
        ({"thinking_level": "off"}, OLD_OFF_SOURCE, ["minimal", "off"], ("minimal", "off")),
        ({"thinking_level": "off"}, OLD_OFF_SOURCE, ["low", "off"], ("low", "off")),
        ({"thinking_level": "off"}, OLD_OFF_SOURCE, ["off"], ("off", "off")),
        ({"thinking_level": "off"}, OLD_OFF_SOURCE, ["minimal", "low"], ("minimal", "low")),
        ({}, "legacy", None, ("minimal", "off")),
        ({}, "legacy", ["low"], ("low", "low")),
        ({"thinking_level": "off"}, "legacy", ["minimal", "off"], ("off", "off")),
        ({"thinking_level": "medium"}, OLD_OFF_SOURCE, ["minimal", "off"], ("medium", "medium")),
        ({"thinking_level": "high"}, "legacy", ["high", "off"], ("high", "high")),
        ({"thinking_level": "low"}, "legacy", ["low", "off"], ("low", "low")),
        ({"thinking_level": "inherit"}, "legacy", ["minimal", "off"], ("inherit", "inherit")),
        ({"thinking_level": "off", "pdf_thinking_level": "high"}, OLD_OFF_SOURCE, ["high", "off"], ("high", "off")),
        ({"pdf_thinking_level": "low", "zjw_thinking_level": "off"}, "split", ["low", "off"], None),
    ],
)
def test_0054_versions_source_levels_and_preserves_historical_data(policy_db, stored, source, levels, expected):
    migration = _script_directory().get_revision(SPLIT_REVISION).module
    with policy_db.connect() as connection, connection.begin():
        seed = _seed_0043_state(connection)
        policies = sa.Table("process_policies", sa.MetaData(), autoload_with=connection)
        bindings = sa.Table("model_bindings", sa.MetaData(), autoload_with=connection)
        jobs = ImportJob.__table__
        parameters = {**CURRENT_0043_PARAMETERS, "max_attempts": 5, "retry_delay_seconds": 23, **stored}
        connection.execute(
            policies.update().where(policies.c.id == seed["current_id"])
            .values(parameters=parameters, initialization_source=source)
        )
        if levels is None:
            connection.execute(bindings.delete().where(bindings.c.id == seed["binding_id"]))
        else:
            model = connection.execute(
                bindings.select().where(bindings.c.id == seed["binding_id"])
            ).mappings().one()
            connection.execute(ModelProviderModel.__table__.insert().values(
                provider_id=model["provider_id"], model_id=model["model_name"], display_name=model["model_name"],
                supports_reasoning=True, thinking_levels=levels,
            ))
        frozen_inputs = deepcopy(STAGE_INPUTS)
        frozen_inputs["ai_review"]["binding"]["request_parameters"] = {"thinking_level": "high", "timeout_seconds": 55}
        connection.execute(jobs.update().where(jobs.c.id == seed["job_id"]).values(stage_inputs=frozen_inputs))
        before = _state(connection)
        with Operations.context(MigrationContext.configure(connection)):
            migration.upgrade()
            after = _state(connection)
            migration.upgrade()
            assert _state(connection) == after
            with pytest.raises(NotImplementedError, match="irreversible"):
                migration.downgrade()
            assert _state(connection) == after
        if expected is None:
            assert after == before
        else:
            review_before, review_after = _review_rows(before), _review_rows(after)
            assert sorted(review_after) == [1, 2, 3]
            assert review_after[1] == review_before[1]
            retired = review_after[2]
            assert retired["retired_at"] is not None
            assert retired == {**review_before[2], "is_current": False, "retired_at": retired["retired_at"]}
            assert review_after[3]["is_current"] is True
            assert review_after[3]["parameters"] == {
                **{key: value for key, value in parameters.items() if key != "thinking_level"},
                **dict(zip(SOURCE_LEVELS, expected, strict=True)),
            }
            assert _other_purpose_rows(after) == _other_purpose_rows(before)
            for key in ("bindings", "jobs", "alembic_version"):
                assert after[key] == before[key]
        connection.rollback()


@pytest.mark.parametrize("intermediate_level,pdf_expected", [(None, "minimal"), ("low", "off")])
def test_0054_distinguishes_budget_edits_from_explicit_reselection_of_off(policy_db, intermediate_level, pdf_expected):
    scripts = _script_directory()
    with policy_db.connect() as connection, connection.begin():
        seed = _seed_0043_state(connection)
        policies = sa.Table("process_policies", sa.MetaData(), autoload_with=connection)
        connection.execute(
            policies.update().where(policies.c.id == seed["current_id"])
            .values(parameters={**CURRENT_0043_PARAMETERS, "thinking_level": "low"})
        )
        with Operations.context(MigrationContext.configure(connection)):
            scripts.get_revision(REVISION).module.upgrade()
            generated = _review_rows(_state(connection))[3]
            assert generated["initialization_source"] == OLD_OFF_SOURCE
            before = generated
            edit_levels = [intermediate_level, "off"] if intermediate_level else ["off"]
            for level in edit_levels:
                connection.execute(
                    policies.update().where(policies.c.id == before["id"])
                    .values(is_current=False, retired_at=func.now())
                )
                connection.execute(policies.insert().values(
                    id=uuid.uuid4(), purpose=REVIEW, version=before["version"] + 1,
                    parameters={**before["parameters"], "timeout_seconds": 291, "thinking_level": level},
                    initialization_source=OLD_OFF_SOURCE, created_by=USER_ID,
                ))
                before = _review_rows(_state(connection))[before["version"] + 1]
            scripts.get_revision(SPLIT_REVISION).module.upgrade()
            split = _review_rows(_state(connection))[before["version"] + 1]
            assert split["parameters"]["timeout_seconds"] == 291
            assert split["parameters"]["pdf_thinking_level"] == pdf_expected
            assert split["parameters"]["zjw_thinking_level"] == "off"
        connection.rollback()
