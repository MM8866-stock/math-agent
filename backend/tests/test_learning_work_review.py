# ruff: noqa: F811  # pytest 夹具需导入本模块命名空间，函数参数同名是夹具注入而非重定义
"""学生上传的老师把关流程：触发批改、串行排队、发布与撤回、退回、删除和对账。"""

import os
import time
from datetime import datetime, timedelta, timezone
from uuid import UUID

import pytest
from sqlalchemy import select, update

from app.models.learning import LearningGrading
from app.services import learning_sheet_store, learning_vision
from app.tasks import learning_tasks
from app.utils.errors import BusinessError, ErrorCode
from tests.conftest import TestSessionLocal
from tests.test_learning_grading import ITEM
from tests.test_learning_portal import (  # noqa: F401 - 共用夹具
    API, WRITE, portal_env, portal_session, sign_in, student_client, student_with_code, upload_work,
)

pytestmark = [pytest.mark.db, pytest.mark.usefixtures("clean_business_tables", "portal_session")]


class _Engine:
    async def dispose(self) -> None:
        return None


@pytest.fixture(autouse=True)
def worker_sessions(monkeypatch, clean_business_tables, portal_env):
    monkeypatch.setattr(learning_tasks, "_session_factory", lambda: (_Engine(), TestSessionLocal))
    return portal_env


async def _status(run_id: str) -> LearningGrading:
    async with TestSessionLocal() as db:
        return await db.get(LearningGrading, UUID(run_id))


async def _teacher(client, path: str, run_id: str, action: str, **body):
    run = (await client.get(f"{path}/gradings/{run_id}")).json()
    return await client.post(f"{path}/gradings/{run_id}/{action}", json={"version": run["version"], **body})


async def test_teacher_grades_in_order_then_publishes(client, portal_env):
    path, code = await student_with_code(client)
    async with student_client() as phone:
        await sign_in(phone, code)
        first, second = await upload_work(phone), await upload_work(phone, kind="test", page_count=1)
        for work in (first, second):
            queued = await _teacher(client, path, work["id"], "grade")
            assert queued.status_code == 202 and queued.json()["status"] == "queued"
        assert portal_env["dispatch"] == [UUID(first["id"]), UUID(second["id"])]
        assert (await client.get("/api/v1/learning/pending-works")).json() == []

        # 同一学生串行：第一份批改中时第二份领取失败并保持排队。
        claimed = await learning_tasks._claim(TestSessionLocal, UUID(first["id"]))
        assert claimed.status == "processing" and claimed.started_at is not None
        assert await learning_tasks._grade(UUID(second["id"])) == "skipped"
        assert (await _status(second["id"])).status == "queued"
        async with TestSessionLocal.begin() as db:
            await db.execute(update(LearningGrading).where(LearningGrading.id == UUID(first["id"]))
                             .values(status="queued", started_at=None))

        portal_env["dispatch"].clear()
        assert await learning_tasks._grade(UUID(first["id"])) == "ready", (await _status(first["id"])).error
        assert portal_env["recognize"] == [2]
        assert portal_env["dispatch"] == [UUID(second["id"])]
        assert await learning_tasks._grade(UUID(first["id"])) == "skipped"
        assert await learning_tasks._grade(UUID(second["id"])) == "ready"

        # 未发布前学生只看到等待；发布后看到结果，老师改分后带“老师已修改”。
        assert (await phone.get(f"{API}/works/{first['id']}")).json()["status"] == "waiting"
        published = await _teacher(client, path, first["id"], "publish")
        assert published.status_code == 200 and published.json()["published_at"]
        detail = (await phone.get(f"{API}/works/{first['id']}")).json()
        assert detail["status"] == "done" and detail["items"][0]["teacher_edited"] is False
        run = (await client.get(f"{path}/gradings/{first['id']}")).json()
        edit = {"index": 0, "answer": "0.5", "full_score": 4, "manual_score": 3, "note": "步骤略",
                "error_cause": "incomplete"}
        revised = await client.patch(f"{path}/gradings/{first['id']}", json={"version": run["version"], "edits": [edit]})
        assert revised.status_code == 200
        item, = (await phone.get(f"{API}/works/{first['id']}")).json()["items"]
        assert (item["teacher_edited"], item["score"], item["error_cause"]) == (True, 3, "incomplete")
        assert item["knowledge"] == ["分数加法"]
        stored = await _status(first["id"])
        assert stored.taxonomy_version_id is not None

        # 已发布不能重新批改；撤回后学生端回到等待，可再次批改。
        assert (await _teacher(client, path, first["id"], "grade")).status_code == 400
        run = (await client.get(f"{path}/gradings/{first['id']}")).json()
        withdrawn = await client.delete(f"{path}/gradings/{first['id']}/publish", params={"version": run["version"]})
        assert withdrawn.status_code == 200 and withdrawn.json()["published_at"] is None
        assert (await phone.get(f"{API}/works/{first['id']}")).json()["items"] == []
        assert (await _teacher(client, path, first["id"], "grade")).status_code == 202

        pages = await client.get(f"{path}/gradings/{second['id']}/pages")
        assert len(pages.json()) == 1 and pages.json()[0].startswith("data:image/jpeg;base64,")
        assert (await phone.delete(f"{API}/works/{second['id']}", headers=WRITE)).status_code == 400


