"""新 AI 裁剪默认通过普通警告，硬错误与历史人工规则不被放宽。"""

from __future__ import annotations

from copy import deepcopy

import pytest

from app.models import ImportJobStage, ImportJobStatus
from app.services.imports import region_review_v2 as review
from app.services.imports.ai_review_contract import SYSTEM_PROMPT
from app.utils.errors import BusinessError
from tests import test_mineru_region_review_gate as gate
from tests.test_ai_review_config import _inputs
from tests.test_mineru_region_review_gate import world as world


def _replace_manifest(db, job, manifest):
    artifact = gate._persist(
        db, job, gate._json(manifest), suffix=".json", filename="regions.json",
        mime="application/json", file_type="question_region_manifest",
        artifact_type="question_region_manifest",
    )
    job.stage_outputs["regions"]["manifest_artifact_id"] = str(artifact.id)


def _ready_with_warnings(world, *, ai=True):
    db, root, calls = world
    job, pdf = gate._published_job(db, root, shared=False)
    job.stage_inputs = {
        **job.stage_inputs,
        **(_inputs() if ai else {"review_mode": "automatic"}),
    }
    regions = job.stage_outputs["regions"]
    regions["diagnostics"] = [{
        "code": "page_content_unmapped", "severity": "warning",
        "block_id": "page-1", "page_no": 1, "question_keys": [],
    }]
    manifest = gate._manifest_of(db, root, job)
    manifest["questions"][0]["warnings"] = ["low_confidence"]
    manifest["questions"][0]["reviewed"] = False
    _replace_manifest(db, job, manifest)
    review.bootstrap_drafts(db, job, pdf)
    return db, root, calls, job


def _evidence_and_tokens(db, job):
    regions = job.stage_outputs["regions"]
    manifest = review._stored_manifest(db, job, regions)
    diagnostics = review._issue_list(regions["diagnostics"])
    evidence = review._evidence_hash(db, job, regions, manifest, diagnostics)
    annotated = review._annotate(regions["revision"], evidence, diagnostics)
    tokens = review._required_tokens(manifest, annotated, regions["revision"], evidence)
    return evidence, tokens


def _system_confirm(db, job, **kwargs):
    evidence, _ = _evidence_and_tokens(db, job)
    return review.confirm_regions(
        db, job, job.stage_outputs["regions"]["revision"], [], None,
        evidence_hash=evidence, confirmation_mode="system", **kwargs,
    )


def test_ai_system_accepts_warning_and_low_confidence_with_honest_audit(world):
    db, root, calls, job = _ready_with_warnings(world)
    before = deepcopy(job.stage_outputs["regions"]["diagnostics"])
    evidence, tokens = _evidence_and_tokens(db, job)
    assert len(tokens) == 2
    assert any(token.endswith(":low_confidence") for token in tokens)

    result = _system_confirm(db, job)

    assert result["confirmed"] is True
    assert result["dispatched"] is True
    assert result["evidence_hash"] == evidence
    assert calls["confirm"] == 1
    assert job.status is ImportJobStatus.queued
    assert job.current_stage is ImportJobStage.extracting_questions
    regions = job.stage_outputs["regions"]
    assert regions["diagnostics"] == before
    assert regions["accepted_warnings"] == sorted(tokens)
    assert regions["accepted_warning_reasons"] == {
        token: "自动策略默认接受" for token in tokens
    }
    assert regions["page_review"] == {
        "mode": "system", "coverage_reviewed": False, "pages": [],
    }


@pytest.mark.parametrize("invalid", ["error", "manifest", "question", "empty"])
def test_ai_system_still_rejects_hard_or_invalid_crops(world, invalid):
    db, root, calls, job = _ready_with_warnings(world)
    if invalid == "error":
        job.stage_outputs["regions"]["diagnostics"].append(gate._error("missing_stem", []))
    else:
        manifest = gate._manifest_of(db, root, job)
        if invalid == "manifest":
            manifest["valid"] = False
        elif invalid == "question":
            manifest["questions"][0]["valid"] = False
            manifest["questions"][0]["errors"] = ["missing_stem"]
        else:
            manifest["questions"] = []
        _replace_manifest(db, job, manifest)

    with pytest.raises(BusinessError, match="硬错误"):
        _system_confirm(db, job)
    assert job.status is ImportJobStatus.awaiting_region_review
    assert calls["confirm"] == 0


def test_legacy_automatic_still_requires_warning_acceptance(world):
    db, root, calls, job = _ready_with_warnings(world, ai=False)
    with pytest.raises(BusinessError, match="裁剪有待确认警告"):
        _system_confirm(db, job)
    assert calls["confirm"] == 0
    assert job.status is ImportJobStatus.awaiting_region_review


def test_manual_still_requires_explicit_tokens_then_can_confirm(world):
    db, root, calls, job = _ready_with_warnings(world)
    evidence, tokens = _evidence_and_tokens(db, job)
    with pytest.raises(BusinessError, match="裁剪警告尚未接受"):
        review.confirm_regions(
            db, job, 1, [], gate.ADMIN, evidence_hash=evidence,
            confirmation_mode="individual", page_reviewed=True,
        )
    assert calls["confirm"] == 0
    result = review.confirm_regions(
        db, job, 1, tokens, gate.ADMIN, evidence_hash=evidence,
        confirmation_mode="individual", page_reviewed=True,
        accepted_warning_reasons={token: "已核对原页" for token in tokens},
    )
    assert result["confirmed"] is True
    assert job.stage_outputs["regions"]["page_review"]["coverage_reviewed"] is True


def test_ai_system_does_not_bypass_evidence_or_bundle_hash(world):
    db, root, calls, job = _ready_with_warnings(world)
    with pytest.raises(BusinessError, match="证据摘要"):
        review.confirm_regions(
            db, job, 1, [], None, evidence_hash="0" * 64,
            confirmation_mode="system",
        )
    with pytest.raises(BusinessError, match="材料摘要"):
        _system_confirm(db, job, bundle_hashes={"q0001": "0" * 64})
    assert calls["confirm"] == 0
    assert job.status is ImportJobStatus.awaiting_region_review


def test_prompt_relaxes_harmless_differences_but_keeps_material_errors():
    for concept in ("不追求与原图字面一致", "LaTeX等价表达", "原图笔误已被候选正确纠正", "不影响结论的局部笔误"):
        assert concept in SYSTEM_PROMPT
    for concept in ("条件/选项缺失", "公式意义改变", "题图错配", "答案错误", "影响结论的推导错误", "实质疑问"):
        assert concept in SYSTEM_PROMPT
    for guard in ("不得隐瞒实质字段缺失或来源冲突", "correction为原图建议，不应用", "严格JSON", "答案/解析独立补空"):
        assert guard in SYSTEM_PROMPT
