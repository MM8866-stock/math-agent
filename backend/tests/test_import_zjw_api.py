"""模块职责：后端自动化测试（backend/tests/test_import_zjw_api.py）。"""

import asyncio
import uuid

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.api.dependencies import UserRole
from app.database import get_async_session
from app.models import AuditEvent, ImportBatch, ImportBatchDiscoveryStatus, Paper
from app.tasks.discovery_tasks import get_zjw_discovery_dispatcher
from app.utils.security import create_jwt_token
from tests.committed_support import (  # noqa: F401
    committed_case as _committed_case,
    committed_module_baseline,
)
from tests.conftest import TestSessionLocal

pytestmark = pytest.mark.usefixtures("committed_case")


USER_ID = uuid.UUID("00000000-0000-0000-0000-000000000021")
OTHER_USER_ID = uuid.UUID("00000000-0000-0000-0000-000000000022")
ADMIN_ID = uuid.UUID("00000000-0000-0000-0000-000000000023")
DETAIL_URL = "https://zujuan.xkw.com/gzsx/shijuan/950001p1.html"


@pytest.fixture(autouse=True)
def frozen_selection(monkeypatch):
    # These endpoint tests isolate discovery from live model admission.
    # The current default is region-v1, not the historical legacy default.
    #
    # create_zjw_batch 自 d7db5fcb 起显式传入 reuse_strategy（组卷网入口不采样本次 PDF
    # 复用策略）；替身必须声明该关键字参数，否则创建批次会以 TypeError 返回 500。
    from app.services.imports import submission

    async def freeze(
        db,
        mode,
        *,
        version=None,
        review_mode="manual",
        source_edition=None,
        reuse_strategy=True,
    ):
        result = {"pipeline_version": "legacy_markdown"}
        if source_edition:
            result["source_edition"] = source_edition
        return result

    monkeypatch.setattr(submission, "freeze_region_selection", freeze)


def _headers(user_id: uuid.UUID, role: UserRole = UserRole.user) -> dict[str, str]:
    token = create_jwt_token(str(user_id), role.value)
    return {"Authorization": f"Bearer {token}"}


class CommitCheckingDispatcher:
    """记录派发调用并检查派发前批次是否已提交的假调度器。"""
    def __init__(self):
        self.calls: list[uuid.UUID] = []
        self.committed_before_dispatch = False

    async def dispatch(self, batch_id: uuid.UUID) -> str:
        """记录批次 id 并检查此刻批次已落库，返回固定任务名。"""
        async with TestSessionLocal() as session:
            self.committed_before_dispatch = await session.get(ImportBatch, batch_id) is not None
        self.calls.append(batch_id)
        return "fake-discovery-task"


class FailingDispatcher:
    """派发时抛出含 broker 凭据的异常，用于验证错误信息不外泄的假调度器。"""
    async def dispatch(self, batch_id: uuid.UUID) -> str:
        """抛出带 broker 凭据的异常，模拟派发失败。"""
        raise RuntimeError("redis://user:secret@broker/internal")


def _override_dispatcher(dispatcher: CommitCheckingDispatcher) -> None:
    from app.main import app

    app.dependency_overrides[get_zjw_discovery_dispatcher] = lambda: dispatcher


