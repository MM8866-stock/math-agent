"""使用独占测试库和本地模型替身验证答卷生命周期。"""

import asyncio
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import pymupdf
import pytest
import pytest_asyncio
from sqlalchemy import update

from app.api.dependencies import Identity, UserRole, get_current_identity
from app.database import get_async_session
from app.main import app
from app.models import MetadataTaxonomyEntry, MetadataTaxonomyVersion
from app.models.learning import LearningGrading
from app.models.question import QuestionType
from app.services import learning_grading, learning_vision
from tests.conftest import TestSessionLocal, _make_session_override
from tests.test_learning_api import ROOT, STUDENT, create
from tests.test_learning_grading import ITEM
from tests.test_paper_api import _add_question, _make_paper

pytestmark = [pytest.mark.db, pytest.mark.usefixtures("clean_business_tables", "offline")]
EXAM = {"name": "小测", "subject": "数学", "category": "单元测试", "exam_date": "2026-12-18"}


async def seed_catalog() -> None:
    """测试库每例清空，写入一份最小的已发布目录：一个知识点叶子与一个易错点叶子。"""
    async with TestSessionLocal.begin() as db:
        version = MetadataTaxonomyVersion(
            version_key=f"hs_math_{uuid4().hex[:12]}", subject="math", title="高中数学目录-测试",
            status="published", course_scopes=["hs_required"], source_manifest={"title": "测试目录"},
            content_hash=uuid4().hex * 2, published_at=datetime.now(timezone.utc),
        )
        db.add(version)
        await db.flush()
        for stable_id, name, category, parent in (
            ("hs.fraction", "分数", "knowledge", None), ("hs.fraction.add", "分数加法", "knowledge", "hs.fraction"),
            ("hs.pitfalls", "常见易错点", "pitfall", None), ("hs.pitfalls.sign", "符号错误", "pitfall", "hs.pitfalls"),
            ("hs.func", "函数", "knowledge", None), ("hs.func.mono", "函数单调性", "knowledge", "hs.func"),
        ):
            db.add(MetadataTaxonomyEntry(
                taxonomy_version_id=version.id, stable_id=stable_id, name=name, description=name,
                category=category, parent_stable_id=parent, course_scope="hs_required",
                aliases=[], source_refs=[], sort_order=0,
            ))


@pytest_asyncio.fixture
async def offline(monkeypatch):
    calls = []
    await seed_catalog()

    async def recognize(pages, questions, catalog):
        calls.append(len(pages))
        return [ITEM]

    monkeypatch.setattr(learning_grading, "AsyncSessionLocal", TestSessionLocal)
    monkeypatch.setattr(learning_vision, "analyze_sheet", recognize)
    return calls


def upload():
    with pymupdf.open() as pdf:
        pdf.new_page().insert_text((10, 40), "1. 1/4+1/4=0.5")
        return dict(params={"request_id": str(uuid4()), "extension": "pdf"},
                    headers={"Content-Type": "application/pdf"}, content=pdf.tobytes())


async def test_upload_retries_one_exam_private_and_no_charge_after_deletion(client, offline, monkeypatch):
    student = f"{ROOT}/{(await create(client, ROOT, STUDENT))['id']}"
    path = student + "/gradings"
    data = upload()
    response = await client.post(path, **data)
    assert response.status_code == 202 and response.json()["status"] == "processing"
    url = f"{path}/{response.json()['id']}"
    ready = (await client.get(url)).json()
    assert ready["status"] == "ready" and ready["items"][0]["reference_source"] == "model"
    assert (await client.post(path, **data)).json() == ready
    assert "items" not in (await client.get(path)).json()[0]
    assert (await client.get(student)).json()["exams"] == []
    with monkeypatch.context() as context:
        stranger = Identity(user_id=uuid4(), role=UserRole.admin)
        context.setitem(app.dependency_overrides, get_current_identity, lambda: stranger)
        assert (await client.get(url)).status_code == 404
        assert (await client.post(path, **data)).status_code == 404
    body = {**EXAM, "version": ready["version"]}
    assert (await client.post(url + "/confirm", json={**body, "score": 99})).status_code == 422
    result = await client.post(url + "/confirm", json=body)
    assert result.json()["status"] == "confirmed"
    assert (await client.post(url + "/confirm", json=body)).status_code == 409
    exam, = (await client.get(student)).json()["exams"]
    assert exam["grading_id"] == ready["id"] and exam["scores"][0]["score"] == 4
    exam_url = f"{student}/exams/{exam['id']}"
    changes = {key: exam[key] for key in ("name", "exam_date", "version", "category", "scores")}
    changes["scores"][0]["score"] = 3
    assert (await client.put(exam_url, json=changes)).status_code == 409
    assert (await client.delete(exam_url, params={"version": 1})).status_code == 204
    assert (await client.get(url)).status_code == 404
    assert (await client.post(path, **data)).status_code == 409
    assert offline == [1]


