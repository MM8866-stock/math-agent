"""组卷网人工批准与正式发布的逐图处置门禁（纯单测，不连库）。"""
import hashlib
from types import SimpleNamespace

import pymupdf
import pytest

from app.services.questions.publishing import unresolved_zjw_content_assets
from app.services.questions.source_review import approval_blockers, content_hash_of
from app.services.zjw import question_llm as pipeline
from app.services.zjw.solution_figure_detection import SOLUTION_FIGURE_FIELD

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


def test_human_formula_review_allows_zjw_formula_blocker_but_keeps_default_and_other_blockers_strict():
    """方案 A：人工通过组卷网候选时放行未确认公式，但默认/AI路径、非组卷网来源及其他硬门禁均保持严格。"""
    evidence = _evidence(
        problems=["content_asset_formula_unconfirmed"],
        figure_refs=[{"artifact_id": "art1", "role": "stem"}],
    )
    candidate = _candidate(figures=[{"artifact_id": "art1", "role": "stem"}], split_evidence=evidence)
    assert "content_asset_formula_unconfirmed" in approval_blockers(candidate)
    assert approval_blockers(candidate, human_formula_review=True) == []

    # 非组卷网来源不受 human_formula_review 放行。
    non_zjw = _candidate(
        figures=[{"artifact_id": "art1", "role": "stem"}],
        split_evidence={**evidence, "source_type": "mineru_region", "pipeline_version": "mineru-region-v2"},
    )
    assert "content_asset_formula_unconfirmed" in approval_blockers(non_zjw, human_formula_review=True)

    # 其他硬门禁在人工通过路径下依然必须拦截。
    blocked_other = _candidate(
        stem_text="",
        figures=[{"artifact_id": "art1", "role": None}],
        split_evidence=_evidence(
            problems=["content_asset_formula_unconfirmed", "missing_stem", "figure_asset_missing"],
            figure_refs=[{"artifact_id": "art1", "role": None}],
        ),
    )
    other_blockers = approval_blockers(blocked_other, human_formula_review=True)
    assert "content_asset_formula_unconfirmed" not in other_blockers
    assert "missing_stem" in other_blockers
    assert "figure_asset_missing" in other_blockers
    assert "figure_role_unresolved" in other_blockers


def test_publish_gate_accepts_human_confirmed_formula_asset_only_for_formula_kind():
    """发布门禁仅放行人工凭证中记录且当前识别分类仍为 formula 的内容图。"""
    candidate = _candidate()
    formula_evidence = _evidence(
        asset_decisions=[{"figure_id": "f1", "kind": "formula", "transcription": "\\alpha"}],
    )
    # 默认/自动路径未携带人工确认集合，仍阻塞。
    assert unresolved_zjw_content_assets(_bundle(), candidate, formula_evidence) == ["f1"]
    # 携带人工确认的公式图 ID 后放行。
    assert unresolved_zjw_content_assets(
        _bundle(), candidate, formula_evidence, human_confirmed_formula_ids=frozenset({"f1"}),
    ) == []
    # 若该图当前并非 formula 分类（例如普通配图或不确定图），即使出现在人工集合里也不放行。
    non_formula_evidence = _evidence(
        asset_decisions=[{"figure_id": "f1", "kind": "figure"}],
    )
    assert unresolved_zjw_content_assets(
        _bundle(), candidate, non_formula_evidence, human_confirmed_formula_ids=frozenset({"f1"}),
    ) == ["f1"]


def _option_figure_png() -> bytes:
    with pymupdf.open() as document:
        page = document.new_page(width=100, height=100)
        for index in range(5):
            top = 20 * index
            page.draw_rect(pymupdf.Rect(0, top, 100, top + 20), color=None, fill=((index + 1) / 5, 0, 0))
        return page.get_pixmap().tobytes("png")


def _prepared_option_figure_response(question_no: int, image_labels: str) -> tuple[dict, dict]:
    question_key = f"q{question_no:04d}"
    question = {"question_key": question_key, "question_no": str(question_no)}
    png = _option_figure_png()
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
        SOLUTION_FIGURE_FIELD: {"status": "none", "regions": []},
    }
    return {"bundle": bundle, "assets": assets, "images": [png, png], "content_hash": "fixture"}, raw


@pytest.mark.parametrize("image_labels", ["ABCD", "ABC"])
def test_zjw_does_not_mark_option_images_missing_during_recognition(image_labels):
    prepared, raw = _prepared_option_figure_response(18, image_labels)
    result = pipeline._validate_parsed_response(
        prepared["bundle"], raw, source_order=18, edition="annotated", locate_solution_figures=True,
    )
    assert [ref["option_label"] for ref in result["figure_refs"]] == list(image_labels)
    assert all(ref["artifact_id"] is None for ref in result["figure_refs"])
    assert "option_figure_missing" not in result["problems"]

