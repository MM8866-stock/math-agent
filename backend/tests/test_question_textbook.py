"""Executable textbook catalog, API, revision, and filter contracts on the test database."""

import asyncio
import uuid

import pytest
from sqlalchemy import func, select

from app.api.dependencies import Identity, UserRole
from app.models import (
    AuditEvent, File, ImportJobStage, PaperQuestion, ProcessingArtifact,
    Question, QuestionFigureReference, QuestionQuality, QuestionType,
)
from app.models.question_textbook import QuestionTextbookLink, QuestionTextbookRevision
from app.schemas.textbook import TextbookDecision
from app.services.textbooks.catalog import CATALOG_VERSION, expand_nodes, load_catalog
from app.services.textbooks.decisions import apply_decision
from app.utils.errors import BusinessError
from tests.conftest import USER_ID, TestSessionLocal
from tests.test_question_api import _make_question_with_source

ELLIPSE = "selective-1:2.2"
VECTOR = "required-2:8.2"
LINE = "selective-1:1.2"
CIRCLE = "selective-1:2.1"
ROOT = "/api/v1/questions"
pytestmark = pytest.mark.asyncio


async def test_catalog_exact_numbering_and_printed_pages():
    catalog = load_catalog()
    assert len(catalog.nodes) == 134
    assert catalog.by_id[ELLIPSE].printed_page == 45
    assert catalog.by_id[ELLIPSE].pdf_page == 52
    assert [node.title for node in catalog.path(CIRCLE)][1:] == ["圆锥曲线", "圆"]
    assert ELLIPSE in expand_nodes(["selective-1", "selective-1:2", ELLIPSE])
    assert not expand_nodes(["required-1"]) & expand_nodes(["selective-1"])
    with pytest.raises(KeyError):
        expand_nodes(["unknown"])


def _link(node_id=ELLIPSE, role="primary", scope_key="whole", evidence="椭圆"):
    return {"node_id": node_id, "scope_key": scope_key, "role": role, "evidence": evidence}


def _payload(version, revision=0, *, links=None):
    return {"version": version, "catalog_version": CATALOG_VERSION, "revision": revision,
            "action": "replace", "links": [_link()] if links is None else links}


async def _orphan(db_session, *, subject="math", quality=QuestionQuality.active):
    question = Question(
        question_type=QuestionType.subjective, stem_text="由焦点求椭圆的标准方程",
        answer_text="长半轴为 2", solution_text="由定义求椭圆", quality_status=quality,
        content_fingerprint=uuid.uuid4().hex.ljust(64, "0"), subject=subject,
    )
    db_session.add(question)
    await db_session.commit()
    return question


async def test_no_stage_needed_and_content_edits_keep_current_and_audit(clean_business_tables, client, db_session, monkeypatch):
    monkeypatch.setattr("app.api.questions._dispatch_vector_refresh", lambda _: True)
    question = await _orphan(db_session)
    assert question.stage is None and question.knowledge_points is None
    url = f"{ROOT}/{question.id}"
    qv = question.version
    before = await client.get(url)
    assert before.status_code == 200
    assert before.json()["textbook"]["state"] == "unlinked"
    response = await client.put(f"{url}/textbook", json=_payload(qv))
    assert response.status_code == 200, response.text
    view = response.json()
    assert view["state"] == "linked" and view["links"][0]["printed_page"] == 45
    change = await client.patch(url, json={"version": qv, "stem_text": "使用新题干",
                                         "answer_text": "新答案", "solution_text": "新解析"})
    assert change.status_code == 200, change.text
    assert change.json()["version"] > qv and change.json()["textbook"] == view
    finder = await client.get(ROOT, params={"textbook_node": ELLIPSE})
    assert finder.status_code == 200
    assert finder.json()["total"] == 1
    assert (await client.get(url)).json()["textbook"] == view
    assert await db_session.scalar(select(func.count()).select_from(QuestionTextbookRevision)) == 1
    assert await db_session.scalar(select(func.count()).select_from(AuditEvent)
                                   .where(AuditEvent.action == "textbook.replace")) == 1


async def test_model_result_is_immediately_searchable_when_valid(clean_business_tables, client, db_session):
    question = await _orphan(db_session)
    url = f"{ROOT}/{question.id}/textbook/model-result"
    version = question.version
    body = {"version": version, "revision": 0, "catalog_version": CATALOG_VERSION, "outcome": "linked",
            "links": [{**_link(evidence="伪造引文"), "evidence_field": "stem_text"}]}
    assert (await client.post(url, json=body)).status_code == 422
    body["links"][0]["evidence"] = "椭圆"
    result = await client.post(url, json=body)
    assert result.status_code == 200, result.text
    assert result.json()["textbook"]["source"] == "ai"
    assert (await client.get(ROOT, params={"textbook_node": ELLIPSE})).json()["total"] == 1
    assert (await client.post(url, json=body)).status_code == 409
    uncertain = {**body, "links": [], "outcome": "missing_image", "reason": "缺少判断需要的配图"}
    assert (await client.post(url, json=uncertain)).json() == {"applied": False, "outcome": "missing_image"}
    assert (await client.get(ROOT, params={"textbook_node": ELLIPSE})).json()["total"] == 1
    assert (await client.put(f"{ROOT}/{question.id}/textbook", json=_payload(version, 1))).status_code == 200
    assert (await client.post(url, json={**body, "revision": 2})).status_code == 409


