import json

from app.services.questions.english_grading import validated_grades


def test_unrequested_invalid_duplicate_missing_and_malformed(caplog):
    rows = [{"key": "a", "verdict": "gaokao"}, {"key": "b", "verdict": "rare"},
            {"key": "c", "verdict": "maybe"}, {"key": "d", "verdict": "rare"},
            {"key": "d", "verdict": "gaokao"}, {"key": "f", "verdict": "rare", "extra": 1},
            {"key": "other", "verdict": "gaokao"}, None]
    result = validated_grades(json.dumps({"items": rows}), set("abcdef"))
    assert [(g.key, g.verdict) for g in result] == [("a", "gaokao"), ("b", "rare")]
    assert "缺失" in caplog.text
    assert validated_grades("not JSON", {"x"}) == []
