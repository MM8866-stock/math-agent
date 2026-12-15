"""mineru-region-v1 第一次审核的纯回归。不连接测试库。"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
import uuid
from pathlib import Path

import pymupdf
import pytest
from sqlalchemy import select

from app.api.dependencies import Identity, UserRole
from app.config import settings
from app.models import File, ImportJob, ImportJobStage, ImportJobStatus, ImportJobType, Paper, PaperQuestion, ProcessingArtifact, QuestionCandidate
from app.services.imports import question_source_bundle as bundles
from app.services.imports import question_source_bundle_io as bundle_io
from app.services.imports.mineru_snapshot import canonical_hash
from app.services.imports import region_review
from app.services.imports import region_review_v2 as review_v2
from app.services.imports.layout_config import mineru_layout_config_v4
from app.services.imports.layout_labels import manifest_from_block_labels
from app.services.imports.question_crops import QuestionCropper
from app.services.imports.question_regions import parse_region_manifest
from app.services.imports.question_source_bundle_io import figure_resource_path
from app.services.imports.recognition import PIPELINE_LEGACY, PIPELINE_MINERU_REGION, PIPELINE_REGION
from app.utils.errors import BusinessError, ErrorCode
from app.services.imports.stages import embed as embed_stage
from app.services.imports.stages import layout as layout_stage
from app.services.imports.stages import route as route_stage
from app.services.imports.stages.prepare_pdf import ImportStageError
from app.services.questions import source_review

ADMIN = Identity(user_id=uuid.uuid4(), role=UserRole.admin)


class FakeDB:
    """内存假会话：按模型存放文件、任务、试卷与批次行，并记录提交次数。"""
    def __init__(self):
        self.files = {}
        self.artifacts = []
        self.jobs = {}
        self.batches = {}
        self.papers = {}
        self.rows = {}
        self.pending = []
        self.commits = 0

    def add(self, obj):
        """把对象放入待刷新的新增列表。"""
        self.pending.append(obj)

    def flush(self):
        """为待新增对象补 id，并把文件行登记进内存表。"""
        for obj in self.pending:
            if getattr(obj, "id", None) is None:
                obj.id = uuid.uuid4()
            if isinstance(obj, File):
                self.files[obj.id] = obj
        self.pending.clear()

    def get(self, model, ident, **_kwargs):
        """按模型与主键返回内存中的文件、任务、试卷或批次行。"""
        if model is File:
            return self.files.get(ident)
        if model is ProcessingArtifact:
            return next((item for item in self.artifacts if item.id == ident), None)
        if model is ImportJob:
            return self.jobs.get(ident)
        if model is Paper:
            return self.papers.get(ident)
        return self.batches.get(ident)

    def scalars(self, statement):
        """按语句主体及简单等值过滤条件返回预置行集合。"""
        entity = statement.column_descriptions[0]["entity"]
        rows = list(self.rows.get(entity, []))
        for criterion in getattr(statement, "_where_criteria", ()):
            col = getattr(getattr(criterion, "left", None), "key", None)
            val = getattr(getattr(criterion, "right", None), "value", None)
            if col is not None:
                rows = [row for row in rows if getattr(row, col, None) == val]

        class _Result:
            def all(self):
                return rows

        return _Result()

    def commit(self):
        """累加提交次数。"""
        self.commits += 1

    def rollback(self):
        """空实现，模拟回滚无副作用。"""
        return None

    def refresh(self, _obj):
        """空实现，模拟刷新无副作用。"""
        return None


@pytest.fixture
def world(monkeypatch):
    """构造隔离的存储目录与假会话，产出（会话、根目录、调用记录）三元组。"""
    # 隔离 runner 会清空环境变量，因此这里回退到临时目录（本机仍优先使用 PI_SCRATCH_DIR）。
    root = Path(os.environ.get("PI_SCRATCH_DIR") or tempfile.gettempdir()) / "region-review-gate" / uuid.uuid4().hex
    root.mkdir(parents=True)
    monkeypatch.setattr(settings, "STORAGE_ROOT", root)
    db = FakeDB()

    def get_or_create(session, job_id, artifact_type, version, *, file_id, stage, checksum, artifact_metadata):
        for artifact in session.artifacts:
            if artifact.import_job_id == job_id and artifact.artifact_type == artifact_type and artifact.artifact_version == version:
                return artifact
        artifact = ProcessingArtifact(
            id=uuid.uuid4(), import_job_id=job_id, file_id=file_id, stage=stage,
            artifact_type=artifact_type, artifact_version=version, checksum=checksum,
            artifact_metadata=artifact_metadata,
        )
        session.artifacts.append(artifact)
        return artifact

    monkeypatch.setattr(bundle_io, "get_or_create_artifact", get_or_create)
    monkeypatch.setattr("app.services.imports.stages.layout.get_or_create_artifact", get_or_create)
    monkeypatch.setattr(review_v2, "frozen_binding_reason", lambda *args, **kwargs: None)
    calls = {"confirm": 0, "crops": 0}
    real_confirm = review_v2.confirm_question_source_bundles
    real_crop = QuestionCropper.crop

    def confirm(*args, **kwargs):
        calls["confirm"] += 1
        return real_confirm(*args, **kwargs)

    def crop(self, parts):
        calls["crops"] += 1
        return real_crop(self, parts)

    monkeypatch.setattr(review_v2, "confirm_question_source_bundles", confirm)
    monkeypatch.setattr(QuestionCropper, "crop", crop)
    try:
        yield db, root, calls
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_public_signature_stays_compatible_and_new_pipeline_is_explicit():
    """确认审核入口签名保持兼容，新流水线需显式指定且配图资源路径稳定。"""
    assert "evidence_hash" in review_v2.confirm_regions.__code__.co_varnames
    assert region_review.confirm_regions.__code__.co_varnames[:5] == ("db", "job_id", "expected_revision", "accepted", "identity")
    assert review_v2.is_mineru_region(type("Job", (), {"stage_inputs": {}})()) is False
    assert review_v2.is_mineru_region(type("Job", (), {"stage_inputs": {"pipeline_version": PIPELINE_MINERU_REGION}})()) is True
    assert PIPELINE_LEGACY != PIPELINE_MINERU_REGION
    sample = figure_resource_path(uuid.UUID(int=1), "q0001", "f0123456789abcdef")
    assert sample.endswith("/question-source-bundles/q0001/figures/f0123456789abcdef")


def test_publish_bootstraps_draft_bundles_without_recropping_or_confirming(world):
    """定位发布成功就要带齐逐题材料：复用已裁件、补 PNG 摘要、不加修订号、不确认。"""

    db, root, calls = world
    job, pdf = _published_job(db, root)
    regions = job.stage_outputs["regions"]
    assert all("image_sha256" not in crop for crop in regions["crops"].values())
    crops_before = json.loads(json.dumps(regions["crops"]))
    cropped = calls["crops"]

    review_v2.bootstrap_drafts(db, job, pdf)

    assert calls["crops"] == cropped
    assert calls["confirm"] == 0
    published = job.stage_outputs["regions"]
    assert published["revision"] == 1
    assert published["confirmed_revision"] is None
    assert _crops_without_digests(published["crops"]) == crops_before
    for key, crop in published["crops"].items():
        assert crop["pdf_artifact_id"] == crops_before[key]["pdf_artifact_id"]
        assert crop["preview_artifact_ids"] == crops_before[key]["preview_artifact_ids"]
        assert crop.get("image_sha256") == [
            hashlib.sha256(_artifact_bytes(db, root, item)).hexdigest() for item in crop["preview_artifact_ids"]
        ]
    drafts = published["draft_bundles"]
    assert set(drafts) == {"q0001", "q0002"}
    hashes = {key: draft["bundle_hash"] for key, draft in drafts.items()}
    assert None not in hashes.values()
    assert hashes["q0001"] != hashes["q0002"]
    for key, draft in drafts.items():
        assert draft["region_revision"] == 1
        assert draft["crop_pdf_artifact_id"] == crops_before[key]["pdf_artifact_id"]
        assert [part["image_artifact_id"] for part in draft["parts"]] == crops_before[key]["preview_artifact_ids"]
        assert [part["image_sha256"] for part in draft["parts"]] == published["crops"][key]["image_sha256"]
        for part in draft["parts"]:
            stored = _artifact_bytes(db, root, part["image_artifact_id"])
            assert hashlib.sha256(stored).hexdigest() == part["image_sha256"]
    assert region_review.region_detail(db, job.id, ADMIN)["draft_bundle_hashes"] == hashes


def test_no_change_save_reuses_bootstrapped_crops(world):
    """第一次不改区域保存必须复用 bootstrap 认过的裁剪件：不重裁，产物 id 不变。"""

    db, root, calls = world
    job, pdf = _published_job(db, root, shared=False)
    before = json.loads(json.dumps(job.stage_outputs["regions"]["crops"]))
    review_v2.bootstrap_drafts(db, job, pdf)
    cropped = calls["crops"]
    assert cropped == 2
    assert set(job.stage_outputs["regions"]["draft_bundles"]) == {"q0001", "q0002"}

    saved = _save(db, job, _manifest_of(db, root, job))

    assert calls["crops"] == cropped
    assert calls["confirm"] == 0
    assert saved["revision"] == 2
    reused = job.stage_outputs["regions"]["crops"]
    assert _crops_without_digests(reused) == before
    for key, crop in reused.items():
        assert crop["pdf_artifact_id"] == before[key]["pdf_artifact_id"]
        assert crop["preview_artifact_ids"] == before[key]["preview_artifact_ids"]
        assert crop.get("image_sha256") == [
            hashlib.sha256(_artifact_bytes(db, root, item)).hexdigest() for item in crop["preview_artifact_ids"]
        ]
    assert set(job.stage_outputs["regions"]["draft_bundles"]) == {"q0001", "q0002"}
    for key, draft in job.stage_outputs["regions"]["draft_bundles"].items():
        assert draft["region_revision"] == 2
        assert draft["crop_pdf_artifact_id"] == before[key]["pdf_artifact_id"]
        assert [part["image_artifact_id"] for part in draft["parts"]] == before[key]["preview_artifact_ids"]


def test_no_change_save_reuses_bootstrapped_crops_with_shared_material(world):
    """带共享材料时第一次不改区域保存同样不重裁：共享副本的来源不能算成题目变化。"""

    db, root, calls = world
    job, pdf = _published_job(db, root)
    assert job.stage_outputs["regions"]["manifest_artifact_id"]
    before = json.loads(json.dumps(job.stage_outputs["regions"]["crops"]))
    review_v2.bootstrap_drafts(db, job, pdf)
    cropped = calls["crops"]
    assert cropped == 2
    assert set(job.stage_outputs["regions"]["draft_bundles"]) == {"q0001", "q0002"}
    assert _shared_rects(job.stage_outputs["regions"]["draft_bundles"])

    saved = _save(db, job, _manifest_of(db, root, job))

    assert calls["crops"] == cropped
    assert saved["revision"] == 2
    reused = job.stage_outputs["regions"]["crops"]
    assert _crops_without_digests(reused) == before
    for key, crop in reused.items():
        assert crop["pdf_artifact_id"] == before[key]["pdf_artifact_id"]
        assert crop["preview_artifact_ids"] == before[key]["preview_artifact_ids"]


def test_publish_drafts_stay_missing_for_hard_errors_and_invalid_questions(world):
    """硬错误或无效题不生成假草稿：缺席原因留在清单里，其他题照常带草稿。"""

    db, root, calls = world
    broken, pdf = _published_job(db, root)
    broken.stage_outputs["regions"]["diagnostics"] = [_error("content_overlap", [])]
    review_v2.bootstrap_drafts(db, broken, pdf)
    assert not broken.stage_outputs["regions"].get("draft_bundles")
    detail = region_review.region_detail(db, broken.id, ADMIN)
    assert [item["code"] for item in detail["hard_errors"]] == ["content_overlap"]
    assert detail["draft_bundle_hashes"] == {"q0001": None, "q0002": None}

    scoped, pdf = _published_job(db, root)
    scoped.stage_outputs["regions"]["diagnostics"] = [_error("content_cut", ["q0001"])]
    review_v2.bootstrap_drafts(db, scoped, pdf)
    assert set(scoped.stage_outputs["regions"]["draft_bundles"]) == {"q0002"}
    assert calls["confirm"] == 0


def test_publish_bootstrap_never_touches_old_region_v1(world):
    """旧 region-v1 不生成 question-source-bundle。"""

    db, root, calls = world
    job, pdf = _published_job(db, root)
    job.stage_inputs = {**job.stage_inputs, "pipeline_version": PIPELINE_REGION}
    review_v2.bootstrap_drafts(db, job, pdf)
    assert not job.stage_outputs["regions"].get("draft_bundles")


def test_save_does_not_confirm_and_hashes_follow_shared_material(world):
    """确认保存草稿不等于确认，哈希随共享材料变化且原清单不被改写。"""
    db, root, calls = world
    job = _ready_job(db)
    first = _save(db, job, _manifest_of(db, root, job))
    assert calls["confirm"] == 0
    assert job.status is ImportJobStatus.awaiting_region_review
    assert first["schema_version"] == "question-regions-v2"
    assert first["pipeline_version"] == PIPELINE_MINERU_REGION
    assert first["evidence_hash"]
    hashes = first["draft_bundle_hashes"]
    assert None not in hashes.values()
    assert set(hashes) == {"q0001", "q0002"}
    drafts = job.stage_outputs["regions"]["draft_bundles"]
    assert drafts["q0001"]["answer_state"] == "selected"
    assert drafts["q0001"]["solution_state"] in {"source_absent", "unknown"}
    shared = _shared_rects(drafts)
    assert shared["q0001"] == shared["q0002"]
    for draft in drafts.values():
        part_shas = {part["image_sha256"] for part in draft["parts"]}
        assert all(item["sha256"] not in part_shas for item in draft.get("figure_assets") or [])
        assert not draft.get("problems")
    original = job.stage_outputs["regions"]["original_manifest"]
    assert original["questions"][0]["question_key"] == "q0001"

    changed = _manifest_of(db, root, job)
    changed["block_overrides"] = [{
        "block_id": "m", "owner_type": "shared_material", "owner_key": "m0001", "role": "material", "rect": [48, 48, 680, 130],
    }]
    second = _save(db, job, changed)
    assert calls["confirm"] == 0
    assert second["draft_bundle_hashes"]["q0001"] != hashes["q0001"]
    assert second["draft_bundle_hashes"]["q0002"] != hashes["q0002"]
    shared_after = _shared_rects(job.stage_outputs["regions"]["draft_bundles"])
    assert shared_after["q0001"] == shared_after["q0002"]
    assert shared_after["q0001"] != shared["q0001"]
    crops_after_shared = calls["crops"]

    stable = second["draft_bundle_hashes"]["q0001"]
    narrowed = _manifest_of(db, root, job)
    narrowed["block_overrides"] = [
        *changed["block_overrides"],
        {"block_id": "b", "owner_type": "question", "owner_key": "q0002", "role": "question_start", "rect": [40, 520, 660, 700]},
    ]
    third = _save(db, job, narrowed)
    assert third["draft_bundle_hashes"]["q0001"] == stable
    assert third["draft_bundle_hashes"]["q0002"] != second["draft_bundle_hashes"]["q0002"]
    assert calls["crops"] == crops_after_shared + 1
    assert job.stage_outputs["regions"]["original_manifest"] == original


def test_question_no_change_is_affected():
    """确认只按题号变化判断受影响题集合。"""
    previous = {"questions": [
        {"question_key": "q0001", "question_no": "1"},
        {"question_key": "q0002", "question_no": "2"},
    ]}
    changed = {"questions": [
        {"question_key": "q0001", "question_no": "11"},
        {"question_key": "q0002", "question_no": "2"},
    ]}
    assert review_v2._affected(previous, changed, "", "", "", 0) == {"q0001"}


@pytest.mark.parametrize("question_no", ["11", None])
def test_question_no_change_updates_draft_and_confirmation_without_recropping(world, question_no):
    """确认仅改题号时同步草稿与确认结果且不重新裁剪。"""
    db, root, calls = world
    job = _ready_job(db)
    first = _save(db, job, _manifest_of(db, root, job))
    old_drafts = job.stage_outputs["regions"]["draft_bundles"]
    old_crops = job.stage_outputs["regions"]["crops"]
    crops_before = calls["crops"]

    changed = _manifest_of(db, root, job)
    changed["questions"][0]["question_no"] = question_no
    second = _save(db, job, changed)
    drafts = job.stage_outputs["regions"]["draft_bundles"]
    draft = drafts["q0001"]
    assert second["questions"][0]["question_no"] == question_no
    assert draft["question_no"] == question_no
    assert draft["bundle_hash"] == second["draft_bundle_hashes"]["q0001"]
    assert draft["bundle_hash"] != first["draft_bundle_hashes"]["q0001"]
    assert draft["bundle_hash"] == bundles.compute_bundle_hash({**old_drafts["q0001"], "question_no": question_no})
    assert draft["region_revision"] == second["revision"]
    assert draft["parts"] == old_drafts["q0001"]["parts"]
    assert draft["crop_pdf_artifact_id"] == old_drafts["q0001"]["crop_pdf_artifact_id"]
    assert drafts["q0002"] == {**old_drafts["q0002"], "region_revision": second["revision"]}
    assert second["draft_bundle_hashes"]["q0002"] == first["draft_bundle_hashes"]["q0002"]
    assert second["evidence_hash"] != first["evidence_hash"]
    assert job.stage_outputs["regions"]["crops"] == old_crops
    assert calls["crops"] == crops_before

    assert _confirm(db, job, second)["confirmed"] is True
    confirmed = bundles.load_confirmed_bundle(db, job, "q0001", expected_hash=draft["bundle_hash"])
    assert confirmed["question_no"] == question_no
    assert confirmed["bundle_hash"] == draft["bundle_hash"]
    assert confirmed["region_revision"] == second["revision"]
    assert bundles.load_confirmed_bundle(db, job, "q0002")["question_no"] == "2"
    assert calls["crops"] == crops_before


def test_confirm_is_once_reopen_keeps_cache_and_rejects_stale_resources(world):
    """确认确认只生效一次，重开后复用缓存并拒绝过期版本与哈希的资源请求。"""
    db, root, calls = world
    job = _ready_job(db)
    detail = _save(db, job, _manifest_of(db, root, job))
    result = _confirm(db, job, detail)
    assert result == {"confirmed": True, "dispatched": True, "revision": detail["revision"], "evidence_hash": detail["evidence_hash"]}
    assert calls["confirm"] == 1
    assert job.status is ImportJobStatus.queued
    again = _confirm(db, job, detail)
    assert again["dispatched"] is False
    assert calls["confirm"] == 1
    pdf = region_review.bundle_pdf(db, job.id, "q0001", ADMIN, bundle_hash=detail["draft_bundle_hashes"]["q0001"], revision=detail["revision"])
    assert pdf.startswith(b"%PDF-")
    image = region_review.bundle_image(
        db, job.id, "q0001", job.stage_outputs["regions"]["draft_bundles"]["q0001"]["parts"][0]["part_id"], ADMIN,
        bundle_hash=detail["draft_bundle_hashes"]["q0001"], revision=detail["revision"],
    )
    assert image.startswith(b"\x89PNG")
    preview = region_review.question_preview(db, job.id, "q0001", 0, ADMIN, revision=detail["revision"])
    assert preview == image or preview.startswith(b"\x89PNG")

    token = "r0:deadbeefdead:missing:low_confidence"
    with pytest.raises(BusinessError) as stale_token:
        region_review.confirm_regions(
            db, job.id, detail["revision"], [token], ADMIN,
            evidence_hash="0" * 64, page_reviewed=True, accepted_warning_reasons={token: "旧警告"},
            bundle_hashes=detail["draft_bundle_hashes"],
        )
    assert stale_token.value.code is ErrorCode.VERSION_CONFLICT
    assert calls["confirm"] == 1

    cache = {"q0001": {"text": "cached-ocr"}}
    job.stage_states = {"extracting_questions": {"status": "succeeded", "attempt_token": "old-token", "questions": cache}}
    reopened = region_review.reopen_regions(db, job.id, detail["revision"], ADMIN)
    assert reopened["status"] == ImportJobStatus.awaiting_region_review.value
    assert job.stage_states["extracting_questions"]["questions"] == cache
    assert job.stage_states["extracting_questions"]["attempt_token"] != "old-token"
    assert job.stage_states["extracting_questions"]["applicable"] is False
    with pytest.raises(BusinessError):
        bundles.load_confirmed_bundle(db, job, "q0001", expected_hash=detail["draft_bundle_hashes"]["q0001"])

    moved = _manifest_of(db, root, job)
    moved["block_overrides"] = [{"block_id": "a", "owner_type": "question", "owner_key": "q0001", "role": "question_start", "rect": [60, 190, 680, 300]}]
    updated = _save(db, job, moved)
    with pytest.raises(BusinessError) as old_hash:
        region_review.bundle_pdf(db, job.id, "q0001", ADMIN, bundle_hash=detail["draft_bundle_hashes"]["q0001"], revision=detail["revision"])
    assert old_hash.value.code is ErrorCode.VERSION_CONFLICT
    with pytest.raises(BusinessError) as old_revision:
        region_review.question_preview(db, job.id, "q0001", 0, ADMIN, revision=detail["revision"], bundle_hash=updated["draft_bundle_hashes"]["q0001"])
    assert old_revision.value.code is ErrorCode.VERSION_CONFLICT
    assert region_review.question_preview(db, job.id, "q0001", 0, ADMIN).startswith(b"\x89PNG")
    assert updated["revision"] != detail["revision"]


def test_reopen_revokes_live_downstream_attempt_tokens(world):
    """重开必须换掉已领取阶段的执行令牌，旧执行不能再把任务写回 succeeded。"""

    db, root, calls = world
    job = _ready_job(db)
    detail = _save(db, job, _manifest_of(db, root, job))
    _confirm(db, job, detail)
    cache = {"q0001": {"text": "cached-ocr"}}
    job.stage_states = {
        "extracting_questions": {"status": "succeeded", "attempt_token": "extract-token", "questions": cache},
        "embedding": {
            "status": "running", "attempt_token": "embed-token",
            "attempt_expires_at": "2099-01-01T00:00:00+00:00", "binding_snapshot": {"embedding_version": "v1"},
        },
        "deduplicating": {"status": "succeeded", "progress": 1.0},
        "routing": {"status": "running", "attempt_token": "route-token", "attempt_expires_at": "2099-01-01T00:00:00+00:00"},
    }
    attempts = {
        "routing": route_stage._Attempt(job.id, "route-token", "v1", None),
        "embedding": embed_stage._Attempt(job.id, "embed-token", (), None),
    }
    job.status = ImportJobStatus.running
    job.current_stage = ImportJobStage.routing
    route_stage._assert_current(job, attempts["routing"])
    job.current_stage = ImportJobStage.embedding
    embed_stage._assert_current(job, attempts["embedding"])

    opened = region_review.reopen_regions(db, job.id, detail["revision"], ADMIN)
    assert opened["bundle_confirmation"]["active"] is False
    assert job.status is ImportJobStatus.awaiting_region_review
    assert job.current_stage is ImportJobStage.awaiting_region_review
    states = job.stage_states
    for name, token in (
        ("extracting_questions", "extract-token"),
        ("embedding", "embed-token"),
        ("routing", "route-token"),
    ):
        assert states[name]["status"] == "superseded"
        assert states[name]["applicable"] is False
        assert states[name]["attempt_token"] not in {None, "", token}
    assert states["deduplicating"]["status"] == "superseded"
    assert states["deduplicating"]["applicable"] is False
    recorded = json.dumps(job.stage_states, ensure_ascii=False, sort_keys=True)
    for token in ("extract-token", "embed-token", "route-token"):
        assert token not in recorded
    assert states["extracting_questions"]["questions"] == cache
    assert states["embedding"]["binding_snapshot"] == {"embedding_version": "v1"}
    with pytest.raises(ImportStageError) as stale_route:
        route_stage._assert_current(job, attempts["routing"])
    assert stale_route.value.code == "ROUTING_ATTEMPT_STALE"
    with pytest.raises(ImportStageError) as stale_embed:
        embed_stage._assert_current(job, attempts["embedding"])
    assert stale_embed.value.code == "EMBEDDING_ATTEMPT_STALE"
    with pytest.raises(BusinessError):
        bundles.load_confirmed_bundle(db, job, "q0001", expected_hash=detail["draft_bundle_hashes"]["q0001"])


def test_source_layout_warnings_survive_save_and_still_need_acceptance(world):
    """源版面警告仍须明确接受，但解释理由可以留空。"""

    db, root, calls = world
    job = _source_warning_job(db, root)
    saved = _save(db, job, _manifest_of(db, root, job))
    stored = [item for item in job.stage_outputs["regions"]["diagnostics"] if item.get("severity") == "warning"]
    assert {item["code"] for item in stored} >= {"multi_question_atom", "page_content_unmapped"}
    warnings = [item for item in saved["diagnostics"] if item.get("severity") == "warning"]
    assert {item["code"] for item in warnings} >= {"multi_question_atom", "page_content_unmapped"}
    assert {item["token"] for item in warnings} <= set(saved["warning_tokens"])
    assert len(saved["warning_tokens"]) == len(warnings)
    assert saved["hard_errors"] == []
    assert all(question["valid"] for question in saved["questions"])

    with pytest.raises(BusinessError, match="尚未接受") as missing:
        region_review.confirm_regions(
            db, job.id, saved["revision"], [], ADMIN,
            evidence_hash=saved["evidence_hash"], page_reviewed=True, accepted_warning_reasons={},
            bundle_hashes=saved["draft_bundle_hashes"],
        )
    assert missing.value.code is ErrorCode.VALIDATION_ERROR
    assert calls["confirm"] == 0
    assert region_review.confirm_regions(
        db, job.id, saved["revision"], saved["warning_tokens"], ADMIN,
        evidence_hash=saved["evidence_hash"], page_reviewed=True, accepted_warning_reasons={},
        bundle_hashes=saved["draft_bundle_hashes"],
    )["dispatched"] is True
    assert calls["confirm"] == 1


def test_reopen_after_rejected_review_returns_job_to_pending_review(world):
    """全部候选被拒后重开：第二次审核回到待审，新候选重新可见。"""

    db, root, calls = world
    job = _ready_job(db)
    detail = _save(db, job, _manifest_of(db, root, job))
    _confirm(db, job, detail)
    paper = type("PaperRow", (), {"id": job.paper_id, "current_result_job_id": uuid.uuid4()})()
    db.papers[paper.id] = paper
    job.stage_outputs = {
        **job.stage_outputs,
        "question_review": {
            "status": "rejected", "partial": True, "published_count": 0, "rejected_count": 2,
            "current_result_replaced": False,
        },
    }
    job.stage_states = {**(job.stage_states or {}), "question_review": {"status": "rejected", "summary": "全部候选已拒绝"}}
    job.status = ImportJobStatus.succeeded
    with pytest.raises(BusinessError) as excluded:
        source_review.assert_job_reviewable(job, paper, job.id)
    assert excluded.value.code is ErrorCode.DRAFT_NOT_PUBLISHABLE

    region_review.reopen_regions(db, job.id, detail["revision"], ADMIN)
    assert (job.stage_outputs.get("question_review") or {}).get("status") == "pending"
    assert (job.stage_states.get("question_review") or {}).get("status") == "pending"
    source_review.assert_job_reviewable(job, paper, job.id)

    published = _ready_job(db)
    published.stage_outputs = {**published.stage_outputs, "question_review": {"status": "finalized"}}
    published.status = ImportJobStatus.succeeded
    db.papers[published.paper_id] = type(
        "PaperRow", (), {"id": published.paper_id, "current_result_job_id": published.id}
    )()
    with pytest.raises(BusinessError, match="重新处理") as still_published:
        region_review.reopen_regions(db, published.id, published.stage_outputs["regions"]["revision"], ADMIN)
    assert still_published.value.code is ErrorCode.VALIDATION_ERROR
    assert (published.stage_outputs.get("question_review") or {}).get("status") == "finalized"
    assert published.status is ImportJobStatus.succeeded


def test_reviewed_flag_cannot_bypass_unknown_duplicate_or_dangling_owners(world):
    """确认 reviewed 标记不能绕过未知、重复或悬空的归属校验。"""
    db, root, calls = world
    job = _ready_job(db)
    unknown = _manifest_of(db, root, job)
    for question in unknown["questions"]:
        question["reviewed"] = True
    unknown["block_overrides"] = [{"block_id": "missing-block", "owner_type": "question", "owner_key": "q0001", "role": "question"}]
    saved = _save(db, job, unknown)
    assert saved["hard_errors"]
    assert any(item["block_id"] == "missing-block" for item in job.stage_outputs["regions"]["block_overrides"])
    assert job.stage_outputs["regions"]["draft_bundles"] == {}
    with pytest.raises(BusinessError, match="硬错误") as skipped:
        _confirm(db, job, saved)
    assert skipped.value.code is ErrorCode.VALIDATION_ERROR
    assert calls["confirm"] == 0
    assert job.status is ImportJobStatus.awaiting_region_review

    dangling = _manifest_of(db, root, job)
    for question in dangling["questions"]:
        question["reviewed"] = True
    dangling["block_overrides"] = [{"block_id": "a", "owner_type": "question", "owner_key": "q9999", "role": "question_start"}]
    dangling_saved = _save(db, job, dangling)
    assert any(item["code"] in {"dangling_owner", "dangling_block_owner"} for item in dangling_saved["hard_errors"])
    with pytest.raises(BusinessError, match="硬错误"):
        _confirm(db, job, dangling_saved)
    assert calls["confirm"] == 0

    duplicated = _manifest_of(db, root, job)
    duplicated["block_overrides"] = [
        {"block_id": "a", "owner_type": "question", "owner_key": "q0001", "role": "question_start"},
        {"block_id": "a", "owner_type": "question", "owner_key": "q0002", "role": "question_start"},
    ]
    revision = job.stage_outputs["regions"]["revision"]
    with pytest.raises(BusinessError, match="块覆盖") as duplicate:
        _save(db, job, duplicated)
    assert duplicate.value.code is ErrorCode.VALIDATION_ERROR
    assert job.stage_outputs["regions"]["revision"] == revision


def test_fixed_dangling_owner_is_not_kept_as_source_layout_issue(world):
    """上一轮保存自己生成的归属错误不能跨保存保留：修正重算为空后清单必须可确认。"""

    db, root, calls = world
    job = _ready_job(db)
    broken = _manifest_of(db, root, job)
    broken["block_overrides"] = [{"block_id": "a", "owner_type": "question", "owner_key": "q9999", "role": "question_start"}]
    dangling = _save(db, job, broken)
    assert any(item["code"] in {"dangling_owner", "dangling_block_owner"} for item in dangling["hard_errors"])
    assert not all(question["valid"] for question in dangling["questions"])
    with pytest.raises(BusinessError, match="硬错误"):
        _confirm(db, job, dangling)

    fixed = _manifest_of(db, root, job)
    fixed["block_overrides"] = [{"block_id": "a", "owner_type": "question", "owner_key": "q0001", "role": "question_start"}]
    saved = _save(db, job, fixed)
    codes = {item["code"] for item in saved["diagnostics"]}
    assert "dangling_owner" not in codes
    assert "dangling_block_owner" not in codes
    assert saved["hard_errors"] == []
    assert all(question["valid"] for question in saved["questions"])
    assert _confirm(db, job, saved)["dispatched"] is True
    assert calls["confirm"] == 1


def test_bad_checksum_cross_job_and_published_reopen_are_rejected(world):
    """确认校验和不符、跨任务访问与已发布任务重开都被拒绝。"""
    db, root, calls = world
    job = _ready_job(db)
    detail = _save(db, job, _manifest_of(db, root, job))
    _confirm(db, job, detail)
    other = _ready_job(db)
    with pytest.raises(BusinessError) as foreign:
        region_review.bundle_pdf(db, other.id, "q0001", ADMIN, bundle_hash=detail["draft_bundle_hashes"]["q0001"], revision=detail["revision"])
    assert foreign.value.code is ErrorCode.VERSION_CONFLICT
    part = job.stage_outputs["regions"]["draft_bundles"]["q0001"]["parts"][0]
    artifact = db.get(ProcessingArtifact, uuid.UUID(part["image_artifact_id"]))
    file_rec = db.get(File, artifact.file_id)
    file_rec.sha256 = "ab" * 32
    with pytest.raises(BusinessError, match="校验失败") as corrupt:
        region_review.bundle_image(
            db, job.id, "q0001", part["part_id"], ADMIN,
            bundle_hash=detail["draft_bundle_hashes"]["q0001"], revision=detail["revision"],
        )
    assert corrupt.value.code is ErrorCode.VERSION_CONFLICT

    published = _ready_job(db)
    foreign_approved = type("Candidate", (), {"id": uuid.uuid4(), "import_job_id": other.id, "status": type("Status", (), {"value": "approved"})(), "duplicate_of_question_id": None})()
    foreign_relation = type("Relation", (), {"id": uuid.uuid4(), "linked_by_job_id": other.id})()
    db.rows[QuestionCandidate] = [foreign_approved]
    db.rows[PaperQuestion] = [foreign_relation]
    # 另一任务的已批准候选与正式关联不能误拦当前未发布任务重开。
    reopened_clean = region_review.reopen_regions(db, published.id, 1, ADMIN)
    assert reopened_clean["status"] == ImportJobStatus.awaiting_region_review.value
    published.stage_outputs["regions"]["revision"] = 1
    db.rows[QuestionCandidate] = [foreign_approved, type("Candidate", (), {"id": uuid.uuid4(), "import_job_id": published.id, "status": type("Status", (), {"value": "approved"})(), "duplicate_of_question_id": None})()]
    with pytest.raises(BusinessError, match="重新处理") as approved:
        region_review.reopen_regions(db, published.id, 1, ADMIN)
    assert approved.value.code is ErrorCode.VALIDATION_ERROR
    db.rows[QuestionCandidate] = []
    db.rows[PaperQuestion] = []
    db.papers[published.paper_id] = type("PaperRow", (), {"id": published.paper_id, "current_result_job_id": published.id})()
    with pytest.raises(BusinessError, match="重新处理"):
        region_review.reopen_regions(db, published.id, 1, ADMIN)
    assert select(QuestionCandidate) is not None
    assert select(PaperQuestion) is not None
    assert calls["confirm"] == 1

    outsider = Identity(user_id=uuid.uuid4(), role=UserRole.user)
    with pytest.raises(BusinessError) as denied:
        region_review.region_detail(db, job.id, outsider)
    assert denied.value.code is ErrorCode.PERMISSION_DENIED


def _save(db, job, payload):
    return region_review.save_regions(db, job.id, job.stage_outputs["regions"]["revision"], payload, ADMIN)


def _confirm(db, job, detail):
    reasons = {token: "已对照原页，接受该警告" for token in detail["warning_tokens"]}
    return region_review.confirm_regions(
        db, job.id, detail["revision"], list(detail["warning_tokens"]), ADMIN,
        evidence_hash=detail["evidence_hash"], page_reviewed=True,
        accepted_warning_reasons=reasons, bundle_hashes=detail["draft_bundle_hashes"],
    )


def _shared_rects(drafts):
    found = {}
    for key, draft in drafts.items():
        material = [part["rect"] for part in draft["parts"] if part["role"] == "shared"]
        assert material
        found[key] = material
    return found

def _crops_without_digests(crops):
    """裁剪结果本身：PNG 摘要只是 bootstrap 补的核验信息，不改变裁剪产物。"""

    return {
        key: {name: value for name, value in crop.items() if name != "image_sha256"}
        for key, crop in crops.items()
    }


def _ready_job(db, *, shared=True):
    materials = [{"material_key": "m0001"}] if shared else []
    keys = [material["material_key"] for material in materials]
    blocks = [
        *([_leaf("m", [40, 40, 700, 140], "材料")] if shared else []),
        _leaf("a", [40, 180, 700, 320], "1."),
        _leaf("ans", [40, 340, 500, 430], "答案"),
        _leaf("b", [40, 500, 700, 680], "2."),
    ]
    payload = _labels(
        *([("m", "shared_material", "m0001", "material", None)] if shared else []),
        ("a", "question", "q0001", "question_start", None),
        ("ans", "question", "q0001", "answer", None),
        ("b", "question", "q0002", "question_start", None),
        questions=[
            {"question_key": "q0001", "question_no": "1", "shared_material_keys": keys},
            {"question_key": "q0002", "question_no": "2", "shared_material_keys": keys},
        ],
        shared=materials,
    )
    manifest, extras = manifest_from_block_labels(payload, blocks)
    assert manifest is not None, extras
    pdf = _pdf()
    job = _bare_job(db)
    source = _persist(db, job, pdf, suffix=".pdf", filename="source.pdf", mime="application/pdf", file_type="standard_pdf", artifact_type="standard_pdf")
    mineru = _persist(db, job, b'{"blocks":[]}', suffix=".json", filename="content.json", mime="application/json", file_type="mineru_content_list", artifact_type="mineru_content_list")
    labels = _persist(db, job, _json({"labels": extras["labels"]}), suffix=".json", filename="labels.json", mime="application/json", file_type="question_block_labels", artifact_type="question_block_labels")
    evidence = _persist(db, job, _json({"blocks": blocks, "block_evidence": extras["evidence"]}), suffix=".json", filename="evidence.json", mime="application/json", file_type="layout_evidence", artifact_type="layout_evidence")
    stored = _persist(db, job, _json(manifest), suffix=".json", filename="regions.json", mime="application/json", file_type="question_region_manifest", artifact_type="question_region_manifest")
    layout_payload = {"_backend": "hybrid", "_version_name": "3.4.4", "pdf_info": []}
    layout = _persist(
        db, job, _json(layout_payload), suffix=".json", filename="layout.json", mime="application/json",
        file_type="mineru_raw_json", artifact_type="mineru_raw_json", metadata={"relative_path": "layout.json"},
    )
    job.stage_inputs = {
        "pipeline_version": PIPELINE_MINERU_REGION,
        "recognition_mode": "vision_llm",
        "layout_config": mineru_layout_config_v4(),
        "extract_binding": {
            "binding_id": str(uuid.uuid4()),
            "config_version": 1,
            "purpose": "question_extract_vision",
            "requested_purpose": "question_extract_vision",
            "provider_version": 1,
            "process_policy_version": 1,
            "request_parameters": {},
            "supports_images": True,
        },
    }
    job.stage_outputs = {
        "preparing_pdf": {"artifact_id": str(source.id), "checksum": source.checksum},
        "mineru": {"content_list": str(mineru.id), "raw_json": [str(layout.id)]},
        "regions": {
            "revision": 1, "confirmed_revision": None, "source_sha256": source.checksum,
            "manifest_artifact_id": str(stored.id), "label_artifact_id": str(labels.id),
            "evidence_artifact_id": str(evidence.id), "source_artifact_id": str(layout.id),
            "coordinate_space": "mineru-page-points-3.4.4", "artifact_hash": canonical_hash(layout_payload),
            "crops": {}, "draft_bundles": {}, "original_manifest": manifest,
            "crop_profile": mineru_layout_config_v4()["crop_profile"], "layout_config": mineru_layout_config_v4(),
            "page_count": 1, "pages": [{"page_no": 1, "width": 420, "height": 640}], "diagnostics": [],
        },
    }
    job.stage_states = {"extracting_questions": {"attempt_token": "seed", "questions": {"q0001": {"text": "cached-ocr"}}}}
    return job


def _bare_job(db):
    paper_id = uuid.uuid4()
    job = ImportJob(
        id=uuid.uuid4(), batch_id=uuid.uuid4(), paper_id=paper_id, job_type=ImportJobType.initial_import,
        status=ImportJobStatus.awaiting_region_review, current_stage=ImportJobStage.awaiting_region_review,
        stage_inputs={"pipeline_version": PIPELINE_MINERU_REGION}, stage_outputs={"regions": {"revision": 1}}, stage_states={},
    )
    db.jobs[job.id] = job
    return job


def _manifest_of(db, root, job):
    artifact = db.get(ProcessingArtifact, uuid.UUID(job.stage_outputs["regions"]["manifest_artifact_id"]))
    return json.loads((root / db.get(File, artifact.file_id).storage_key).read_bytes())


def _published_job(db, root, *, shared=True):
    """定位发布成功后的任务：规范化清单、证据和 crops 都在，但 crops 还没有 PNG 摘要。"""

    job = _ready_job(db, shared=shared)
    regions = job.stage_outputs["regions"]
    manifest = parse_region_manifest(_manifest_of(db, root, job), page_count=1)
    stored = _persist(
        db, job, _json(manifest), suffix=".json", filename="regions.json", mime="application/json",
        file_type="question_region_manifest", artifact_type="question_region_manifest",
    )
    regions["manifest_artifact_id"] = str(stored.id)
    dpi = regions["layout_config"]["crop_dpi"]
    pdf = _artifact_bytes(db, root, job.stage_outputs["preparing_pdf"]["artifact_id"])
    with QuestionCropper(pdf, profile=regions["crop_profile"], dpi=dpi) as cropper:
        for question in manifest["questions"]:
            crop_pdf, previews = cropper.crop(question["parts"])
            regions["crops"][question["question_key"]] = layout_stage._store_question(
                db, job, question, crop_pdf, previews, regions["source_sha256"], 1,
                crop_profile=regions["crop_profile"], dpi=dpi,
            )
    regions["block_evidence"] = []
    return job, pdf


def _artifact_bytes(db, root, artifact_id):
    artifact = db.get(ProcessingArtifact, uuid.UUID(str(artifact_id)))
    return (root / db.get(File, artifact.file_id).storage_key).read_bytes()


def _error(code: str, question_keys: list[str]) -> dict:
    return {"code": code, "severity": "error", "block_id": "a", "page_no": 1, "question_keys": question_keys}


def _persist(db, job, content: bytes, **kwargs):
    metadata = kwargs.pop("metadata", {})
    return bundle_io.persist_bytes(
        db, job, content, version=hashlib.sha256(content).hexdigest(), metadata=metadata, max_bytes=8 * 1024 * 1024, **kwargs,
    )


def _json(payload) -> bytes:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True).encode()


def _leaf(block_id, rect, text, kind="text"):
    return {
        "id": block_id, "block_id": block_id, "page_no": 1, "rect": rect, "text": text, "kind": kind,
        "image": kind != "text", "column": 0, "zone": 0, "reading_order": 0, "label_input": True,
    }


def _labels(*rows, questions, shared):
    """把逐块归属聚成 v4 分组 payload（题目/材料按角色分组，排除与未解决逐块列出）。"""
    groups: dict[tuple, dict[str, list[str]]] = {}
    excluded: list[dict] = []
    unresolved: list[dict] = []
    for block_id, owner, key, role, reason in rows:
        if owner in {"question", "shared_material"}:
            kind = "question" if owner == "question" else "material"
            groups.setdefault((kind, key), {}).setdefault(role, []).append(block_id)
            continue
        entry = {"block_id": block_id, "role": role, **({"reason": reason} if reason else {})}
        (excluded if owner == "excluded" else unresolved).append(entry)
    return {
        "schema_version": "question-block-labels-v4",
        "questions": [
            {**question, "blocks": groups.get(("question", question["question_key"]), {})}
            for question in questions
        ],
        "shared_materials": [
            {**item, "blocks": groups.get(("material", item["material_key"]), {})}
            for item in shared
        ],
        "excluded": excluded,
        "unresolved": unresolved,
    }


def _pdf() -> bytes:
    document = pymupdf.open()
    try:
        page = document.new_page(width=420, height=640)
        page.draw_rect(pymupdf.Rect(30, 20, 300, 90), color=(0, 0, 0), fill=(0.2, 0.4, 0.8), width=1)
        page.draw_rect(pymupdf.Rect(30, 120, 300, 210), color=(0, 0, 0), fill=(0.9, 0.9, 0.2), width=1)
        page.draw_rect(pymupdf.Rect(30, 230, 180, 290), color=(0, 0, 0), fill=(0.2, 0.8, 0.3), width=1)
        page.draw_rect(pymupdf.Rect(30, 330, 300, 450), color=(0, 0, 0), fill=(0.8, 0.3, 0.2), width=1)
        return document.tobytes()
    finally:
        document.close()


def _source_warning_job(db, root):
    """生产证据只有 block_evidence：块要从证据重建，reason_code 也必须重建出来。"""

    job = _ready_job(db)
    regions = job.stage_outputs["regions"]
    evidence = _artifact_payload(db, root, regions["evidence_artifact_id"])
    assert evidence.pop("blocks", None)
    for item in evidence["block_evidence"]:
        if item["block_id"] == "a":
            item["reason_code"] = "multi_question_atom"
    stored = _persist(
        db, job, _json(evidence), suffix=".json", filename="evidence.json", mime="application/json",
        file_type="layout_evidence", artifact_type="layout_evidence",
    )
    regions["evidence_artifact_id"] = str(stored.id)
    regions["diagnostics"] = [
        {
            "code": "multi_question_atom", "severity": "warning", "block_id": "a", "page_no": 1,
            "rect": [40, 180, 700, 320], "question_keys": ["q0001"],
        },
        {"code": "page_content_unmapped", "severity": "warning", "block_id": "page-1", "page_no": 1, "question_keys": []},
    ]
    return job


def _artifact_payload(db, root, artifact_id):
    artifact = db.get(ProcessingArtifact, uuid.UUID(artifact_id))
    return json.loads((root / db.get(File, artifact.file_id).storage_key).read_bytes())
