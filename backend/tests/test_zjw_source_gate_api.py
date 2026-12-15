"""组卷网全局采集闸门的 HTTP 契约：权限、版本冲突、等待期限与旧标记兼容。"""

from __future__ import annotations

import asyncio

import httpx
import pytest

from app.config import settings
from app.main import app
from app.services.zjw import source_gate
from app.utils.security import create_jwt_token

BASE = "/api/v1/imports/zjw-source-gate"
ADMIN_ID = "00000000-0000-0000-0000-0000000000a1"
USER_ID = "00000000-0000-0000-0000-0000000000a2"
SNAPSHOT_KEYS = {"paused", "reason", "retry_after_seconds", "revision"}


@pytest.fixture(autouse=True)
def gate_auth(monkeypatch):
    """不依赖测试鉴权旁路或真实账号：本地签发令牌，关闭旁路。"""
    monkeypatch.setenv("AUTH_BYPASS_FOR_TEST", "0")
    monkeypatch.setattr(settings, "AUTH_BYPASS_FOR_TEST", "0")
    monkeypatch.setattr(settings, "JWT_SECRET", "zjw-source-gate-test-signing-key-" * 3)


def _bearer(user_id: str, role: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_jwt_token(user_id, role)}"}


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


def _admin() -> dict[str, str]:
    return _bearer(ADMIN_ID, "admin")


def _user() -> dict[str, str]:
    return _bearer(USER_ID, "user")


def _assert_snapshot(body: dict, *, paused: bool, reason: str | None, retry_after_seconds: int) -> None:
    assert set(body) == SNAPSHOT_KEYS
    assert body["paused"] is paused
    assert body["reason"] == reason
    assert body["retry_after_seconds"] == retry_after_seconds
    assert isinstance(body["revision"], str) and body["revision"]


@pytest.mark.asyncio
async def test_gate_snapshot_is_readable_for_logged_in_users_and_read_only_for_regular_users():
    async with _client() as client:
        assert (await client.get(BASE)).status_code == 401
        assert (await client.post(f"{BASE}/pause", json={"revision": "unused"})).status_code == 401

        user_read = await client.get(BASE, headers=_user())
        admin_read = await client.get(BASE, headers=_admin())
        assert user_read.status_code == admin_read.status_code == 200
        assert user_read.headers["cache-control"] == "no-store"
        initial = user_read.json()
        _assert_snapshot(initial, paused=False, reason=None, retry_after_seconds=0)
        assert admin_read.json() == initial

        for action in ("pause", "resume"):
            denied = await client.post(
                f"{BASE}/{action}", json={"revision": initial["revision"]}, headers=_user(),
            )
            assert denied.status_code == 403
            assert denied.json()["error"]["code"] == "PERMISSION_DENIED"

        after = await client.get(BASE, headers=_user())
        assert after.json() == initial


@pytest.mark.asyncio
async def test_manual_pause_and_resume_require_the_current_opaque_revision():
    async with _client() as client:
        initial = (await client.get(BASE, headers=_admin())).json()
        paused = await client.post(
            f"{BASE}/pause", json={"revision": initial["revision"]}, headers=_admin(),
        )
        assert paused.status_code == 200
        paused_body = paused.json()
        _assert_snapshot(paused_body, paused=True, reason="manual", retry_after_seconds=0)
        assert paused_body["revision"] != initial["revision"]

        # 普通登录用户能看到状态，但仍不能写。
        assert (await client.get(BASE, headers=_user())).json() == paused_body
        denied = await client.post(
            f"{BASE}/resume", json={"revision": paused_body["revision"]}, headers=_user(),
        )
        assert denied.status_code == 403

        # 旧版本（暂停前）不能用于暂停或恢复。
        for action in ("pause", "resume"):
            stale = await client.post(
                f"{BASE}/{action}", json={"revision": initial["revision"]}, headers=_admin(),
            )
            assert stale.status_code == 409
            assert stale.json()["error"]["code"] == "VERSION_CONFLICT"
            assert "已变化" in stale.json()["error"]["message"]

        # 用当前版本重复暂停是幂等的：不改 revision。
        repeated = await client.post(
            f"{BASE}/pause", json={"revision": paused_body["revision"]}, headers=_admin(),
        )
        assert repeated.status_code == 200
        assert repeated.json() == paused_body

        resumed = await client.post(
            f"{BASE}/resume", json={"revision": paused_body["revision"]}, headers=_admin(),
        )
        assert resumed.status_code == 200
        resumed_body = resumed.json()
        _assert_snapshot(resumed_body, paused=False, reason=None, retry_after_seconds=0)
        assert resumed_body["revision"] not in {initial["revision"], paused_body["revision"]}

        stale_after_resume = await client.post(
            f"{BASE}/resume", json={"revision": paused_body["revision"]}, headers=_admin(),
        )
        assert stale_after_resume.status_code == 409
        assert (await client.get(BASE, headers=_user())).json() == resumed_body


