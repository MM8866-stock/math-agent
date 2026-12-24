"""正式题按组卷网来源题次留存完整解析，使用隔离数据库和临时 PNG。"""

import uuid

import pytest
from sqlalchemy import delete, select

from app.config import settings
from app.models import (
    File, ImportJob, ImportJobStatus, PaperQuestion, ProcessingArtifact, Question, QuestionCandidate,
    QuestionSolutionSource, QuestionType,
)
from app.services.questions.solution_sources import backfill_solution_sources, bind_solution_source
from app.services.questions.source_review import _finalize_zjw_import
from app.utils.errors import BusinessError, ErrorCode
from tests import test_zjw_solution_figures as figures
from tests.committed_support import committed_case, committed_module_baseline  # noqa: F401
from tests.test_zjw_solution_figures import _snapshot, _tokens
from tests.test_zjw_solution_mineru import _rgb_png

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("committed_case", "no_outbound_model_calls")]


async def _paper(db, monkeypatch, tmp_path, index=1):
    png = _rgb_png(index)
    monkeypatch.setattr(figures, "_png", lambda: png)
    paper, rows = await figures._seed(db, monkeypatch, tmp_path)
    paper.paper_title = f"原解析试卷 {index}"
    await db.commit()
    return paper, rows, png


async def _decide(client, row, action, **values):
    snapshot = await _snapshot(client, row.id)
    response = await client.post(
        f"/api/v1/question-candidates/{row.id}/{action}", json={**_tokens(snapshot), **values},
    )
    assert response.status_code == 200, response.text


async def _sources(client, question_id):
    response = await client.get(f"/api/v1/questions/{question_id}/solution-sources")
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["has_zjw_annotated_source"] is True
    return data["items"]


async def _assert_png(client, question_id, source_id, png):
    image = await client.get(f"/api/v1/questions/{question_id}/solution-sources/{source_id}/image")
    assert image.status_code == 200
    assert image.headers["content-type"] == "image/png"
    assert "no-store" in image.headers["cache-control"]
    assert image.headers["x-content-type-options"] == "nosniff"
    assert image.content == png


async def _shared_question(db):
    question = Question(question_type=QuestionType.subjective, stem_text="共享正式题", content_fingerprint="a" * 64)
    db.add(question)
    await db.commit()
    return question.id


async def test_partial_publish_keeps_source(client, db_session, monkeypatch, tmp_path):
    paper, (first, second), png = await _paper(db_session, monkeypatch, tmp_path)
    question_id = await _shared_question(db_session)
    await _decide(client, first, "link-duplicate", question_id=str(question_id))
    await _decide(client, second, "reject", reason="题干不全")
    assert await db_session.scalar(select(PaperQuestion.id)) is None
    # 当前部分拒绝的审核仍在等待，未定稿候选不公开原图。
    response = await client.get(f"/api/v1/questions/{question_id}/solution-sources")
    assert response.status_code == 200, response.text
    assert response.json()["items"] == []
    # 单独覆盖历史兼容分支，保留仅发布题目、未登记 PaperQuestion 的来源。
    await db_session.refresh(first)
    job = await db_session.get(ImportJob, first.import_job_id)
    question = await db_session.get(Question, question_id)
    await db_session.run_sync(_finalize_zjw_import, job, paper, {}, [(first, question)], 1)
    await db_session.commit()
    assert await db_session.scalar(select(PaperQuestion.id)) is None
    [item] = await _sources(client, question_id)
    assert item == {
        "id": item["id"], "paper_id": str(paper.id), "paper_title": paper.paper_title,
        "source_order": 1, "question_no": "1",
    }
    await _assert_png(client, question_id, item["id"], png)


async def test_shared_question_two_papers(client, db_session, monkeypatch, tmp_path):
    question_id = await _shared_question(db_session)
    expected = {}
    for index in (1, 2):
        paper, (first, second), png = await _paper(db_session, monkeypatch, tmp_path, index)
        await _decide(client, first, "link-duplicate", question_id=str(question_id))
        await _decide(client, second, "approve")
        expected[str(paper.id)] = png
    items = await _sources(client, question_id)
    assert len(items) == len({item["id"] for item in items}) == 2
    assert {item["paper_id"] for item in items} == set(expected)
    response = await client.post("/api/v1/papers/batch-delete", json={"paper_ids": [items[0]["paper_id"]]})
    assert response.status_code == 200 and response.json()["failed_count"] == 1, response.text
    assert "RESOURCE_IN_USE" in response.text
    for item in items:
        await _assert_png(client, question_id, item["id"], expected[item["paper_id"]])


