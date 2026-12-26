"""部分登记后的后续操作走真实链路：遗留题仍算未审完、可单题重审补入，已登记题可经重生成替换原题序。

不替换批准凭证、正式题发布与来源核验；只有模型调用用替身。
"""

import asyncio
from copy import deepcopy
import uuid

import pytest
from sqlalchemy import select

from app.api.dependencies import Identity, UserRole
from app.models import CandidateStatus, ImportBatch, ImportJob, PaperQuestion, QuestionCandidate
from app.utils.errors import BusinessError
from app.services.imports import ai_review
from app.services.imports.ai_review_recovery import can_retry_candidate_ai_review, retry_candidate_ai_review
from app.services.imports.batches import batch_manifest
from app.services.questions.paper_review import count_actionable_review_papers, finalize_paper_partial
from app.services.questions.regeneration import queue_regeneration, run_regeneration
from app.services.questions.review import approve_candidate, candidate_for_mutation, reject_candidate, update_candidate
from tests.conftest import TestSessionLocal, USER_ID
from tests.test_ai_review_zjw_flow import _embed_and_route, _zjw_v7_response
from tests.test_zjw_reference_review import _extract, _verified as _legacy_verified, frozen as base_frozen  # noqa: F401
from tests.test_zjw_solution_batches import db as db  # noqa: F401
from tests.test_zjw_solution_mineru import _block

ADMIN = Identity(user_id=USER_ID, role=UserRole.admin)


@pytest.fixture(name="frozen")
def _adjudicate_frozen(base_frozen):  # noqa: F811
    config = deepcopy(base_frozen)
    config["ai_review"]["secondary_review_policy"] = "adjudicate-v1"
    return config


def _verified(request):
    if request.get("adjudication_mode") == "adjudicate-v1":
        return {**_zjw_v7_response(request), "solution_figure_required": False}
    return _legacy_verified(request)


def _route(session, job_id):
    """只跑向量与分流；审核由用例用替身单独驱动。"""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("app.services.imports.ai_review.run_ai_review", lambda *_a, **_k: None)
        _embed_and_route(session, job_id)


def _import_with_timeout(db, monkeypatch, frozen, count, broken_index):
    """导入 count 题，让第 broken_index 题审核超时，经单题隔离后留待处理。"""
    job, candidates = _extract(db, monkeypatch, frozen, [_block("text", i) for i in range(count)], count)
    broken = candidates[broken_index]

    def reviewer(request):
        if request["candidate_id"] == str(broken.id):
            raise TimeoutError("simulated review timeout")
        return _zjw_v7_response(request)

    ai_review.run_ai_review(db, job.id, reviewer=reviewer, post_repair_verifier=_verified)
    _route(db, job.id)
    db.expire_all()
    return job, candidates


def _relations(db, job):
    return {
        row.source_order: (row.candidate_id, row.question_id)
        for row in db.scalars(select(PaperQuestion).where(PaperQuestion.paper_id == job.paper_id))
    }


async def _register_partially(job):
    async with TestSessionLocal() as session:
        result = await finalize_paper_partial(session, ADMIN, job.paper_id)
        await session.commit()
    return result


def test_registered_question_is_edited_in_the_bank_unless_solution_backfill(db, frozen, monkeypatch):
    job, (c1, c2, c3) = _import_with_timeout(db, monkeypatch, frozen, 3, 2)

    async def edit(candidate_id, text):
        async with TestSessionLocal() as session:
            candidate = await candidate_for_mutation(session, candidate_id, ADMIN)
            evidence = candidate.split_evidence
            await update_candidate(
                session, candidate=candidate, values={"stem_text": text}, identity=ADMIN,
                bundle_hash=evidence["bundle_hash"], content_hash=evidence["content_hash"],
            )
            await session.commit()

    async def run():
        await _register_partially(job)
        with pytest.raises(BusinessError, match="请到题库中修改"):
            await edit(c1.id, "已登记题的新题干")
        await edit(c3.id, "遗留题补录的题干")
        async with TestSessionLocal() as session:
            backfilled = await session.get(QuestionCandidate, c2.id)
            backfilled.split_evidence = {**backfilled.split_evidence, "zjw_solution_backfill": {}}
            await session.commit()
        await edit(c2.id, "回填复审时修订的题干")

    asyncio.run(run())
    db.expire_all()
    assert db.get(QuestionCandidate, c1.id).status is CandidateStatus.approved
    assert db.get(QuestionCandidate, c2.id).stem_text == "回填复审时修订的题干"
    assert db.get(QuestionCandidate, c3.id).stem_text == "遗留题补录的题干"


