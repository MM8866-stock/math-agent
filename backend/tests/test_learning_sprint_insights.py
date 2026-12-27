# ruff: noqa: F811  # pytest 夹具需导入本模块命名空间，函数参数同名是夹具注入而非重定义
"""高三冲刺一对一学情分析：全口径合并、动态四象限、失分双拆、易错点聚合、上海题位、三态消错与考前备忘。"""

from datetime import date, datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest

from app.models.learning import LearningExam, LearningGrading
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


@pytest.fixture(autouse=True)
def sheets(monkeypatch, clean_business_tables, portal_env):
    queue = []

    async def recognize(pages, questions, catalog):
        return queue.pop(0)

    monkeypatch.setattr(learning_tasks, "_session_factory", lambda: (_Engine(), TestSessionLocal))
    monkeypatch.setattr(learning_vision, "analyze_sheet", recognize)
    return queue


async def _seed_exam_grading(student_id: UUID, *, name: str, exam_date: date, items: list[dict], taxonomy_id=None):
    async with TestSessionLocal() as db:
        exam = LearningExam(
            student_id=student_id,
            name=name,
            exam_date=exam_date,
            category="模考",
            scores=[{"subject": "数学", "score": 115.0, "full_score": 150.0}],
        )
        db.add(exam)
        await db.flush()
        grading = LearningGrading(
            student_id=student_id,
            exam_id=exam.id,
            request_id=uuid4(),
            request_hash="a" * 64,
            status="confirmed",
            page_count=4,
            items=items,
            started_at=datetime.now(timezone.utc),
            taxonomy_version_id=taxonomy_id,
        )
        db.add(grading)
        await db.commit()
        return grading.id, exam.id


def _grade_item(
    number: str,
    *,
    status: str = "correct",
    score: float = 5.0,
    full_score: float = 5.0,
    error_cause: str | None = None,
    knowledge_ids: list[str] | None = None,
    knowledge: list[str] | None = None,
    pitfall_ids: list[str] | None = None,
    pitfalls: list[str] | None = None,
    stem: str = "已知集合 A，求值。",
    kind: str = "fill_blank",
):
    return {
        **ITEM,
        "key": None,
        "number": number,
        "stem": stem,
        "kind": kind,
        "answer": None if status == "blank" else "1",
        "reference": "2",
        "reference_source": "model",
        "knowledge_source": "model" if (knowledge or knowledge_ids) else "none",
        "score": score,
        "full_score": full_score,
        "status": status,
        "error_cause": error_cause if status in ("incorrect", "partial") else None,
        "knowledge_ids": knowledge_ids if knowledge_ids is not None else [],
        "knowledge": knowledge if knowledge is not None else (["分数加法"] if knowledge_ids else []),
        "pitfall_ids": pitfall_ids if pitfall_ids is not None else [],
        "pitfalls": pitfalls if pitfalls is not None else [],
        "source": "model",
        "diagnosis": "核对步骤",
        "advice": "复做一遍",
    }


