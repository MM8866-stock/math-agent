"""卷级确认 -> 单题视觉修复 -> 人工再审 -> 原卷补题（隔离测试数据库）。"""

import hashlib
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.api import reviews as api
from app.api.dependencies import Identity, UserRole, get_current_identity
from app.main import app
from app.models import (
    CandidateStatus,
    ImportJob,
    ImportJobStage,
    ImportJobStatus,
    PaperQuestion,
    Question,
    QuestionCandidate,
    QuestionType,
)
from app.schemas.candidates import (
    PaperApproval,
    RejectCandidate,
    RejectionPatch,
    ReviewBatch,
)
from app.services.imports.recognition import (
    PIPELINE_MINERU_REGION,
    PIPELINE_ZJW_QUESTION,
)
from app.services.imports.stages import extract
from app.services.questions import regeneration, source_review
from app.services.questions.automatic_review import approve_automatically
from tests.committed_support import (  # noqa: F401
    committed_case as _committed_case,
    committed_module_baseline,
)
from tests.conftest import USER_ID
from tests.test_review_api import _make_import, _make_provisional

PNG = b"\x89PNG\r\n\x1a\nverified-test-image"
PDF = b"test-single-question-pdf"


@pytest.fixture(autouse=True)
def isolated_database(request):
    if "db_session" in request.fixturenames or "client" in request.fixturenames:
        request.getfixturevalue("committed_case")


@pytest.fixture
def materials(monkeypatch):
    bundles = {}

    def load(_db, _job, key, *, expected_hash):
        bundle = bundles[key]
        if bundle["bundle_hash"] != expected_hash:
            from app.utils.errors import BusinessError, ErrorCode

            raise BusinessError(ErrorCode.VERSION_CONFLICT, "bundle changed")
        return bundle

    from app.services.imports import question_source_bundle

    monkeypatch.setattr(question_source_bundle, "load_confirmed_bundle", load)
    monkeypatch.setattr(question_source_bundle, "read_bundle_materials", lambda *args: (PDF, [PNG]))
    monkeypatch.setattr(
        api, "try_dispatch_embedding_refresh", lambda *args, **kwargs: True
    )
    deliveries = []
    monkeypatch.setattr(
        api, "dispatch_regeneration", lambda cid, rid: deliveries.append((cid, rid))
    )
    return bundles, deliveries


async def make_paper(db, materials, count=20, pipeline=PIPELINE_MINERU_REGION):
    bundles, _ = materials
    paper, job = await _make_import(db)
    job.stage_inputs = {"pipeline_version": pipeline, "source_edition": "student"}
    job.stage_states = {"extracting_questions": {"status": "succeeded"}}
    job.stage_outputs = {"question_review": {"status": "awaiting"}}
    candidates = []
    for order in range(1, count + 1):
        key = f"{job.id}-q{order}"
        bundle = {
            "question_key": key,
            "question_no": str(order),
            "bundle_hash": hashlib.sha256(key.encode()).hexdigest(),
            "crop_pdf_sha256": hashlib.sha256(PDF).hexdigest(),
            "region_revision": 1,
            "parts": [
                {
                    "part_id": "stem",
                    "role": "question",
                    "page_no": 1,
                    "image_sha256": hashlib.sha256(PNG).hexdigest(),
                }
            ],
            "figure_assets": [],
            "answer_state": "source_absent",
            "solution_state": "source_absent",
        }
        if pipeline == PIPELINE_ZJW_QUESTION:
            from app.services.zjw.question_llm import zjw_bundle_hash

            bundle.update(
                source_type="zjw_question", crop_pdf_sha256=None, region_revision=None
            )
            bundle["parts"][0].update(page_no=None, rect=None)
            bundle["bundle_hash"] = zjw_bundle_hash(bundle)
        bundles[key] = bundle
        row = QuestionCandidate(
            import_job_id=job.id,
            source_order=order,
            question_no=str(order),
            question_type=QuestionType.subjective,
            stem_text=f"原题 {order}",
            content_fingerprint=hashlib.sha256(f"stem-{order}".encode()).hexdigest(),
            status=CandidateStatus.review_required,
            hard_gate_failed=False,
            split_evidence={
                "pipeline_version": pipeline,
                "question_key": key,
                "bundle_hash": bundle["bundle_hash"],
                "region_revision": 1,
                "materials": {
                    "image_sha256": [hashlib.sha256(PNG).hexdigest()],
                    "crop_pdf_sha256": hashlib.sha256(PDF).hexdigest(),
                },
                "problems": [],
            },
        )
        row.split_evidence = {
            **row.split_evidence,
            "content_hash": source_review.content_hash_of(row),
        }
        db.add(row)
        candidates.append(row)
    if pipeline == PIPELINE_ZJW_QUESTION:
        paper.current_result_job_id = None
        job.stage_outputs = {
            **job.stage_outputs,
            "zjw_questions": {
                "questions": {
                    key: {"bundle": bundle} for key, bundle in bundles.items()
                }
            },
        }
    else:
        job.stage_outputs = {
            **job.stage_outputs,
            "regions": {
                "revision": 1,
                "confirmed_revision": 1,
                "bundles": {
                    "active": True,
                    "questions": {
                        key: {"bundle_hash": bundle["bundle_hash"]}
                        for key, bundle in bundles.items()
                    },
                },
            },
        }
    await db.commit()
    return paper, job, candidates


def snapshot(row):
    return {
        "id": str(row.id),
        "version": row.version,
        "bundle_hash": row.split_evidence["bundle_hash"],
        "content_hash": row.split_evidence["content_hash"],
    }


async def reject(client, db, row, reason="修正分母识别"):
    result = await client.post(
        f"/api/v1/question-candidates/{row.id}/reject",
        json={**snapshot(row), "reason": reason},
    )
    assert result.status_code == 200, result.text
    assert result.json()["rejection_reason"] == reason
    await db.refresh(row)


def model_result(bundle, images, request):
    assert images == [PNG]
    assert "修正分母识别" in request[0]["content"][0]["text"]
    assert "不另编题" in request[0]["content"][0]["text"]
    return {
        "question_key": bundle["question_key"],
        "question_no": bundle["question_no"],
        "stem_markdown": "修正后的原题 $1/(x+1)$",
        "options": [],
        "answer": "模型试图补造答案",
        "solution": "模型试图补造解析",
        "formulas": [],
        "figure_refs": [],
        "source_refs": {"stem_markdown": ["stem"], "answer": [], "solution": []},
        "problems": [],
    }