async def test_concurrent_upload_and_student_deletion(client, monkeypatch, offline):
    entered, resume = asyncio.Event(), asyncio.Event()

    async def recognize(pages, questions, catalog):
        entered.set()
        await asyncio.wait_for(resume.wait(), 10)
        offline.append(len(pages))
        return [ITEM]

    async def independent_session():
        async with TestSessionLocal() as db:
            async for session in _make_session_override(db)():
                yield session

    monkeypatch.setattr(learning_vision, "analyze_sheet", recognize)
    monkeypatch.setitem(app.dependency_overrides, get_async_session, independent_session)
    student = f"{ROOT}/{(await create(client, ROOT, STUDENT))['id']}"
    path = student + "/gradings"
    data = upload()
    pending = asyncio.create_task(client.post(path, **data))
    try:
        await asyncio.wait_for(entered.wait(), 8)
        assert (await client.post(path, **data)).json()["status"] == "processing"
        assert (await client.post(path, **upload())).status_code == 409
        version = (await client.get(student)).json()["student"]["version"]
        assert (await client.delete(student, params={"version": version})).status_code == 409
    finally:
        resume.set()
        await pending
    run, = (await client.get(path)).json()
    assert run["status"] == "ready" and offline == [1]
    assert (await client.delete(f"{path}/{run['id']}", params={"version": run["version"]})).status_code == 204
    assert (await client.post(path, **data)).status_code == 409
    assert offline == [1]


async def test_only_published_paper_manual_correction_and_stale_question(client, db_session, offline):
    path = f"{ROOT}/{(await create(client, ROOT, STUDENT))['id']}/gradings"
    paper, job = await _make_paper(db_session)
    q, candidate = await _add_question(db_session, paper, job)
    q.question_type = candidate.question_type = QuestionType.fill_blank
    q.answer_text = "1/2"
    q.figures = [{"role": "stem", "storage_key": "first.png"}]
    await db_session.commit()
    ready = await client.post(path, params={"request_id": str(uuid4()), "paper_id": str(paper.id)})
    assert ready.status_code == 202, ready.text
    url = f"{path}/{ready.json()['id']}"
    assert (await client.post(url + "/confirm", json={**EXAM, "version": 1})).status_code == 400
    edit = {"index": 0, "answer": "0.5", "full_score": 5.25, "manual_score": 0, "note": "零分", "error_cause": "concept"}
    marked = await client.patch(url, json={"version": 1, "edits": [edit]})
    assert marked.json()["items"][0]["score"] == 0
    edit["manual_score"] = None
    cleared = await client.patch(url, json={"version": 2, "edits": [edit]})
    item, = cleared.json()["items"]
    assert item["score"] == 5.25 and item["source"] == "rule" and item["diagnosis"] != "零分"
    assert (await client.patch(url, json={"version": 2, "edits": [edit]})).status_code == 409
    await db_session.refresh(q)
    q.figures = [{"role": "stem", "storage_key": "replacement.png"}]
    await db_session.commit()
    stale = await client.post(url + "/confirm", json={**EXAM, "version": 3})
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "SNAPSHOT_EXPIRED"
    assert not offline


