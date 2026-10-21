"""已经补齐内容后的无 correction 重审可以消解旧文字选项门禁。"""

import pytest
from app.services.imports.ai_review_transcription_v5 import resolved_problem_codes

CODES = {
    "option_identity_invalid",
    "option_labels_incomplete",
    "option_prefix_unresolved",
    "option_labels_unresolved",
}


def sample():
    candidate = {
        "stem_text": "其中正确的命题个数是（）．",
        "question_type": "choice",
        "figures": [],
        "options_json": [{"label": x, "text": f"{i}个"} for i, x in enumerate("ABCD")],
    }
    result = {
        "content_checks": {
            "source_completeness": "complete",
            "transcription": "consistent",
        },
        "field_checks": {"options_json": "ok", "stem_text": "ok"},
    }
    return candidate, result


def test_already_repaired_content_can_clear_stale_option_flags_without_new_correction():
    candidate, result = sample()
    resolved = resolved_problem_codes(result, candidate, {}, bundle={}, images=[])
    assert CODES <= resolved
    assert (
        not {
            "option_figure_missing",
            "figure_binding_unresolved",
            "text_binding_unresolved",
        }
        & resolved
    )


def test_same_round_confirmed_stem_and_options_corrections_can_clear_prefix():
    candidate, result = sample()
    result["field_checks"].update(stem_text="missing", options_json="missing")
    result["content_checks"]["transcription"] = "mismatched"
    corrections = {name: candidate[name] for name in ("stem_text", "options_json")}
    assert CODES <= resolved_problem_codes(result, candidate, corrections, bundle={}, images=[])
    corrections.pop("stem_text")
    assert "option_prefix_unresolved" not in resolved_problem_codes(result, candidate, corrections, bundle={}, images=[])


@pytest.mark.parametrize(
    "case",
    [
        "incomplete_source",
        "unchecked_options",
        "missing_a",
        "duplicate",
        "unconfirmed_stem",
        "missing_stem",
    ],
)
def test_gate_does_not_clear_on_insufficient_evidence(case):
    candidate, result = sample()
    if case == "incomplete_source":
        result["content_checks"]["source_completeness"] = "incomplete"
    elif case == "unchecked_options":
        result["field_checks"]["options_json"] = "incorrect"
    elif case == "missing_a":
        candidate["options_json"].pop(0)
    elif case == "duplicate":
        candidate["options_json"][1]["label"] = "A"
    elif case == "unconfirmed_stem":
        result["field_checks"]["stem_text"] = "incorrect"
    else:
        candidate["stem_text"] = ""
    resolved = resolved_problem_codes(result, candidate, {}, bundle={}, images=[])
    if case in {"unconfirmed_stem", "missing_stem"}:
        assert "option_prefix_unresolved" not in resolved
    else:
        assert not CODES & resolved