@pytest.mark.asyncio
@pytest.mark.parametrize("role", [UserRole.user, UserRole.admin])
async def test_post_only_commits_pending_batch_then_dispatches_and_returns_202(
    unauthenticated_client,
    db_session,
    role,
):
    """确认创建批次先提交为 pending 再派发，返回 202、轮询地址，并规范化入参。"""
    dispatcher = CommitCheckingDispatcher()
    _override_dispatcher(dispatcher)
    actor = ADMIN_ID if role is UserRole.admin else USER_ID
    raw_urls = f"  {DETAIL_URL}#top  \nhttps://zujuan.xkw.com/gzsx/shijuan/"
    raw_subject = "  math  "

    response = await unauthenticated_client.post(
        "/api/v1/imports/zjw-batches",
        headers=_headers(actor, role),
        json={"urls": raw_urls, "subject": raw_subject},
    )

    assert response.status_code == 202
    payload = response.json()
    assert payload["status"] == "pending"
    assert payload["scanned_pages"] == 0
    assert payload["discovered"] == 0
    assert payload["dispatch_pending"] is False
    assert payload["polling_url"] == f"/api/v1/imports/batches/{payload['batch_id']}"
    assert dispatcher.committed_before_dispatch is True
    assert dispatcher.calls == [uuid.UUID(payload["batch_id"])]

    batch = await db_session.get(ImportBatch, payload["batch_id"])
    assert batch is not None
    # 未显式选择版本时，组卷网批次默认冻结 annotated 版本；未选课程范围时
    # 一并写入显式关闭的元数据分析快照（见 submission.create_zjw_batch 的 **selection）。
    assert batch.input_payload == {
        "urls": raw_urls,
        "subject": raw_subject,
        "auto_paginate": True,
        "limits": {"max_pages": None, "max_new_papers": None},
        "source_request_policy": {"min_seconds": 10, "max_seconds": 20},
        "pipeline_version": "legacy_markdown",
        "source_edition": "annotated",
        "metadata_analysis": {
            "schema": "import-metadata-analysis-v1",
            "enabled": False,
            "course_scope": None,
            "model_config": {},
        },
    }
    assert (
        await db_session.scalar(
            select(Paper).where(Paper.source_external_id == "950001")
        )
        is None
    )


@pytest.mark.asyncio
async def test_english_batch_retains_grade_and_rejects_math_scope(unauthenticated_client, db_session):
    dispatcher = CommitCheckingDispatcher()
    _override_dispatcher(dispatcher)
    route = "/api/v1/imports/zjw-batches"
    body = {
        "subject": "english", "grade": "高二", "review_mode": "automatic",
        "urls": ["https://zujuan.xkw.com/gzyy/shijuan/123p1.html",
                 "https://zujuan.xkw.com/gzyy/shijuan/bk/t12a310000"],
    }
    for change in ({"grade": None}, {"grade": "初二"}, {"metadata_course_scope": "hs_required"}):
        rejected = await unauthenticated_client.post(route, headers=_headers(USER_ID), json=body | change)
        assert rejected.status_code == 422, rejected.text
    assert not dispatcher.calls
    response = await unauthenticated_client.post(route, headers=_headers(USER_ID), json=body)
    assert response.status_code == 202, response.text
    batch = await db_session.get(ImportBatch, response.json()["batch_id"])
    assert batch.input_payload["subject"] == "english"
    assert batch.input_payload["grade"] == "高二"
    assert not batch.input_payload["metadata_analysis"]["enabled"]
    assert dispatcher.calls == [batch.id]


@pytest.mark.asyncio
async def test_source_edition_is_frozen_in_zjw_batch(unauthenticated_client, db_session):
    """确认 source_edition 被冻结进批次 input_payload。"""
    _override_dispatcher(CommitCheckingDispatcher())
    response = await unauthenticated_client.post(
        "/api/v1/imports/zjw-batches",
        headers=_headers(USER_ID),
        json={"urls": [DETAIL_URL], "source_edition": "student"},
    )
    assert response.status_code == 202
    batch = await db_session.get(ImportBatch, response.json()["batch_id"])
    assert batch.input_payload["source_edition"] == "student"


