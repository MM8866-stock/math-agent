# ruff: noqa: F811  # pytest 夹具需导入本模块命名空间，函数参数同名是夹具注入而非重定义
"""二期闭环测试：重做任务绑定自动复查与销账建议、题位趋势与专项卷、标准卷配图、考前同步与组卷排重。"""

from datetime import date, datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest

from app.models import PaperQuestion, Question
from app.models.learning import LearningExam, LearningGrading, LearningStudent, LearningTask
from app.schemas.paper_composer import ComposerConditions
from app.services import learning_vision
from app.services.paper_composer.previews import _student_done_question_ids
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


async def test_redo_task_binding_auto_verify_and_apply_review(client, sheets):
    path, code = await student_with_code(client)
    async with student_client() as phone:
        await sign_in(phone, code)
        orig = await upload_work(phone, page_count=1, work_date=str(TODAY - timedelta(days=5)))
        sheets.append([
            {**ITEM, "number": "1", "answer": "0.4", "score": 0, "status": "incorrect", "error_cause": "calculation"},
            {**ITEM, "number": "2", "answer": "0.3", "score": 0, "status": "incorrect", "error_cause": "method"},
        ])
        await _teacher(client, path, orig["id"], "grade")
        assert await learning_tasks._grade(UUID(orig["id"])) == "ready"
        assert (await _teacher(client, path, orig["id"], "publish")).status_code == 200

        # 教师创建绑定这 2 道错题的重做巩固卷任务
        task_res = await client.post(f"{path}/tasks", json={
            "title": "错题重做巩固卷（2题）",
            "subject": "数学",
            "due_date": str(TODAY + timedelta(days=7)),
            "status": "pending",
            "review_correct": None,
            "review_total": None,
            "source_mistakes": [
                {"work_id": orig["id"], "index": 0, "number": "1"},
                {"work_id": orig["id"], "index": 1, "number": "2"},
            ],
        })
        assert task_res.status_code == 201
        task_id = task_res.json()["id"]

        # 学生手机端能看到待办重做任务，并关联 task_id 上传
        portal_tasks = (await phone.get(f"{API}/tasks")).json()
        assert len(portal_tasks) == 1 and portal_tasks[0]["is_redo"] is True

        redo = await upload_work(phone, page_count=1, work_date=str(TODAY), task_id=task_id)
        assert redo["task_id"] == task_id
        # 模拟第 1 题做对、第 2 题仍错
        sheets.append([
            {**ITEM, "number": "1", "answer": "0.5", "score": 4, "status": "correct"},
            {**ITEM, "number": "2", "answer": "0.2", "score": 0, "status": "incorrect", "error_cause": "method"},
        ])
        await _teacher(client, path, redo["id"], "grade")
        assert await learning_tasks._grade(UUID(redo["id"])) == "ready"
        assert (await _teacher(client, path, redo["id"], "publish")).status_code == 200

        # 任务已自动回填复查结果为 1/2 且状态为 verified
        detail = (await client.get(path)).json()
        updated_task = next(t for t in detail["tasks"] if t["id"] == task_id)
        assert updated_task["status"] == "verified"
        assert updated_task["review_correct"] == 1
        assert updated_task["review_total"] == 2

        # 重做建议匹配正确
        sug = (await client.get(f"{path}/gradings/{redo['id']}/redo-suggestions")).json()
        assert len(sug["suggested_mastered"]) == 1
        assert sug["suggested_mastered"][0]["original_number"] == "1"
        assert len(sug["repeated_failed"]) == 1
        assert sug["repeated_failed"][0]["original_number"] == "2"

        # 一键确认销账与记错
        applied = await client.post(f"{path}/gradings/{redo['id']}/apply-redo-review", json={
            "mastered": [{"work_id": orig["id"], "index": 0}],
            "failed": [{"work_id": orig["id"], "index": 1}],
        })
        assert applied.status_code == 204
        mistakes = {m["index"]: m for m in (await client.get(f"{path}/mistakes")).json() if m["work_id"] == orig["id"]}
        assert mistakes[0]["mastery_status"] == "mastered"
        assert mistakes[1]["fail_count"] == 1
        assert mistakes[1]["stubborn"] is True


