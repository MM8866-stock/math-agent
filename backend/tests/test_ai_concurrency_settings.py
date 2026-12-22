"""AI 主识别/审核并发设置：HTTP 契约、权限、真实持久化、审计与独立性。"""

import uuid

import pytest
import pytest_asyncio
from cryptography.fernet import Fernet
from httpx import ASGITransport, AsyncClient
from sqlalchemy import create_engine, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from app.config import settings
from app.models import AiConcurrencyConfig, AuditEvent, ModelBinding, ZjwImportConcurrencyConfig
from app.services.settings.ai_concurrency import get_ai_concurrency
from app.utils.security import create_jwt_token
from tests.conftest import TEST_DB_SYNC_URL, TestSessionLocal
from tests.committed_support import committed_case as _committed_case, committed_module_baseline  # noqa: F401

ADMIN_ID = uuid.UUID("00000000-0000-0000-0000-0000000000a1")
MEMBER_ID = uuid.UUID("00000000-0000-0000-0000-0000000000a2")
PATH = "/api/v1/settings/ai-concurrency"
DEFAULTS = {
    "recognition_concurrency": 10,
    "review_concurrency": 10,
    "recognition_max": 12,
    "review_max": 16,
}


def _authorization(user_id: uuid.UUID, role: str) -> dict[str, str]:
    """签发真实 JWT，供设置接口的权限判定使用。"""
    return {"Authorization": f"Bearer {create_jwt_token(str(user_id), role)}"}


@pytest.fixture(autouse=True)
def clean_settings_tables(committed_case):
    """本模块用真实提交读写设置表，每例结束后独占清理。"""


@pytest.fixture(autouse=True)
def unset_concurrency_environment(monkeypatch):
    """默认环境不带并发覆盖，避免部署环境变量掩盖默认值断言。"""
    monkeypatch.delenv("ZJW_EXTRACT_MAX_CONCURRENCY", raising=False)
    monkeypatch.delenv("AI_REVIEW_MAX_CONCURRENCY", raising=False)


@pytest_asyncio.fixture
async def http_client(monkeypatch):
    """关闭认证旁路的真实 HTTP 客户端，每个请求独立会话并真实提交。"""
    from app.database import get_async_session
    from app.main import app

    monkeypatch.setitem(settings.__dict__, "AUTH_BYPASS_FOR_TEST", "0")
    monkeypatch.delenv("AUTH_BYPASS_FOR_TEST", raising=False)
    monkeypatch.setattr(
        settings,
        "JWT_SECRET",
        "test-jwt-secret-at-least-64-bytes-long-for-all-hmac-algorithms-1234",
    )
    monkeypatch.setattr(settings, "MODEL_SECRET_ENCRYPTION_KEY", Fernet.generate_key().decode())

    async def independent_session():
        async with TestSessionLocal() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    saved = app.dependency_overrides.get(get_async_session)
    app.dependency_overrides[get_async_session] = independent_session
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            yield client
    finally:
        if saved is None:
            app.dependency_overrides.pop(get_async_session, None)
        else:
            app.dependency_overrides[get_async_session] = saved


@pytest.fixture
def sync_session_factory():
    """同步会话工厂：NullPool 让每次回读都拿新连接，能看到已提交的行。"""
    engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
    try:
        yield lambda: Session(engine, expire_on_commit=False)
    finally:
        engine.dispose()


def _audits(session: Session) -> list[AuditEvent]:
    """按创建顺序返回并发配置审计事件。"""
    return list(session.scalars(
        select(AuditEvent)
        .where(AuditEvent.action == "ai_concurrency_config.updated")
        .order_by(AuditEvent.created_at)
    ))


@pytest.mark.asyncio
async def test_admin_get_reports_defaults_and_does_not_persist(http_client):
    """未配置时返回文档化默认值与上限，且读取不落库。"""
    res = await http_client.get(PATH, headers=_authorization(ADMIN_ID, "admin"))

    assert res.status_code == 200
    assert res.json() == DEFAULTS
    assert res.headers["cache-control"] == "no-store"
    async with TestSessionLocal() as session:
        assert (await session.scalars(select(AiConcurrencyConfig))).all() == []


