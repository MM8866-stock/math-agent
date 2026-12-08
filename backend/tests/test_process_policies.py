"""流程设置真实 HTTP／数据库回归，无外部调用。"""

import importlib.util
from pathlib import Path

import pytest
from sqlalchemy import delete, func, select

from app.clients.split_constants import CHAT_CHANNEL_PURPOSES
from app.models import AuditEvent, ModelBinding
from app.models.process_policy import ProcessPolicy
from app.schemas.process_policy import parameter_defaults, validate_parameters
from tests.test_settings_api import (
    ADMIN_ID,
    USER_ID,
    _authorization,
    http_client as _http_client_fixture,
)

http_client = _http_client_fixture

URL = "/api/v1/settings/process-policies"

pytestmark = pytest.mark.usefixtures("clean_business_tables")


@pytest.mark.asyncio
async def test_policy_read_partial_version_history_audit(db_session, http_client):
    headers = _authorization(ADMIN_ID, "admin")
    response = await http_client.get(URL, headers=headers)
    assert response.status_code == 200
    rows = response.json()
    assert {row["purpose"] for row in rows} == set(CHAT_CHANNEL_PURPOSES)
    layout = next(row for row in rows if row["purpose"] == "question_layout")
    assert set(layout) == {
        "purpose",
        "version",
        "parameters",
        "editable_fields",
        "fixed_parameters",
        "initialization_source",
        "created_at",
    }
    assert [
        layout["parameters"][key]
        for key in ("max_input_chars", "timeout_seconds")
    ] == [200000, 600]
    assert "max_output_tokens" not in layout["parameters"]
    assert "max_output_tokens" not in layout["editable_fields"]
    assert "max_attempts" not in layout["editable_fields"]
    before_bindings = await db_session.scalar(
        select(func.count()).select_from(ModelBinding)
    )
    response = await http_client.patch(
        URL + "/question_layout",
        headers=headers,
        json={"version": layout["version"], "parameters": {"timeout_seconds": 500}},
    )
    assert response.status_code == 200, response.text
    changed = response.json()
    assert changed["version"] == 2
    assert changed["parameters"] == {**layout["parameters"], "timeout_seconds": 500}
    stale = await http_client.patch(
        URL + "/question_layout",
        headers=headers,
        json={"version": 1, "parameters": {"timeout_seconds": 400}},
    )
    assert stale.status_code == 409
    assert (
        await db_session.scalar(select(func.count()).select_from(ModelBinding))
        == before_bindings
    )
    history = (
        await db_session.scalars(
            select(ProcessPolicy)
            .where(ProcessPolicy.purpose == "question_layout")
            .order_by(ProcessPolicy.version)
        )
    ).all()
    assert [(r.version, r.is_current) for r in history] == [(1, False), (2, True)]
    assert (
        history[0].parameters["timeout_seconds"] == 600
        and history[0].retired_at is not None
    )
    event = await db_session.scalar(
        select(AuditEvent).where(AuditEvent.action == "process_policy.updated")
    )
    assert event is not None and event.evidence["version"] == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "parameters",
    [
        {"max_attempts": 2},
        {"response_format": "text"},
        {"prompt_version": "custom"},
        {"api_path": "/bad"},
        {"max_output_tokens": 32769},
        {"max_input_chars": True},
        {"temperature": 0.5},
    ],
)
async def test_policy_rejects_fixed_unknown_and_invalid(
    db_session, http_client, parameters
):
    before_count = await db_session.scalar(select(func.count()).select_from(ProcessPolicy))
    response = await http_client.patch(
        URL + "/question_layout",
        headers=_authorization(ADMIN_ID, "admin"),
        json={"version": 1, "parameters": parameters},
    )
    assert response.status_code == 422, response.text
    assert before_count == len(CHAT_CHANNEL_PURPOSES)
    assert await db_session.scalar(select(func.count()).select_from(ProcessPolicy)) == before_count


