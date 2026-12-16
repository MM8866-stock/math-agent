"""在隔离测试库与临时图片存储中验收组卷网解析原图手工补图。"""

import hashlib
import uuid

import pymupdf
import pytest
from sqlalchemy import select

from app.api.dependencies import Identity, UserRole, get_current_identity
from app.config import settings
from app.main import app
from app.models import (
    CandidateStatus,
    File,
    ImportBatch,
    ImportJob,
    ImportJobStage,
    ImportJobStatus,
    ImportJobType,
    Paper,
    PaperQuestion,
    ProcessingArtifact,
    Question,
    QuestionCandidate,
    QuestionType,
)
from app.services.questions.automatic_review import automatic_candidate_problem
from app.services.questions.duplicate_matcher import DuplicateDecision
from app.services.questions.quality_router import QualityDecision
from app.services.questions.source_review import approval_blockers, content_hash_of
from app.services.zjw import question_llm as pipeline
from app.services.zjw.question_llm import _bundle, _part, _persist_png
from app.services.zjw.solution_figure_detection import SOLUTION_FIGURE_FIELD
from tests.committed_support import (  # noqa: F401
    committed_case as _committed_case,
    committed_module_baseline,
)
from tests.conftest import USER_ID
from tests.test_zjw_question_mvp import make_job


pytestmark = pytest.mark.usefixtures("committed_case")

RECTS = [[100, y, 500, y + 100] for y in range(0, 1000, 200)]
MISSING = "option_figure_missing"


def _png() -> bytes:
    with pymupdf.open() as document:
        page = document.new_page(width=100, height=100)
        for index in range(5):
            top = 20 * index
            page.draw_rect(pymupdf.Rect(0, top, 100, top + 20), color=None, fill=((index + 1) / 5, 0, 0))
        return page.get_pixmap().tobytes("png")


def _tokens(row: dict) -> dict:
    return {key: row[key] for key in ("version", "bundle_hash", "content_hash")}