def test_held_question_stays_unfinished_and_can_be_rereviewed_into_the_paper(db, frozen, monkeypatch):
    job, (c1, c2, c3) = _import_with_timeout(db, monkeypatch, frozen, 3, 2)

    async def register_and_check():
        result = await _register_partially(job)
        assert (result["status"], result["published_count"], result["held_count"]) == ("pending", 2, 1)
        async with TestSessionLocal() as session:
            current = await session.get(ImportJob, job.id)
            held = await session.get(QuestionCandidate, c3.id)
            assert await count_actionable_review_papers(session, ADMIN) == 1
            manifest = await batch_manifest(session, await session.get(ImportBatch, current.batch_id))
            assert manifest["counts"].get("completed", 0) == 0
            assert await can_retry_candidate_ai_review(session, held, current, identity=ADMIN) is True
        async with TestSessionLocal() as session:
            await retry_candidate_ai_review(session, candidate_id=c3.id, operation_id=uuid.uuid4(), identity=ADMIN)
            await session.commit()

    asyncio.run(register_and_check())
    db.expire_all()
    before = _relations(db, job)
    assert sorted(before) == [1, 2]

    ai_review.run_ai_review(db, job.id, reviewer=_zjw_v7_response, post_repair_verifier=_verified)
    _route(db, job.id)
    db.expire_all()

    after = _relations(db, job)
    assert sorted(after) == [1, 2, 3]
    assert {order: after[order] for order in before} == before
    review = db.get(ImportJob, job.id).stage_outputs["question_review"]
    assert (review["status"], review["partial"], review["held_count"]) == ("finalized", False, 0)


def test_regenerated_question_takes_over_the_registered_slot(db, frozen, monkeypatch):
    job, (c1, _c2) = _import_with_timeout(db, monkeypatch, frozen, 2, 1)
    asyncio.run(_register_partially(job))
    db.expire_all()
    old_question_id = _relations(db, job)[1][1]

    async def reject_and_queue():
        async with TestSessionLocal() as session:
            row = await candidate_for_mutation(session, c1.id, ADMIN)
            evidence = row.split_evidence
            await reject_candidate(session, candidate=row, reason="题干漏了条件", identity=ADMIN,
                                   bundle_hash=evidence["bundle_hash"], content_hash=evidence["content_hash"])
            await session.commit()
        async with TestSessionLocal() as session:
            row = await candidate_for_mutation(session, c1.id, ADMIN)
            evidence = row.split_evidence
            assert await queue_regeneration(session, row, ADMIN, bundle_hash=evidence["bundle_hash"],
                                            content_hash=evidence["content_hash"])
            await session.commit()
            return row.split_evidence["regeneration"]["id"]

    generation_id = asyncio.run(reject_and_queue())
    db.expire_all()

    def extractor(bundle, _images, _request):
        return {
            "question_key": bundle["question_key"], "stem_markdown": "重生成后的第 1 题题干",
            "answer": "42", "solution": "重生成后的解析", "figure_refs": [],
            "asset_decisions": [{"figure_id": asset["figure_id"], "kind": "ignore"}
                                for asset in bundle.get("figure_assets") or []
                                if asset.get("kind") != "zjw_solution_crop"],
            "source_refs": {"stem_markdown": ["stem"], "answer": ["answer"], "solution": ["answer"]},
        }

    outcome = run_regeneration(db, c1.id, generation_id, extractor=extractor)
    assert outcome["status"] == "completed", outcome
    child_id = uuid.UUID(outcome["candidate_id"])

    async def approve_child():
        async with TestSessionLocal() as session:
            child = await candidate_for_mutation(session, child_id, ADMIN)
            evidence = child.split_evidence
            await approve_candidate(session, candidate=child, identity=ADMIN,
                                    bundle_hash=evidence["bundle_hash"], content_hash=evidence["content_hash"])
            await session.commit()

    asyncio.run(approve_child())
    db.expire_all()

    after = _relations(db, job)
    assert after[1][0] == child_id and after[1][1] != old_question_id