async def test_invalid_links_skip_and_delete_are_atomic(clean_business_tables, client, db_session):
    question = await _orphan(db_session)
    version, question_id = question.version, question.id
    url = f"{ROOT}/{question_id}/textbook"
    for invalid in ([_link("selective-1:2")], [_link(role="supporting")],
                    [_link(), _link(role="prerequisite")], [_link(), _link(VECTOR)],
                    [_link(), _link(VECTOR, scope_key="2")]):
        result = await client.put(url, json=_payload(version, links=invalid))
        assert result.status_code == 422, result.text
    assert await db_session.scalar(select(func.count()).select_from(QuestionTextbookRevision)) == 0
    skipped = await client.put(url, json={
        **_payload(version, links=[]), "action": "skip", "reason": "超出教材范围",
    })
    assert skipped.status_code == 200
    assert skipped.json()["state"] == "skipped"
    assert (await client.get(ROOT, params={"textbook_state": "skipped"})).json()["total"] == 1
    assert (await client.get(ROOT, params={"textbook_state": "skipped", "textbook_node": ELLIPSE})).status_code == 422
    assert (await client.put(url, json=_payload(version))).status_code == 409
    assert (await client.put(url, json=_payload(version, 1))).status_code == 200
    assert (await client.delete(f"{ROOT}/{question_id}")).status_code == 200
    assert await db_session.scalar(select(func.count()).select_from(QuestionTextbookRevision)) == 0
    assert await db_session.scalar(select(func.count()).select_from(QuestionTextbookLink)) == 0


async def test_parent_leaf_overlap_roles_other_filters_and_distinct_counts(clean_business_tables, client, db_session):
    question, paper, job = await _make_question_with_source(db_session, region="上海", exam_year=2026,
                                                           stem_text="椭圆与向量综合", question_type=QuestionType.subjective)
    _, other_paper, other_job = await _make_question_with_source(db_session, region="上海", exam_year=2026)
    db_session.add(PaperQuestion(paper_id=other_paper.id, question_id=question.id, source_order=9,
                                linked_by_job_id=other_job.id))
    await db_session.commit()
    response = await client.put(
        f"{ROOT}/{question.id}/textbook",
        json=_payload(question.version, links=[_link(scope_key="1"), _link(VECTOR, scope_key="2"),
                                              _link(LINE, role="supporting", scope_key="2")]),
    )
    assert response.status_code == 200, response.text
    params = [("textbook_node", ELLIPSE), ("textbook_node", "selective-1:2"), ("textbook_node", VECTOR),
              ("q", "椭圆与向量"), ("region", "上海"), ("exam_year", 2026), ("include_textbook_counts", "true")]
    first = await client.get(ROOT, params=params + [("page_size", 1)])
    assert first.status_code == 200, first.text
    result = first.json()
    assert [item["id"] for item in result["items"]] == [str(question.id)]
    assert result["total"] == result["textbook_counts"]["selective-1"] == result["textbook_counts"][VECTOR] == 1
    assert result["textbook_counts"][LINE] == 0
    assert len(result["items"][0]["sources"]) == 2
    second = await client.get(ROOT, params=params + [("page_size", 1), ("page", 2)])
    assert second.json()["items"] == [] and second.json()["total"] == 1
    assert (await client.get(ROOT, params={"textbook_node": LINE})).json()["total"] == 0
    assert (await client.get(ROOT, params={"textbook_node": LINE, "textbook_scope": "supporting"})).json()["total"] == 1
    assert (await client.get(ROOT, params={"textbook_node": "invented"})).status_code == 422
    assert (await client.get(ROOT, params={"textbook_node": ELLIPSE, "region": "other"})).json()["total"] == 0
    assert (await client.get(ROOT)).json()["total"] == 2


async def test_two_concurrent_replacements_one_wins_without_partial_data(clean_business_tables, db_session):
    question = await _orphan(db_session)
    question_id, version = question.id, question.version
    start = asyncio.Event()
    actor = Identity(user_id=USER_ID, role=UserRole.user)

    async def replace(node):
        async with TestSessionLocal() as session:
            await start.wait()
            try:
                result = await apply_decision(session, question_id,
                                              TextbookDecision(**_payload(version, links=[_link(node)])), actor)
                await session.commit()
            except BusinessError as error:
                await session.rollback()
                return error.code.name
            return result.revision

    first = asyncio.create_task(replace(ELLIPSE))
    second = asyncio.create_task(replace(VECTOR))
    start.set()
    assert sorted(await asyncio.gather(first, second), key=str) == [1, "VERSION_CONFLICT"]
    assert await db_session.scalar(select(func.count()).select_from(QuestionTextbookRevision)) == 1
    assert await db_session.scalar(select(func.count()).select_from(QuestionTextbookLink)) == 1