@pytest.mark.asyncio
async def test_twenty_questions_only_two_repairs_then_append_without_touching_eighteen(
    client, db_session, materials
):
    paper, job, rows = await make_paper(db_session, materials)
    # 新卷尚未登记：current_result_job_id 在最后一道完成项通过前必须保持为空。
    paper.current_result_job_id = None
    await db_session.commit()
    for row in rows[-2:]:
        await reject(client, db_session, row)
    body = {
        "items": [snapshot(row) for row in rows[:-2]],
        "rejected_items": [snapshot(row) for row in rows[-2:]],
    }
    response = await client.post(
        f"/api/v1/reviews/papers/{paper.id}/approve", json=body
    )
    assert response.status_code == 200, response.text
    # 新语义：本卷还有拒绝题未修复，即使已通过 18 题也不登记试卷库。
    assert response.json() == {"approved": 18, "regeneration_queued": 2, "paper_registered": False}
    _, deliveries = materials
    assert len(deliveries) == 2
    repeat = await client.post(f"/api/v1/reviews/papers/{paper.id}/approve", json=body)
    assert repeat.status_code == 200 and repeat.json() == response.json()
    assert len(deliveries) == 2
    # 新语义：单题通过只记录审核结论，整卷还剩两道修复题未完成，因此还没有正式题目。
    await db_session.refresh(paper)
    assert paper.current_result_job_id is None
    assert (
        await db_session.scalars(
            select(PaperQuestion).where(PaperQuestion.paper_id == paper.id)
        )
    ).all() == []
    assert len((await db_session.scalars(select(Question))).all()) == 0
    for cid, generation in deliveries:
        outcome = await db_session.run_sync(
            lambda sync: regeneration.run_regeneration(
                sync, cid, generation, extractor=model_result
            )
        )
        assert outcome["status"] == "completed", outcome
        again = await db_session.run_sync(
            lambda sync: regeneration.run_regeneration(
                sync,
                cid,
                generation,
                extractor=lambda *args: pytest.fail("duplicate model call"),
            )
        )
        assert again["status"] == "completed"
    await db_session.refresh(job)
    await db_session.refresh(paper)
    children = (
        await db_session.scalars(
            select(QuestionCandidate).where(
                QuestionCandidate.import_job_id == job.id,
                QuestionCandidate.source_order < 1_000_000_000,
                QuestionCandidate.status == CandidateStatus.review_required,
            )
        )
    ).all()
    assert len(children) == 2
    assert all(
        child.answer_text is None
        and child.solution_text is None
        and child.reviewed_by is None
        for child in children
    )
    assert all(
        "human_approval" not in child.split_evidence
        and "system_approval" not in child.split_evidence
        for child in children
    )
    queue = await client.get("/api/v1/reviews/papers")
    info = queue.json()["items"][0]
    assert (
        info["total_count"],
        info["approved_count"],
        info["pending_count"],
        info["regenerated_pending_count"],
        info["rejected_count"],
    ) == (20, 18, 2, 2, 0)
    history = await client.get(
        f"/api/v1/reviews/papers/{paper.id}/candidates",
        params={"status": "history", "page_size": 100},
    )
    assert history.json()["total"] == 2
    assert (
        len(
            [
                item
                for item in history.json()["items"]
                if item["rejection_reason"] == "修正分母识别"
            ]
        )
        == 2
    )
    # 新语义：最后一题通过后自动登记。第一道修复题通过时另一道仍在复审，不登记。
    first_approved = await client.post(
        f"/api/v1/question-candidates/{children[0].id}/approve", json=snapshot(children[0])
    )
    assert first_approved.status_code == 200, first_approved.text
    await db_session.refresh(paper)
    assert paper.current_result_job_id is None
    assert (
        await db_session.scalars(
            select(PaperQuestion).where(PaperQuestion.paper_id == paper.id)
        )
    ).all() == []
    # 最后一道完成项直接建立完整 PaperQuestion 与 current_result_job_id，无需整卷 API。
    last_approved = await client.post(
        f"/api/v1/question-candidates/{children[1].id}/approve", json=snapshot(children[1])
    )
    assert last_approved.status_code == 200, last_approved.text
    await db_session.refresh(paper)
    assert paper.current_result_job_id == job.id
    relations = (
        await db_session.scalars(
            select(PaperQuestion)
            .where(PaperQuestion.paper_id == paper.id)
            .order_by(PaperQuestion.source_order)
        )
    ).all()
    assert len(relations) == 20
    assert [relation.source_order for relation in relations] == list(range(1, 21))
    # 18 道原通过题按原题序保留各自题目；两道修复题落在被拒谱系的原题序上。
    baseline = {relation.source_order: (relation.id, relation.question_id) for relation in relations}
    assert all(baseline[order][1] is not None for order in range(1, 21))
    completed = await client.get(
        "/api/v1/reviews/papers", params={"status": "completed"}
    )
    assert completed.json()["items"][0]["approved_count"] == 20
    # 重复定稿幂等：不抢回、不新增关系。
    await db_session.run_sync(lambda sync: source_review.finalize_reviewed_import(sync, job.id))
    await db_session.commit()
    await db_session.refresh(paper)
    assert paper.current_result_job_id == job.id
    assert {
        (relation.id, relation.question_id) for relation in await db_session.scalars(
            select(PaperQuestion).where(PaperQuestion.paper_id == paper.id)
        )
    } == {value for value in baseline.values()}
    # 已登记卷的后续修复只替换该谱系的原题序槽位，不动其他已通过题。
    child = children[0]
    await db_session.refresh(child)
    repair_relation = next(row for row in relations if row.candidate_id == child.id)
    repair_relation_id, previous_question_id = repair_relation.id, repair_relation.question_id
    previous_question_version = (await db_session.get(Question, previous_question_id)).version
    await reject(client, db_session, child)
    retry = await client.post(
        f"/api/v1/question-candidates/{child.id}/regenerate", json=snapshot(child)
    )
    assert retry.status_code == 200, retry.text
    cid, generation = deliveries[-1]
    outcome = await db_session.run_sync(lambda sync: regeneration.run_regeneration(sync, cid, generation, extractor=model_result))
    assert outcome["status"] == "completed", outcome
    next_child = await db_session.get(QuestionCandidate, uuid.UUID(outcome["candidate_id"]))
    accepted = await client.post(f"/api/v1/question-candidates/{next_child.id}/approve", json=snapshot(next_child))
    assert accepted.status_code == 200, accepted.text
    relation = await db_session.get(PaperQuestion, repair_relation_id, populate_existing=True)
    assert relation.candidate_id == next_child.id
    assert (await db_session.get(Question, previous_question_id)).version == previous_question_version
    await db_session.refresh(paper)
    assert paper.current_result_job_id == job.id
    relations = (await db_session.scalars(select(PaperQuestion).where(PaperQuestion.paper_id == paper.id))).all()
    assert len(relations) == 20
    # 除被再次修复的那一题序外，其余关系（含另一道修复题）保持原关系与题目不变。
    repaired_order = repair_relation.source_order
    assert all(
        baseline[relation.source_order] == (relation.id, relation.question_id)
        for relation in relations
        if relation.source_order in baseline and relation.source_order != repaired_order
    )
    # 被取代的旧拒绝候选不能再直接批准。
    old = rows[-1]
    await db_session.refresh(old)
    forbidden = await client.post(
        f"/api/v1/question-candidates/{old.id}/approve", json=snapshot(old)
    )
    assert forbidden.status_code in {409, 422}


@pytest.mark.asyncio
async def test_all_rejected_keeps_old_formal_result_and_missing_material_is_retryable(
    client, db_session, materials
):
    paper, job, rows = await make_paper(db_session, materials, count=2)
    old_job = ImportJob(
        batch_id=job.batch_id,
        paper_id=paper.id,
        job_type=job.job_type,
        status=job.status,
    )
    db_session.add(old_job)
    await db_session.flush()
    paper.current_result_job_id = old_job.id
    # Make the new result newer than the preserved result.
    old_job.created_at = datetime.now(timezone.utc) - timedelta(days=1)
    old_question = Question(
        question_type=QuestionType.subjective,
        stem_text="旧正式题",
        content_fingerprint="e" * 64,
    )
    db_session.add(old_question)
    await db_session.flush()
    relation = PaperQuestion(
        paper_id=paper.id,
        source_order=1,
        question_id=old_question.id,
        linked_by_job_id=old_job.id,
    )
    db_session.add(relation)
    await db_session.flush()
    old_relation_id = relation.id
    for row in rows:
        await reject(client, db_session, row)
    response = await client.post(
        f"/api/v1/reviews/papers/{paper.id}/approve",
        json={"items": [], "rejected_items": [snapshot(row) for row in rows]},
    )
    assert response.status_code == 200, response.text
    await db_session.refresh(paper)
    assert paper.current_result_job_id == old_job.id
    assert (
        await db_session.get(PaperQuestion, old_relation_id)
    ).question_id == old_question.id
    materials[0].pop(rows[0].split_evidence["question_key"])
    cid, generation = materials[1][0]
    failed = await db_session.run_sync(
        lambda sync: regeneration.run_regeneration(
            sync, cid, generation, extractor=model_result
        )
    )
    assert failed["status"] == "failed"
    await db_session.refresh(rows[0])
    context = await client.get(f"/api/v1/question-candidates/{cid}/review-context")
    assert context.json()["candidate"]["regeneration_status"] == "failed"
    retry = await client.post(
        f"/api/v1/question-candidates/{cid}/regenerate", json=snapshot(rows[0])
    )
    assert retry.status_code == 200 and retry.json()["regeneration_status"] == "queued"
    assert len(materials[1]) == 3
    assert generation != materials[1][-1][1]


@pytest.mark.asyncio
async def test_conflicts_snapshots_and_permission(client, db_session, materials):
    paper, job, rows = await make_paper(db_session, materials, count=2)
    other_paper, _, others = await make_paper(db_session, materials, count=1)
    for body in (
        {"items": [snapshot(rows[0])]},
        {"items": [snapshot(row) for row in [*rows, *others]]},
        {"items": [{**snapshot(rows[0]), "bundle_hash": "f" * 64}, snapshot(rows[1])]},
    ):
        bad = await client.post(f"/api/v1/reviews/papers/{paper.id}/approve", json=body)
        assert bad.status_code == 409, bad.text
        await db_session.refresh(paper)
    for row in rows:
        await db_session.refresh(row)
    await reject(client, db_session, rows[0])
    queued = await client.post(
        f"/api/v1/reviews/papers/{paper.id}/approve",
        json={"items": [snapshot(rows[1])], "rejected_items": [snapshot(rows[0])]},
    )
    assert queued.status_code == 200
    await db_session.refresh(rows[0])
    edit = await client.patch(
        f"/api/v1/question-candidates/{rows[0].id}/rejection",
        json={"version": rows[0].version, "reason": "改建议"},
    )
    assert edit.status_code == 409
    await db_session.refresh(rows[0])
    app.dependency_overrides[get_current_identity] = lambda: Identity(
        user_id=uuid.uuid4(), role=UserRole.user
    )
    hidden = await client.get("/api/v1/reviews/papers", params={"status": "all"})
    assert hidden.json()["items"] == []
    denied = await client.post(
        f"/api/v1/question-candidates/{rows[0].id}/regenerate", json=snapshot(rows[0])
    )
    assert denied.status_code == 403
    app.dependency_overrides[get_current_identity] = lambda: Identity(
        user_id=USER_ID, role=UserRole.admin
    )
    await db_session.refresh(job)
    await db_session.refresh(paper)
    cid, generation = materials[1][0]
    # A newer source result fences the old delivery before it can invoke the model.
    replacement = ImportJob(
        batch_id=job.batch_id,
        paper_id=paper.id,
        job_type=job.job_type,
        status=job.status,
        stage_inputs=job.stage_inputs,
        stage_states=job.stage_states,
    )
    db_session.add(replacement)
    await db_session.commit()
    fenced = await db_session.run_sync(
        lambda sync: regeneration.run_regeneration(
            sync,
            cid,
            generation,
            extractor=lambda *args: pytest.fail("stale model call"),
        )
    )
    assert fenced["status"] == "failed" and "原卷" in fenced["error"]


@pytest.mark.asyncio
async def test_paper_manual_approval_count_increases_only_after_human_approval(
    client, db_session, materials
):
    paper, job, rows = await make_paper(db_session, materials, count=4)
    job.stage_inputs = {**job.stage_inputs, "review_mode": "automatic"}
    await db_session.run_sync(
        lambda sync: approve_automatically(
            sync, job, rows[0], embedding_version="test", policy_version=1
        )
    )
    await db_session.commit()
    await reject(client, db_session, rows[3])

    async def counts():
        response = await client.get("/api/v1/reviews/papers", params={"status": "all"})
        assert response.status_code == 200, response.text
        item = next(row for row in response.json()["items"] if row["paper_id"] == str(paper.id))
        return (
            item["approved_count"],
            item["manual_approved_count"],
            item["pending_count"],
            item["rejected_count"],
        )

    async def list_candidates(status, page_size=20):
        response = await client.get(
            f"/api/v1/reviews/papers/{paper.id}/candidates",
            params={"status": status, "page_size": page_size},
        )
        assert response.status_code == 200, response.text
        return response.json()

    assert await counts() == (1, 0, 2, 1)
    manual = await list_candidates("manual_approved")
    assert manual["items"] == [] and manual["total"] == 0
    assert manual["paper"]["total_count"] == 4
    assert manual["paper"]["manual_approved_count"] == 0

    approved = await client.post(
        f"/api/v1/question-candidates/{rows[1].id}/approve", json=snapshot(rows[1])
    )
    assert approved.status_code == 200, approved.text
    assert await counts() == (2, 1, 1, 1)
    all_approved = await list_candidates("approved")
    assert [item["id"] for item in all_approved["items"]] == [
        str(rows[0].id),
        str(rows[1].id),
    ]
    manual = await list_candidates("manual_approved", page_size=1)
    assert [item["id"] for item in manual["items"]] == [str(rows[1].id)]
    assert manual["total"] == manual["paper"]["manual_approved_count"] == 1
    assert manual["paper"]["total_count"] == 4
    assert manual["paper"]["approved_count"] == 2