@pytest.mark.asyncio
async def test_ai_concurrency_endpoints_are_admin_only(http_client):
    """匿名与普通用户既不能读也不能写，且不留下配置或审计痕迹。"""
    member = _authorization(MEMBER_ID, "user")
    anonymous_get = await http_client.get(PATH)
    anonymous_put = await http_client.put(PATH, json={"recognition_concurrency": 4})
    member_get = await http_client.get(PATH, headers=member)
    member_put = await http_client.put(PATH, headers=member, json={"recognition_concurrency": 4})

    assert [anonymous_get.status_code, anonymous_put.status_code] == [401, 401]
    assert [member_get.status_code, member_put.status_code] == [403, 403]
    async with TestSessionLocal() as session:
        assert (await session.scalars(select(AiConcurrencyConfig))).all() == []
        assert (await session.scalars(select(AuditEvent))).all() == []


@pytest.mark.asyncio
async def test_partial_put_persists_only_sent_field_and_audits_actor(http_client, sync_session_factory):
    """单字段写入只落该字段，审计记录操作者与旧/新值。"""
    admin = _authorization(ADMIN_ID, "admin")

    res = await http_client.put(PATH, headers=admin, json={"recognition_concurrency": 4})

    assert res.status_code == 200
    assert res.json() == {**DEFAULTS, "recognition_concurrency": 4}
    with sync_session_factory() as session:
        row = session.get(AiConcurrencyConfig, 1)
        assert (row.recognition_concurrency, row.review_concurrency) == (4, None)
        events = _audits(session)
        assert len(events) == 1
        assert events[0].entity_type == "ai_concurrency_config"
        assert events[0].actor_user_id == ADMIN_ID
        assert events[0].actor_role == "admin"
        assert events[0].changes == {"recognition_concurrency": {"old": None, "new": 4}}


@pytest.mark.asyncio
async def test_cross_partial_updates_keep_the_other_field_and_skip_noop_audit(http_client, sync_session_factory):
    """先后分别更新两个字段互不覆盖；重复提交相同值不新增审计。"""
    admin = _authorization(ADMIN_ID, "admin")
    await http_client.put(PATH, headers=admin, json={"recognition_concurrency": 4})

    review = await http_client.put(PATH, headers=admin, json={"review_concurrency": 16})

    assert review.status_code == 200
    assert review.json() == {"recognition_concurrency": 4, "review_concurrency": 16, "recognition_max": 12, "review_max": 16}
    with sync_session_factory() as session:
        row = session.get(AiConcurrencyConfig, 1)
        assert (row.recognition_concurrency, row.review_concurrency) == (4, 16)
        events = _audits(session)
        assert [event.changes for event in events] == [
            {"recognition_concurrency": {"old": None, "new": 4}},
            {"review_concurrency": {"old": None, "new": 16}},
        ]

    noop = await http_client.put(PATH, headers=admin, json={"review_concurrency": 16})

    assert noop.status_code == 200
    assert noop.json()["review_concurrency"] == 16
    with sync_session_factory() as session:
        assert len(_audits(session)) == 2


@pytest.mark.asyncio
async def test_both_fields_can_be_updated_in_one_request(http_client, sync_session_factory):
    """一次请求同时提交两个字段时整体生效并记一条审计。"""
    res = await http_client.put(
        PATH,
        headers=_authorization(ADMIN_ID, "admin"),
        json={"recognition_concurrency": 12, "review_concurrency": 1},
    )

    assert res.status_code == 200
    assert res.json() == {"recognition_concurrency": 12, "review_concurrency": 1, "recognition_max": 12, "review_max": 16}
    with sync_session_factory() as session:
        row = session.get(AiConcurrencyConfig, 1)
        assert (row.recognition_concurrency, row.review_concurrency) == (12, 1)
        events = _audits(session)
        assert len(events) == 1
        assert events[0].changes == {
            "recognition_concurrency": {"old": None, "new": 12},
            "review_concurrency": {"old": None, "new": 1},
        }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"recognition_concurrency": None},
        {"review_concurrency": None},
        {"recognition_concurrency": 0},
        {"recognition_concurrency": -1},
        {"recognition_concurrency": 13},
        {"review_concurrency": 0},
        {"review_concurrency": 17},
        {"recognition_concurrency": True},
        {"recognition_concurrency": 4.0},
        {"recognition_concurrency": "4"},
        {"recognition_concurrency": 4, "review_concurrency": 17},
        {"recognition_concurrency": 4, "review_concurrency": None},
        {"recognition_concurrency": 4, "unknown": 1},
        {"recognition_concurrency": 4, "recognition_max": 99},
    ],
)
async def test_invalid_payloads_are_rejected_without_writing(http_client, sync_session_factory, payload):
    """空对象、null、越界、布尔、浮点、字符串与额外键都整单拒绝。"""
    res = await http_client.put(PATH, headers=_authorization(ADMIN_ID, "admin"), json=payload)

    assert res.status_code == 422
    with sync_session_factory() as session:
        assert session.get(AiConcurrencyConfig, 1) is None
        assert _audits(session) == []