@pytest.mark.asyncio
async def test_policy_permissions_and_missing_rows_do_not_seed(db_session, http_client):
    for method, path in (
        ("get", URL),
        ("get", URL + "/question_split"),
        ("patch", URL + "/question_split"),
    ):
        kwargs = {"json": {"version": 1, "parameters": {}}} if method == "patch" else {}
        response = await getattr(http_client, method)(
            path, headers=_authorization(USER_ID, "user"), **kwargs
        )
        assert response.status_code == 403
    await db_session.execute(delete(ProcessPolicy))
    await db_session.commit()
    for path in (URL, URL + "/question_split"):
        response = await http_client.get(
            path, headers=_authorization(ADMIN_ID, "admin")
        )
        assert response.status_code == 503
    assert await db_session.scalar(select(func.count()).select_from(ProcessPolicy)) == 0


def test_migration_seed_each_purpose_and_effective_reasoning():
    path = Path(__file__).parents[1] / "alembic/versions/0040_process_policies.py"
    spec = importlib.util.spec_from_file_location("process_seed", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    old = {
        "id": "history",
        "config_version": 7,
        "parameters": {
            "max_input_chars": 12000,
            "timeout_seconds": 60,
            "max_output_tokens": 1024,
            "supports_reasoning": True,
        },
    }
    # 0040 has a frozen historical purpose set; question_review was added by 0043,
    # question_enrichment by 0047 (each seeds its own policy, not through this migration).
    assert set(module.PURPOSES) == set(CHAT_CHANNEL_PURPOSES) - {
        "question_review",
        "question_enrichment",
    }
    for purpose in module.PURPOSES:
        defaults, source = module.seed_values(purpose, {})
        policy_defaults = {key: value for key, value in defaults.items() if key != "max_output_tokens"}
        assert policy_defaults == {
            key: value for key, value in parameter_defaults(purpose).items() if key != "thinking_level"
        }
        assert validate_parameters(purpose, policy_defaults) == {
            **policy_defaults,
            "thinking_level": "inherit",
        }
        values, source = module.seed_values(purpose, {purpose: old})
        if purpose == "question_layout":
            assert [
                values[key]
                for key in ("max_input_chars", "timeout_seconds", "max_output_tokens")
            ] == [200000, 600, 32768]
            assert source.startswith("approved-layout")
        else:
            assert (
                values["max_input_chars"] == 12000 and values["timeout_seconds"] == 60
            )
            assert values["max_output_tokens"] == (
                1024 if purpose.startswith("metadata_") else 32768
            )
            assert "history:v7" in source
    values, source = module.seed_values(
        "question_recognition_compare", {"question_split": old}
    )
    assert values["max_output_tokens"] == 32768 and "reasoning-runtime-32768" in source


@pytest.mark.asyncio
async def test_concurrent_policy_writers_have_one_winner(db_session, http_client):
    import asyncio

    async def update(timeout):
        return await http_client.patch(
            URL + "/question_layout",
            headers=_authorization(ADMIN_ID, "admin"),
            json={"version": 1, "parameters": {"timeout_seconds": timeout}},
        )

    responses = await asyncio.gather(update(450), update(550))
    assert sorted(response.status_code for response in responses) == [200, 409]
    rows = (
        await db_session.scalars(
            select(ProcessPolicy).where(ProcessPolicy.purpose == "question_layout")
        )
    ).all()
    assert sorted(row.version for row in rows) == [1, 2]
    assert sum(row.is_current for row in rows) == 1
    assert (
        await db_session.scalar(
            select(func.count())
            .select_from(AuditEvent)
            .where(AuditEvent.action == "process_policy.updated")
        )
        == 1
    )


def test_migration_follows_historical_disabled_fallback_without_bypassing_review_stop():
    path = Path(__file__).parents[1] / "alembic/versions/0040_process_policies.py"
    spec = importlib.util.spec_from_file_location("process_seed", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    split = {"id": "split", "config_version": 3, "parameters": {"timeout_seconds": 333}}
    disabled = {
        "id": "disabled",
        "config_version": 1,
        "parameters": {"timeout_seconds": 444},
        "is_enabled": False,
    }
    purpose = "question_recognition_compare"
    rows = {"question_split": split, "question_extract_vision": disabled}
    values, source = module.seed_values(purpose, rows)
    assert (
        values["timeout_seconds"] == 333
        and source == "legacy-effective:binding:split:v3"
    )
    for blocked in (disabled, {**disabled, "is_enabled": True, "available": False}):
        values, source = module.seed_values(purpose, {**rows, purpose: blocked})
        assert {key: value for key, value in values.items() if key != "max_output_tokens"} == {
            key: value for key, value in parameter_defaults(purpose).items() if key != "thinking_level"
        }
        assert source == "purpose-default:no-effective-binding"


@pytest.mark.asyncio
async def test_policy_per_purpose_thinking_level_independent_and_validated(db_session, http_client):
    headers = _authorization(ADMIN_ID, "admin")
    layout = (await http_client.get(URL + "/question_layout", headers=headers)).json()
    review = (await http_client.get(URL + "/question_review", headers=headers)).json()
    assert layout["parameters"]["thinking_level"] == "inherit"
    assert "thinking_level" in layout["editable_fields"]
    assert review["parameters"]["pdf_thinking_level"] == "minimal"
    assert review["parameters"]["zjw_thinking_level"] == "off"
    assert "thinking_level" not in review["parameters"]
    assert "thinking_level" not in review["editable_fields"]
    assert {"pdf_thinking_level", "zjw_thinking_level"} <= set(review["editable_fields"])

    r1 = await http_client.patch(
        URL + "/question_layout",
        headers=headers,
        json={"version": layout["version"], "parameters": {"thinking_level": "off"}},
    )
    assert r1.status_code == 200, r1.text
    assert r1.json()["parameters"]["thinking_level"] == "off"
    assert r1.json()["parameters"]["timeout_seconds"] == layout["parameters"]["timeout_seconds"]

    for key, level in (("pdf_thinking_level", "low"), ("zjw_thinking_level", "high")):
        saved = await http_client.patch(
            URL + "/question_review",
            headers=headers,
            json={"version": review["version"], "parameters": {key: level}},
        )
        assert saved.status_code == 200, saved.text
        previous = review
        review = saved.json()
        assert review["parameters"] == {**previous["parameters"], key: level}
        assert review["version"] == previous["version"] + 1

    # 各自独立：改 question_review 不影响 question_layout。
    layout_after = (await http_client.get(URL + "/question_layout", headers=headers)).json()
    assert layout_after["parameters"]["thinking_level"] == "off"

    # 非法值拒绝。
    bad = await http_client.patch(
        URL + "/question_layout",
        headers=headers,
        json={"version": layout_after["version"], "parameters": {"thinking_level": "turbo"}},
    )
    assert bad.status_code == 422

    for parameters in ({"thinking_level": "low"}, {"pdf_thinking_level": "turbo"}, {"zjw_thinking_level": 0}):
        bad = await http_client.patch(
            URL + "/question_review", headers=headers, json={"version": review["version"], "parameters": parameters},
        )
        assert bad.status_code == 422, bad.text
    assert (await http_client.get(URL + "/question_review", headers=headers)).json() == review


@pytest.mark.asyncio
async def test_legacy_review_policy_projects_the_same_level_for_both_sources(db_session, http_client):
    row = await db_session.scalar(select(ProcessPolicy).where(ProcessPolicy.purpose == "question_review"))
    legacy = {
        **{key: value for key, value in row.parameters.items() if key not in {"pdf_thinking_level", "zjw_thinking_level"}},
        "thinking_level": "medium",
        "timeout_seconds": 250,
        "retry_delay_seconds": 23,
    }
    row.parameters = legacy
    await db_session.commit()
    headers = _authorization(ADMIN_ID, "admin")

    read = await http_client.get(URL + "/question_review", headers=headers)
    assert read.status_code == 200, read.text
    review = read.json()
    expected = {
        **{key: value for key, value in legacy.items() if key != "thinking_level"},
        "pdf_thinking_level": "medium",
        "zjw_thinking_level": "medium",
    }
    assert review["parameters"] == expected
    assert "thinking_level" not in review["editable_fields"]
    await db_session.refresh(row)
    assert row.parameters == legacy and row.is_current

    updated = await http_client.patch(
        URL + "/question_review",
        headers=headers,
        json={"version": review["version"], "parameters": {"pdf_thinking_level": "minimal"}},
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["parameters"] == {**expected, "pdf_thinking_level": "minimal"}
    await db_session.refresh(row)
    assert row.parameters == legacy and not row.is_current and row.retired_at is not None