async def test_failure_retry_return_and_teacher_delete(client, portal_env, monkeypatch, tmp_path):
    path, code = await student_with_code(client)
    calls = []

    async def unavailable(pages, questions, catalog):
        calls.append(len(pages))
        if len(calls) == 1:
            raise BusinessError(ErrorCode.RECOGNITION_MODEL_UNAVAILABLE, "no model")
        return [{**ITEM, "status": "uncertain", "score": None}]

    monkeypatch.setattr(learning_vision, "analyze_sheet", unavailable)
    async with student_client() as phone:
        await sign_in(phone, code)
        work = await upload_work(phone)
        await _teacher(client, path, work["id"], "grade")
        assert await learning_tasks._grade(UUID(work["id"])) == "failed"
        failed = (await client.get(f"{path}/gradings/{work['id']}")).json()
        assert failed["status"] == "failed" and "主视觉模型不可用" in failed["error"]
        assert (await phone.get(f"{API}/works/{work['id']}")).json()["status"] == "waiting"

        # 老师决定重试次数；待复核的题必须先核对才能发布。
        await _teacher(client, path, work["id"], "grade")
        assert await learning_tasks._grade(UUID(work["id"])) == "ready"
        refused = await _teacher(client, path, work["id"], "publish")
        assert refused.status_code == 400 and "人工复核" in refused.json()["error"]["message"]

        returned = await _teacher(client, path, work["id"], "return", note="第 2 页拍糊了，请重拍")
        assert returned.json()["status"] == "returned" and returned.json()["items"] == []
        shown = (await phone.get(f"{API}/works/{work['id']}")).json()
        assert (shown["status"], shown["return_note"]) == ("returned", "第 2 页拍糊了，请重拍")
        assert (await _teacher(client, path, work["id"], "grade")).status_code == 400

        other = await upload_work(phone)
        learning_sheet_store.page_path(UUID(path.rsplit("/", 1)[1]), UUID(other["id"]), 2).unlink()
        missing = await _teacher(client, path, other["id"], "grade")
        assert missing.status_code == 400 and "第 2 张" in missing.json()["error"]["message"]
        run = (await client.get(f"{path}/gradings/{other['id']}")).json()
        assert (await client.delete(f"{path}/gradings/{other['id']}", params={"version": run["version"]})).status_code == 204
        assert not learning_sheet_store.run_dir(UUID(path.rsplit("/", 1)[1]), UUID(other["id"])).exists()
    assert calls == [2, 2]

    student = (await client.get(path)).json()["student"]
    assert (await client.delete(path, params={"version": student["version"]})).status_code == 204
    assert not (tmp_path / "learning_sheets" / path.rsplit("/", 1)[1]).exists()


async def test_reconcile_expires_dispatches_and_cleans(client, portal_env, tmp_path):
    path, code = await student_with_code(client)
    student_id = UUID(path.rsplit("/", 1)[1])
    async with student_client() as phone:
        await sign_in(phone, code)
        stuck, waiting = await upload_work(phone), await upload_work(phone)
        draft = (await phone.post(f"{API}/works", json={
            "request_id": "6b8f2b8e-5d0e-4a7a-9d76-4b8c1f3c2a10", "kind": "homework",
            "work_date": "2026-12-22", "page_count": 1}, headers=WRITE)).json()
    for work in (stuck, waiting):
        await _teacher(client, path, work["id"], "grade")
    await learning_tasks._claim(TestSessionLocal, UUID(stuck["id"]))
    old = datetime.now(timezone.utc) - timedelta(days=2)
    async with TestSessionLocal.begin() as db:
        await db.execute(update(LearningGrading).where(LearningGrading.id == UUID(stuck["id"])).values(started_at=old))
        await db.execute(update(LearningGrading).where(LearningGrading.id == UUID(draft["id"])).values(created_at=old))
    orphan = learning_sheet_store.run_dir(student_id, UUID("00000000-0000-4000-8000-000000000001"))
    orphan.mkdir(parents=True)
    os.utime(orphan, (time.time() - 7200, time.time() - 7200))
    learning_sheet_store.write_page(student_id, UUID(draft["id"]), 1, b"x")

    portal_env["dispatch"].clear()
    result = await learning_tasks._reconcile()
    assert result == {"expired": 1, "drafts": 1, "dispatched": 1, "orphans": 1}
    expired = await _status(stuck["id"])
    assert expired.status == "failed" and "照片已保留" in expired.error
    assert portal_env["dispatch"] == [UUID(waiting["id"])]
    assert not orphan.exists() and not learning_sheet_store.run_dir(student_id, UUID(draft["id"])).exists()
    async with TestSessionLocal() as db:
        assert await db.scalar(select(LearningGrading.id).where(LearningGrading.id == UUID(draft["id"]))) is None
    # 老师重新触发超时记录，排队等待不计入超时。
    assert (await _teacher(client, path, stuck["id"], "grade")).status_code == 202