async def _seed(db, monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    batch = ImportBatch(created_by=USER_ID, source="zjw", input_payload={})
    paper = Paper(paper_title="解析补图验收卷", source_provider="zjw", subject="math")
    db.add_all([batch, paper])
    await db.flush()
    job = ImportJob(
        batch_id=batch.id, paper_id=paper.id, job_type=ImportJobType.initial_import,
        status=ImportJobStatus.succeeded, current_stage=ImportJobStage.routing,
        stage_inputs={"pipeline_version": "zjw-question-llm-v1", "source_edition": "annotated", "review_mode": "manual"},
        stage_states={"extracting_questions": {"status": "succeeded"}},
    )
    db.add(job)
    await db.flush()
    png = _png()
    rows = []
    question_bundles = {}
    for num in (1, 2):
        key = f"q{num:04d}"
        bundle = _bundle(
            {"question_key": key, "question_no": str(num)},
            [_part("stem", "question", png), _part("answer", "answer_solution", png)],
            [], "selected", "selected",
        )
        for part in bundle["parts"]:
            def persist(sync, part=part):
                return _persist_png(
                    sync, job, png, version=f"fixture-{key}-{part['part_id']}",
                    metadata={"part_id": part["part_id"], "question_key": key, "bundle_hash": bundle["bundle_hash"]},
                ).id

            part["image_artifact_id"] = str(await db.run_sync(persist))
        question_bundles[key] = {"bundle": bundle}
        candidate = QuestionCandidate(
            import_job_id=job.id, source_order=num, question_no=str(num), question_type=QuestionType.subjective,
            stem_text=f"第 {num} 题题干", answer_text="答案", solution_text="解析", figures=[],
            content_fingerprint=hashlib.sha256(key.encode()).hexdigest(),
            status=CandidateStatus.review_required,
        )
        candidate.split_evidence = {
            "source_type": "zjw_question", "pipeline_version": "zjw-question-llm-v1", "question_key": key,
            "bundle_hash": bundle["bundle_hash"], "content_hash": content_hash_of(candidate),
            "materials": {"image_sha256": [part["image_sha256"] for part in bundle["parts"]]},
            "figure_refs": [], "problems": [],
            "ai_review": {"status": "needs_review", "content_hash": content_hash_of(candidate)},
        }
        db.add(candidate)
        rows.append(candidate)
    job.stage_outputs = {"zjw_questions": {"questions": question_bundles}}
    await db.commit()
    return paper, rows


async def _snapshot(client, candidate_id):
    prefix = f"/api/v1/question-candidates/{candidate_id}"
    response = await client.get(prefix + "/review-context")
    assert response.status_code == 200, response.text
    return response.json()["candidate"]


def _selection(row: dict, rects=RECTS) -> dict:
    return {
        **_tokens(row), "source_part_id": "answer", "image_sha256": hashlib.sha256(_png()).hexdigest(),
        "rects": rects, "reason": "对照解析原图框选。",
    }


@pytest.mark.asyncio
async def test_solution_crops_change_approval_revision_and_publish_in_order(
    client, db_session, monkeypatch, tmp_path, no_outbound_model_calls,
):
    paper, (candidate, sibling) = await _seed(db_session, monkeypatch, tmp_path)
    paper_id, candidate_id, sibling_id = paper.id, candidate.id, sibling.id
    prefix = f"/api/v1/question-candidates/{candidate_id}"
    before = await _snapshot(client, candidate_id)
    saved = await client.put(prefix + "/solution-figures", json=_selection(before))
    assert saved.status_code == 200, saved.text
    row = saved.json()
    assert row["status"] == "review_required"
    assert row["version"] > before["version"] and row["content_hash"] != before["content_hash"]
    assert row["bundle_hash"] == before["bundle_hash"]
    assert row["split_evidence"]["ai_review"]["status"] == "stale"
    figures = row["figures"]
    assert [figure["role"] for figure in figures] == ["solution"] * 5
    actual_colors = []
    for figure in figures:
        image = await client.get(figure["path"])
        assert image.status_code == 200, image.text
        pixels = pymupdf.Pixmap(image.content)
        assert (pixels.width, pixels.height) == (40, 10)
        actual_colors.append(pixels.pixel(20, 5)[0])
    assert actual_colors == sorted(set(actual_colors))
    materials = await client.get(prefix + "/source-comparison")
    assert materials.status_code == 200, materials.text
    assert materials.json()["figure_assets"] == []

    accepted = await client.post(prefix + "/approve", json=_tokens(row))
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["formal_question"] is None
    approved = await _snapshot(client, candidate_id)
    assert approved["status"] == "approved"

    edited_rects = [RECTS[-1], [100, 0, 510, 100], *RECTS[1:-1]]
    edited = await client.put(prefix + "/solution-figures", json=_selection(approved, edited_rects))
    assert edited.status_code == 200, edited.text
    updated = edited.json()
    assert updated["status"] == "review_required"
    assert not updated["split_evidence"].get("human_approval")
    assert [ref["rect"] for ref in updated["split_evidence"]["figure_refs"]] == edited_rects
    assert updated["figures"][0] == figures[-1]
    assert updated["figures"][1]["artifact_id"] != figures[0]["artifact_id"]
    assert (await client.post(prefix + "/approve", json=_tokens(approved))).status_code == 409

    # 通用候选编辑产生不完整、错序或错角色的配图时，审核仍以原图的图框引用为准。
    changed_figures = updated["figures"]
    for invalid_figures in [
        changed_figures[1:],
        changed_figures[::-1],
        [{**changed_figures[0], "role": "stem"}, *changed_figures[1:]],
    ]:
        invalid = await client.patch(prefix, json={**_tokens(updated), "figures": invalid_figures})
        assert invalid.status_code == 200, invalid.text
        blocked = await client.post(prefix + "/approve", json=_tokens(invalid.json()))
        assert blocked.status_code == 400, blocked.text
        assert "figure_asset_missing" in blocked.text
        restored = await client.put(prefix + "/solution-figures", json=_selection(invalid.json(), edited_rects))
        assert restored.status_code == 200, restored.text
        updated = restored.json()

    assert (await client.post(prefix + "/approve", json=_tokens(updated))).status_code == 200
    second = await _snapshot(client, sibling_id)
    final = await client.post(f"/api/v1/question-candidates/{sibling_id}/approve", json=_tokens(second))
    assert final.status_code == 200, final.text
    relation = await db_session.scalar(select(PaperQuestion).where(PaperQuestion.candidate_id == candidate_id))
    assert relation is not None and relation.paper_id == paper_id
    question = await db_session.get(Question, relation.question_id)
    assert [figure["artifact_id"] for figure in question.figures] == [figure["artifact_id"] for figure in updated["figures"]]
    for figure in question.figures:
        assert (await client.get(f"/api/v1/questions/{question.id}/figures/{figure['artifact_id']}")).status_code == 200


@pytest.mark.asyncio
async def test_solution_selection_requires_current_bounded_owned_source(
    client, db_session, monkeypatch, tmp_path, no_outbound_model_calls,
):
    _, (candidate, _) = await _seed(db_session, monkeypatch, tmp_path)
    candidate_id = candidate.id
    job = await db_session.get(ImportJob, candidate.import_job_id)
    bundle = job.stage_outputs["zjw_questions"]["questions"]["q0001"]["bundle"]
    answer_id = uuid.UUID(bundle["parts"][1]["image_artifact_id"])
    artifact = await db_session.get(ProcessingArtifact, answer_id)
    record = await db_session.get(File, artifact.file_id)
    answer_path = settings.STORAGE_ROOT / record.storage_key
    path = f"/api/v1/question-candidates/{candidate_id}/solution-figures"
    row = await _snapshot(client, candidate_id)
    valid = _selection(row)
    for changes, codes in [
        ({"version": row["version"] + 1}, (409,)),
        ({"content_hash": "0" * 64}, (409,)),
        ({"bundle_hash": "0" * 64}, (409,)),
        ({"image_sha256": "0" * 64}, (409,)),
        ({"source_part_id": "stem"}, (400, 422)),
        ({"rects": [[0, 1, 1001, 2]]}, (400, 422)),
        ({"rects": [[0, 2, 400, 2]]}, (400, 422)),
        ({"rects": [RECTS[0], RECTS[0]]}, (400, 422)),
    ]:
        response = await client.put(path, json={**valid, **changes})
        assert response.status_code in codes, response.text
    with monkeypatch.context() as actor:
        actor.setitem(
            app.dependency_overrides, get_current_identity,
            lambda: Identity(user_id="11111111-1111-1111-1111-111111111111", role=UserRole.user),
        )
        unauthorized = await client.put(path, json=valid)
        assert unauthorized.status_code == 403, unauthorized.text
    answer_path.write_bytes(answer_path.read_bytes() + b"corruption")
    damaged = await client.put(path, json=valid)
    assert damaged.status_code == 409, damaged.text
    assert await _snapshot(client, candidate_id) == row


def _prepared_response(question_no: int, image_labels: str, solution_crops: int) -> tuple[dict, dict]:
    question_key = f"q{question_no:04d}"
    question = {"question_key": question_key, "question_no": str(question_no)}
    png = _png()
    assets = [
        {
            "figure_id": f"{question_key}-f{index:04d}",
            "source_part_id": "stem",
            "sha256": hashlib.sha256(png).hexdigest(),
            "kind": "content_asset",
            "image": png,
        }
        for index, _ in enumerate(image_labels, start=1)
    ]
    bundle = pipeline._bundle(
        question,
        [pipeline._part("stem", "question", png), pipeline._part("answer", "answer_solution", png)],
        assets,
        "selected",
        "selected",
    )
    raw = {
        **question,
        "stem_markdown": "选择满足条件的图形。",
        "options": [{"label": label, "text": ""} for label in "ABCD"],
        "answer": "A",
        "solution": "根据坐标关系判断。",
        "formulas": [],
        "problems": [],
        "source_refs": {"stem_markdown": ["stem"], "options": ["stem"], "answer": ["answer"], "solution": ["answer"]},
        "figure_refs": [
            {"figure_id": asset["figure_id"], "source_part_id": "stem", "role": "stem", "option_label": label}
            for label, asset in zip(image_labels, assets, strict=True)
        ],
        "asset_decisions": [{"figure_id": asset["figure_id"], "kind": "figure"} for asset in assets],
        SOLUTION_FIGURE_FIELD: {
            "status": "found" if solution_crops else "none",
            "regions": [{"source_part_id": "answer", "rect": rect} for rect in RECTS[:solution_crops]],
        },
    }
    return {"bundle": bundle, "assets": assets, "images": [png, png], "content_hash": "fixture"}, raw


@pytest.mark.parametrize(
    ("question_no", "image_labels", "solution_crops", "stale_missing", "review_reason"),
    [
        pytest.param(13, "ABCD", 4, True, "regeneration_requires_human_review", id="2735276-q13"),
        pytest.param(18, "ABCD", 0, True, None, id="1441935-q18"),
        pytest.param(18, "ABC", 0, False, "recognition_requires_review", id="missing-option-d"),
    ],
)
def test_zjw_checks_missing_options_at_candidate_publication(
    sync_session_factory, monkeypatch, tmp_path, no_outbound_model_calls,
    question_no, image_labels, solution_crops, stale_missing, review_reason,
):
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path)
    prepared, raw = _prepared_response(question_no, image_labels, solution_crops)
    key = raw["question_key"]
    with sync_session_factory() as db:
        job, _ = make_job(db)
        job.stage_inputs = {**job.stage_inputs, "source_edition": "annotated"}
        db.commit()
        token = pipeline._claim(db, job.id)["token"]
        inputs = dict(job.stage_inputs)
        result = pipeline._validate_parsed_response(
            prepared["bundle"], raw, source_order=question_no, edition="annotated", locate_solution_figures=True,
        )
        if stale_missing and MISSING not in result["problems"]:
            result["problems"].append(MISSING)  # 复现图片保存前形成的旧标记。
        result = pipeline._with_fingerprint(result, prepared, inputs)
        pipeline._save_question(db, job.id, token, key, prepared, result, inputs)
        db.refresh(job)
        cached = job.stage_outputs["zjw_questions"]["questions"][key]["result"]
        artifacts = [db.get(ProcessingArtifact, uuid.UUID(ref["artifact_id"])) for ref in cached["figure_refs"]]
        assert all(asset is not None and asset.import_job_id == job.id for asset in artifacts)
        pipeline._publish(db, job.id, token, [cached], 1, inputs)
        db.refresh(job)
        candidate = db.scalars(select(QuestionCandidate).where(QuestionCandidate.import_job_id == job.id)).one()
        assert job.current_stage is ImportJobStage.embedding
        assert candidate.status is CandidateStatus.review_required
        assert [figure["option_label"] for figure in candidate.figures if figure["role"] == "stem"] == list(image_labels)
        assert sum(figure["role"] == "solution" for figure in candidate.figures) == solution_crops
        missing = image_labels != "ABCD"
        assert (MISSING in candidate.split_evidence["problems"]) is missing
        assert candidate.splitting_metrics["problems"] == candidate.split_evidence["problems"]
        assert candidate.hard_gate_failed is missing
        assert (MISSING in approval_blockers(candidate)) is missing
        assert automatic_candidate_problem(
            candidate, DuplicateDecision(kind="new"), QualityDecision("active", "auto_approved", 1), job=job,
        ) == review_reason