async def test_sprint_insights_merges_sources_and_classifies_topics(client, sheets):
    path, code = await student_with_code(client)
    student_id = UUID(path.rsplit("/", 1)[-1])
    async with student_client() as phone:
        await sign_in(phone, code)
        # 1) 早于 14 天的已发布作业：hs.fraction.add 错、hs.func.mono 错、hs.geo.line 对
        old_work = await upload_work(phone, page_count=1, work_date=str(TODAY - timedelta(days=20)))
        sheets.append([
            {**ITEM, "number": "1", "answer": "0.4", "score": 0, "status": "incorrect", "error_cause": "calculation",
             "knowledge_ids": ["hs.fraction.add"], "pitfall_ids": ["hs.pitfalls.sign"]},
            {**ITEM, "number": "2", "answer": "0.3", "score": 0, "status": "incorrect", "error_cause": "method",
             "knowledge_ids": ["hs.func.mono"]},
            {**ITEM, "number": "3", "score": 4, "status": "correct", "knowledge_ids": ["hs.fraction.add"]},
        ])
        await _teacher(client, path, old_work["id"], "grade")
        assert await learning_tasks._grade(UUID(old_work["id"])) == "ready"
        run = (await client.get(f"{path}/gradings/{old_work['id']}")).json()
        tax_id = UUID(run["taxonomy_version_id"]) if run.get("taxonomy_version_id") else None
        assert (await _teacher(client, path, old_work["id"], "publish")).status_code == 200

        # 2) 近 14 天已发布的作业（同时也是已确认考试，只应计 1 次）：
        # hs.fraction.add 再错 -> stubborn；hs.func.mono 全对 -> improving
        both_work = await upload_work(phone, page_count=1, work_date=str(TODAY - timedelta(days=3)))
        sheets.append([
            {**ITEM, "number": "1", "answer": "0.4", "score": 0, "status": "incorrect", "error_cause": "reading",
             "knowledge_ids": ["hs.fraction.add"], "pitfall_ids": ["hs.pitfalls.sign"]},
            {**ITEM, "number": "2", "score": 4, "status": "correct", "knowledge_ids": ["hs.func.mono"]},
        ])
        await _teacher(client, path, both_work["id"], "grade")
        assert await learning_tasks._grade(UUID(both_work["id"])) == "ready"
        await _teacher(client, path, both_work["id"], "publish")
        run2 = (await client.get(f"{path}/gradings/{both_work['id']}")).json()
        confirm = await client.post(f"{path}/gradings/{both_work['id']}/confirm", json={
            "version": run2["version"], "name": "周测一", "subject": "数学",
            "category": "周测", "exam_date": str(TODAY - timedelta(days=3)),
        })
        assert confirm.status_code == 200

        # 3) 纯教师端上传并确认的上海整卷模考（150 分）：验证融合与题位拆解
        exam_items = [
            _grade_item("1", status="correct", score=4, full_score=4),
            _grade_item("6", status="incorrect", score=0, full_score=4, error_cause="calculation",
                        knowledge_ids=["hs.fraction.add"], pitfall_ids=["hs.pitfalls.sign"],
                        pitfalls=["符号错误"], stem="基础填空题 6"),
            _grade_item("10", status="partial", score=2, full_score=5, error_cause="incomplete"),
            _grade_item("12", status="blank", score=0, full_score=5),
            _grade_item("14", status="correct", score=5, full_score=5, kind="choice"),
            _grade_item("15", status="incorrect", score=0, full_score=5, error_cause="reading", kind="choice"),
            _grade_item("16", status="incorrect", score=0, full_score=5, error_cause="method", kind="choice"),
            _grade_item("17", status="partial", score=10, full_score=14, error_cause="calculation", kind="subjective"),
            _grade_item("18", status="correct", score=14, full_score=14, kind="subjective"),
            _grade_item("19", status="correct", score=14, full_score=14, kind="subjective"),
            _grade_item("20(1)", status="correct", score=6, full_score=6, kind="subjective"),
            _grade_item("20(2)", status="partial", score=4, full_score=6, error_cause="method", kind="subjective"),
            _grade_item("20(3)", status="blank", score=0, full_score=6, kind="subjective"),
            _grade_item("21(1)", status="correct", score=10, full_score=10, kind="subjective"),
            _grade_item("21(2)", status="correct", score=20, full_score=20, kind="subjective"),
            _grade_item("21(3)", status="blank", score=0, full_score=27, kind="subjective"),
        ]
        # 满分校验：4+4+5+5+5+5+5+14+14+14+6+6+6+10+20+27 = 150
        await _seed_exam_grading(student_id, name="高三一模", exam_date=TODAY - timedelta(days=2),
                                 items=exam_items, taxonomy_id=tax_id)

        # 未发布的草稿不应进入教师全口径统计
        hidden = await upload_work(phone, page_count=1, work_date=str(TODAY))
        sheets.append([{**ITEM, "number": "1", "answer": "0.4", "score": 0, "status": "incorrect", "error_cause": "concept"}])
        await _teacher(client, path, hidden["id"], "grade")
        assert await learning_tasks._grade(UUID(hidden["id"])) == "ready"

        res = await client.get(f"{path}/sprint-insights", params={"range": "all"})
        assert res.status_code == 200
        data = res.json()
        assert data["sources"] == {"total_runs": 3, "exam_runs": 2, "work_runs": 1}

        # 失分双拆：
        # recoverable: calculation(old_w1 #1, exam #6, exam #17) + reading(both #1, exam #15) + incomplete(exam #10) = 6
        # capability: method(old_w1 #2, exam #16, exam #20(2)) + blank(exam #12, #20(3), #21(3)) = 6
        assert data["loss_split"]["recoverable_count"] == 6
        assert data["loss_split"]["capability_count"] == 6
        assert data["loss_split"]["unclassified_count"] == 0
        assert data["loss_split"]["recoverable_lost"] == pytest.approx(24.0)

        # 易错点聚合：hs.pitfalls.sign 命中 3 次，其中近 14 天命中 2 次
        assert data["pitfalls"][0]["id"] == "hs.pitfalls.sign"
        assert data["pitfalls"][0]["count"] == 3
        assert data["pitfalls"][0]["recent_count"] == 2
        assert data["pitfalls"][0]["sample_number"] == "6"

        # 知识点四象限：hs.fraction.add 为 stubborn，hs.func.mono 为 improving
        topics = {t["id"]: t for t in data["topics"] if t["id"] is not None}
        assert topics["hs.fraction.add"]["status"] == "stubborn"
        assert topics["hs.func.mono"]["status"] == "improving"
        assert data["topics"][0]["id"] == "hs.fraction.add"

        # 上海题位拆解：只纳入 150 分的高三一模，周测小卷与日常作业被排除
        slots = data["exam_slots"]
        assert slots["included_exams"] == 1
        assert slots["excluded_runs"] == 2
        assert slots["unmatched_items"] == 0
        zone_map = {z["zone"]: z for z in slots["zones"]}
        assert set(zone_map.keys()) == {
            "basic_obj", "mid_obj", "hard_obj", "core_subj", "hard_subj_early", "hard_subj_final",
        }
        assert zone_map["basic_obj"]["avg_lost"] == pytest.approx(4.0)
        assert zone_map["basic_obj"]["recoverable_lost"] == pytest.approx(4.0)
        assert zone_map["hard_subj_final"]["avg_full"] == pytest.approx(33.0)
        assert zone_map["hard_subj_final"]["avg_lost"] == pytest.approx(33.0)


