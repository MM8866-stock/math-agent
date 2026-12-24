"""锚题草案与现行评定提示词的隔离。"""

import json
from collections import Counter
from itertools import product

import pytest
from pydantic import ValidationError

from app.services.metadata import anchors
from app.services.metadata.catalog import LEVEL_ORDER
from app.services.metadata.matrix import MATRIX_KEYS, matrix_snapshot
from app.services.metadata.prompts import analysis_system_prompt


def test_draft_has_three_distinct_examples_per_cell_without_content():
    rows = anchors.load_anchors()
    assert len({a.question_id for a in rows}) == 45
    assert Counter((a.dimension, a.level) for a in rows) == {
        cell: 3 for cell in product(MATRIX_KEYS, LEVEL_ORDER)
    }
    for row in rows:
        assert set(row.model_dump()) == {"question_id", "dimension", "level", "reason"}
        assert row.reason.strip()


@pytest.mark.parametrize(
    "patch",
    [
        {"dimension": "method"},
        {"level": "L5"},
        {"level": "L1"},  # 合法等级但破坏每格三题
        {"reason": " "},
        {"question_id": "invalid"},
        {"stem": "不允许携带题面"},
    ],
)
def test_invalid_anchor_rejected(patch):
    rows = json.loads(anchors.ANCHOR_PATH.read_bytes())
    rows[0].update(patch)
    with pytest.raises(ValidationError):
        anchors.DifficultyAnchors.model_validate(rows)


def test_repeated_question_rejected_even_across_dimensions():
    rows = json.loads(anchors.ANCHOR_PATH.read_bytes())
    rows[-1]["question_id"] = rows[0]["question_id"]
    with pytest.raises(ValidationError, match="不得重复"):
        anchors.DifficultyAnchors.model_validate(rows)


def test_optional_comparison_preserves_default_and_evidence(monkeypatch, tmp_path):
    rubric = matrix_snapshot()
    args = dict(rubric=rubric, source_refs=["stem", "solution"])
    enhanced = analysis_system_prompt(**args, use_anchors=True)
    section = anchors.anchor_guidance(rubric)
    assert enhanced.count(section) == 1
    assert "逐维" in section and "相邻" in section
    assert "不得写入 evidence_refs" in section
    for row in anchors.load_anchors(confirmed=True):
        assert section.count(row.reason) == 1
        assert str(row.question_id) not in enhanced
    monkeypatch.setattr(anchors, "CONFIRMED_PATH", tmp_path / "missing.json")
    original = analysis_system_prompt(**args)
    assert original == analysis_system_prompt(**args, use_anchors=False)
    assert original == enhanced.replace(section, "")
    assert "锚题" not in original
    with pytest.raises(FileNotFoundError):
        analysis_system_prompt(**args, use_anchors=True)


def test_anchor_requires_exact_matrix():
    rubric = matrix_snapshot()
    rubric["knowledge"]["levels"]["L0"] = "另一口径"
    with pytest.raises(ValueError, match="三维量规"):
        analysis_system_prompt(rubric=rubric, source_refs=["stem"], use_anchors=True)


def test_review_embeds_data_without_allowing_script_injection(monkeypatch, tmp_path):
    from app.services.metadata import anchor_review

    monkeypatch.setattr(
        anchor_review, "katex_assets", lambda _: ("CSS_STUB", "JS_STUB", "LICENSE_STUB")
    )
    row = anchors.load_anchors()[0].model_dump(mode="json")
    row.update(stem="</script><script>untrusted()</script>", answer="x", solution="y")
    html = anchor_review.render_page([row], tmp_path)
    assert "<script>untrusted()" not in html
    assert r"\u003c/script>" in html
    for key in (
        "CSS_STUB",
        "JS_STUB",
        "LICENSE_STUB",
        row["question_id"],
        row["reason"],
    ):
        assert key in html
    for key in ("__KATEX_CSS__", "__KATEX_JS__", "__RUBRIC_JSON__", "__ROWS_JSON__"):
        assert key not in html
    for dim in matrix_snapshot().values():
        assert all(level in html for level in dim["levels"].values())


def test_confirmation_moves_only_the_reviewed_question_and_replaces_its_rationale():
    draft = {a.question_id: a for a in anchors.load_anchors()}
    confirmed = {a.question_id: a for a in anchors.load_anchors(confirmed=True)}
    assert draft.keys() == confirmed.keys()
    changed = [key for key in draft if draft[key] != confirmed[key]]
    assert [str(key) for key in changed] == ["d4495dc8-9890-4ef1-a00b-cd6dd5b5efb6"]
    old, new = draft[changed[0]], confirmed[changed[0]]
    assert (old.dimension, old.level) == ("knowledge", "L1")
    assert (new.dimension, new.level) == ("knowledge", "L2")
    prompt = anchors.anchor_guidance(matrix_snapshot())
    assert old.reason not in prompt
    assert new.reason in next(
        line for line in prompt.splitlines() if line.startswith("L2 ")
    )
    assert "01ddb4c4-2312-4d99-8c64-b58d1c7afe43" not in {str(key) for key in confirmed}
    with pytest.raises(ValidationError, match="标尺版本"):
        anchors.DifficultyAnchors.model_validate_json(
            anchors.ANCHOR_PATH.read_bytes(), context={"confirmed": True}
        )


def test_thinking_only_leaves_knowledge_and_computation_unchanged():
    rubric = matrix_snapshot()
    args = dict(rubric=rubric, source_refs=["stem", "solution"])
    base = analysis_system_prompt(**args)
    selective = analysis_system_prompt(**args, use_anchors="thinking")
    section = anchors.anchor_guidance(rubric, thinking_only=True)
    assert selective.count(section) == 1
    assert selective.replace(section, "") == base
    assert "只在评定数学思维时" in section
    assert "知识广度和运算复杂度各自沿用上方量规" in section
    assert "不得写入 evidence_refs" in section
    rows = anchors.load_anchors(confirmed=True)
    for row in rows:
        assert section.count(row.reason) == int(row.dimension == "thinking")
    for level in LEVEL_ORDER:
        (line,) = (
            line for line in section.splitlines() if line.startswith(level + " ")
        )
        assert sum(row.reason in line for row in rows if row.level == level) == 3
    assert section.splitlines()[1:] == anchors.anchor_guidance(rubric).splitlines()[-6:]


@pytest.mark.parametrize(
    "invalid", ["", "false", "all", "knowledge", "computation", 1, None]
)
def test_invalid_anchor_mode_never_silently_enables_all_dimensions(invalid):
    with pytest.raises(ValueError, match="use_anchors"):
        analysis_system_prompt(
            rubric=matrix_snapshot(), source_refs=["stem"], use_anchors=invalid
        )