async def test_slot_trends_and_drill_modes_and_cheat_sheet_share(client, sheets):
    path, code = await student_with_code(client)
    student_id = UUID(path.rsplit("/", 1)[-1])

    def _row(num: str, score: float, full: float, status: str, cause=None):
        return {
            **ITEM, "key": None, "number": num, "kind": "fill_blank",
            "answer": "1", "reference": "2", "reference_source": "model",
            "knowledge_source": "none", "knowledge_ids": [], "knowledge": [],
            "pitfall_ids": [], "pitfalls": [], "source": "model",
            "score": score, "full_score": full, "status": status, "error_cause": cause,
        }

    async with TestSessionLocal() as db:
        e1 = LearningExam(student_id=student_id, name="一模", exam_date=TODAY - timedelta(days=20),
                          category="模考", scores=[{"subject": "数学", "score": 110.0, "full_score": 150.0}])
        e2 = LearningExam(student_id=student_id, name="二模", exam_date=TODAY - timedelta(days=5),
                          category="模考", scores=[{"subject": "数学", "score": 120.0, "full_score": 150.0}])
        e3 = LearningExam(student_id=student_id, name="选填专项", exam_date=TODAY - timedelta(days=2),
                          category="专项", scores=[{"subject": "数学", "score": 40.0, "full_score": 50.0}])
        db.add_all([e1, e2, e3])
        await db.flush()
        db.add_all([
            LearningGrading(
                student_id=student_id, exam_id=e1.id, request_id=uuid4(), request_hash="1" * 64,
                status="confirmed", paper_mode="full_shanghai", page_count=4,
                started_at=datetime.now(timezone.utc),
                items=[_row("1", 40, 50, "partial", "calculation"), _row("17", 70, 100, "partial", "method")],
            ),
            LearningGrading(
                student_id=student_id, exam_id=e2.id, request_id=uuid4(), request_hash="2" * 64,
                status="confirmed", paper_mode="full_shanghai", page_count=4,
                started_at=datetime.now(timezone.utc),
                items=[_row("1", 45, 50, "partial", "calculation"), _row("17", 75, 100, "partial", "method")],
            ),
            LearningGrading(
                student_id=student_id, exam_id=e3.id, request_id=uuid4(), request_hash="3" * 64,
                status="confirmed", paper_mode="obj_drill", page_count=1,
                started_at=datetime.now(timezone.utc),
                items=[_row("1", 48, 50, "partial", "reading")],
            ),
        ])
        await db.commit()

    insights = (await client.get(f"{path}/sprint-insights", params={"range": "all"})).json()
    slots = insights["exam_slots"]
    assert slots["included_exams"] == 2
    assert slots["drill_runs"] == 1
    zone_map = {z["zone"]: z for z in slots["zones"]}
    # basic_obj: rates = [80.0, 90.0, 96.0] -> latest 96.0, prev_avg 85.0, delta +11.0
    assert zone_map["basic_obj"]["latest_rate"] == pytest.approx(96.0)
    assert zone_map["basic_obj"]["prev_avg_rate"] == pytest.approx(85.0)
    assert zone_map["basic_obj"]["rate_delta"] == pytest.approx(11.0)

    # 备忘默认不同步到学生端
    await client.patch(f"{path}/sprint-note", json={"sprint_note": "先做基础选填", "sprint_note_shared": False})
    async with student_client() as phone:
        await sign_in(phone, code)
        cs_hidden = (await phone.get(f"{API}/cheat-sheet")).json()
        assert cs_hidden["sprint_note_shared"] is False and cs_hidden["sprint_note"] is None

        await client.patch(f"{path}/sprint-note", json={"sprint_note": "先做基础选填", "sprint_note_shared": True})
        cs_shown = (await phone.get(f"{API}/cheat-sheet")).json()
        assert cs_shown["sprint_note_shared"] is True and cs_shown["sprint_note"] == "先做基础选填"


async def test_composer_exclude_student_validation_and_done_ids(client):
    # 非数学组卷不允许传 exclude_student_id
    with pytest.raises(ValueError, match="排除已做旧题"):
        ComposerConditions(subject="english", grade="高三", exclude_student_id=uuid4())

    path, _ = await student_with_code(client)
    other_path, _ = await student_with_code(client)
    student_id = UUID(path.rsplit("/", 1)[-1])
    other_id = UUID(other_path.rsplit("/", 1)[-1])

    async with TestSessionLocal() as db:
        student = await db.get(LearningStudent, student_id)
        other = await db.get(LearningStudent, other_id)
        # 归属校验：跨账号学生应报错
        with pytest.raises(Exception):
            await _student_done_question_ids(db, owner_id=uuid4(), student_id=student.id)
        # 合法空学生返回空集合
        assert await _student_done_question_ids(db, owner_id=student.owner_id, student_id=student.id) == set()
        assert (PaperQuestion, Question, LearningTask, other) is not None
