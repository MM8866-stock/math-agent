"""人工回收前仅用虚构数据验证分层、方向和两批隔离。"""

import pytest
from app.services.metadata.difficulty_validation_score import STAGES, compare

SOURCES = {"one": "高考", "two": "模考"}


def inputs():
    payload = {
        "version": "difficulty_gold_v2",
        "items": [
            {
                "id": "one",
                "grade": "中等",
                "dims": {"knowledge": "L1", "computation": None, "thinking": None},
                "note": "",
            },
            {
                "id": "two",
                "grade": "较难",
                "dims": {"knowledge": None, "computation": None, "thinking": "L3"},
                "note": "私有",
            },
        ],
    }
    preds = {
        stage: {
            "one/whole": {
                "grade": "中等",
                "dims": {"knowledge": "L2", "computation": "L1", "thinking": "L2"},
            },
            "two/whole": {
                "grade": "简单",
                "dims": {"knowledge": "L1", "computation": "L0", "thinking": "L1"},
            },
        }
        for stage in STAGES
    }
    return payload, preds


def test_compare_two_rounds_with_missing_results():
    payload, preds = inputs()
    preds["high/N2"]["two/whole"] = None
    preds["off/A1"]["one/whole"] = {
        "grade": "极难",
        "dims": {"knowledge": "L3", "computation": "L3", "thinking": "L4"},
    }
    out = compare(payload, preds, SOURCES, ["two", "one"])
    assert "私有" not in str(out)
    assert set(out["全部"]) == {"off/A", "off/N", "high/A", "high/N"}
    assert out["高考"]["off/A"]["grade"]["combined"]["harder_rate"] == 0.5
    assert out["模考"]["high/N"]["grade"]["combined"]["missing"] == 1
    assert out["全部"]["high/N"]["grade"]["combined"]["n"] == 3
    assert out["全部"]["off/N"]["grade"]["common"]["n"] == 2
    assert out["全部"]["off/N"]["grade"]["combined"]["easier"] == 2
    assert out["全部"]["off/N"]["grade"]["combined"]["within_one_rate"] == 0.5
    assert out["全部"]["off/A"]["grade"]["round1"]["matrix"][1][3] == 1
    assert out["全部"]["off/A"]["knowledge"]["combined"]["harder"] == 2
    assert out["全部"]["off/A"]["computation"]["combined"]["exact_rate"] is None


def test_reject_wrong_split_incomplete_and_inconsistent_data():
    payload, preds = inputs()
    with pytest.raises(ValueError):
        compare(payload, preds, SOURCES, list(SOURCES), training=True)
    payload["version"] = "difficulty_gold_v1"

    def training():
        return compare(payload, preds, SOURCES, list(SOURCES), training=True)

    assert training()["全部"]["high/N"]["grade"]["combined"]["n"] == 4
    payload["items"][0]["grade"] = None
    with pytest.raises(ValueError, match="四档标注"):
        training()
    payload["items"][0]["grade"] = "简单"
    preds["off/A2"]["one/whole"]["grade"] = "极难"
    with pytest.raises(ValueError, match="三维"):
        training()
    del preds["off/A2"]
    with pytest.raises(ValueError, match="轮次"):
        training()