@pytest.mark.asyncio
async def test_one_invalid_field_blocks_the_valid_change_in_the_same_request(http_client, sync_session_factory):
    """一字段合法、另一字段越界时整单 422，已存的合法值不被改动。"""
    admin = _authorization(ADMIN_ID, "admin")
    ok = await http_client.put(PATH, headers=admin, json={"recognition_concurrency": 4})
    assert ok.status_code == 200

    bad = await http_client.put(PATH, headers=admin, json={"recognition_concurrency": 6, "review_concurrency": 17})

    assert bad.status_code == 422
    assert (await http_client.get(PATH, headers=admin)).json() == {**DEFAULTS, "recognition_concurrency": 4}
    with sync_session_factory() as session:
        row = session.get(AiConcurrencyConfig, 1)
        assert (row.recognition_concurrency, row.review_concurrency) == (4, None)
        assert len(_audits(session)) == 1


@pytest.mark.asyncio
async def test_environment_values_apply_until_each_field_is_overridden(http_client, monkeypatch, sync_session_factory):
    """未覆盖字段继续读部署环境值；覆盖后的字段不再受环境变化影响。"""
    admin = _authorization(ADMIN_ID, "admin")
    monkeypatch.setenv("ZJW_EXTRACT_MAX_CONCURRENCY", "5")
    monkeypatch.setenv("AI_REVIEW_MAX_CONCURRENCY", "7")

    before = await http_client.get(PATH, headers=admin)
    assert before.json() == {"recognition_concurrency": 5, "review_concurrency": 7, "recognition_max": 12, "review_max": 16}

    first = await http_client.put(PATH, headers=admin, json={"recognition_concurrency": 3})
    assert first.json() == {"recognition_concurrency": 3, "review_concurrency": 7, "recognition_max": 12, "review_max": 16}
    second = await http_client.put(PATH, headers=admin, json={"review_concurrency": 2})
    assert second.json() == {"recognition_concurrency": 3, "review_concurrency": 2, "recognition_max": 12, "review_max": 16}

    monkeypatch.setenv("ZJW_EXTRACT_MAX_CONCURRENCY", "9")
    monkeypatch.setenv("AI_REVIEW_MAX_CONCURRENCY", "11")
    after = await http_client.get(PATH, headers=admin)
    assert after.json() == {"recognition_concurrency": 3, "review_concurrency": 2, "recognition_max": 12, "review_max": 16}
    with sync_session_factory() as session:
        row = session.get(AiConcurrencyConfig, 1)
        assert (row.recognition_concurrency, row.review_concurrency) == (3, 2)


def test_environment_fallback_is_clamped_to_documented_limits(monkeypatch):
    """环境回退值同样受 1..上限 约束，非法值退回默认 10。"""
    monkeypatch.setenv("ZJW_EXTRACT_MAX_CONCURRENCY", "40")
    monkeypatch.setenv("AI_REVIEW_MAX_CONCURRENCY", "0")
    assert get_ai_concurrency().model_dump() == {"recognition_concurrency": 12, "review_concurrency": 1, "recognition_max": 12, "review_max": 16}

    monkeypatch.setenv("ZJW_EXTRACT_MAX_CONCURRENCY", "not-a-number")
    monkeypatch.delenv("AI_REVIEW_MAX_CONCURRENCY")
    assert get_ai_concurrency().model_dump() == DEFAULTS


