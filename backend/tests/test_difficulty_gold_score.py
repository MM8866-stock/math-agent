"""分别核对各强度、两轮、选择性填写和缺测分母。"""

import json

import pytest

from app.services.metadata import difficulty_gold_score as scorer


def exported():
    return {
        "version": "difficulty_gold_v1",
        "items": [
            {
                "id": uid,
                "grade": grade,
                "dims": {"knowledge": level, "computation": None, "thinking": None},
                "note": "保密备注",
            }
            for uid, grade, level in (
                ("a", "中等", "L2"),
                ("b", "简单", None),
                ("c", None, "L0"),
            )
        ],
    }


def predictions():
    return {
        effort: {
            scheme + turn: {
                "a/whole": {"grade": "中等", "dims": {"knowledge": "L2"}},
                "b/whole": {"grade": "较难", "dims": {"knowledge": "L1"}},
                "c/whole": {"grade": "极难", "dims": {"knowledge": "L1"}},
            }
            for scheme in "ABC"
            for turn in "12"
        }
        for effort in ("off", "medium", "high")
    }


def test_deltas_missing_and_optional_labels():
    data = predictions()
    data["high"]["C2"]["a/whole"] = {"grade": "简单", "dims": {"knowledge": "L0"}}
    del data["off"]["B1"]["b/whole"]
    result = scorer.score(exported(), data, ["c", "a", "b"])
    assert "保密备注" not in str(result)
    assert result["labeled"] == {
        "grade": 2,
        "knowledge": 2,
        "computation": 0,
        "thinking": 0,
    }
    assert result["common_questions"]["grade"] == 1
    assert result["common_questions"]["knowledge"] == 2
    assert result["scores"]["off"]["B"]["round1"]["grade"]["missing"] == 1
    assert result["scores"]["off"]["B"]["combined"]["grade"]["n"] == 3
    assert result["scores"]["medium"]["B"]["common"]["grade"]["exact_rate"] == 1
    c = result["scores"]["high"]["C"]
    assert c["round1"]["grade"]["exact"] == 1
    assert c["round2"]["grade"]["easier"] == 1
    assert c["combined"]["grade"]["exact_rate"] == 0.25
    assert c["combined"]["grade"]["within_one_rate"] == 0.5
    assert c["combined"]["grade"]["harder_rate"] == 0.5
    assert c["combined"]["grade"]["easier_rate"] == 0.25
    assert c["combined"]["knowledge"]["within_one_rate"] == 0.75
    assert c["combined"]["thinking"]["exact_rate"] is None


@pytest.mark.parametrize(
    "field,value",
    [("id", "b"), ("grade", "L0"), ("extra", True), ("dims", {"thinking": "L5"})],
)
def test_reject_foreign_or_invalid_annotations(field, value):
    payload = exported()
    payload["items"][0][field] = value
    with pytest.raises(ValueError):
        scorer.score(payload, predictions(), ["a", "b", "c"])


def test_load_only_isolated_experiment_rounds(tmp_path):
    data = predictions()
    high = data.pop("high")
    high["A1"]["a/whole"]["grade"] = "极难"
    data["old"] = {}
    for directory, content in [
        ("思考强度", data),
        ("high全量", dict(high, B_ref={}, D1={})),
    ]:
        folder = tmp_path / directory
        folder.mkdir()
        (folder / "逐题结果.json").write_text(json.dumps(content))
    parsed = scorer.load_predictions(tmp_path)
    assert set(parsed) == {"off", "medium", "high"}
    assert parsed["high"] == high
    assert parsed["off"]["A1"]["a/whole"]["grade"] == "中等"