@pytest.mark.asyncio
async def test_explicit_collection_policy_is_persisted_and_audited(
    unauthenticated_client,
    db_session,
):
    """确认显式采集限额与请求间隔策略被写入批次载荷并留审计。"""
    dispatcher = CommitCheckingDispatcher()
    _override_dispatcher(dispatcher)

    response = await unauthenticated_client.post(
        "/api/v1/imports/zjw-batches",
        headers=_headers(USER_ID),
        json={
            "urls": [DETAIL_URL],
            "max_pages": 5,
            "max_new_papers": 7,
            "request_interval_min_seconds": 12,
            "request_interval_max_seconds": 18,
        },
    )

    assert response.status_code == 202
    payload = response.json()
    batch = await db_session.get(ImportBatch, payload["batch_id"])
    assert batch.input_payload["limits"] == {"max_pages": 5, "max_new_papers": 7}
    assert batch.input_payload["source_request_policy"] == {
        "min_seconds": 12,
        "max_seconds": 18,
    }
    audit = await db_session.scalar(
        select(AuditEvent).where(
            AuditEvent.entity_id == batch.id,
            AuditEvent.action == "import.zjw_batch_created",
        )
    )
    assert audit is not None
    assert audit.evidence["limits"] == {"max_pages": 5, "max_new_papers": 7}
    assert audit.evidence["source_request_policy"] == {
        "min_seconds": 12,
        "max_seconds": 18,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "overrides",
    [
        {"request_interval_min_seconds": 9},
        {"request_interval_max_seconds": 21},
        {"request_interval_min_seconds": 18, "request_interval_max_seconds": 12},
        {"max_pages": 0},
        {"unknown_field": 1},
    ],
)
async def test_invalid_policy_rejected_without_creating_batch(
    unauthenticated_client,
    db_session,
    overrides,
):
    """确认越界、区间颠倒或含未知字段的采集策略请求被拒且不创建批次。"""
    dispatcher = CommitCheckingDispatcher()
    _override_dispatcher(dispatcher)
    before = len((await db_session.scalars(select(ImportBatch))).all())

    response = await unauthenticated_client.post(
        "/api/v1/imports/zjw-batches",
        headers=_headers(USER_ID),
        json={"urls": [DETAIL_URL], **overrides},
    )
    await db_session.rollback()
    after = len((await db_session.scalars(select(ImportBatch))).all())

    assert response.status_code == 422
    assert after == before
    assert dispatcher.calls == []


@pytest.mark.asyncio
async def test_dispatch_failure_keeps_pending_outbox_and_returns_202_without_broker_leak(
    unauthenticated_client,
    db_session,
):
    """确认派发失败时批次保持 pending、返回 202，且响应与审计不泄露 broker 凭据。"""
    from app.main import app

    app.dependency_overrides[get_zjw_discovery_dispatcher] = lambda: FailingDispatcher()
    response = await unauthenticated_client.post(
        "/api/v1/imports/zjw-batches",
        headers=_headers(USER_ID),
        json={"urls": [DETAIL_URL]},
    )

    assert response.status_code == 202
    payload = response.json()
    assert payload["status"] == "pending"
    assert payload["dispatch_pending"] is True
    assert "redis" not in response.text.lower()
    batch_id = uuid.UUID(payload["batch_id"])
    batch = await db_session.get(ImportBatch, batch_id)
    assert batch.discovery_status is ImportBatchDiscoveryStatus.pending
    audit = await db_session.scalar(
        select(AuditEvent).where(
            AuditEvent.entity_id == batch_id,
            AuditEvent.action == "import.zjw_dispatch_failed",
        )
    )
    assert audit is not None
    assert "redis" not in str(audit.evidence).lower()


@pytest.mark.asyncio
async def test_sensitive_query_rejects_entire_request_without_persisting_raw_input(
    unauthenticated_client,
    db_session,
):
    """确认 URL 含敏感查询参数时整单拒绝，不落库且回显不含敏感值。"""
    before = len((await db_session.scalars(select(ImportBatch))).all())
    response = await unauthenticated_client.post(
        "/api/v1/imports/zjw-batches",
        headers=_headers(USER_ID),
        json={"urls": [f"{DETAIL_URL}?refresh_token=secret"]},
    )
    after = len((await db_session.scalars(select(ImportBatch))).all())
    assert response.status_code == 400
    assert after == before
    assert "secret" not in response.text