def test_database_check_constraints_reject_out_of_range_and_second_row(sync_session_factory):
    """数据库硬约束兜住越界并发与非单例行，上限边界可写入。"""
    with sync_session_factory() as session:
        session.add(AiConcurrencyConfig(id=1, recognition_concurrency=12, review_concurrency=16))
        session.commit()
    with sync_session_factory() as session:
        row = session.get(AiConcurrencyConfig, 1)
        assert (row.recognition_concurrency, row.review_concurrency) == (12, 16)

    for column, value in (
        ("recognition_concurrency", 0),
        ("recognition_concurrency", 13),
        ("review_concurrency", 0),
        ("review_concurrency", 17),
    ):
        with sync_session_factory() as session:
            row = session.get(AiConcurrencyConfig, 1)
            setattr(row, column, value)
            with pytest.raises(IntegrityError):
                session.flush()
            session.rollback()

    with sync_session_factory() as session:
        session.add(AiConcurrencyConfig(id=2, recognition_concurrency=2, review_concurrency=2))
        with pytest.raises(IntegrityError):
            session.flush()
        session.rollback()


@pytest.mark.asyncio
async def test_ai_concurrency_update_leaves_parallel_papers_model_binding_and_source_gate_alone(
    http_client, monkeypatch, sync_session_factory, active_embedding_binding
):
    """并发设置只改自身：整卷并行数、模型绑定与来源节流唤醒都保持不变。"""
    from app.api import settings as settings_api

    admin = _authorization(ADMIN_ID, "admin")
    woken: list[object] = []
    monkeypatch.setattr(
        settings_api, "try_advance_batch", lambda *args, **kwargs: woken.append(args) or True
    )
    monkeypatch.setattr(
        settings_api, "try_dispatch_import_job", lambda *args, **kwargs: woken.append(args) or True
    )
    await http_client.put(
        "/api/v1/settings/zjw-import-concurrency", headers=admin, json={"max_concurrency": 2}
    )
    with sync_session_factory() as session:
        paper_parallel = session.get(ZjwImportConcurrencyConfig, 1)
        binding = session.get(ModelBinding, active_embedding_binding)
        paper_before = paper_parallel.max_concurrency
        binding_before = (binding.config_version, dict(binding.parameters), binding.status)

    res = await http_client.put(PATH, headers=admin, json={"recognition_concurrency": 4, "review_concurrency": 3})

    assert res.status_code == 200
    assert woken == []
    with sync_session_factory() as session:
        paper_parallel = session.get(ZjwImportConcurrencyConfig, 1)
        binding = session.get(ModelBinding, active_embedding_binding)
        assert paper_parallel.max_concurrency == paper_before == 2
        assert (binding.config_version, dict(binding.parameters), binding.status) == binding_before
    zjw_status = await http_client.get("/api/v1/settings/zjw-import-concurrency", headers=admin)
    assert zjw_status.json()["max_concurrency"] == 2
    assert (await http_client.get(PATH, headers=admin)).json()["recognition_concurrency"] == 4

    # 反向：改整卷并行数不影响 AI 并发设置。
    await http_client.put(
        "/api/v1/settings/zjw-import-concurrency", headers=admin, json={"max_concurrency": 4}
    )
    assert (await http_client.get(PATH, headers=admin)).json() == {
        "recognition_concurrency": 4, "review_concurrency": 3, "recognition_max": 12, "review_max": 16,
    }


def test_stage_helpers_read_persisted_values_over_environment(sync_session_factory, monkeypatch):
    """阶段入口的取数函数以库内覆盖值为准，环境只在未覆盖时兜底。"""
    from app.services.imports import ai_review
    from app.services.zjw import question_llm as pipeline

    monkeypatch.setenv("ZJW_EXTRACT_MAX_CONCURRENCY", "8")
    monkeypatch.setenv("AI_REVIEW_MAX_CONCURRENCY", "9")
    with sync_session_factory() as session:
        session.add(AiConcurrencyConfig(id=1, recognition_concurrency=3, review_concurrency=2))
        session.commit()
    with sync_session_factory() as session:
        assert pipeline._extract_max_concurrency(session) == 3
        assert ai_review._ai_review_max_concurrency(session) == 2
        assert pipeline._extract_max_concurrency() == 8
        assert ai_review._ai_review_max_concurrency() == 9