async def test_invalid_upload_failure_and_timeout_do_not_create_an_exam(client, db_session, monkeypatch):
    student = f"{ROOT}/{(await create(client, ROOT, STUDENT))['id']}"
    path = student + "/gradings"
    data = upload()
    assert (await client.post(path, **{**data, "content": b"%PDF-damaged"})).status_code == 415

    async def failed(*args):
        raise RuntimeError("private-output")

    monkeypatch.setattr(learning_vision, "analyze_sheet", failed)
    response = await client.post(path, **data)
    url = f"{path}/{response.json()['id']}"
    run = (await client.get(url)).json()
    assert run["status"] == "failed" and "private-output" not in run["error"]
    await db_session.execute(update(LearningGrading).where(LearningGrading.id == UUID(run["id"])).values(
        started_at=datetime.now(timezone.utc) - timedelta(hours=1), error=None, status="processing",
    ))
    await db_session.commit()
    expired = (await client.get(url)).json()
    assert expired["status"] == "failed" and "超时" in expired["error"]
    assert (await client.delete(url, params={"version": expired["version"]})).status_code == 204
    assert (await client.get(student)).json()["exams"] == []


async def test_uploaded_sheet_uses_published_answer_and_conflicting_key_needs_review(client, db_session, monkeypatch):
    path = f"{ROOT}/{(await create(client, ROOT, STUDENT))['id']}/gradings"
    paper, job = await _make_paper(db_session)
    q, candidate = await _add_question(db_session, paper, job)
    q.question_type = candidate.question_type = QuestionType.fill_blank
    q.stem_text = candidate.stem_text = ITEM["stem"]
    q.answer_text = "1/2"
    await db_session.commit()
    paper_id = str(paper.id)

    async def with_paper(pages, questions, catalog):
        question, = questions
        assert len(pages) == 1 and question["reference"] == "1/2"
        return [{**ITEM, "key": question["key"], "number": question["number"], "reference": "2/3"}]

    monkeypatch.setattr(learning_vision, "analyze_sheet", with_paper)
    data = upload()
    data["params"]["paper_id"] = paper_id
    created = await client.post(path, **data)
    assert created.status_code == 202
    url = f"{path}/{created.json()['id']}"
    run = (await client.get(url)).json()
    item, = run["items"]
    assert item["reference"] == "1/2" and item["reference_source"] == "paper"
    assert item["source"] == "review" and item["score"] is None
    assert (await client.post(url + "/confirm", json={**EXAM, "version": run["version"]})).status_code == 400
    edit = {"index": 0, "answer": "0.5", "full_score": 4, "manual_score": 4, "note": "核对原卷，计算正确"}
    saved = (await client.patch(url, json={"version": run["version"], "edits": [edit]})).json()
    assert saved["items"][0]["source"] == "manual"
    confirmed = await client.post(url + "/confirm", json={**EXAM, "version": saved["version"]})
    assert confirmed.status_code == 200 and confirmed.json()["paper_id"] == paper_id


async def test_preview_requires_matching_original_and_owner_without_regrading(client, offline, monkeypatch):
    student = f"{ROOT}/{(await create(client, ROOT, STUDENT))['id']}"
    other = f"{ROOT}/{(await create(client, ROOT, STUDENT))['id']}"
    upload_data = upload()
    created = (await client.post(student + "/gradings", **upload_data)).json()
    path = f"/gradings/{created['id']}"
    before = (await client.get(student + path)).json()
    original = {**upload_data, "params": {"extension": "pdf"}}
    with monkeypatch.context() as context:
        stranger = Identity(user_id=uuid4(), role=UserRole.admin)
        context.setitem(app.dependency_overrides, get_current_identity, lambda: stranger)
        assert (await client.post(student + path + "/preview", **original)).status_code == 404
    assert (await client.post(other + path + "/preview", **original)).status_code == 404
    url = student + path + "/preview"
    assert (await client.post(url, **{**original, "content": b"not-the-original"})).status_code == 400
    assert (await client.post(url, **{**original, "headers": {"Content-Type": "image/jpeg"}})).status_code == 415
    for stage in ("ready", "confirmed"):
        if stage == "confirmed":
            confirmed = await client.post(student + path + "/confirm", json={**EXAM, "version": before["version"]})
            before = confirmed.json()
        result = await client.post(url, **original)
        assert result.status_code == 200 and "no-store" in result.headers["cache-control"]
        page, = result.json()
        assert page.startswith("data:image/jpeg;base64,/9j/")
        after = (await client.get(student + path)).json()
        assert after == before and after["status"] == stage
        assert page not in str(after) and offline == [1]
