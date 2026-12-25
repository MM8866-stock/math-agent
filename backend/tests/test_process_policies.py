"""流程设置真实 HTTP／数据库回归，无外部调用。"""

import importlib.util
from pathlib import Path

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, func, select

from app.config import settings
from app.database import get_async_session
from app.models import AuditEvent, ModelBinding
from app.models.process_policy import ProcessPolicy
from tests.committed_support import (  # noqa: F401
    committed_case as _committed_case,
    committed_module_baseline,
)
from tests.test_settings_api import (
    ADMIN_ID,
    USER_ID,
    _authorization,
    http_client as _http_client_fixture,
)

http_client = _http_client_fixture

URL = "/api/v1/settings/process-policies"
VISION = "question_extract_vision"
REVIEW = "question_review"
SECONDARY = "question_secondary_review"
SOLUTION = "question_solution_generation"
ROLES = {VISION, REVIEW, SECONDARY, SOLUTION, "english_collocation_grading"}

_uses_business_tables = pytest.mark.usefixtures("committed_case")


class _UnexpectedDbSession:
    """零写 422 校验客户端的数据库哨兵：拒绝任何数据库访问。"""

    def __getattr__(self, name: str):
        raise AssertionError(f"纯 422 校验用例不应访问数据库: {name}")


@pytest_asyncio.fixture
async def no_db_http_client(monkeypatch):
    """与真实设置接口一致的 JWT 校验客户端，不连库不清表。"""
    from app.main import app

    monkeypatch.setitem(settings.__dict__, "AUTH_BYPASS_FOR_TEST", "0")
    monkeypatch.delenv("AUTH_BYPASS_FOR_TEST", raising=False)
    monkeypatch.setattr(
        settings,
        "JWT_SECRET",
        "test-jwt-secret-at-least-64-bytes-long-for-all-hmac-algorithms-1234",
    )

    async def reject_session():
        yield _UnexpectedDbSession()

    saved = app.dependency_overrides.copy()
    app.dependency_overrides[get_async_session] = reject_session
    try:
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            yield client
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(saved)


@_uses_business_tables
@pytest.mark.asyncio
async def test_policy_update_keeps_one_current_row_and_no_model_audit(db_session, http_client):
    headers = _authorization(ADMIN_ID, "admin")
    response = await http_client.get(URL, headers=headers)
    assert response.status_code == 200
    rows = response.json()
    assert {row["purpose"] for row in rows} == ROLES
    vision = next(row for row in rows if row["purpose"] == VISION)
    assert set(vision) == {
        "purpose",
        "version",
        "parameters",
        "editable_fields",
        "fixed_parameters",
        "initialization_source",
        "created_at",
    }
    assert vision["editable_fields"] == ["thinking_level"]
    assert vision["fixed_parameters"] == {
        key: value for key, value in vision["parameters"].items()
        if key != "thinking_level"
    }
    assert vision["fixed_parameters"]["max_attempts"] == 1
    assert "max_output_tokens" not in vision["parameters"]
    before_bindings = await db_session.scalar(
        select(func.count()).select_from(ModelBinding)
    )
    response = await http_client.patch(
        f"{URL}/{VISION}",
        headers=headers,
        json={"version": vision["version"], "parameters": {"thinking_level": "low"}},
    )
    assert response.status_code == 200, response.text
    changed = response.json()
    assert changed["version"] == 2
    assert changed["parameters"] == {**vision["parameters"], "thinking_level": "low"}
    stale = await http_client.patch(
        f"{URL}/{VISION}",
        headers=headers,
        json={"version": 1, "parameters": {"thinking_level": "off"}},
    )
    assert stale.status_code == 409
    assert (
        await db_session.scalar(select(func.count()).select_from(ModelBinding))
        == before_bindings
    )
    history = (
        await db_session.scalars(
            select(ProcessPolicy)
            .where(ProcessPolicy.purpose == VISION)
            .order_by(ProcessPolicy.version)
        )
    ).all()
    assert len(history) == 1
    assert history[0].version == 2
    assert history[0].parameters == {"thinking_level": "low"}
    assert await db_session.scalar(select(AuditEvent).where(AuditEvent.action == "process_policy.updated")) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "parameters",
    [
        {"max_attempts": 2},
        {"response_format": "text"},
        {"prompt_version": "custom"},
        {"api_path": "/bad"},
        {"max_output_tokens": 32769},
        {"max_input_chars": 10000},
        {"temperature": 0.5},
        {"top_p": 0.5},
        {"timeout_seconds": 500},
        {"retry_delay_seconds": 23},
    ],
)
async def test_policy_rejects_fixed_unknown_and_invalid(
    no_db_http_client, parameters
):
    response = await no_db_http_client.patch(
        f"{URL}/{VISION}",
        headers=_authorization(ADMIN_ID, "admin"),
        json={"version": 1, "parameters": parameters},
    )
    assert response.status_code == 422, response.text