@pytest.mark.asyncio
async def test_paper_manual_approval_count_excludes_provisional_candidates(
    client, db_session
):
    paper, _, candidate, _ = await _make_provisional(db_session)
    candidate.reviewed_by = USER_ID
    await db_session.commit()

    response = await client.get("/api/v1/reviews/papers", params={"status": "all"})
    assert response.status_code == 200, response.text
    item = next(row for row in response.json()["items"] if row["paper_id"] == str(paper.id))
    assert (item["approved_count"], item["manual_approved_count"], item["pending_count"]) == (0, 0, 1)
    filtered = await client.get(
        f"/api/v1/reviews/papers/{paper.id}/candidates",
        params={"status": "manual_approved"},
    )
    assert filtered.status_code == 200, filtered.text
    result = filtered.json()
    assert result["items"] == [] and result["total"] == 0
    assert result["paper"]["pending_count"] == 1
    assert result["paper"]["manual_approved_count"] == 0


@pytest.mark.asyncio
async def test_paper_pagination_counts_and_saved_legacy_advice(
    client, db_session, materials
):
    first, _, rows = await make_paper(db_session, materials, count=3)
    second, _, _ = await make_paper(db_session, materials, count=1)
    await reject(client, db_session, rows[1])
    page1 = (await client.get("/api/v1/reviews/papers", params={"page_size": 1})).json()
    page2 = (
        await client.get("/api/v1/reviews/papers", params={"page_size": 1, "page": 2})
    ).json()
    assert page1["total"] == page2["total"] == 2
    assert page1["items"][0]["paper_id"] != page2["items"][0]["paper_id"]
    info = next(
        item
        for item in [*page1["items"], *page2["items"]]
        if item["paper_id"] == str(first.id)
    )
    assert (info["total_count"], info["pending_count"], info["rejected_count"]) == (
        3,
        2,
        1,
    )
    rejected = (
        await client.get(
            f"/api/v1/reviews/papers/{first.id}/candidates",
            params={"status": "rejected"},
        )
    ).json()
    assert (
        rejected["total"] == 1
        and rejected["items"][0]["rejection_reason"] == "修正分母识别"
    )
    patched = await client.patch(
        f"/api/v1/question-candidates/{rows[1].id}/rejection",
        json={"version": rows[1].version, "reason": " 补全建议 "},
    )
    assert (
        patched.status_code == 200 and patched.json()["rejection_reason"] == "补全建议"
    )
    assert not materials[1]


def test_nonempty_advice_and_unbounded_paper_snapshot():
    from pydantic import ValidationError

    for cls, payload in (
        (RejectCandidate, {"version": 1}),
        (RejectCandidate, {"version": 1, "reason": "  "}),
        (RejectionPatch, {"version": 1, "reason": "\t"}),
        (
            ReviewBatch,
            {"action": "reject", "items": [{"id": uuid.uuid4(), "version": 1}]},
        ),
    ):
        with pytest.raises(ValidationError):
            cls(**payload)
    assert (
        len(
            PaperApproval(
                items=[{"id": uuid.uuid4(), "version": 1} for _ in range(120)]
            ).items
        )
        == 120
    )


@pytest.mark.asyncio
async def test_zjw_paper_stays_publication_only_until_every_question_is_processed(
    client, db_session, materials, monkeypatch
):
    """只要还有拒绝待修复的题，就不登记正式关系、也不切换当前结果。"""
    from app.services.zjw import question_llm as zjw

    monkeypatch.setattr(zjw, "read_zjw_part_bytes", lambda *args, **kwargs: PNG)
    paper, job, rows = await make_paper(
        db_session, materials, count=3, pipeline=PIPELINE_ZJW_QUESTION
    )
    old = ImportJob(
        batch_id=job.batch_id,
        paper_id=paper.id,
        job_type=job.job_type,
        status=job.status,
        created_at=datetime.now(timezone.utc) - timedelta(days=1),
    )
    db_session.add(old)
    await db_session.flush()
    paper.current_result_job_id = old.id
    await db_session.commit()
    await reject(client, db_session, rows[1])
    await reject(client, db_session, rows[2])
    response = await client.post(
        f"/api/v1/reviews/papers/{paper.id}/approve",
        json={
            "items": [snapshot(rows[0])],
            "rejected_items": [snapshot(rows[1]), snapshot(rows[2])],
        },
    )
    assert response.status_code == 200, response.text
    assert response.json() == {
        "approved": 1,
        "regeneration_queued": 2,
        "paper_registered": False,
    }
    await db_session.refresh(paper)
    await db_session.refresh(job)
    assert paper.current_result_job_id == old.id
    assert (
        await db_session.scalars(
            select(PaperQuestion).where(PaperQuestion.paper_id == paper.id)
        )
    ).all() == []
    # 新语义：混合「通过 + 待修复拒绝」的新卷保持 awaiting，不写 publication_only 摘要、
    # 也不登记正式关系；已通过的单题仍成功发布，等待最后一道完成项。
    review = job.stage_outputs["question_review"]
    assert review["status"] == "awaiting"
    assert "publication_only" not in review
    assert review.get("current_result_replaced") is not True
    # 新语义：整卷还有两道拒绝待修复，已通过的那道题也不提前建正式题。
    assert len((await db_session.scalars(select(Question))).all()) == 0


@pytest.mark.asyncio
async def test_zjw_result_switches_only_after_repair_is_approved(
    client, db_session, materials, monkeypatch
):
    """拒绝题修完并通过后，组卷网卷才按原题序登记关系并切换当前结果。"""
    from app.services.zjw import question_llm as zjw

    monkeypatch.setattr(zjw, "read_zjw_part_bytes", lambda *args, **kwargs: PNG)
    paper, job, rows = await make_paper(
        db_session, materials, count=2, pipeline=PIPELINE_ZJW_QUESTION
    )
    old = ImportJob(
        batch_id=job.batch_id,
        paper_id=paper.id,
        job_type=job.job_type,
        status=job.status,
        created_at=datetime.now(timezone.utc) - timedelta(days=1),
    )
    db_session.add(old)
    await db_session.flush()
    paper.current_result_job_id = old.id
    old_question = Question(
        question_type=QuestionType.subjective,
        stem_text="原卷正式题",
        content_fingerprint="a" * 64,
    )
    db_session.add(old_question)
    await db_session.flush()
    old_relation = PaperQuestion(
        paper_id=paper.id,
        source_order=1,
        question_id=old_question.id,
        linked_by_job_id=old.id,
    )
    db_session.add(old_relation)
    await db_session.commit()
    old_relation_id = old_relation.id
    await reject(client, db_session, rows[1])
    accepted = await client.post(
        f"/api/v1/reviews/papers/{paper.id}/approve",
        json={"items": [snapshot(rows[0])], "rejected_items": [snapshot(rows[1])]},
    )
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["paper_registered"] is False
    empty = {"items": [], "rejected_items": []}
    waiting = await client.post(f"/api/v1/reviews/papers/{paper.id}/approve", json=empty)
    assert waiting.status_code == 200, waiting.text
    assert waiting.json()["paper_registered"] is False
    cid, generation = materials[1][0]
    result = await db_session.run_sync(
        lambda sync: regeneration.run_regeneration(
            sync, cid, generation, extractor=model_result
        )
    )
    assert result["status"] == "completed", result
    child = await db_session.get(QuestionCandidate, uuid.UUID(result["candidate_id"]))
    # 刚才的空确认不得缓存成跳过新生成题复审的成功回执。
    stale_empty = await client.post(f"/api/v1/reviews/papers/{paper.id}/approve", json=empty)
    assert stale_empty.status_code == 409, stale_empty.text
    await db_session.refresh(paper)
    await db_session.refresh(old)
    await db_session.refresh(child)
    await db_session.refresh(job)
    assert paper.current_result_job_id == old.id
    assert (await db_session.get(PaperQuestion, old_relation_id)) is not None
    await db_session.refresh(old_question)
    assert old_question.stem_text == "原卷正式题"
    approved = await client.post(
        f"/api/v1/question-candidates/{child.id}/approve", json=snapshot(child)
    )
    assert approved.status_code == 200, approved.text
    await db_session.refresh(paper)
    relations = (
        await db_session.scalars(
            select(PaperQuestion)
            .where(PaperQuestion.paper_id == paper.id)
            .order_by(PaperQuestion.source_order)
        )
    ).all()
    assert paper.current_result_job_id == job.id
    assert [relation.source_order for relation in relations] == [1, 2]
    assert all(relation.linked_by_job_id == job.id for relation in relations)
    assert old_relation_id not in {relation.id for relation in relations}
    assert relations[1].candidate_id == child.id
    await db_session.refresh(job)
    review = job.stage_outputs["question_review"]
    assert review["published_count"] == 2
    assert review["publication_only"] is False
    assert review["current_result_replaced"] is True
    relation_ids = {relation.id for relation in relations}
    repeated = await client.post(f"/api/v1/reviews/papers/{paper.id}/approve", json=empty)
    assert repeated.status_code == 200, repeated.text
    assert repeated.json()["paper_registered"] is True
    assert set(await db_session.scalars(
        select(PaperQuestion.id).where(PaperQuestion.paper_id == paper.id)
    )) == relation_ids


