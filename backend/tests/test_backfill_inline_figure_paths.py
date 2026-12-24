"""内联 figure_id 回填只按候选自身的唯一映射替换，无法映射时整条跳过。"""
from types import SimpleNamespace

from scripts.backfill_inline_figure_paths import candidate_paths
from app.services.zjw.question_figures import bind_inline_figure_paths

P2 = "/api/v1/question-candidates/c1/figures/a2"
P3 = "/api/v1/question-candidates/c1/figures/a3"


def _candidate(stem, refs, figures):
    return SimpleNamespace(stem_text=stem, split_evidence={"figure_refs": refs}, figures=figures)


def _refs(*pairs):
    return [{"figure_id": fid, "artifact_id": aid} for fid, aid in pairs]


def test_backfill_maps_only_registered_ids_and_is_idempotent():
    figures = [{"artifact_id": "a2", "path": P2, "role": "stem"}, {"artifact_id": "a3", "path": P3, "role": "stem"}]
    candidate = _candidate("A. ![](q0018-f0002)\nB. ![](q0018-f0003)",
                           _refs(("q0018-f0002", "a2"), ("q0018-f0003", "a3")), figures)
    paths = candidate_paths(candidate)
    new = bind_inline_figure_paths(candidate.stem_text, paths)
    assert new == f"A. ![]({P2})\nB. ![]({P3})"
    candidate.stem_text = new
    assert bind_inline_figure_paths(new, candidate_paths(candidate)) == new


def test_backfill_skips_whole_candidate_when_any_reference_is_ambiguous():
    figures = [{"artifact_id": "a2", "path": P2, "role": "stem"}, {"artifact_id": "a3", "path": P3, "role": "solution"}]
    stem = "A. ![](q0018-f0002)\nB. ![](q0018-f0003)"
    assert candidate_paths(_candidate(stem, _refs(("q0018-f0002", "a2"), ("q0018-f0003", "a3")), figures)) is None
    assert candidate_paths(_candidate(stem, _refs(("q0018-f0002", "a2")), figures)) is None
    duplicate = _refs(("q0018-f0002", "a2"), ("q0018-f0002", "a3"), ("q0018-f0003", "a3"))
    assert candidate_paths(_candidate(stem, duplicate, figures)) is None
