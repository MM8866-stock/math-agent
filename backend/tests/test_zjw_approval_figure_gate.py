"""组卷网人工批准与正式发布的逐图处置门禁（纯单测，不连库）。"""
from types import SimpleNamespace

import pytest

from app.services.questions.publishing import unresolved_zjw_content_assets
from app.services.questions.source_review import approval_blockers, content_hash_of

HASH = "h" * 64


def _candidate(**overrides):
    base = {
        "question_type": "free",
        "stem_text": "已知 $\\alpha=1$，求 $x$。",
        "options_json": None,
        "answer_text": None,
        "solution_text": None,
        "notes_text": None,
        "formulas": None,
        "figures": [],
        "split_evidence": {
            "pipeline_version": "zjw-question-llm-v1",
            "source_type": "zjw_question",
            "problems": [],
            "figure_refs": [],
        },
    }
    base.update(overrides)
    return SimpleNamespace(**base)


def _evidence(**overrides):
    value = {
        "pipeline_version": "zjw-question-llm-v1",
        "source_type": "zjw_question",
        "problems": [],
        "figure_refs": [],
        "bundle_hash": HASH,
    }
    value.update(overrides)
    return value


def _bundle():
    return {"figure_assets": [
        {"figure_id": "f1", "kind": "content_asset", "sha256": "b" * 64, "artifact_id": "art1"},
        {"figure_id": "f2", "kind": "formula_asset", "sha256": "a" * 64},
    ]}


def _ai_record(candidate, **overrides):
    record = {
        "status": "passed",
        "bundle_hash": HASH,
        "content_hash": content_hash_of(candidate),
        "_image_manifest": [{"image_id": "figure:f1", "sha256": "b" * 64}],
        "result": {"confirmed_formula_figure_ids": ["f1"]},
    }
    record.update(overrides)
    return record


def test_uncertain_candidate_with_unassigned_role_is_blocked_even_without_legacy_manual_evidence():
    """非破坏性 uncertain 候选（无 recognition_failure）也不能带 role=None 被人工直接批准。"""
    evidence = _evidence(problems=["figure_asset_uncertain"],
                         figure_refs=[{"artifact_id": "art1", "role": None}])
    candidate = _candidate(figures=[{"artifact_id": "art1", "role": None}], split_evidence=evidence)
    blockers = approval_blockers(candidate)
    assert "figure_role_unresolved" in blockers
    assert "figure_asset_uncertain" in blockers


def test_binding_figure_role_recomputes_uncertain_gate():
    """人工给出合法 role 后，不确定门禁与角色门禁都应重算放行。"""
    evidence = _evidence(problems=["figure_asset_uncertain"])
    candidate = _candidate(figures=[{"artifact_id": "art1", "role": "stem"}], split_evidence=evidence)
    blockers = approval_blockers(candidate)
    assert "figure_role_unresolved" not in blockers
    assert "figure_asset_uncertain" not in blockers


def test_current_passed_ai_review_resolves_formula_code():
    """当前有效 AI 审核已通过且匹配内容摘要时，不再重复拦截其消解过的公式门禁。"""
    evidence = _evidence(
        problems=["content_asset_formula_unconfirmed"],
        figure_refs=[{"artifact_id": "art1", "role": "stem"}],
        ai_review={"status": "passed", "content_hash": "0" * 64},
    )
    candidate = _candidate(figures=[{"artifact_id": "art1", "role": "stem"}], split_evidence=evidence)
    assert "content_asset_formula_unconfirmed" in approval_blockers(candidate)
    candidate.split_evidence["ai_review"]["content_hash"] = content_hash_of(candidate)
    assert "content_asset_formula_unconfirmed" not in approval_blockers(candidate)


def test_passed_ai_review_resolves_uncertain_code_but_not_unassigned_role():
    """AI 审核可消解用途不确定，但不能替代人工为配图指定合法 role。"""
    evidence = _evidence(problems=["figure_asset_uncertain"],
                         figure_refs=[{"artifact_id": "art1", "role": None}])
    candidate = _candidate(figures=[{"artifact_id": "art1", "role": None}], split_evidence=evidence)
    evidence["ai_review"] = _ai_record(candidate)
    blockers = approval_blockers(candidate)
    assert "figure_asset_uncertain" not in blockers
    assert "figure_role_unresolved" in blockers


