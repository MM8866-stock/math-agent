# ruff: noqa: F811  # pytest 夹具需导入本模块命名空间，函数参数同名是夹具注入而非重定义
"""错题本与学情统计：只计已发布记录（发布前须核对完待复核的题），订正标记随重新批改清除。"""

from datetime import date, timedelta
from uuid import UUID

import pytest
from sqlalchemy import func, select

from app.models.learning import MistakeMark
from app.services import learning_vision
from app.tasks import learning_tasks
from tests.conftest import TestSessionLocal
from tests.test_learning_grading import ITEM
from tests.test_learning_portal import (  # noqa: F401 - 共用夹具
    API, WRITE, portal_env, portal_session, sign_in, student_client, student_with_code, upload_work,
)
from tests.test_learning_work_review import _Engine, _teacher

pytestmark = [pytest.mark.db, pytest.mark.usefixtures("clean_business_tables", "portal_session")]
TODAY = date.today()
CORRECT = {**ITEM, "number": "1"}
WRONG = {**ITEM, "number": "2", "answer": "0.4", "score": 0, "status": "incorrect", "diagnosis": "通分出错",
         "advice": "先通分", "error_cause": "calculation", "pitfall_ids": ["hs.pitfalls.sign"]}
BLANK = {**ITEM, "number": "3", "answer": None, "score": 0, "status": "blank", "diagnosis": "未作答", "advice": "补做"}
PARTIAL = {**ITEM, "number": "1", "kind": "subjective", "answer": "在 (0,+∞) 上递增，未证明",
           "reference": "在 (0,+∞) 上递增", "score": 2, "status": "partial", "diagnosis": "单调区间漏端点",
           "advice": "检查端点", "error_cause": "method", "knowledge_ids": ["hs.func.mono"]}


@pytest.fixture(autouse=True)
def sheets(monkeypatch, clean_business_tables, portal_env):
    queue = []

    async def recognize(pages, questions, catalog):
        return queue.pop(0)

    monkeypatch.setattr(learning_tasks, "_session_factory", lambda: (_Engine(), TestSessionLocal))
    monkeypatch.setattr(learning_vision, "analyze_sheet", recognize)
    return queue


async def _graded(client, path, phone, sheets, items, *, publish=True, **work):
    uploaded = await upload_work(phone, page_count=1, **work)
    sheets.append(items)
    await _teacher(client, path, uploaded["id"], "grade")
    assert await learning_tasks._grade(UUID(uploaded["id"])) == "ready"
    if publish:
        assert (await _teacher(client, path, uploaded["id"], "publish")).status_code == 200
    return uploaded["id"]


async def test_summary_and_mistakes_count_only_published_judged_items(client, sheets):
    path, code = await student_with_code(client)
    async with student_client() as phone:
        await sign_in(phone, code)
        recent = await _graded(client, path, phone, sheets, [CORRECT, WRONG, BLANK],
                               work_date=str(TODAY - timedelta(days=5)))
        older = await _graded(client, path, phone, sheets, [PARTIAL], kind="test",
                              work_date=str(TODAY - timedelta(days=60)))
        hidden = await _graded(client, path, phone, sheets, [WRONG], publish=False, work_date=str(TODAY))

        month = (await phone.get(f"{API}/summary")).json()
        assert {key: month[key] for key in ("range", "works", "judged", "correct", "incorrect", "blank", "partial")} == {
            "range": "30d", "works": 1, "judged": 3, "correct": 1, "incorrect": 1, "blank": 1, "partial": 0}
        assert month["causes"] == {"calculation": 1}
        assert month["weak"] == [{"id": "hs.fraction.add", "name": "分数加法", "chapter": {"id": "hs.fraction", "name": "分数"},
                                  "wrong": 2, "total": 3}]
        overall = (await phone.get(f"{API}/summary", params={"range": "all"})).json()
        assert overall["works"] == 2 and overall["causes"] == {"calculation": 1, "method": 1}
        assert [point["id"] for point in overall["weak"]] == ["hs.fraction.add", "hs.func.mono"]
        assert (await client.get(f"{path}/summary", params={"range": "all"})).json() == overall
        assert (await phone.get(f"{API}/summary", params={"range": "7d"})).status_code == 422

        book = (await phone.get(f"{API}/mistakes")).json()
        assert [(item["work_id"], item["number"], item["status"]) for item in book] == [
            (recent, "2", "incorrect"), (recent, "3", "blank"), (older, "1", "partial")]
        wrong = book[0]
        assert wrong["chapters"] == [{"id": "hs.fraction", "name": "分数"}] and wrong["pitfalls"] == ["符号错误"]
        assert wrong["error_cause"] == "calculation" and wrong["corrected"] is False and wrong["photos"] is True

        # 只能标记本人已发布记录里的错题，重复标记幂等。
        target = f"{API}/mistakes/{recent}/{wrong['index']}"
        assert (await phone.put(target, headers=WRITE)).status_code == 204
        assert (await phone.put(target, headers=WRITE)).status_code == 204
        assert (await phone.get(f"{API}/mistakes")).json()[0]["corrected"] is True
        for refused in (f"{API}/mistakes/{recent}/0", f"{API}/mistakes/{recent}/9", f"{API}/mistakes/{hidden}/0"):
            assert (await phone.put(refused, headers=WRITE)).status_code == 404
        assert (await phone.put(target)).status_code == 403

        other_path, other_code = await student_with_code(client)
        async with student_client() as other:
            await sign_in(other, other_code)
            assert (await other.put(target, headers=WRITE)).status_code == 404
            assert (await other.get(f"{API}/mistakes")).json() == []

        # 撤回后不计入；重新批改清除订正标记。
        run = (await client.get(f"{path}/gradings/{recent}")).json()
        await client.delete(f"{path}/gradings/{recent}/publish", params={"version": run["version"]})
        assert (await phone.get(f"{API}/summary", params={"range": "all"})).json()["works"] == 1
        assert (await phone.put(target, headers=WRITE)).status_code == 404
        assert (await _teacher(client, path, recent, "grade")).status_code == 202
        async with TestSessionLocal() as db:
            assert await db.scalar(select(func.count()).select_from(MistakeMark)) == 0
        assert (await phone.delete(f"{API}/mistakes/{older}/0", headers=WRITE)).status_code == 204