@pytest.mark.asyncio
async def test_restricted_wait_blocks_resume_until_deadline_and_never_auto_resumes(monkeypatch):
    now = [10_000.0]
    monkeypatch.setattr(source_gate, "_now", lambda: now[0])
    source_gate.pause("120")

    async with _client() as client:
        first = (await client.get(BASE, headers=_admin())).json()
        _assert_snapshot(first, paused=True, reason="restricted", retry_after_seconds=120)
        revision = first["revision"]

        early = await client.post(f"{BASE}/resume", json={"revision": revision}, headers=_admin())
        assert early.status_code == 409
        assert early.json()["error"]["code"] == "VERSION_CONFLICT"
        assert "等待时间" in early.json()["error"]["message"]

        # 受限状态下再点暂停不会把原因降级成人工暂停，也不会改变快照。
        still_restricted = await client.post(
            f"{BASE}/pause", json={"revision": revision}, headers=_admin(),
        )
        assert still_restricted.status_code == 200
        assert still_restricted.json() == first

        now[0] += 60
        midway = (await client.get(BASE, headers=_admin())).json()
        _assert_snapshot(midway, paused=True, reason="restricted", retry_after_seconds=60)
        assert midway["revision"] == revision

        now[0] += 60
        elapsed = (await client.get(BASE, headers=_admin())).json()
        _assert_snapshot(elapsed, paused=True, reason="restricted", retry_after_seconds=0)
        assert elapsed["revision"] == revision
        assert source_gate.paused() is True

        resumed = await client.post(
            f"{BASE}/resume", json={"revision": elapsed["revision"]}, headers=_admin(),
        )
        assert resumed.status_code == 200
        resumed_body = resumed.json()
        _assert_snapshot(resumed_body, paused=False, reason=None, retry_after_seconds=0)
        assert resumed_body["revision"] != revision
        assert source_gate.paused() is False

        again = await client.post(f"{BASE}/resume", json={"revision": revision}, headers=_admin())
        assert again.status_code == 409


@pytest.mark.asyncio
async def test_legacy_paused_timestamp_without_revision_is_honored(monkeypatch):
    now = [20_000.0]
    monkeypatch.setattr(source_gate, "_now", lambda: now[0])
    root = source_gate._root()
    root.mkdir(parents=True, exist_ok=True)
    (root / "paused").write_text(str(now[0] + 45), encoding="ascii")

    async with _client() as client:
        first = (await client.get(BASE, headers=_admin())).json()
        _assert_snapshot(first, paused=True, reason="restricted", retry_after_seconds=45)
        assert (await client.get(BASE, headers=_admin())).json() == first

        early = await client.post(
            f"{BASE}/resume", json={"revision": first["revision"]}, headers=_admin(),
        )
        assert early.status_code == 409

        now[0] += 45
        elapsed = (await client.get(BASE, headers=_admin())).json()
        _assert_snapshot(elapsed, paused=True, reason="restricted", retry_after_seconds=0)
        assert elapsed["revision"] == first["revision"]

        resumed = await client.post(
            f"{BASE}/resume", json={"revision": elapsed["revision"]}, headers=_admin(),
        )
        assert resumed.status_code == 200
        _assert_snapshot(resumed.json(), paused=False, reason=None, retry_after_seconds=0)
        assert not (root / "paused").exists()


@pytest.mark.asyncio
async def test_legacy_manual_marker_without_revision_can_be_read_and_resumed():
    root = source_gate._root()
    root.mkdir(parents=True, exist_ok=True)
    (root / "manual").write_text("legacy-manual-token", encoding="ascii")

    async with _client() as client:
        first = (await client.get(BASE, headers=_user())).json()
        _assert_snapshot(first, paused=True, reason="manual", retry_after_seconds=0)
        assert (await client.get(BASE, headers=_admin())).json() == first

        resumed = await client.post(
            f"{BASE}/resume", json={"revision": first["revision"]}, headers=_admin(),
        )
        assert resumed.status_code == 200
        _assert_snapshot(resumed.json(), paused=False, reason=None, retry_after_seconds=0)
        assert not (root / "manual").exists()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "payload",
    [
        None,
        {},
        {"revision": ""},
        {"revision": "x" * 129},
        {"revision": 7},
        {"revision": "ok", "extra": "field"},
    ],
)
async def test_invalid_revision_payloads_are_rejected_without_changing_state(payload):
    async with _client() as client:
        before = (await client.get(BASE, headers=_admin())).json()
        for action in ("pause", "resume"):
            options = {} if payload is None else {"json": payload}
            response = await client.post(f"{BASE}/{action}", headers=_admin(), **options)
            assert response.status_code == 422
        assert (await client.get(BASE, headers=_admin())).json() == before


@pytest.mark.asyncio
async def test_gate_storage_errors_are_reported_as_internal_errors(monkeypatch):
    def unavailable():
        raise OSError("storage unavailable")

    monkeypatch.setattr(source_gate, "status", unavailable)
    async with _client() as client:
        response = await client.get(BASE, headers=_admin())
    assert response.status_code == 500
    error = response.json()["error"]
    assert error["code"] == "INTERNAL_ERROR"
    assert error["message"] == "无法访问组卷网采集状态，请联系管理员"


@pytest.mark.asyncio
async def test_invalid_legacy_paused_timestamp_is_reported_as_internal_error():
    root = source_gate._root()
    root.mkdir(parents=True, exist_ok=True)
    (root / "paused").write_text("not-a-timestamp", encoding="ascii")
    async with _client() as client:
        response = await client.get(BASE, headers=_admin())
    assert response.status_code == 500
    assert response.json()["error"]["code"] == "INTERNAL_ERROR"


@pytest.mark.asyncio
async def test_concurrent_pause_with_same_revision_has_one_winner():
    async with _client() as client:
        initial = (await client.get(BASE, headers=_admin())).json()
        responses = await asyncio.gather(*[
            client.post(f"{BASE}/pause", json={"revision": initial["revision"]}, headers=_admin())
            for _ in range(2)
        ])
        assert sorted(response.status_code for response in responses) == [200, 409]
        winner = next(response for response in responses if response.status_code == 200).json()
        _assert_snapshot(winner, paused=True, reason="manual", retry_after_seconds=0)
        assert winner["revision"] != initial["revision"]
        conflict = next(response for response in responses if response.status_code == 409).json()
        assert conflict["error"]["code"] == "VERSION_CONFLICT"
        assert (await client.get(BASE, headers=_admin())).json() == winner