async def test_same_paper_two_occurrences(client, db_session, monkeypatch, tmp_path):
    question_id = await _shared_question(db_session)
    paper, rows, _ = await _paper(db_session, monkeypatch, tmp_path)
    for row in rows:
        await _decide(client, row, "link-duplicate", question_id=str(question_id))
    items = await _sources(client, question_id)
    by_order = {item["source_order"]: item["id"] for item in items}
    assert len(items) == len(set(by_order.values())) == 2
    response = await client.get(f"/api/v1/papers/{paper.id}/questions")
    assert response.status_code == 200, response.text
    occurrences = response.json()["items"]
    assert [item["source_order"] for item in occurrences] == [1, 2]
    for item in occurrences:
        assert item["has_zjw_annotated_source"] is True
        assert item["solution_source_id"] == by_order[item["source_order"]]


@pytest.fixture
async def published(client, db_session, monkeypatch, tmp_path):
    paper, rows, png = await _paper(db_session, monkeypatch, tmp_path)
    for row in rows:
        await _decide(client, row, "approve")
    sources = [
        await db_session.scalar(select(QuestionSolutionSource).where(QuestionSolutionSource.candidate_id == row.id))
        for row in rows
    ]
    assert all(sources)
    return paper, rows[0].import_job_id, sources, png


async def test_cross_question_source_denied(client, published):
    _, _, (first, second), png = published
    assert first.question_id != second.question_id
    question_id, source_id = first.question_id, first.id
    denied = await client.get(f"/api/v1/questions/{second.question_id}/solution-sources/{first.id}/image")
    assert denied.status_code == 404 and png not in denied.content
    await _assert_png(client, question_id, source_id, png)


async def test_solution_sources_require_login(unauthenticated_client, monkeypatch):
    monkeypatch.setattr(settings, "AUTH_BYPASS_FOR_TEST", False)
    base = f"/api/v1/questions/{uuid.uuid4()}/solution-sources"
    for path in (base, f"{base}/{uuid.uuid4()}/image"):
        assert (await unauthenticated_client.get(path)).status_code == 401


@pytest.mark.parametrize("damage", ["digest", "size", "mime_type", "missing"])
async def test_corrupt_png_rejected(client, db_session, published, damage):
    _, _, (source, _), png = published
    question_id, source_id = source.question_id, source.id
    artifact = await db_session.get(ProcessingArtifact, source.artifact_id)
    record = await db_session.get(File, artifact.file_id)
    path = settings.STORAGE_ROOT / record.storage_key
    if damage == "digest":
        path.write_bytes(png[:-1] + bytes([png[-1] ^ 1]))
    elif damage == "size":
        record.size_bytes += 1
    elif damage == "mime_type":
        record.mime_type = "text/html"
    else:
        path.unlink()
    await db_session.commit()
    response = await client.get(f"/api/v1/questions/{question_id}/solution-sources/{source_id}/image")
    assert response.status_code == 404
    assert str(path) not in response.text
    await _sources(client, question_id)


async def test_referenced_source_survives_cleanup(client, published):
    _, job_id, (source, _), png = published
    question_id, source_id = source.question_id, source.id
    response = await client.delete(f"/api/v1/imports/{job_id}")
    assert response.status_code == 409, response.text
    assert "RESOURCE_IN_USE" in response.text
    await _assert_png(client, question_id, source_id, png)


async def test_delete_unshared_paper_releases_sources(client, db_session, published):
    paper, _, sources, _ = published
    ids = [source.id for source in sources]
    response = await client.post("/api/v1/papers/batch-delete", json={"paper_ids": [str(paper.id)]})
    assert response.status_code == 200 and response.json()["deleted_count"] == 1, response.text
    assert await db_session.scalar(select(QuestionSolutionSource.id).where(QuestionSolutionSource.id.in_(ids))) is None


