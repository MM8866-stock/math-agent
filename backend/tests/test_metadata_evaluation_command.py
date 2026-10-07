"""本地元数据评估只验证响应和人工参考，不触碰数据库或出站网关。"""

import json
from pathlib import Path

import pytest

from scripts.evaluate_question_metadata import evaluate_cases, main


@pytest.fixture
def payloads():
    return json.loads(
        (Path(__file__).parent / "fixtures/metadata/fixed_cases.json").read_text(encoding="utf-8")
    )["cases"]


def test_no_reference_does_not_claim_accuracy_or_calibration(payloads):
    report = evaluate_cases([{"id": "plain", "response": payloads["plain_with_source_tag"]}])
    assert report["valid"] == 1
    assert report["knowledge_precision"] is None
    assert report["knowledge_recall"] is None
    assert report["difficulty_level_agreement"] is None
    assert report["cases"][0]["final_score"] == 25
    assert report["cases"][0]["calibration_status"] == "uncalibrated"
    assert report["cases"][0]["label"] is None
    assert "facts" not in report["cases"][0]


def test_human_reference_metrics_and_invalid_response_are_separate(payloads):
    report = evaluate_cases([
        {"id": "reference", "response": payloads["plain_with_source_tag"], "expected": {
            "knowledge_ids": ["hs.set_logic.set.membership"],
            "difficulty_levels": {"knowledge_span": "L1", "method_entry": "L2"},
        }},
        {"id": "invalid", "response": payloads["invalid_catalog_id"]},
    ])
    assert report["valid"] == 1 and report["invalid"] == 1
    assert report["knowledge_reference_cases"] == 1
    assert report["knowledge_precision"] == report["knowledge_recall"] == 1
    assert report["difficulty_reference_dimensions"] == 2
    assert report["difficulty_level_agreement"] == 0.5


def test_uncertain_result_has_no_total(payloads):
    report = evaluate_cases([{"id": "uncertain", "response": payloads["no_source_tag_no_solution"]}])
    assert report["cases"][0]["final_score"] is None
    assert report["cases"][0]["uncertain_dimensions"] == ["condition_transform"]


@pytest.mark.parametrize("expected", [
    {"knowledge_ids": ["not-in-catalog"]},
    {"difficulty_levels": {"not-a-dimension": "L2"}},
    {"difficulty_levels": {"knowledge_span": "L5"}},
    {"knowledge_ids": ["hs.set_logic.set.membership"] * 2},
    {"total_score": 100},
])
def test_invalid_human_reference_is_rejected(payloads, expected):
    with pytest.raises(ValueError):
        evaluate_cases([{"id": "bad-reference", "response": payloads["plain_with_source_tag"], "expected": expected}])


def test_duplicate_case_is_rejected(payloads):
    case = {"id": "duplicate", "response": payloads["plain_with_source_tag"]}
    with pytest.raises(ValueError, match="唯一"):
        evaluate_cases([case, case])


def test_cli_exit_codes(tmp_path, payloads, capsys):
    source = tmp_path / "cases.json"
    source.write_text(json.dumps([{"id": "valid", "response": payloads["plain_with_source_tag"]}]))
    assert main(["--input", str(source)]) == 0
    assert json.loads(capsys.readouterr().out)["mode"] == "offline"
    source.write_text(json.dumps([{"id": "invalid", "response": payloads["invalid_catalog_id"]}]))
    assert main(["--input", str(source)]) == 1
    capsys.readouterr()
    source.write_text("not json")
    assert main(["--input", str(source)]) == 2
    assert "error" in json.loads(capsys.readouterr().err)
