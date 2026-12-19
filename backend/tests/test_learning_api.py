"""在独占的 questionbank_test 上验证学情私有数据及试卷库联动。"""

import asyncio
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select

from app.api.dependencies import Identity, UserRole, get_current_identity
from app.database import get_async_session
from app.main import app
from app.models import LearningExam, LearningTask, Paper
from app.services.imports.deletion import delete_paper
from tests.conftest import TestSessionLocal, USER_ID
from tests.test_paper_api import _make_paper

pytestmark = [pytest.mark.db, pytest.mark.usefixtures("clean_business_tables")]
ROOT = "/api/v1/learning/students"
STUDENT = {"name": " 小林 ", "class_name": "高一（3）班", "target_rate": 87.5}
MATH = {"subject": "数学", "score": 0, "full_score": 120, "class_rank": 12}
EXAM = {
    "name": "期中", "exam_date": "2026-11-06", "category": "综合考试",
    "class_size": 40, "grade_size": 410, "class_rank": 10, "grade_rank": 70,
    "scores": [MATH, {"subject": "英语", "score": None, "full_score": 100}],
}
TASK = {"title": "订正错题", "status": "pending", "due_date": "2026-11-09"}


async def create(client, path, body):
    result = await client.post(path, json=body)
    assert result.status_code == 201, result.text
    assert "no-store" in result.headers["cache-control"]
    return result.json()


async def test_student_exam_task_lifecycle_and_stale_delete(client, db_session):
    student = await create(client, ROOT, STUDENT)
    assert student["name"] == "小林" and student["target_rate"] == 87.5
    path = f"{ROOT}/{student['id']}"
    assert (await client.get(ROOT)).json() == [student]
    change = await client.put(path, json={**STUDENT, "term": "第一学期", "version": 1})
    assert change.status_code == 200 and change.json()["version"] == 2
    exam = await create(client, path + "/exams", EXAM)
    task = await create(client, path + "/tasks", TASK)
    assert (await client.delete(path, params={"version": 2})).status_code == 409
    profile = (await client.get(path)).json()
    assert profile["exams"] == [exam] and profile["tasks"] == [task]
    assert [s["score"] for s in exam["scores"]] == [0, None]
    assert profile["student"]["term"] == "第一学期"
    assert (await client.post(path + "/exams", json=EXAM)).status_code == 409
    exam_path = f"{path}/exams/{exam['id']}"
    update = {**EXAM, "scores": [{**MATH, "score": 102.25}], "version": 1}
    assert (await client.put(exam_path, json=update)).json()["version"] == 2
    assert (await client.put(exam_path, json=update)).status_code == 409
    task_path = f"{path}/tasks/{task['id']}"
    done = await client.put(task_path, json={**TASK, "version": 1, "status": "done"})
    assert done.json()["status"] == "done"
    verified = {**TASK, "version": 2, "status": "verified", "review_total": 5, "review_correct": 0}
    assert (await client.put(task_path, json=verified)).json()["review_correct"] == 0
    assert (await client.delete(task_path, params={"version": 1})).status_code == 409
    # 清除旧事务的 ORM 缓存，以重新从数据库验证持久化和级联。
    db_session.expire_all()
    detail = (await client.get(path)).json()
    assert detail["exams"][0]["scores"][0]["score"] == 102.25
    assert detail["tasks"][0]["review_total"] == 5
    assert (await client.delete(path, params={"version": detail["student"]["version"]})).status_code == 204
    assert (await client.get(path)).status_code == 404
    for model in (LearningExam, LearningTask):
        assert await db_session.scalar(select(model.id).where(model.student_id == UUID(student["id"]))) is None


async def test_owner_and_parent_are_required_for_every_mutation(client, monkeypatch):
    path = f"{ROOT}/{(await create(client, ROOT, STUDENT))['id']}"
    other = f"{ROOT}/{(await create(client, ROOT, STUDENT))['id']}"
    records = []
    for kind, body in (("exams", EXAM), ("tasks", TASK)):
        record = await create(client, f"{path}/{kind}", body)
        suffix = f"/{kind}/{record['id']}"
        records.append((kind, body, suffix))
        assert (await client.delete(other + suffix, params={"version": 1})).status_code == 404
        assert (await client.put(other + suffix, json={**body, "version": 1})).status_code == 404
    with monkeypatch.context() as context:
        stranger = Identity(user_id=uuid4(), role=UserRole.admin)
        context.setitem(app.dependency_overrides, get_current_identity, lambda: stranger)
        assert (await client.get(ROOT)).json() == []
        assert (await client.get(path)).status_code == 404
        assert (await client.put(path, json={**STUDENT, "version": 3})).status_code == 404
        assert (await client.delete(path, params={"version": 3})).status_code == 404
        for kind, body, suffix in records:
            assert (await client.post(f"{path}/{kind}", json=body)).status_code == 404
            assert (await client.put(path + suffix, json={**body, "version": 1})).status_code == 404
            assert (await client.delete(path + suffix, params={"version": 1})).status_code == 404
    for _, _, suffix in records:
        assert (await client.delete(path + suffix, params={"version": 1})).status_code == 204
    result = (await client.get(path)).json()
    assert not result["exams"] and not result["tasks"]