@pytest.mark.asyncio
async def test_zjw_paper_registers_relations_when_every_question_approved(
    client, db_session, materials, monkeypatch
):
    """全部通过后登记正式关系并入试卷库；重复确认保持幂等，不改题库题目内容。"""
    from app.services.zjw import question_llm as zjw

    monkeypatch.setattr(zjw, "read_zjw_part_bytes", lambda *args, **kwargs: PNG)
    paper, job, rows = await make_paper(
        db_session, materials, count=3, pipeline=PIPELINE_ZJW_QUESTION
    )
    approved = await client.post(
        f"/api/v1/reviews/papers/{paper.id}/approve",
        json={"items": [snapshot(row) for row in rows], "rejected_items": []},
    )
    assert approved.status_code == 200, approved.text
    assert approved.json() == {
        "approved": 3,
        "regeneration_queued": 0,
        "paper_registered": True,
    }
    await db_session.refresh(paper)
    relations = (
        await db_session.scalars(
            select(PaperQuestion)
            .where(PaperQuestion.paper_id == paper.id)
            .order_by(PaperQuestion.source_order)
        )
    ).all()
    assert paper.current_result_job_id == job.id
    assert [relation.source_order for relation in relations] == [1, 2, 3]
    assert [relation.question_no for relation in relations] == ["1", "2", "3"]
    question_ids = {relation.question_id for relation in relations}
    assert None not in question_ids
    stems = {
        (await db_session.get(Question, question_id)).stem_text
        for question_id in question_ids
    }
    repeated = await client.post(
        f"/api/v1/reviews/papers/{paper.id}/approve",
        json={"items": [], "rejected_items": []},
    )
    assert repeated.status_code == 200, repeated.text
    assert repeated.json() == {
        "approved": 0,
        "regeneration_queued": 0,
        "paper_registered": True,
    }
    await db_session.refresh(paper)
    again = (
        await db_session.scalars(
            select(PaperQuestion).where(PaperQuestion.paper_id == paper.id)
        )
    ).all()
    assert len(again) == 3
    assert {relation.id for relation in again} == {relation.id for relation in relations}
    assert {relation.question_id for relation in again} == question_ids
    assert {
        (await db_session.get(Question, question_id)).stem_text
        for question_id in question_ids
    } == stems


@pytest.mark.asyncio
async def test_material_version_change_during_model_does_not_publish_old_generation(
    client, db_session, materials
):
    paper, job, rows = await make_paper(db_session, materials, count=1)
    await reject(client, db_session, rows[0])
    response = await client.post(
        f"/api/v1/reviews/papers/{paper.id}/approve",
        json={"items": [], "rejected_items": [snapshot(rows[0])]},
    )
    assert response.status_code == 200
    cid, generation = materials[1][0]

    def execute(sync):
        def model(bundle, images, request):
            result = model_result(bundle, images, request)
            source = sync.get(QuestionCandidate, cid)
            source.stem_text = "并发修改原题"
            sync.commit()
            return result

        return regeneration.run_regeneration(sync, cid, generation, extractor=model)

    outcome = await db_session.run_sync(execute)
    assert outcome["status"] == "failed" and "版本" in outcome["error"]
    await db_session.refresh(job)
    candidates = (
        await db_session.scalars(
            select(QuestionCandidate).where(QuestionCandidate.import_job_id == job.id)
        )
    ).all()
    assert len(candidates) == 1 and candidates[0].stem_text == "并发修改原题"