@_uses_business_tables
@pytest.mark.asyncio
async def test_policy_permissions_and_missing_rows_do_not_seed(db_session, http_client):
    for method, path in (
        ("get", URL),
        ("get", f"{URL}/{REVIEW}"),
        ("patch", f"{URL}/{REVIEW}"),
    ):
        kwargs = {"json": {"version": 1, "parameters": {}}} if method == "patch" else {}
        response = await getattr(http_client, method)(
            path, headers=_authorization(USER_ID, "user"), **kwargs
        )
        assert response.status_code == 403
    await db_session.execute(delete(ProcessPolicy))
    await db_session.commit()
    for path in (URL, f"{URL}/{REVIEW}"):
        response = await http_client.get(
            path, headers=_authorization(ADMIN_ID, "admin")
        )
        assert response.status_code == 503
    assert await db_session.scalar(select(func.count()).select_from(ProcessPolicy)) == 0


@_uses_business_tables
@pytest.mark.asyncio
async def test_retired_policy_is_hidden_and_its_persisted_values_are_untouched(
    db_session, http_client
):
    legacy = ProcessPolicy(
        purpose="question_layout",
        version=7,
        parameters={"thinking_level": "high", "max_input_chars": 12345},
        initialization_source="test-historical-policy",
    )
    db_session.add(legacy)
    await db_session.commit()
    headers = _authorization(ADMIN_ID, "admin")

    listed = await http_client.get(URL, headers=headers)
    assert listed.status_code == 200, listed.text
    assert {row["purpose"] for row in listed.json()} == ROLES
    assert (await http_client.get(f"{URL}/question_layout", headers=headers)).status_code == 404
    response = await http_client.patch(
        f"{URL}/question_layout",
        headers=headers,
        json={"version": 7, "parameters": {"thinking_level": "off"}},
    )
    assert response.status_code == 404, response.text
    await db_session.refresh(legacy)
    assert legacy.version == 7
    assert legacy.parameters == {"thinking_level": "high", "max_input_chars": 12345}


def test_historical_migration_seed_preserves_effective_reasoning():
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
    assert set(module.PURPOSES) == {
        "question_split",
        "question_layout",
        "question_extract_vision",
        "question_extract_text",
        "question_recognize_independent",
        "question_recognition_compare",
        "question_recognition_recheck",
        "metadata_analyze",
        "metadata_review",
    }
    for purpose in module.PURPOSES:
        defaults, source = module.seed_values(purpose, {})
        if purpose != "question_layout":
            assert defaults["max_input_chars"] == (64000 if purpose.startswith("metadata_") else 24000)
            assert defaults["timeout_seconds"] == 120 and defaults["max_output_tokens"] == 4096
            assert source == "purpose-default:no-effective-binding"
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