async def test_authentication_no_originals_or_network(clean_business_tables, unauthenticated_client):
    assert (await unauthenticated_client.get("/api/v1/textbooks/sh-hs-math")).status_code == 401
    url = f"{ROOT}/{uuid.uuid4()}/textbook"
    assert (await unauthenticated_client.put(url, json=_payload(1))).status_code == 401
    assert (await unauthenticated_client.post(f"{url}/model-result", json={
        "version": 1, "catalog_version": CATALOG_VERSION, "revision": 0,
        "outcome": "out_of_scope", "reason": "不属于高中数学",
    })).status_code == 401


async def test_real_options_and_normalized_figure_replacements_keep_ai_links(
    clean_business_tables, client, db_session, monkeypatch, tmp_path,
):
    import hashlib

    import fitz

    from app.config import settings

    monkeypatch.setattr("app.api.questions._dispatch_vector_refresh", lambda _: True)
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path)
    question, _, job = await _make_question_with_source(db_session, stem_text="椭圆图示")
    diagram_ids = []
    for number in (1, 2):
        image = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 10, 10), False)
        image.clear_with(number * 60)
        data = image.tobytes("png")
        path = f"diagram{number}.png"
        (tmp_path / path).write_bytes(data)
        checksum = hashlib.sha256(data).hexdigest()
        file = File(storage_key=path, original_filename=path, mime_type="image/png", size_bytes=len(data),
                    sha256=checksum, file_type="artifact")
        db_session.add(file)
        await db_session.flush()
        artifact = ProcessingArtifact(import_job_id=job.id, file_id=file.id, stage=ImportJobStage.mineru,
                                      artifact_type="mineru_image", artifact_version=f"1:image:{number}",
                                      checksum=checksum)
        db_session.add(artifact)
        await db_session.flush()
        diagram_ids.append(artifact.id)
    await db_session.commit()
    url = f"{ROOT}/{question.id}"
    v = question.version
    old_model = {"version": v, "revision": 0, "catalog_version": CATALOG_VERSION, "outcome": "linked",
                 "links": [{**_link(), "evidence_field": "stem_text"}]}
    linked = await client.post(f"{url}/textbook/model-result", json=old_model)
    assert linked.status_code == 200, linked.text
    old = linked.json()["textbook"]
    for number, artifact_id in enumerate(diagram_ids, start=1):
        updated = await client.patch(url, json={
            "version": v, "options_json": [{"key": "A", "text": f"新选项 {number}"}],
            "figures": [{"path": f"diagram{number}.png", "artifact_id": str(artifact_id), "role": "stem"}],
        })
        assert updated.status_code == 200, updated.text
        assert updated.json()["version"] > v
        assert updated.json()["textbook"] == old
        v = updated.json()["version"]
        ref_ids = await db_session.scalars(select(QuestionFigureReference.artifact_id)
                                          .where(QuestionFigureReference.question_id == question.id))
        assert list(ref_ids) == [artifact_id]
        figure = await client.get(f"{url}/figures/{artifact_id}")
        assert figure.status_code == 200 and figure.headers["content-type"] == "image/png"
    assert (await client.post(f"{url}/textbook/model-result", json={**old_model, "revision": 1})).status_code == 409
    assert (await client.get(ROOT, params={"textbook_node": ELLIPSE})).json()["total"] == 1


async def test_shared_reader_can_correct_but_cannot_submit_model_output(clean_business_tables, client, db_session, monkeypatch):
    from app.api.dependencies import get_current_identity
    from app.main import app

    monkeypatch.setitem(app.dependency_overrides, get_current_identity,
                        lambda: Identity(user_id=USER_ID, role=UserRole.user))
    catalog = await client.get("/api/v1/textbooks/sh-hs-math")
    assert catalog.status_code == 200 and len(catalog.json()["nodes"]) == 134
    assert all(set(node) == {"id", "parent_id", "title", "type", "sort_order", "printed_page"}
               for node in catalog.json()["nodes"])
    question = await _orphan(db_session)
    url = f"{ROOT}/{question.id}/textbook"
    assert (await client.put(url, json=_payload(question.version))).status_code == 200
    result = await client.post(f"{url}/model-result", json={
        "version": question.version, "revision": 1, "catalog_version": CATALOG_VERSION,
        "outcome": "linked", "links": [{**_link(), "evidence_field": "stem_text"}],
    })
    assert result.status_code == 403


async def test_invalid_textbook_semantic_filter_does_not_call_embedding(clean_business_tables, client, monkeypatch):
    async def reject_embedding(*args):
        raise AssertionError("Invalid chapter filter called the embedding provider")

    monkeypatch.setattr("app.services.questions.queries.semantic_query", reject_embedding)
    for extra in ({"textbook_node": "invented"}, {"textbook_node": ELLIPSE, "textbook_state": "unlinked"}):
        result = await client.get(ROOT, params={"q": "椭圆", "search_mode": "semantic", **extra})
        assert result.status_code == 422