async def test_invalid_inputs_are_redacted_and_never_persisted(client):
    invalid = {**STUDENT, "target_rate": 101, "name": "学生私密内容", "owner_id": str(USER_ID)}
    rejected = await client.post(ROOT, json=invalid)
    assert rejected.status_code == 422 and invalid["name"] not in rejected.text
    assert "no-store" in rejected.headers["cache-control"]
    path = f"{ROOT}/{(await create(client, ROOT, STUDENT))['id']}"
    for changes in (
        {"scores": []}, {"scores": [MATH, {**MATH, "subject": " 数学 "}]},
        {"scores": [{**MATH, "score": 120.01}]}, {"scores": [{**MATH, "score": 0.001}]},
        {"scores": [{**MATH, "class_average": 122}]}, {"scores": [{**MATH, "full_score": 0}]},
        {"grade_rank": 411}, {"class_size": 11}, {"exam_date": "2026-02-29"},
    ):
        response = await client.post(path + "/exams", json={**EXAM, **changes})
        assert response.status_code == 422 and EXAM["name"] not in response.text
    for changes in (
        {"status": "unknown"}, {"status": "done", "review_total": 10},
        {"status": "verified"}, {"status": "verified", "review_total": 2, "review_correct": 3},
        {"status": "verified", "review_total": 0, "review_correct": 0},
    ):
        assert (await client.post(path + "/tasks", json={**TASK, **changes})).status_code == 422
    assert (await client.get(path)).json()["student"]["version"] == 1


async def test_only_published_papers_link_and_deleting_paper_preserves_scores(client, db_session):
    path = f"{ROOT}/{(await create(client, ROOT, STUDENT))['id']}"
    published, _ = await _make_paper(db_session, title="期中数学卷")
    unpublished, _ = await _make_paper(db_session, succeeded=False)
    await db_session.commit()
    published_id, unpublished_id = str(published.id), str(unpublished.id)
    for invalid_id in (str(uuid4()), unpublished_id):
        assert (await client.post(path + "/exams", json={**EXAM, "paper_id": invalid_id})).status_code == 404
    exam = await create(client, path + "/exams", {**EXAM, "paper_id": published_id})
    assert exam["paper_title"] == "期中数学卷"
    assert (await client.get(path)).json()["exams"] == [exam]
    paper = await db_session.get(Paper, UUID(published_id))
    paper.current_result_job_id = None
    await db_session.commit()
    # 已在历史考试中关联的卷子即便后来撤回，也不应妨碍更正成绩。
    edited = await client.put(f"{path}/exams/{exam['id']}", json={
        **EXAM, "version": 1, "name": "更正期中", "paper_id": published_id,
    })
    assert edited.status_code == 200 and edited.json()["paper_title"] == "期中数学卷"
    await delete_paper(db_session, UUID(published_id), actor=Identity(user_id=USER_ID, role=UserRole.admin))
    db_session.expire_all()
    saved = (await client.get(path)).json()["exams"][0]
    assert saved["paper_id"] is None and saved["paper_title"] is None
    assert saved["scores"] == exam["scores"]


async def test_racing_creates_and_updates_have_one_winner(client, monkeypatch):
    async def new_session():
        async with TestSessionLocal.begin() as session:
            yield session

    monkeypatch.setitem(app.dependency_overrides, get_async_session, new_session)
    path = f"{ROOT}/{(await create(client, ROOT, STUDENT))['id']}/exams"
    results = await asyncio.gather(*(client.post(path, json=EXAM) for _ in range(2)))
    assert sorted(r.status_code for r in results) == [201, 409]
    exam = next(r.json() for r in results if r.status_code == 201)
    updates = await asyncio.gather(*(
        client.put(f"{path}/{exam['id']}", json={**EXAM, "version": 1, "name": name})
        for name in ("期中一", "期中二")
    ))
    assert sorted(r.status_code for r in updates) == [200, 409]


async def test_learning_requires_identity(unauthenticated_client):
    response = await unauthenticated_client.get(ROOT, headers={"Authorization": "Bearer invalid"})
    assert response.status_code == 401