async def test_teacher_three_state_mastery_and_sprint_note(client, sheets):
    path, code = await student_with_code(client)
    other_path, _ = await student_with_code(client)
    async with student_client() as phone:
        await sign_in(phone, code)
        uploaded = await upload_work(phone, page_count=1, work_date=str(TODAY - timedelta(days=1)))
        sheets.append([
            {**ITEM, "number": "1", "answer": "0.4", "score": 0, "status": "incorrect", "error_cause": "calculation"},
        ])
        await _teacher(client, path, uploaded["id"], "grade")
        assert await learning_tasks._grade(UUID(uploaded["id"])) == "ready"
        assert (await _teacher(client, path, uploaded["id"], "publish")).status_code == 200

        # 教师端标为已攻克
        put_url = f"{path}/mistakes/{uploaded['id']}/0"
        assert (await client.put(put_url, json={"status": "mastered"})).status_code == 204
        items = (await client.get(f"{path}/mistakes")).json()
        assert len(items) == 1 and items[0]["mastery_status"] == "mastered" and items[0]["corrected"] is True

        # 学生端看到已攻克，但不能撤销或覆盖为 corrected
        student_items = (await phone.get(f"{API}/mistakes")).json()
        assert student_items[0]["mastery_status"] == "mastered"
        assert (await phone.delete(f"{API}/mistakes/{uploaded['id']}/0", headers=WRITE)).status_code == 400
        assert (await phone.put(f"{API}/mistakes/{uploaded['id']}/0", headers=WRITE)).status_code == 204
        assert (await phone.get(f"{API}/mistakes")).json()[0]["mastery_status"] == "mastered"

        # 教师端可以重开为待重做
        assert (await client.put(put_url, json={"status": "todo"})).status_code == 204
        assert (await client.get(f"{path}/mistakes")).json()[0]["mastery_status"] == "todo"

        # 跨账号/跨学生隔离
        assert (await client.put(f"{other_path}/mistakes/{uploaded['id']}/0", json={"status": "mastered"})).status_code == 404

        # 考前备忘持久化与空白规范化
        note_url = f"{path}/sprint-note"
        r1 = await client.patch(note_url, json={"sprint_note": "前 10 填控制在 25 分钟以内"})
        assert r1.status_code == 200 and r1.json() == {"sprint_note": "前 10 填控制在 25 分钟以内", "sprint_note_shared": False}
        assert (await client.get(f"{path}/sprint-insights")).json()["sprint_note"] == "前 10 填控制在 25 分钟以内"
        r2 = await client.patch(note_url, json={"sprint_note": "   "})
        assert r2.status_code == 200 and r2.json() == {"sprint_note": None, "sprint_note_shared": False}