@_uses_business_tables
@pytest.mark.asyncio
async def test_concurrent_policy_writers_have_one_winner(db_session, http_client):
    import asyncio

    async def update(level):
        return await http_client.patch(
            f"{URL}/{VISION}",
            headers=_authorization(ADMIN_ID, "admin"),
            json={"version": 1, "parameters": {"thinking_level": level}},
        )

    responses = await asyncio.gather(update("low"), update("high"))
    assert sorted(response.status_code for response in responses) == [200, 409]
    rows = (
        await db_session.scalars(
            select(ProcessPolicy).where(ProcessPolicy.purpose == VISION)
        )
    ).all()
    assert [row.version for row in rows] == [2]
    assert (
        await db_session.scalar(
            select(func.count())
            .select_from(AuditEvent)
            .where(AuditEvent.action == "process_policy.updated")
        )
        == 0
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
        assert values == module.seed_values(purpose, {})[0]
        assert source == "purpose-default:no-effective-binding"


@_uses_business_tables
@pytest.mark.asyncio
async def test_policy_per_purpose_thinking_level_independent_and_validated(db_session, http_client):
    headers = _authorization(ADMIN_ID, "admin")
    vision = (await http_client.get(f"{URL}/{VISION}", headers=headers)).json()
    review = (await http_client.get(f"{URL}/{REVIEW}", headers=headers)).json()
    secondary = (await http_client.get(f"{URL}/{SECONDARY}", headers=headers)).json()
    assert secondary["editable_fields"] == ["thinking_level", "import_secondary_review_enabled"]
    assert secondary["parameters"]["import_secondary_review_enabled"] is True
    assert "pdf_dynamic_thinking" not in secondary["parameters"]
    assert "import_secondary_review_enabled" not in vision["parameters"]
    assert "import_secondary_review_enabled" not in review["parameters"]
    assert vision["parameters"]["thinking_level"] == "inherit"
    assert vision["editable_fields"] == ["thinking_level"]
    assert review["parameters"]["pdf_thinking_level"] == "minimal"
    assert review["parameters"]["zjw_thinking_level"] == "off"
    assert "thinking_level" not in review["parameters"]
    assert "thinking_level" not in review["editable_fields"]
    assert review["parameters"]["pdf_dynamic_thinking"] is False
    assert set(review["editable_fields"]) == {"pdf_thinking_level", "zjw_thinking_level", "pdf_dynamic_thinking"}

    r1 = await http_client.patch(
        f"{URL}/{VISION}",
        headers=headers,
        json={"version": vision["version"], "parameters": {"thinking_level": "off"}},
    )
    assert r1.status_code == 200, r1.text
    assert r1.json()["parameters"]["thinking_level"] == "off"
    assert r1.json()["fixed_parameters"] == vision["fixed_parameters"]

    for key, level in (("pdf_thinking_level", "low"), ("pdf_dynamic_thinking", True), ("zjw_thinking_level", "high")):
        saved = await http_client.patch(
            f"{URL}/{REVIEW}",
            headers=headers,
            json={"version": review["version"], "parameters": {key: level}},
        )
        assert saved.status_code == 200, saved.text
        previous = review
        review = saved.json()
        assert review["parameters"] == {**previous["parameters"], key: level}
        assert review["version"] == previous["version"] + 1

    vision_after = (await http_client.get(f"{URL}/{VISION}", headers=headers)).json()
    assert vision_after == r1.json()
    # 动态档位只属于初审，不能更改独立二审的能力、档位或配置版本。
    denied = await http_client.patch(
        f"{URL}/{SECONDARY}", headers=headers,
        json={"version": secondary["version"], "parameters": {"pdf_dynamic_thinking": True}},
    )
    assert denied.status_code == 422, denied.text
    for bad_val in (0, "false", None):
        denied_switch = await http_client.patch(
            f"{URL}/{SECONDARY}", headers=headers,
            json={"version": secondary["version"], "parameters": {"import_secondary_review_enabled": bad_val}},
        )
        assert denied_switch.status_code == 422, denied_switch.text
    assert (await http_client.get(f"{URL}/{SECONDARY}", headers=headers)).json() == secondary

    # 独立切换导入自动二审开关不改动 thinking_level，也不影响其他角色。
    toggled = await http_client.patch(
        f"{URL}/{SECONDARY}", headers=headers,
        json={"version": secondary["version"], "parameters": {"import_secondary_review_enabled": False}},
    )
    assert toggled.status_code == 200, toggled.text
    assert toggled.json()["parameters"]["import_secondary_review_enabled"] is False
    assert toggled.json()["parameters"]["thinking_level"] == secondary["parameters"]["thinking_level"]
    assert toggled.json()["version"] == secondary["version"] + 1
    assert (await http_client.get(f"{URL}/{REVIEW}", headers=headers)).json() == review

    # 非法值拒绝。
    bad = await http_client.patch(
        f"{URL}/{VISION}",
        headers=headers,
        json={"version": vision_after["version"], "parameters": {"thinking_level": "turbo"}},
    )
    assert bad.status_code == 422

    for parameters in ({"thinking_level": "low"}, {"pdf_thinking_level": "turbo"}, {"zjw_thinking_level": 0},
                       {"pdf_dynamic_thinking": 1}, {"pdf_dynamic_thinking": "false"},
                       {"pdf_thinking_level": "inherit"}, {"pdf_thinking_level": "off"},
                       {"pdf_thinking_level": "minimal"}):
        bad = await http_client.patch(
            f"{URL}/{REVIEW}", headers=headers, json={"version": review["version"], "parameters": parameters},
        )
        assert bad.status_code == 422, bad.text
    assert (await http_client.get(f"{URL}/{REVIEW}", headers=headers)).json() == review