def test_stale_ai_review_does_not_resolve_formula_gate():
    """内容已变更（摘要不匹配）的旧 AI 审核记录不能消解公式未确认门禁。"""
    evidence = _evidence(
        problems=["content_asset_formula_unconfirmed"],
        figure_refs=[{"artifact_id": "art1", "role": "stem"}],
        ai_review={"status": "passed", "content_hash": "0" * 64},
    )
    candidate = _candidate(figures=[{"artifact_id": "art1", "role": "stem"}], split_evidence=evidence)
    assert "content_asset_formula_unconfirmed" in approval_blockers(candidate)


def test_formula_gate_stays_blocked_without_ai_review_or_human_binding():
    evidence = _evidence(
        problems=["content_asset_formula_unconfirmed"],
        figure_refs=[{"artifact_id": "art1", "role": "stem"}],
    )
    candidate = _candidate(figures=[{"artifact_id": "art1", "role": "stem"}], split_evidence=evidence)
    assert "content_asset_formula_unconfirmed" in approval_blockers(candidate)


def test_human_binding_new_figure_disposes_formula_uncertainty():
    """人工把原公式图重新绑定为正文配图后，视为已显式处置。"""
    evidence = _evidence(
        problems=["content_asset_formula_unconfirmed"],
        figure_refs=[{"artifact_id": "art1", "role": None}],
    )
    candidate = _candidate(figures=[{"artifact_id": "art2", "role": "stem"}], split_evidence=evidence)
    assert "content_asset_formula_unconfirmed" not in approval_blockers(candidate)


def test_publish_gate_requires_every_content_asset_to_be_disposed():
    evidence = _evidence(asset_decisions=[{"figure_id": "f1", "kind": "uncertain"}])
    candidate = _candidate(split_evidence=evidence)
    assert unresolved_zjw_content_assets(_bundle(), candidate, evidence) == ["f1"]


@pytest.mark.parametrize("role", ["stem", "solution"])
def test_publish_gate_accepts_legally_bound_figure(role):
    evidence = _evidence(asset_decisions=[{"figure_id": "f1", "kind": "uncertain"}])
    candidate = _candidate(figures=[{"figure_id": "f1", "artifact_id": "art1", "role": role}],
                           split_evidence=evidence)
    assert unresolved_zjw_content_assets(_bundle(), candidate, evidence) == []


def test_publish_gate_rejects_illegal_bound_role():
    evidence = _evidence(asset_decisions=[{"figure_id": "f1", "kind": "uncertain"}])
    candidate = _candidate(figures=[{"figure_id": "f1", "artifact_id": "art1", "role": "option"}],
                           split_evidence=evidence)
    assert unresolved_zjw_content_assets(_bundle(), candidate, evidence) == ["f1"]


def test_publish_gate_accepts_double_vision_confirmed_formula_with_matching_text():
    candidate = _candidate(stem_text="已知 $\\alpha=1$，求 $x$。")
    evidence = _evidence(
        asset_decisions=[{"figure_id": "f1", "kind": "formula", "transcription": "\\alpha"}],
        ai_review=_ai_record(candidate),
    )
    assert unresolved_zjw_content_assets(_bundle(), candidate, evidence) == []


def test_publish_gate_rejects_confirmed_formula_missing_from_text():
    candidate = _candidate(stem_text="求 $x$ 的值。")
    evidence = _evidence(
        asset_decisions=[{"figure_id": "f1", "kind": "formula", "transcription": "\\alpha"}],
        ai_review=_ai_record(candidate),
    )
    assert unresolved_zjw_content_assets(_bundle(), candidate, evidence) == ["f1"]


def test_publish_gate_rejects_stale_or_mismatched_ai_confirmation():
    candidate = _candidate()
    evidence = _evidence(
        asset_decisions=[{"figure_id": "f1", "kind": "formula", "transcription": "\\alpha"}],
        ai_review=_ai_record(candidate, bundle_hash="0" * 64),
    )
    assert unresolved_zjw_content_assets(_bundle(), candidate, evidence) == ["f1"]
    evidence["ai_review"] = _ai_record(candidate, _image_manifest=[{"image_id": "figure:f1", "sha256": "c" * 64}])
    assert unresolved_zjw_content_assets(_bundle(), candidate, evidence) == ["f1"]


def test_publish_gate_keeps_legacy_bundles_without_decisions_compatible():
    evidence = _evidence()
    candidate = _candidate()
    assert unresolved_zjw_content_assets(_bundle(), candidate, evidence) == []