@pytest.mark.asyncio
async def test_paused_cancel_immediately_sets_terminal_state_timestamp_and_audit(
    unauthenticated_client,
    db_session,
):
    """确认取消暂停中的批次立即置终结状态并刷新时间戳与审计，重复取消幂等。"""
    batch = ImportBatch(
        created_by=USER_ID,
        source="zjw",
        input_payload={
            "urls": [DETAIL_URL],
            "subject": "math",
            "auto_paginate": True,
        },
        discovery_status=ImportBatchDiscoveryStatus.paused,
    )
    db_session.add(batch)
    await db_session.commit()
    batch_id = batch.id
    original_updated_at = batch.updated_at

    owner = await unauthenticated_client.post(
        f"/api/v1/imports/batches/{batch_id}/cancel-discovery",
        headers=_headers(USER_ID),
    )
    repeated = await unauthenticated_client.post(
        f"/api/v1/imports/batches/{batch_id}/cancel-discovery",
        headers=_headers(ADMIN_ID, UserRole.admin),
    )
    assert owner.status_code == 200
    assert owner.json()["status"] == "cancelled"
    assert owner.json()["cancel_requested"] is True
    assert repeated.status_code == 409

    visible = await unauthenticated_client.get(
        f"/api/v1/imports/batches/{batch_id}",
        headers=_headers(USER_ID),
    )
    assert visible.status_code == 200
    assert visible.json()["status"] == "cancelled"

    stored = await db_session.get(ImportBatch, batch_id)
    assert stored is not None
    assert stored.discovery_status is ImportBatchDiscoveryStatus.cancelled
    assert stored.discovery_run_token is None
    assert stored.discovery_lease_expires_at is None
    assert stored.cancel_requested is True
    assert stored.updated_at >= original_updated_at
    assert stored.error_summary["reason"] == "cancel_requested"
    audit = await db_session.scalar(
        select(AuditEvent).where(
            AuditEvent.entity_id == batch_id,
            AuditEvent.action == "import.zjw_discovery_cancelled",
        )
    )
    assert audit is not None
    assert audit.actor_user_id == USER_ID
    assert audit.reason == "cancel_requested"


@pytest.mark.asyncio
async def test_other_user_cannot_read_or_cancel_batch(
    unauthenticated_client,
    db_session,
):
    """确认非所有者读取批次返回 404、取消请求被拒。"""
    batch = ImportBatch(
        created_by=USER_ID,
        source="zjw",
        input_payload={
            "urls": [DETAIL_URL],
            "subject": "math",
            "auto_paginate": True,
        },
        discovery_status=ImportBatchDiscoveryStatus.running,
    )
    db_session.add(batch)
    await db_session.commit()
    batch_id = batch.id

    hidden = await unauthenticated_client.get(
        f"/api/v1/imports/batches/{batch_id}", headers=_headers(OTHER_USER_ID)
    )
    denied = await unauthenticated_client.post(
        f"/api/v1/imports/batches/{batch_id}/cancel-discovery",
        headers=_headers(OTHER_USER_ID),
    )

    assert hidden.status_code == 404
    assert denied.status_code == 403


@pytest.mark.asyncio
async def test_concurrent_cancel_requests_are_idempotent_for_running_batch(setup_database):
    """确认并发取消运行中的批次请求幂等，不重复写入终结状态。"""
    from app.main import app

    async with TestSessionLocal() as session:
        batch = ImportBatch(
            created_by=USER_ID,
            source="zjw",
            input_payload={
                "urls": [DETAIL_URL],
                "subject": "math",
                "auto_paginate": True,
            },
            discovery_status=ImportBatchDiscoveryStatus.running,
        )
        session.add(batch)
        await session.commit()
        batch_id = batch.id

    async def independent_session():
        async with TestSessionLocal() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    app.dependency_overrides[get_async_session] = independent_session
    transport = ASGITransport(app=app)
    try:
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            responses = await asyncio.gather(
                client.post(
                    f"/api/v1/imports/batches/{batch_id}/cancel-discovery",
                    headers=_headers(USER_ID),
                ),
                client.post(
                    f"/api/v1/imports/batches/{batch_id}/cancel-discovery",
                    headers=_headers(USER_ID),
                ),
            )
    finally:
        app.dependency_overrides.clear()

    assert [response.status_code for response in responses] == [200, 200]
    async with TestSessionLocal() as session:
        stored = await session.get(ImportBatch, batch_id)
    assert stored is not None
    assert stored.cancel_requested is True
    assert stored.discovery_status is ImportBatchDiscoveryStatus.running
