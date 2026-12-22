"""识别模型 problems 闭合清单：提示词、入库校验与中文说明保持一致。"""

from app.services.imports.ai_review_text import STRUCTURAL_FALLBACK, structural_problem
from app.services.imports.english_recognition import ENGLISH_PROBLEM_FLAGS, build_english_pdf_visual_prompt
from app.services.imports.physics_recognition import PHYSICS_PROBLEM_FLAGS, build_physics_pdf_visual_prompt
from app.services.imports.recognition_problems import (
    GENERAL_PROBLEM_CODES,
    MODEL_PROBLEM_CODES,
    UNCLASSIFIED_PROBLEM,
    closed_problem_codes,
)
from app.services.imports.stages.extract import build_visual_request, validate_visual_result
from tests.test_source_edition import bundle, raw


def test_every_model_code_has_reviewer_text_and_subject_flags_are_members():
    for code in [*MODEL_PROBLEM_CODES, UNCLASSIFIED_PROBLEM]:
        assert structural_problem(code) != STRUCTURAL_FALLBACK, code
    assert set(GENERAL_PROBLEM_CODES) <= set(MODEL_PROBLEM_CODES)
    assert ENGLISH_PROBLEM_FLAGS <= set(MODEL_PROBLEM_CODES)
    assert PHYSICS_PROBLEM_FLAGS <= set(MODEL_PROBLEM_CODES)


def test_unknown_or_malformed_codes_become_one_unclassified_problem():
    # 生产数据中模型自创过 answer_image_unreadable、字段名和数字。
    assert closed_problem_codes(
        ["answer_image_unreadable", "answer", "4", 8, {"code": "x"}, "stem_unreadable", "stem_unreadable"],
    ) == [UNCLASSIFIED_PROBLEM, "stem_unreadable"]


def test_model_output_is_closed_at_the_shared_validator():
    result = validate_visual_result(
        bundle(), {**raw(), "problems": ["answer_unreadable", "ocr_uncertainty"]}, source_order=1,
    )
    assert result["problems"] == ["answer_unreadable", UNCLASSIFIED_PROBLEM]


def test_prompts_list_the_closed_codes():
    math_prompt = build_visual_request(bundle(), [b"", b"", b""])[0]["content"][0]["text"]
    english = build_english_pdf_visual_prompt("{}", [])
    physics = build_physics_pdf_visual_prompt("{}", [])
    for prompt in (math_prompt, english, physics):
        assert "不得自创代码" in prompt
        assert all(code in prompt for code in GENERAL_PROBLEM_CODES)
    assert all(code in english for code in ENGLISH_PROBLEM_FLAGS)
    assert all(code in physics for code in PHYSICS_PROBLEM_FLAGS)
    assert "listening_audio_missing" not in math_prompt
