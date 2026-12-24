"""离线量规与盲标样本的回归边界。"""

from hashlib import sha256
import json

import pytest

from app.services.metadata import difficulty_validation as validation
from app.services.metadata import difficulty_gold
from app.services.metadata.matrix import (
    MATRIX_VERSION,
    MATRIX_VERSION_V2_1,
    load_matrix_seed,
    matrix_snapshot,
)
from app.services.metadata.prompts import analysis_system_prompt
from app.utils.errors import BusinessError


def test_candidate_rubric_is_opt_in_and_preserves_tables():
    assert MATRIX_VERSION == "hs_math_matrix_v2"
    assert MATRIX_VERSION_V2_1 == "hs_math_matrix_v2_1"
    old = load_matrix_seed()
    new = load_matrix_seed(version=MATRIX_VERSION_V2_1)
    assert old.version_key == MATRIX_VERSION
    assert new.version_key == MATRIX_VERSION_V2_1
    assert (
        old.content_hash
        == "73ccbb83c6f2167be3be3deabe68805a308d4da17d17cd5267dfb28b7b2b359d"
    )
    assert old.content_hash != new.content_hash
    assert old.source_manifest == new.source_manifest
    assert new.calibration_status == old.calibration_status == "uncalibrated"
    assert matrix_snapshot() == matrix_snapshot(version=MATRIX_VERSION)
    for fn in (matrix_snapshot, load_matrix_seed):
        with pytest.raises(BusinessError):
            fn(version="unknown")


def test_prompt_changes_only_the_seven_level_descriptions():
    old = matrix_snapshot()
    new = matrix_snapshot(version=MATRIX_VERSION_V2_1)
    refs = ["stem", "solution"]
    baseline = analysis_system_prompt(rubric=old, source_refs=refs)
    assert (
        sha256(baseline.encode()).hexdigest()
        == "f98a896a6e6c99cba9a32beb281e9e03ba7837d71e598b8612d6078de66e3ba9"
    )
    changes = {
        (k, lv)
        for k, r in new.items()
        for lv, v in r["levels"].items()
        if v != old[k]["levels"][lv]
    }
    assert changes == {
        ("knowledge", "L2"),
        ("knowledge", "L3"),
        ("computation", "L1"),
        ("computation", "L2"),
        ("thinking", "L1"),
        ("thinking", "L2"),
        ("thinking", "L3"),
    }
    expected = baseline
    for k, lv in changes:
        expected = expected.replace(old[k]["levels"][lv], new[k]["levels"][lv])
    assert analysis_system_prompt(rubric=new, source_refs=refs) == expected
    for text in ("逻辑问法", "独立结论", "常规反例", "建立递推", "不可省略"):
        assert text in expected
    assert "锚题比照" not in expected


def test_blind_validation_strips_strata_and_isolates_backup(monkeypatch, tmp_path):
    ids = validation.validation_ids()
    assert len(set(ids)) == 40
    entries = [
        dict(
            id=uid + "/whole",
            layer="高考" if i < 20 else "模考",
            paper="private_paper",
            stratum="private_result",
            images=[],
            snapshot=dict(
                question_id=uid,
                stem_text="difficulty_gold_v1 </script>",
                answer_text="A",
                solution_text="解",
                options_json=None,
                figures=[],
            ),
        )
        for i, uid in enumerate(ids)
    ]
    sample = tmp_path / "sample.json"
    sample.write_text(json.dumps(entries[::-1]))
    rows = validation.validation_rows(sample)
    assert [r["id"] for r in rows] == ids
    monkeypatch.setattr(difficulty_gold, "katex_assets", lambda main: ("", "", ""))
    html = validation.render_validation(rows, tmp_path)
    assert "private_" not in html
    assert r"difficulty_gold_v1 \u003c/script>" in html
    assert 'const VERSION = "difficulty_gold_v2"' in html
    assert "difficulty_gold_v2::" in html and "difficulty-gold-v2-" in html
    assert "difficulty_gold_v1::" not in html
    entries[0]["layer"] = "模考"
    sample.write_text(json.dumps(entries))
    with pytest.raises(ValueError, match="各 20"):
        validation.validation_rows(sample)
    entries[0] = entries[1]
    sample.write_text(json.dumps(entries))
    with pytest.raises(ValueError, match="冻结"):
        validation.validation_rows(sample)