@pytest.mark.asyncio
async def test_outbox_recovery_and_expired_running_requires_explicit_retry(
    client, db_session, materials, monkeypatch
):
    from app.tasks import question_regeneration_tasks as tasks

    paper, _, rows = await make_paper(db_session, materials, count=1)
    await reject(client, db_session, rows[0])
    queued = await client.post(
        f"/api/v1/reviews/papers/{paper.id}/approve",
        json={"items": [], "rejected_items": [snapshot(rows[0])]},
    )
    assert queued.status_code == 200
    cid, generation = materials[1][0]
    pending = await db_session.run_sync(regeneration.recoverable_requests)
    assert pending == [(str(cid), generation)]
    monkeypatch.setattr(
        tasks.regenerate_question,
        "delay",
        lambda *args: (_ for _ in ()).throw(RuntimeError("broker offline")),
    )
    assert tasks.dispatch_regeneration(cid, generation) is False
    await db_session.refresh(rows[0])
    request = {
        **rows[0].split_evidence["regeneration"],
        "status": "running",
        "started_at": (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat(),
    }
    rows[0].split_evidence = {**rows[0].split_evidence, "regeneration": request}
    await db_session.commit()
    assert await db_session.run_sync(regeneration.recoverable_requests) == []
    await db_session.refresh(rows[0])
    assert rows[0].split_evidence["regeneration"]["status"] == "failed"
    fingerprint = request["input_fingerprint"]
    retry = await client.post(
        f"/api/v1/question-candidates/{cid}/regenerate", json=snapshot(rows[0])
    )
    assert retry.status_code == 200
    await db_session.refresh(rows[0])
    new_request = rows[0].split_evidence["regeneration"]
    assert (
        new_request["id"] != generation
        and new_request["input_fingerprint"] != fingerprint
    )
    result = await db_session.run_sync(
        lambda sync: regeneration.run_regeneration(
            sync, cid, new_request["id"], extractor=model_result
        )
    )
    assert result["status"] == "completed", result


def test_zjw_real_vision_gateway_consumes_advice(monkeypatch):
    from app.services.zjw import question_llm as zjw

    bundle = {
        "question_key": "q1",
        "question_no": "1",
        "parts": [{"part_id": "stem", "role": "question"}],
        "figure_assets": [],
    }
    prepared = {
        "bundle": bundle,
        "images": [PNG],
        "assets": [],
        "repair_instruction": "审核建议：修正分母识别",
    }
    model = SimpleNamespace(
        api_url="https://example.invalid",
        api_key="test",
        model_name="test",
        max_output_tokens=500,
        api_path="/chat/completions",
        timeout_seconds=60,
        api_style="openai",
        custom_headers={},
    )
    monkeypatch.setattr(zjw, "load_frozen_model", lambda *args, **kwargs: model)
    monkeypatch.setattr(zjw, "_cancel_requested", lambda *args: False)
    calls = []

    async def chat(**kwargs):
        calls.append(kwargs)
        return {"choices": [{"message": {"content": '{"stem_markdown":"修正结果"}'}}]}

    monkeypatch.setattr(
        zjw, "get_model_http_gateway", lambda: SimpleNamespace(chat=chat)
    )
    result = extract._run_async(
        zjw._vision(
            SimpleNamespace(get=lambda *args: SimpleNamespace(stage_inputs={})),
            uuid.uuid4(),
            prepared,
        )
    )
    assert result["stem_markdown"] == "修正结果"
    content = calls[0]["messages"][0]["content"]
    assert "审核建议：修正分母识别" in content[0]["text"] and any(
        item["type"] == "image_url" for item in content
    )


def test_pdf_real_vision_gateway_consumes_advice_and_validates_absent_answers(
    monkeypatch,
):
    job = SimpleNamespace(id=uuid.uuid4(), stage_inputs={"source_edition": "student"})
    candidate = SimpleNamespace(
        stem_text="旧题干", answer_text=None, solution_text=None, split_evidence={}
    )
    bundle = {
        "question_key": "q1",
        "question_no": "1",
        "bundle_hash": "a" * 64,
        "crop_pdf_sha256": hashlib.sha256(PDF).hexdigest(),
        "parts": [
            {
                "part_id": "stem",
                "role": "question",
                "image_sha256": hashlib.sha256(PNG).hexdigest(),
            }
        ],
        "figure_assets": [],
        "answer_state": "source_absent",
        "solution_state": "source_absent",
    }
    from app.services.imports import question_source_bundle

    monkeypatch.setattr(
        question_source_bundle,
        "read_bundle_materials",
        lambda *args: (PDF, [PNG]),
    )
    model = SimpleNamespace(
        api_url="https://example.invalid",
        api_key="test",
        model_name="test",
        max_output_tokens=500,
        api_path="/chat/completions",
        timeout_seconds=60,
        api_style="openai",
        custom_headers={},
    )
    monkeypatch.setattr(extract, "load_frozen_model", lambda *args, **kwargs: model)
    calls = []

    async def chat(**kwargs):
        import json

        calls.append(kwargs)
        raw = model_result(bundle, [PNG], kwargs["messages"])
        return {"choices": [{"message": {"content": json.dumps(raw)}}]}

    monkeypatch.setattr(
        extract, "get_model_http_gateway", lambda: SimpleNamespace(chat=chat)
    )
    result = regeneration.recognize_repair(
        None, job, bundle, 1, "修正分母识别", candidate
    )
    assert result["answer"] == result["solution"] == ""
    assert "旧题干" in calls[0]["messages"][0]["content"][0]["text"]


@pytest.mark.asyncio
async def test_rejected_generated_candidate_can_start_next_round(
    client, db_session, materials
):
    paper, job, rows = await make_paper(db_session, materials, count=1)
    await reject(client, db_session, rows[0])
    start = await client.post(
        f"/api/v1/reviews/papers/{paper.id}/approve",
        json={"items": [], "rejected_items": [snapshot(rows[0])]},
    )
    assert start.status_code == 200
    cid, generation = materials[1][0]
    result = await db_session.run_sync(
        lambda sync: regeneration.run_regeneration(
            sync, cid, generation, extractor=model_result
        )
    )
    assert result["status"] == "completed"
    child = await db_session.get(QuestionCandidate, uuid.UUID(result["candidate_id"]))
    await reject(client, db_session, child)
    assert regeneration.regeneration_fields(child)["regeneration_status"] is None
    # 新语义：首次单题重生成由显式确认触发，不需要先走整卷确认，也不多发请求。
    explicit = await client.post(
        f"/api/v1/question-candidates/{child.id}/regenerate", json=snapshot(child)
    )
    assert explicit.status_code == 200, explicit.text
    assert explicit.json()["regeneration_status"] == "queued"
    assert len(materials[1]) == 2
    cid2, generation2 = materials[1][-1]
    result2 = await db_session.run_sync(
        lambda sync: regeneration.run_regeneration(
            sync, cid2, generation2, extractor=model_result
        )
    )
    assert result2["status"] == "completed"
    grandchild = await db_session.get(
        QuestionCandidate, uuid.UUID(result2["candidate_id"])
    )
    assert grandchild.split_evidence["regenerated_from_id"] == str(cid2)
    assert (
        grandchild.split_evidence["input_fingerprint"]
        != child.split_evidence["input_fingerprint"]
    )
    approved = await client.post(
        f"/api/v1/question-candidates/{grandchild.id}/approve",
        json=snapshot(grandchild),
    )
    assert approved.status_code == 200, approved.text
    await db_session.refresh(paper)
    await db_session.refresh(job)
    assert paper.current_result_job_id == job.id


@pytest.mark.asyncio
async def test_regeneration_finishes_before_original_automatic_routing_and_stays_manual(
    client, db_session, materials, monkeypatch
):
    from decimal import Decimal
    from app.models import QuestionEmbedding
    from app.services.imports import question_source_bundle
    from app.services.imports.stages import route
    from app.services.questions.automatic_review import automatic_candidate_problem, valid_system_decision
    from app.services.questions.quality_router import ReviewPolicySnapshot, route_quality

    paper, job, rows = await make_paper(db_session, materials, count=2)
    job.stage_inputs = {
        **job.stage_inputs,
        "review_mode": "automatic",
        "embedding_binding_snapshot": {"embedding_version": "test-repair-routing"},
        "review_policy_snapshot": ReviewPolicySnapshot(
            version=1, auto_approve_enabled=True,
            auto_approve_min_confidence=Decimal("0.75"),
            provisional_min_confidence=Decimal("0.5"), random_sample_rate=Decimal("0"),
        ).to_state(),
    }
    await db_session.commit()
    for row in rows:
        await reject(client, db_session, row)
    confirmed = await client.post(
        f"/api/v1/reviews/papers/{paper.id}/approve",
        json={"items": [], "rejected_items": [snapshot(row) for row in rows]},
    )
    assert confirmed.status_code == 200, confirmed.text
    child_ids = []
    for cid, generation in materials[1]:
        outcome = await db_session.run_sync(
            lambda sync: regeneration.run_regeneration(sync, cid, generation, extractor=model_result)
        )
        assert outcome["status"] == "completed", outcome
        child_ids.append(uuid.UUID(outcome["candidate_id"]))
    await db_session.refresh(job)
    job_id = job.id
    children = [await db_session.get(QuestionCandidate, cid) for cid in child_ids]
    # Persist/reload the generation barrier; ordinary quality rules would approve these results.
    policy = ReviewPolicySnapshot.from_state(job.stage_inputs["review_policy_snapshot"])
    for child in children:
        assert child.split_evidence["requires_human_review"] is True
        assert route_quality(child, policy).kind == "active"
        assert automatic_candidate_problem(child, SimpleNamespace(kind="new"), route_quality(child, policy)) == "regeneration_requires_human_review"
        db_session.add(QuestionEmbedding(
            candidate_id=child.id, embedding_model="test", embedding_dimension=1024,
            output_dtype="float32", embedding_version="test-repair-routing",
            content_hash=child.content_fingerprint, embedding=[0.0] * 1024,
        ))
    job.stage_states = {**job.stage_states, "embedding": {"status": "succeeded"}}
    await db_session.commit()
    monkeypatch.setattr(route, "assert_embedding_namespace_readable", lambda *args: None)
    monkeypatch.setattr(question_source_bundle, "read_bundle_materials", lambda *args: (PDF, [PNG]))
    await db_session.run_sync(lambda sync: route.run_route(sync, job_id))
    for child in children:
        await db_session.refresh(child)
        assert child.status is CandidateStatus.review_required and child.reviewed_by is None
        assert "system_approval" not in child.split_evidence
    assert (await db_session.scalars(select(Question))).all() == []
    # Explicit human approval succeeds, and later routing cannot rewrite that decision.
    approved = await client.post(
        f"/api/v1/question-candidates/{children[0].id}/approve", json=snapshot(children[0])
    )
    assert approved.status_code == 200, approved.text
    await db_session.refresh(children[0])
    human_snapshot = (children[0].version, children[0].reviewed_by, children[0].split_evidence.copy())
    await db_session.refresh(job)
    job.stage_states = {key: value for key, value in job.stage_states.items() if key != "routing"}
    await db_session.commit()
    await db_session.run_sync(lambda sync: route.run_route(sync, job_id))
    await db_session.refresh(children[0])
    assert children[0].status is CandidateStatus.approved
    assert (children[0].version, children[0].reviewed_by, children[0].split_evidence) == human_snapshot
    assert not valid_system_decision(children[0], job)
    # 新语义：另一道修复题仍未审完，单题通过不建正式题。
    assert len((await db_session.scalars(select(Question))).all()) == 0


@pytest.mark.parametrize("marker", ["requires_human_review", "generation_id", "regenerated_from_id"])
def test_generated_candidate_rejects_direct_automatic_publication_and_forged_decisions(marker):
    from app.services.questions.automatic_review import (
        approve_automatically, automatic_candidate_problem, system_approval_payload, valid_system_decision,
    )
    from app.services.questions.publishing import PublishingError, _require_system_approval, publish_candidate
    from app.utils.errors import BusinessError, ErrorCode

    job = SimpleNamespace(stage_inputs={"pipeline_version": PIPELINE_MINERU_REGION, "review_mode": "automatic"})
    candidate = QuestionCandidate(
        id=uuid.uuid4(), version=1, question_type=QuestionType.subjective, stem_text="可发布原题",
        status=CandidateStatus.approved, hard_gate_failed=False, split_evidence={"bundle_hash": "a" * 64},
    )
    content = source_review.content_hash_of(candidate)
    candidate.split_evidence = {
        **candidate.split_evidence, "content_hash": content, "published_question_id": str(uuid.uuid4()),
    }
    forged = system_approval_payload(candidate, policy_version=1)
    candidate.split_evidence = {**candidate.split_evidence, "system_approval": forged}
    # Unrelated ordinary candidates keep the previous system eligibility/decision behavior.
    assert valid_system_decision(candidate, job)
    assert automatic_candidate_problem(candidate, SimpleNamespace(kind="new"), SimpleNamespace(kind="active")) is None
    candidate.split_evidence = {**candidate.split_evidence, marker: True if marker == "requires_human_review" else str(uuid.uuid4())}
    candidate.reviewed_by = USER_ID
    before = candidate.split_evidence.copy()
    assert not valid_system_decision(candidate, job)
    assert automatic_candidate_problem(candidate, SimpleNamespace(kind="new"), SimpleNamespace(kind="active")) == "regeneration_requires_human_review"
    with pytest.raises(BusinessError) as denied:
        approve_automatically(None, job, candidate, embedding_version="test", policy_version=1)
    assert denied.value.code is ErrorCode.PERMISSION_DENIED
    with pytest.raises(PublishingError, match="require human review"):
        _require_system_approval(job, candidate, "active", forged)
    with pytest.raises(PublishingError, match="require human review"):
        publish_candidate(None, candidate=candidate, paper_id=uuid.uuid4(), job_id=uuid.uuid4(),
                          kind="active", embedding_version="test", system_approval=forged)
    assert candidate.split_evidence == before and candidate.reviewed_by == USER_ID


@pytest.mark.asyncio
@pytest.mark.parametrize("omitted", ["all", "partial"])
async def test_paper_confirmation_requires_full_rejected_snapshot_without_side_effects(
    client, db_session, materials, omitted
):
    paper, job, rows = await make_paper(db_session, materials, count=3)
    for row in rows[1:]:
        await reject(client, db_session, row)
    versions = {row.id: row.version for row in rows}
    response = await client.post(
        f"/api/v1/reviews/papers/{paper.id}/approve",
        json={"items": [snapshot(rows[0])], "rejected_items": [] if omitted == "all" else [snapshot(rows[1])]},
    )
    assert response.status_code == 409 and response.json()["error"]["code"] == "VERSION_CONFLICT"
    assert "拒绝修复快照" in response.json()["error"]["message"]
    for row in rows:
        await db_session.refresh(row)
        assert row.version == versions[row.id]
        assert "regeneration" not in row.split_evidence
    assert rows[0].status is CandidateStatus.review_required
    assert (await db_session.scalars(select(Question))).all() == []
    assert (await db_session.scalars(select(PaperQuestion))).all() == []
    assert materials[1] == []
    await db_session.refresh(job)
    assert not job.stage_outputs.get("paper_review_receipts")


@pytest.mark.asyncio
async def test_paper_rejected_snapshot_excludes_queued_and_includes_failed_retry(
    client, db_session, materials
):
    paper, job, rows = await make_paper(db_session, materials, count=3)
    for row in rows[1:]:
        await reject(client, db_session, row)
    queued = await client.post(
        f"/api/v1/reviews/papers/{paper.id}/approve",
        json={"items": [snapshot(rows[0])], "rejected_items": [snapshot(row) for row in rows[1:]]},
    )
    assert queued.status_code == 200, queued.text
    assert len(materials[1]) == 2
    failed_id, failed_generation = materials[1][-1]
    await db_session.run_sync(lambda sync: regeneration.persist_failure(sync, failed_id, failed_generation, "显式重试测试"))
    for row in rows:
        await db_session.refresh(row)
    body = {"items": [], "rejected_items": [snapshot(rows[2])]}
    approved = await client.post(f"/api/v1/reviews/papers/{paper.id}/approve", json=body)
    assert approved.status_code == 200, approved.text
    assert approved.json() == {"approved": 0, "regeneration_queued": 1, "paper_registered": True}
    assert len(materials[1]) == 3
    repeated = await client.post(f"/api/v1/reviews/papers/{paper.id}/approve", json=body)
    assert repeated.status_code == 200 and repeated.json() == approved.json()
    assert len(materials[1]) == 3
    await db_session.refresh(rows[1])
    assert rows[1].split_evidence["regeneration"]["status"] == "queued"
    assert rows[1].split_evidence["regeneration"]["id"] == materials[1][0][1]
    await db_session.refresh(rows[2])
    assert rows[2].split_evidence["regeneration"]["id"] != failed_generation


@pytest.mark.asyncio
@pytest.mark.parametrize("pipeline", [PIPELINE_MINERU_REGION, PIPELINE_ZJW_QUESTION])
async def test_single_candidate_can_start_first_repair_with_explicit_confirmation(
    client, db_session, materials, pipeline, monkeypatch
):
    """新语义：首次单题重生成不再被 retry_only 拦住，显式确认即可排队且仅当前题。"""
    from app.services.zjw import question_llm as zjw

    monkeypatch.setattr(zjw, "read_zjw_part_bytes", lambda *args, **kwargs: PNG)
    paper, job, rows = await make_paper(db_session, materials, count=2, pipeline=pipeline)
    await reject(client, db_session, rows[1])
    version = rows[1].version
    assert materials[1] == []
    response = await client.post(
        f"/api/v1/question-candidates/{rows[1].id}/regenerate", json=snapshot(rows[1])
    )
    assert response.status_code == 200, response.text
    assert response.json()["regeneration_status"] == "queued"
    # 首次单题修复只排队这一道题，另一道未受影响。
    assert len(materials[1]) == 1
    assert materials[1][0][0] == rows[1].id
    await db_session.refresh(rows[1])
    assert rows[1].split_evidence["regeneration"]["status"] == "queued"
    assert rows[1].split_evidence["regeneration"]["source_version"] == version
    assert rows[1].split_evidence["rejection_reason"] == "修正分母识别"
    assert rows[1].version != version
    # 未通过单题入口发布正式题，也不登记试卷关系。
    assert (await db_session.scalars(select(Question))).all() == []
    await db_session.refresh(paper)
    assert (
        await db_session.scalars(
            select(PaperQuestion).where(PaperQuestion.paper_id == paper.id)
        )
    ).all() == []
    await db_session.refresh(rows[0])

    # 已排队的同一轮请求幂等：重复调用不多发模型或 outbox。
    queued_version = rows[1].version
    repeated = await client.post(
        f"/api/v1/question-candidates/{rows[1].id}/regenerate", json=snapshot(rows[1])
    )
    assert repeated.status_code == 200, repeated.text
    await db_session.refresh(rows[1])
    assert rows[1].version == queued_version
    assert len(materials[1]) == 1

    # 另一题通过单题入口审核成功，但本卷仍有排队中的拒绝题，不登记正式关系。
    other = await client.post(
        f"/api/v1/question-candidates/{rows[0].id}/approve", json=snapshot(rows[0])
    )
    assert other.status_code == 200, other.text
    await db_session.refresh(paper)
    assert (
        await db_session.scalars(
            select(PaperQuestion).where(PaperQuestion.paper_id == paper.id)
        )
    ).all() == []
    await db_session.refresh(rows[1])
    assert rows[1].split_evidence["regeneration"]["status"] == "queued"


@pytest.mark.asyncio
async def test_zjw_empty_confirmation_backfills_legacy_publication_without_editing_questions(
    client, db_session, materials, monkeypatch
):
    from app.services.questions import review
    from app.services.zjw import question_llm as zjw

    monkeypatch.setattr(zjw, "read_zjw_part_bytes", lambda *args, **kwargs: PNG)
    paper, job, rows = await make_paper(
        db_session, materials, count=3, pipeline=PIPELINE_ZJW_QUESTION
    )
    # 模拟旧版：单题已经发布，但整卷只记 publication_only，没有正式关联。
    with monkeypatch.context() as legacy:
        legacy.setattr(review, "finalize_reviewed_import", lambda *args, _locked=None: {})
        for row in rows:
            approved = await client.post(
                f"/api/v1/question-candidates/{row.id}/approve", json=snapshot(row)
            )
            assert approved.status_code == 200, approved.text
            # 旧版单题通过即建题，这里补上当时会写下的 published_question_id 证据。
            await db_session.refresh(row)
            published = await db_session.run_sync(
                lambda sync, candidate=row: source_review.publish_approved_candidate(
                    sync, sync.get(ImportJob, candidate.import_job_id), candidate
                )
            )
            row.split_evidence = {
                **row.split_evidence,
                "published_question_id": str(published.id),
            }
            await db_session.commit()
    await db_session.refresh(job)
    job.stage_outputs = {
        **job.stage_outputs,
        "question_review": {
            "status": "finalized", "partial": False, "published_count": 3,
            "rejected_count": 0, "publication_only": True, "current_result_replaced": False,
        },
    }
    await db_session.commit()
    before = (await db_session.execute(select(Question.__table__).order_by(Question.id))).all()
    assert len(before) == 3
    assert list(await db_session.scalars(
        select(PaperQuestion).where(PaperQuestion.paper_id == paper.id)
    )) == []

    def must_not_publish(*args, **kwargs):
        pytest.fail("补登不应再次发布或修改已通过题目")

    monkeypatch.setattr(review, "publish_candidate", must_not_publish)
    empty = {"items": [], "rejected_items": []}
    registered = await client.post(f"/api/v1/reviews/papers/{paper.id}/approve", json=empty)
    assert registered.status_code == 200, registered.text
    assert registered.json() == {
        "approved": 0, "regeneration_queued": 0, "paper_registered": True,
    }
    await db_session.refresh(paper)
    assert paper.current_result_job_id == job.id
    relations = list(await db_session.scalars(
        select(PaperQuestion).where(PaperQuestion.paper_id == paper.id).order_by(PaperQuestion.source_order)
    ))
    assert [relation.candidate_id for relation in relations] == [row.id for row in rows]
    assert [relation.source_order for relation in relations] == [1, 2, 3]
    assert all(relation.linked_by_job_id == job.id for relation in relations)
    after = (await db_session.execute(select(Question.__table__).order_by(Question.id))).all()
    assert after == before  # 包含内容、版本、时间戳在内的整行逐列比较
    assert materials[1] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("rejected", [False, True])
async def test_empty_confirmation_cannot_omit_pending_or_rejected_questions(
    client, db_session, materials, rejected
):
    paper, job, rows = await make_paper(
        db_session, materials, count=1, pipeline=PIPELINE_ZJW_QUESTION
    )
    if rejected:
        await reject(client, db_session, rows[0])
    result = await client.post(
        f"/api/v1/reviews/papers/{paper.id}/approve", json={"items": [], "rejected_items": []}
    )
    assert result.status_code == 409, result.text
    await db_session.refresh(paper)
    assert paper.current_result_job_id is None
    assert materials[1] == []


@pytest.mark.asyncio
async def test_zjw_repeated_old_finalization_does_not_switch_back_from_new_result(
    client, db_session, materials, monkeypatch
):
    from app.services.zjw import question_llm as zjw

    monkeypatch.setattr(zjw, "read_zjw_part_bytes", lambda *args, **kwargs: PNG)
    paper, job, rows = await make_paper(
        db_session, materials, count=1, pipeline=PIPELINE_ZJW_QUESTION
    )
    approved = await client.post(
        f"/api/v1/reviews/papers/{paper.id}/approve",
        json={"items": [snapshot(rows[0])], "rejected_items": []},
    )
    assert approved.status_code == 200, approved.text
    newer = ImportJob(batch_id=job.batch_id, paper_id=paper.id, job_type=job.job_type, status=job.status)
    db_session.add(newer)
    await db_session.flush()
    paper.current_result_job_id = newer.id
    relation = await db_session.scalar(select(PaperQuestion).where(PaperQuestion.paper_id == paper.id))
    relation.linked_by_job_id = newer.id
    await db_session.commit()
    baseline = (await db_session.execute(
        select(PaperQuestion.__table__).where(PaperQuestion.paper_id == paper.id)
    )).all()
    for _ in range(2):
        await db_session.run_sync(lambda sync: source_review.finalize_reviewed_import(sync, job.id))
        await db_session.commit()
        await db_session.refresh(paper)
        assert paper.current_result_job_id == newer.id
        assert (await db_session.execute(
            select(PaperQuestion.__table__).where(PaperQuestion.paper_id == paper.id)
        )).all() == baseline


async def _register_by_last_approval(db, paper, job, rows, client):
    """通过真实单题 approve 逐个审完，返回最后一道的响应；不调用任何整卷 API。"""
    responses = []
    for row in rows:
        await db.refresh(row)
        response = await client.post(
            f"/api/v1/question-candidates/{row.id}/approve", json=snapshot(row)
        )
        assert response.status_code == 200, response.text
        responses.append(response)
    return responses


@pytest.mark.asyncio
async def test_last_single_approval_registers_paper_without_whole_paper_api(
    client, db_session, materials
):
    """最后一道单题 approve 直接建立完整 PaperQuestion 与 current_result_job_id，无需整卷 API。"""
    paper, job, rows = await make_paper(db_session, materials, count=3)
    paper.current_result_job_id = None
    await db_session.commit()
    await _register_by_last_approval(db_session, paper, job, rows, client)

    # 只有最后一题触发登记；此前每题都不建立关系。
    await db_session.refresh(paper)
    assert paper.current_result_job_id == job.id
    relations = (
        await db_session.scalars(
            select(PaperQuestion)
            .where(PaperQuestion.paper_id == paper.id)
            .order_by(PaperQuestion.source_order)
        )
    ).all()
    assert [relation.source_order for relation in relations] == [1, 2, 3]
    assert all(relation.linked_by_job_id == job.id for relation in relations)
    assert all(relation.question_id is not None for relation in relations)
    assert all(relation.source_evidence["review_mode"] == "human" for relation in relations)
    # 重复批准最后一道仍幂等：关系集合不变、不抢回。
    baseline = {(relation.id, relation.question_id) for relation in relations}
    last = rows[-1]
    await db_session.refresh(last)
    repeated = await client.post(
        f"/api/v1/question-candidates/{last.id}/approve", json=snapshot(last)
    )
    assert repeated.status_code == 200, repeated.text
    await db_session.refresh(paper)
    assert paper.current_result_job_id == job.id
    assert {
        (relation.id, relation.question_id)
        for relation in await db_session.scalars(
            select(PaperQuestion).where(PaperQuestion.paper_id == paper.id)
        )
    } == baseline


@pytest.mark.asyncio
async def test_last_single_approval_before_final_question_does_not_register(
    client, db_session, materials
):
    """未到最后一题时单题 approve 不登记；最后一题才建立关系。"""
    paper, job, rows = await make_paper(db_session, materials, count=3)
    paper.current_result_job_id = None
    await db_session.commit()
    for row in rows[:-1]:
        await db_session.refresh(row)
        response = await client.post(
            f"/api/v1/question-candidates/{row.id}/approve", json=snapshot(row)
        )
        assert response.status_code == 200, response.text
        await db_session.refresh(paper)
        assert paper.current_result_job_id is None
        assert (
            await db_session.scalars(
                select(PaperQuestion).where(PaperQuestion.paper_id == paper.id)
            )
        ).all() == []
    last = rows[-1]
    await db_session.refresh(last)
    final = await client.post(
        f"/api/v1/question-candidates/{last.id}/approve", json=snapshot(last)
    )
    assert final.status_code == 200, final.text
    await db_session.refresh(paper)
    assert paper.current_result_job_id == job.id
    assert len(
        (await db_session.scalars(
            select(PaperQuestion).where(PaperQuestion.paper_id == paper.id)
        )).all()
    ) == 3


@pytest.mark.asyncio
async def test_duplicate_link_can_be_the_last_completing_decision(
    client, db_session, materials
):
    """duplicate 关联也能作为最后一个完成项触发登记。"""
    paper, job, rows = await make_paper(db_session, materials, count=3)
    paper.current_result_job_id = None
    await db_session.commit()
    # 先建立一道可被关联的正式题。
    existing = Question(
        question_type=QuestionType.subjective,
        stem_text="已存在的正式题",
        content_fingerprint="f" * 64,
    )
    db_session.add(existing)
    await db_session.flush()
    for row in rows[:-1]:
        await db_session.refresh(row)
        response = await client.post(
            f"/api/v1/question-candidates/{row.id}/approve", json=snapshot(row)
        )
        assert response.status_code == 200, response.text
        await db_session.refresh(paper)
        assert paper.current_result_job_id is None
    target = rows[-1]
    await db_session.refresh(target)
    linked = await client.post(
        f"/api/v1/question-candidates/{target.id}/link-duplicate",
        json={**snapshot(target), "question_id": str(existing.id)},
    )
    assert linked.status_code == 200, linked.text
    await db_session.refresh(paper)
    assert paper.current_result_job_id == job.id
    relations = (
        await db_session.scalars(
            select(PaperQuestion)
            .where(PaperQuestion.paper_id == paper.id)
            .order_by(PaperQuestion.source_order)
        )
    ).all()
    assert [relation.source_order for relation in relations] == [1, 2, 3]
    assert relations[-1].question_id == existing.id
    assert relations[-1].source_evidence["review_decision"] == "duplicate"
    filtered = await client.get(
        f"/api/v1/reviews/papers/{paper.id}/candidates",
        params={"status": "manual_approved"},
    )
    assert filtered.status_code == 200, filtered.text
    result = filtered.json()
    assert result["total"] == result["paper"]["manual_approved_count"] == 3
    assert [item["id"] for item in result["items"]] == [str(row.id) for row in rows]
    assert result["items"][-1]["status"] == "duplicate"


@pytest.mark.asyncio
async def test_mixed_pending_and_rejected_keeps_awaiting_and_old_relations(
    client, db_session, materials
):
    """pending/rejected 混合时不新登记，且旧 PaperQuestion 与 current_result_job_id 保留。"""
    paper, job, rows = await make_paper(db_session, materials, count=3)
    old_job = ImportJob(
        batch_id=job.batch_id, paper_id=paper.id, job_type=job.job_type,
        status=job.status, created_at=datetime.now(timezone.utc) - timedelta(days=1),
    )
    db_session.add(old_job)
    await db_session.flush()
    old_question = Question(
        question_type=QuestionType.subjective, stem_text="旧正式题",
        content_fingerprint="d" * 64,
    )
    db_session.add(old_question)
    await db_session.flush()
    old_relation = PaperQuestion(
        paper_id=paper.id, source_order=1, question_id=old_question.id,
        linked_by_job_id=old_job.id,
    )
    db_session.add(old_relation)
    paper.current_result_job_id = old_job.id
    await db_session.commit()
    old_relation_id, old_question_id = old_relation.id, old_question.id
    # 只有「已通过 + 拒绝」两类结论：旧语义会把拒绝当成完成项而登记，
    # 新语义必须继续等待拒绝题修复。
    await reject(client, db_session, rows[1])
    await reject(client, db_session, rows[2])
    await db_session.refresh(rows[0])
    approved = await client.post(
        f"/api/v1/question-candidates/{rows[0].id}/approve", json=snapshot(rows[0])
    )
    assert approved.status_code == 200, approved.text
    await db_session.refresh(paper)
    await db_session.refresh(job)
    assert paper.current_result_job_id == old_job.id
    relation = await db_session.get(PaperQuestion, old_relation_id, populate_existing=True)
    assert relation is not None and relation.question_id == old_question_id
    assert (await db_session.get(Question, old_question_id)).stem_text == "旧正式题"
    assert (
        await db_session.scalars(
            select(PaperQuestion).where(PaperQuestion.paper_id == paper.id)
        )
    ).all() != [] and len(
        (await db_session.scalars(
            select(PaperQuestion).where(PaperQuestion.paper_id == paper.id)
        )).all()
    ) == 1
    review = job.stage_outputs["question_review"]
    assert review["status"] == "awaiting"
    # 被拒题排队重生成期间同样不登记。
    queued = await client.post(
        f"/api/v1/question-candidates/{rows[1].id}/regenerate", json=snapshot(rows[1])
    )
    assert queued.status_code == 200, queued.text
    await db_session.refresh(paper)
    assert paper.current_result_job_id == old_job.id
    assert (await db_session.get(PaperQuestion, old_relation_id, populate_existing=True)) is not None


@pytest.mark.asyncio
async def test_failed_rejected_stale_result_version_does_not_block_other_approval(
    client, db_session, materials
):
    """拒绝题重生成失败推进版本后，另一道题的合法 approve 不被其过期批准证据拖回滚。

    定稿必须跳过 rejected 候选的批准证据校验：保存建议/重生成会推进版本，使旧
    human_approval 相对当前候选过期；若仍校验，会把另一题刚作出的有效结论一并回滚。
    """
    paper, job, rows = await make_paper(db_session, materials, count=2)
    paper.current_result_job_id = None
    await db_session.commit()
    await reject(client, db_session, rows[1])
    # 制造过期批准证据：版本推进后旧 approval 的哈希与当前候选不再一致。
    await db_session.refresh(rows[1])
    stale = dict(rows[1].split_evidence)
    stale["human_approval"] = {
        **stale["human_approval"],
        "content_hash": "0" * 64,
        "result_version": rows[1].version + 1,
    }
    rows[1].split_evidence = stale
    await db_session.commit()
    queued = await client.post(
        f"/api/v1/question-candidates/{rows[1].id}/regenerate", json=snapshot(rows[1])
    )
    assert queued.status_code == 200, queued.text
    cid, generation = materials[1][-1]
    failed = await db_session.run_sync(
        lambda sync: regeneration.persist_failure(sync, cid, generation, "模型失败")
    )
    assert failed is not False
    await db_session.refresh(rows[1])
    assert rows[1].split_evidence["regeneration"]["status"] == "failed"
    stale_version = rows[1].split_evidence["human_approval"]["result_version"]
    assert stale_version != rows[1].version
    # 另一道题的单题 approve 成功，且不被拒绝题的过期批准证据影响。
    await db_session.refresh(rows[0])
    approved = await client.post(
        f"/api/v1/question-candidates/{rows[0].id}/approve", json=snapshot(rows[0])
    )
    assert approved.status_code == 200, approved.text
    await db_session.refresh(rows[0])
    assert rows[0].status is CandidateStatus.approved
    # 再跑一次定稿：不得因拒绝题的过期证据抛冲突，也不得登记。
    await db_session.run_sync(lambda sync: source_review.finalize_reviewed_import(sync, job.id))
    await db_session.commit()
    await db_session.refresh(paper)
    await db_session.refresh(rows[0])
    assert rows[0].status is CandidateStatus.approved
    assert paper.current_result_job_id is None
    # 新语义：另一道题仍因重生成失败待处理，单题 approve 不提前建正式题。
    assert len((await db_session.scalars(select(Question))).all()) == 0
    assert (
        await db_session.scalars(
            select(PaperQuestion).where(PaperQuestion.paper_id == paper.id)
        )
    ).all() == []


@pytest.mark.asyncio
async def test_all_rejected_keeps_rejected_summary_without_registration(
    client, db_session, materials
):
    """全拒绝保留 rejected 兼容摘要，绝不登记。"""
    paper, job, rows = await make_paper(db_session, materials, count=2)
    paper.current_result_job_id = None
    await db_session.commit()
    for row in rows:
        await reject(client, db_session, row)
    # 全拒绝时定稿保留 rejected 兼容摘要，且不建立任何关系。
    result = await db_session.run_sync(
        lambda sync: source_review.finalize_reviewed_import(sync, job.id)
    )
    await db_session.commit()
    assert result == {
        "status": "rejected",
        "partial": True,
        "published_count": 0,
        "rejected_count": 2,
    }
    await db_session.refresh(paper)
    await db_session.refresh(job)
    assert paper.current_result_job_id is None
    assert (
        await db_session.scalars(
            select(PaperQuestion).where(PaperQuestion.paper_id == paper.id)
        )
    ).all() == []
    assert job.stage_outputs["question_review"]["status"] == "rejected"
    assert job.stage_outputs["question_review"]["current_result_replaced"] is False
    # 全拒绝后显式单题重生成仍不登记。
    for row in rows:
        await db_session.refresh(row)
        response = await client.post(
            f"/api/v1/question-candidates/{row.id}/regenerate", json=snapshot(row)
        )
        assert response.status_code == 200, response.text
        await db_session.refresh(paper)
        assert paper.current_result_job_id is None
        assert (
            await db_session.scalars(
                select(PaperQuestion).where(PaperQuestion.paper_id == paper.id)
            )
        ).all() == []


@pytest.mark.asyncio
async def test_publication_only_legacy_can_register_when_all_approved(
    client, db_session, materials, monkeypatch
):
    """旧 publication_only 摘要不是登记凭证；全通过后最后一道单题仍能正常登记。

    真实旧 publication_only 摘要来自组卷网（ZJW）逐题导入，因此这里用 ZJW 流水线构造。
    """
    from app.services.questions import review
    from app.services.zjw import question_llm as zjw

    monkeypatch.setattr(zjw, "read_zjw_part_bytes", lambda *args, **kwargs: PNG)
    paper, job, rows = await make_paper(
        db_session, materials, count=2, pipeline=PIPELINE_ZJW_QUESTION
    )
    paper.current_result_job_id = None
    await db_session.commit()
    # 模拟旧版：单题已发布，但整卷只记 publication_only，没有正式关联。
    with monkeypatch.context() as legacy:
        legacy.setattr(review, "finalize_reviewed_import", lambda *args, _locked=None: {})
        for row in rows[:-1]:
            await db_session.refresh(row)
            response = await client.post(
                f"/api/v1/question-candidates/{row.id}/approve", json=snapshot(row)
            )
            assert response.status_code == 200, response.text
    await db_session.refresh(job)
    job.stage_outputs = {
        **job.stage_outputs,
        "question_review": {
            "status": "finalized", "partial": False, "published_count": 1,
            "rejected_count": 0, "publication_only": True, "current_result_replaced": False,
        },
    }
    await db_session.commit()
    await db_session.refresh(paper)
    assert paper.current_result_job_id is None
    assert (
        await db_session.scalars(
            select(PaperQuestion).where(PaperQuestion.paper_id == paper.id)
        )
    ).all() == []
    # 最后一道通过 → 建立完整关系；旧 publication_only 摘要被改写为真实登记。
    last = rows[-1]
    await db_session.refresh(last)
    final = await client.post(
        f"/api/v1/question-candidates/{last.id}/approve", json=snapshot(last)
    )
    assert final.status_code == 200, final.text
    await db_session.refresh(paper)
    await db_session.refresh(job)
    assert paper.current_result_job_id == job.id
    relations = (
        await db_session.scalars(
            select(PaperQuestion)
            .where(PaperQuestion.paper_id == paper.id)
            .order_by(PaperQuestion.source_order)
        )
    ).all()
    assert [relation.source_order for relation in relations] == [1, 2]
    assert job.stage_outputs["question_review"]["current_result_replaced"] is True
    assert job.stage_outputs["question_review"]["publication_only"] is False


@pytest.mark.asyncio
async def test_first_single_regeneration_requires_version_and_tokens_and_is_idempotent(
    client, db_session, materials
):
    """首次单题重生成的版本/材料摘要校验与幂等。"""
    paper, job, rows = await make_paper(db_session, materials, count=1)
    await reject(client, db_session, rows[0])
    target = rows[0]
    await db_session.refresh(target)
    target_id = target.id
    # 版本过期必须拒绝且无副作用。API 的 rollback 会让共享会话对象过期，
    # 因此每次预期 4xx 后显式 refresh 再取快照，避免 MissingGreenlet。
    stale = await client.post(
        f"/api/v1/question-candidates/{target_id}/regenerate",
        json={**snapshot(target), "version": target.version + 5},
    )
    assert stale.status_code == 409, stale.text
    assert materials[1] == []
    await db_session.refresh(target)
    # 材料摘要不符必须拒绝。
    forged = await client.post(
        f"/api/v1/question-candidates/{target_id}/regenerate",
        json={**snapshot(target), "bundle_hash": "f" * 64},
    )
    assert forged.status_code == 409, forged.text
    assert materials[1] == []
    await db_session.refresh(target)
    # 未授权用户不能绕过。
    app.dependency_overrides[get_current_identity] = lambda: Identity(
        user_id=uuid.uuid4(), role=UserRole.user
    )
    denied = await client.post(
        f"/api/v1/question-candidates/{target_id}/regenerate", json=snapshot(target)
    )
    assert denied.status_code == 403, denied.text
    assert materials[1] == []
    app.dependency_overrides[get_current_identity] = lambda: Identity(
        user_id=USER_ID, role=UserRole.admin
    )
    # 合法首次调用排队一次。
    await db_session.refresh(target)
    queued = await client.post(
        f"/api/v1/question-candidates/{target_id}/regenerate", json=snapshot(target)
    )
    assert queued.status_code == 200, queued.text
    assert len(materials[1]) == 1
    # 重复调用幂等：不多发模型/outbox，版本不再推进。
    await db_session.refresh(target)
    version = target.version
    repeat = await client.post(
        f"/api/v1/question-candidates/{target_id}/regenerate", json=snapshot(target)
    )
    assert repeat.status_code == 200, repeat.text
    await db_session.refresh(target)
    assert target.version == version
    assert len(materials[1]) == 1
    assert target.split_evidence["regeneration"]["status"] == "queued"


@pytest.mark.asyncio
async def test_ai_review_running_paper_hidden_until_routing_completes(
    client, db_session, materials
):
    """启用 AI 审核的导入任务在 AI 审核与分流完成前，不得提前出现在审核中心与待审角标中。"""
    from app.services.questions.paper_review import count_actionable_review_papers

    admin = Identity(user_id=USER_ID, role=UserRole.admin)
    paper, job, rows = await make_paper(db_session, materials, count=2, pipeline=PIPELINE_ZJW_QUESTION)
    paper.current_result_job_id = None
    job.status = ImportJobStatus.running
    job.current_stage = ImportJobStage.embedding
    job.stage_inputs = {**job.stage_inputs, "ai_review": {"schema": "question-ai-review-v1"}}
    job.stage_states = {
        "extracting_questions": {"status": "succeeded"},
        "ai_review": {"status": "running"},
    }
    await db_session.commit()

    async def assert_visible(*, expected: bool) -> None:
        for filter_status in ("actionable", "all"):
            papers_resp = await client.get("/api/v1/reviews/papers", params={"status": filter_status})
            assert papers_resp.status_code == 200, papers_resp.text
            ids = {item["paper_id"] for item in papers_resp.json()["items"]}
            assert (str(paper.id) in ids) is expected
        assert await count_actionable_review_papers(db_session, admin) == (1 if expected else 0)
        cand_resp = await client.get(f"/api/v1/reviews/papers/{paper.id}/candidates")
        assert cand_resp.status_code == 200, cand_resp.text
        if expected:
            assert cand_resp.json()["total"] == len(rows)
        else:
            assert cand_resp.json()["items"] == [] and cand_resp.json()["total"] == 0

    await assert_visible(expected=False)

    # AI 审核刚完成但向量/分流尚未结束时，依然不可见。
    job.stage_states = {
        "extracting_questions": {"status": "succeeded"},
        "ai_review": {"status": "succeeded"},
        "embedding": {"status": "running"},
    }
    await db_session.commit()
    await assert_visible(expected=False)

    # 分流完成后立即进入审核中心列表、待审角标与候选队列。
    job.status = ImportJobStatus.succeeded
    job.current_stage = ImportJobStage.routing
    job.stage_states = {
        "extracting_questions": {"status": "succeeded"},
        "ai_review": {"status": "succeeded"},
        "embedding": {"status": "succeeded"},
        "routing": {"status": "succeeded"},
    }
    await db_session.commit()
    await assert_visible(expected=True)


@pytest.mark.asyncio
async def test_english_manual_kind_requires_source_tokens_and_written_class(client, db_session, materials):
    paper, job, rows = await make_paper(db_session, materials, count=1)
    paper.subject = "english"
    job.stage_inputs = {**job.stage_inputs, "subject": "english"}
    row = rows[0]
    await db_session.commit()
    payload = snapshot(row)
    url = "/api/v1/question-candidates/" + payload.pop("id")
    assert (await client.patch(url, json={**payload, "english_question_kind": "speaking"})).status_code in (400, 422)
    missing = await client.patch(url, json={"version": payload["version"], "english_question_kind": "translation"})
    assert missing.status_code in (400, 409, 422)
    saved = await client.patch(url, json={**payload, "english_question_kind": "translation"})
    assert saved.status_code == 200, saved.text
    assert saved.json()["english_question_kind"] == "translation"
    await db_session.refresh(row)
    assert row.split_evidence["english_question_kind"] == "translation"
    assert row.split_evidence["requires_human_review"] is True
    assert row.status == CandidateStatus.review_required
    overwrite = await client.patch(url, json={**payload, "version": row.version, "english_question_kind": "guided_writing"})
    assert overwrite.status_code in (400, 409, 422)


def test_english_zjw_regeneration_preserves_written_kind(monkeypatch):
    from app.services.zjw import question_llm as zjw

    monkeypatch.setattr(zjw, "read_zjw_part_bytes", lambda *args: PNG)
    job = SimpleNamespace(stage_inputs={"subject": "english", "source_edition": "student",
                                       "pipeline_version": PIPELINE_ZJW_QUESTION})
    candidate = SimpleNamespace(stem_text="Old", answer_text="", solution_text="", split_evidence={})
    bundle = {"question_key": "q11", "question_no": "11", "source_type": "zjw_question",
              "parts": [{"part_id": "stem", "role": "question"}], "figure_assets": [],
              "bundle_hash": "f" * 64, "answer_state": "source_absent", "solution_state": "source_absent"}

    def extractor(bundle, images, request):
        assert "english_question_kind" in request[0]["content"][0]["text"]
        return {**model_result(bundle, images, request), "stem_markdown": "Write about your school.",
                "asset_decisions": [], "english_question_kind": "guided_writing"}

    result = regeneration.recognize_repair(None, job, bundle, 11, "修正分母识别", candidate, extractor=extractor)
    assert result["english_question_kind"] == "guided_writing"
    assert result["source_order"] == 11
