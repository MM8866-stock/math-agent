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
    for row in anchors.load_anchors():
        assert section.count(row.reason) == 1
        assert str(row.question_id) not in enhanced
    monkeypatch.setattr(anchors, "ANCHOR_PATH", tmp_path / "missing.json")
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