async def test_backfill_twice(client, db_session, published, monkeypatch, sync_session_factory):
    from app.services.questions.solution_sources import backfill_solution_sources
    from scripts import backfill_zjw_solution_sources as cli

    paper, _, (source, _), png = published
    question_id = source.question_id
    await db_session.execute(delete(QuestionSolutionSource))
    await db_session.commit()
    assert await _sources(client, question_id) == []
    listing = (await client.get(f"/api/v1/papers/{paper.id}/questions")).json()["items"]
    assert all(row["has_zjw_annotated_source"] and row["solution_source_id"] is None for row in listing)
    monkeypatch.setattr(cli, "SyncSessionLocal", sync_session_factory)
    monkeypatch.setattr(cli.sys, "argv", ["backfill", "--a"])
    with pytest.raises(SystemExit) as abbreviated:
        cli.main()
    assert abbreviated.value.code != 0
    monkeypatch.setattr(cli.sys, "argv", ["backfill"])
    cli.main()
    preview = await db_session.run_sync(backfill_solution_sources)
    assert preview["eligible"] == 2 and preview["inserted"] == 0
    assert await db_session.scalar(select(QuestionSolutionSource.id)) is None
    applied = await db_session.run_sync(backfill_solution_sources, apply=True)
    assert applied["inserted"] == 2
    await db_session.commit()
    repeated = await db_session.run_sync(backfill_solution_sources, apply=True)
    assert repeated["inserted"] == 0 and repeated["existing"] == 2
    [item] = await _sources(client, question_id)
    await _assert_png(client, question_id, item["id"], png)


async def test_failed_job_with_only_source_references_is_not_pruned(client, db_session, monkeypatch, tmp_path):
    from app.services.imports.deletion import prune_superseded_failed_jobs_sync

    question_id = await _shared_question(db_session)
    paper, rows, png = await _paper(db_session, monkeypatch, tmp_path)
    for row in rows:
        await _decide(client, row, "link-duplicate", question_id=str(question_id))
    [source, _] = await _sources(client, question_id)
    job_id = rows[0].import_job_id
    paper.current_result_job_id = None
    await db_session.execute(delete(PaperQuestion))
    job = await db_session.get(ImportJob, job_id)
    job.status = ImportJobStatus.failed
    await db_session.commit()
    summary = await db_session.run_sync(prune_superseded_failed_jobs_sync, paper_id=paper.id, keep_job_id=uuid.uuid4())
    assert summary.deleted_jobs == 0
    await db_session.commit()
    response = await client.delete(f"/api/v1/import-jobs/{job_id}/result")
    assert response.status_code == 409 and "RESOURCE_IN_USE" in response.text
    await _assert_png(client, question_id, source["id"], png)


async def test_v6_reframe_publish_and_edit_keep_original(client, db_session, sync_session_factory, monkeypatch, tmp_path):
    """离线走完转写、定位、独立复审、人工框选、审核、重复关联和正式题编辑。"""
    import asyncio
    import hashlib

    from cryptography.fernet import Fernet

    from app.models import CandidateStatus, QuestionCandidate
    from app.services.imports.ai_review import run_ai_review
    from app.services.imports.ai_review_contract import review_echo_token
    from app.services.imports.ai_review_transcription_v7 import TRANSCRIPTION_V7_SCHEMA
    from app.services.zjw.question_llm import normalize_png
    from tests.test_ai_review_zjw_flow import _embed_and_route, _seed_embedding_binding, _seed_review_binding
    from tests.test_zjw_solution_batches import _setup
    from tests.test_zjw_solution_mineru import _block

    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    monkeypatch.setattr(settings, "MINERU_MODEL_VERSION", "vlm")
    monkeypatch.setattr(settings, "MINERU_TOKEN", "offline-test-token")
    monkeypatch.setattr(settings, "MODEL_SECRET_ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setattr("app.api.questions.dispatch_question_embedding_refresh.delay", lambda *_a, **_kw: None)

    def matched(request):
        return {
            "schema_version": TRANSCRIPTION_V7_SCHEMA,
            "echo_token": review_echo_token(request),
            "inspected_image_ids": [image["image_id"] for image in request["images"]],
            "material": "complete",
            "fields": {field: "match" if request["candidate"].get(field) else "absent" for field in (
                "stem_text", "options_json", "answer_text", "solution_text", "notes_text", "formulas", "figures",
            )},
        }

    def recognize_and_review():
        with sync_session_factory() as db:
            blocks = [_block("image", i, [0, 0, 500, 500]) for i in range(4)]
            blocks += [_block("image", 4, rect) for rect in figures.RECTS[:4]]
            job, calls, run = _setup(db, monkeypatch, count=5, flat_blocks=blocks, distinct_stems=True)
            _seed_embedding_binding(db)
            _seed_review_binding(db, job)
            job.stage_inputs = {
                **job.stage_inputs, "ai_review": {**job.stage_inputs["ai_review"], "response_schema": TRANSCRIPTION_V7_SCHEMA},
            }
            db.commit()
            run()
            assert calls["submit"] == [5], job.error_detail
            run_ai_review(db, job.id, reviewer=matched)
            _embed_and_route(db, job.id)
            rows = db.scalars(select(QuestionCandidate).order_by(QuestionCandidate.source_order)).all()
            assert len(rows) == 5 and len(rows[4].figures) == 4
            # 原图上即使只有一个待复核细节，独立审核通过也不能替人确认定位完整。
            assert rows[4].split_evidence["ai_review"]["status"] == "passed"
            assert rows[4].status == CandidateStatus.review_required
            assert rows[4].split_evidence["requires_human_review"] and not rows[4].split_evidence.get("system_approval")
            return job.paper_id, [row.id for row in rows]

    paper_id, ids = await asyncio.to_thread(recognize_and_review)
    rows = [await db_session.get(QuestionCandidate, row_id) for row_id in ids]
    original = normalize_png(_rgb_png(5))
    digest = hashlib.sha256(original).hexdigest()
    fifth = await _snapshot(client, ids[4])
    assert fifth["split_evidence"]["materials"]["solution_image_sha256"] == digest
    updated = await client.put(f"/api/v1/question-candidates/{ids[4]}/solution-figures", json={
        **_tokens(fifth), "image_sha256": digest, "source_part_id": "answer",
        "rects": [*figures.RECTS[:3], [100, 600, 700, 720]], "reason": "人工核对第 4 幅图边界。",
    })
    assert updated.status_code == 200, updated.text
    assert updated.json()["status"] == "review_required"
    overlap = await _shared_question(db_session)
    await _decide(client, rows[0], "link-duplicate", question_id=str(overlap))
    for row in rows[1:]:
        await _decide(client, row, "approve")
    occurrences = (await client.get(f"/api/v1/papers/{paper_id}/questions")).json()["items"]
    assert len(occurrences) == 5 and occurrences[0]["question_id"] == str(overlap)
    [duplicate] = await _sources(client, overlap)
    await _assert_png(client, overlap, duplicate["id"], normalize_png(_rgb_png(1)))
    question_id = occurrences[4]["question_id"]
    [source] = await _sources(client, question_id)
    assert source["id"] == occurrences[4]["solution_source_id"]
    await _assert_png(client, question_id, source["id"], original)
    question = (await client.get(f"/api/v1/questions/{question_id}")).json()
    edited = await client.patch(f"/api/v1/questions/{question_id}", json={
        "version": question["version"], "solution_text": "核对后重新编辑的解析正文。",
    })
    assert edited.status_code == 200, edited.text
    db_session.expire_all()
    refreshed = (await client.get(f"/api/v1/questions/{question_id}")).json()
    assert refreshed["solution_text"] == "核对后重新编辑的解析正文。"
    assert await _sources(client, question_id) == [source]
    await _assert_png(client, question_id, source["id"], original)


@pytest.mark.parametrize("evidence", ["both", "audit"])
async def test_same_job_misbound_original_is_not_disclosed(client, db_session, published, evidence):
    _, _, (first, second), png = published
    question_id, bad_id, good_id = second.question_id, first.id, second.id
    if evidence == "audit":
        await db_session.execute(delete(PaperQuestion).where(PaperQuestion.candidate_id == first.candidate_id))
    await _assert_misbound_hidden(client, db_session, first, question_id, bad_id, good_id, png)


async def _assert_misbound_hidden(client, db_session, first, question_id, bad_id, good_id, png):
    first.question_id = question_id
    await db_session.commit()
    items = await _sources(client, question_id)
    assert [item["id"] for item in items] == [str(good_id)]
    denied = await client.get(f"/api/v1/questions/{question_id}/solution-sources/{bad_id}/image")
    assert denied.status_code == 404 and png not in denied.content
    await _assert_png(client, question_id, good_id, png)


async def test_only_paper_relation_can_prove_same_job_misbinding(client, db_session, monkeypatch, tmp_path):
    from app.models import CandidateStatus

    # 模拟只有试卷关系的历史记录；真实的建题审计记录禁止删除。
    paper, rows, png = await _paper(db_session, monkeypatch, tmp_path)
    job = await db_session.get(ImportJob, rows[0].import_job_id)
    accepted = []
    for row in rows:
        row.status = CandidateStatus.approved
        question = Question(
            question_type=row.question_type, stem_text=row.stem_text,
            content_fingerprint=row.content_fingerprint, created_by_job_id=job.id,
        )
        db_session.add(question)
        accepted.append((row, question))
    await db_session.flush()
    await db_session.run_sync(_finalize_zjw_import, job, paper, {}, accepted, 0)
    await db_session.commit()
    first, second = [
        (await db_session.scalars(select(QuestionSolutionSource).where(QuestionSolutionSource.candidate_id == row.id))).one()
        for row in rows
    ]
    await _assert_misbound_hidden(client, db_session, first, second.question_id, first.id, second.id, png)


@pytest.mark.parametrize("conflict", ["relation_hash", "source_order", "answer_digest", "legacy_without_hash"])
async def test_source_identity_matches_publication(client, db_session, published, conflict):
    """同一候选的题次、题包和解析原图须与发布时的显式证据一致。"""
    paper, job_id, (source, sibling), png = published
    job = await db_session.get(ImportJob, job_id)
    candidate = await db_session.get(QuestionCandidate, source.candidate_id)
    relation = await db_session.scalar(select(PaperQuestion).where(PaperQuestion.candidate_id == candidate.id))
    question_id, source_id = source.question_id, source.id
    if conflict == "relation_hash":
        relation.source_evidence = {**relation.source_evidence, "bundle_hash": sibling.bundle_hash}
    elif conflict == "source_order":
        relation.source_order += 10
    elif conflict == "answer_digest":
        candidate.split_evidence = {
            **candidate.split_evidence,
            "materials": {**candidate.split_evidence["materials"], "solution_image_sha256": "0" * 64},
        }
    else:
        relation.source_evidence = {}
    await db_session.commit()

    items = await _sources(client, question_id)
    rows = (await client.get(f"/api/v1/papers/{paper.id}/questions")).json()["items"]
    occurrence = next(row for row in rows if row["question_id"] == str(question_id))
    assert occurrence["has_zjw_annotated_source"] is True
    await _assert_png(client, sibling.question_id, sibling.id, png)
    if conflict == "legacy_without_hash":
        assert [item["id"] for item in items] == [str(source_id)]
        assert occurrence["solution_source_id"] == str(source_id)
        await _assert_png(client, question_id, source_id, png)
        await db_session.run_sync(bind_solution_source, job, candidate, question_id)
    else:
        assert items == [] and occurrence["solution_source_id"] is None
        image = await client.get(f"/api/v1/questions/{question_id}/solution-sources/{source_id}/image")
        assert image.status_code == 404 and png not in image.content
        with pytest.raises(BusinessError) as exc:
            await db_session.run_sync(bind_solution_source, job, candidate, question_id)
        assert exc.value.code == ErrorCode.VERSION_CONFLICT

    await db_session.execute(delete(QuestionSolutionSource).where(QuestionSolutionSource.id == source_id))
    preview = await db_session.run_sync(backfill_solution_sources)
    assert preview["existing"] == 1
    assert preview["eligible"] == int(conflict == "legacy_without_hash")
    assert preview["ambiguous"] == int(conflict != "legacy_without_hash")
