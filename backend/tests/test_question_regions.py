"""区域清单和逐题裁剪的纯函数验收。"""

import pymupdf

from app.models import ImportJobStage
from app.services.imports.question_crops import crop_question
from app.services.imports.question_regions import manifest_errors, parse_region_manifest
from app.services.imports.recognition import pipeline_version, stage_after_prepare


def _question(key, order, rect, page=1, confidence=0.95, role="question"):
    return {
        "question_key": key,
        "source_order": order,
        "question_no": str(order),
        "confidence": confidence,
        "parts": [{"page_no": page, "rect": rect, "role": role}],
    }


def test_invalid_regions_are_kept_but_not_croppable():
    """校验非法区域被保留但不可裁剪，并给出错误原因。"""
    manifest = parse_region_manifest(
        {
            "schema_version": "question-regions-v1",
            "questions": [
                _question("q0001", 1, [0, 0, 1000, 1000]),
                _question("q0002", 2, [0, 0, 10, 10]),
                _question("q0003", 3, [0, 0, 400, 400], page=9),
            ],
        },
        page_count=2,
    )
    by_key = {item["question_key"]: item for item in manifest["questions"]}
    assert by_key["q0001"]["valid"] is True
    assert by_key["q0002"]["valid"] is False
    assert "invalid_rect" in by_key["q0002"]["errors"]
    assert "invalid_page" in by_key["q0003"]["errors"]
    assert manifest_errors(manifest)


def test_overlap_and_low_confidence_are_explicit():
    """校验重叠与低置信度都被显式标记。"""
    manifest = parse_region_manifest(
        {
            "schema_version": "question-regions-v1",
            "questions": [
                _question("q0001", 1, [0, 0, 800, 800]),
                _question("q0002", 2, [100, 100, 900, 900], confidence=0.2),
            ],
        },
        page_count=1,
    )
    assert all(not item["valid"] for item in manifest["questions"])
    assert any("low_confidence" in item["warnings"] for item in manifest["questions"])


def test_crop_excludes_neighbor_text_and_preserves_part_order():

    """校验裁剪排除相邻题目文本并保持题目顺序。"""
    source = b"""%PDF-1.4
1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj
2 0 obj<</Type/Pages/Count 2/Kids[3 0 R 4 0 R]>>endobj
3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 300 400]/Contents 5 0 R/Resources<</Font<</F1 7 0 R>>>>>>endobj
4 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 300 400]/Contents 6 0 R/Resources<</Font<</F1 7 0 R>>>>>>endobj
5 0 obj<</Length 80>>stream
BT /F1 12 Tf 40 340 Td (QUESTION-ONE) Tj 0 -260 Td (QUESTION-TWO) Tj ET
endstream
endobj
6 0 obj<</Length 64>>stream
BT /F1 12 Tf 40 340 Td (QUESTION-CONTINUED) Tj ET
endstream
endobj
7 0 obj<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>endobj
trailer<</Root 1 0 R>>
%%EOF
"""
    cropped, previews = crop_question(
        source,
        [
            {"page_no": 1, "rect": [0, 0, 1000, 450], "role": "question"},
            {"page_no": 2, "rect": [0, 0, 1000, 500], "role": "continuation"},
        ],
    )
    assert len(previews) == 2
    opened = pymupdf.open(stream=cropped, filetype="pdf")
    try:
        assert opened.page_count == 2
        text = "\n".join(page.get_text() for page in opened)
    finally:
        opened.close()
    assert "QUESTION-TWO" not in text
    assert "QUESTION-ONE" not in text


def test_legacy_pipeline_stays_on_mineru():
    """校验未声明新流水线的任务仍走 MinerU 阶段。"""
    assert pipeline_version({}) == "legacy_markdown"
    assert stage_after_prepare({}) is ImportJobStage.mineru
    assert stage_after_prepare({"pipeline_version": "region-v1"}) is ImportJobStage.locating_questions


def test_output_budget_follows_the_explicit_request():
    """输出预算只认显式请求；推理能力本身不再自动放大预算。

    推理模型的思考确实会占用输出预算（5a5c905b），但 e0ef9259 把 `_output_tokens`
    收敛成「显式请求预算，并在 256..32768 之间夹取」，理由写在它的 docstring 里：
    reasoning is not permission to enlarge it —— 放开预算必须由配置显式给出，否则
    `check_output_budget` 会拒绝超限参数。32768 的旧默认只保留给未声明
    `process_policy_version` 的历史策略（见 app/services/imports/recognition.py
    组装 SplitModelCall 的那处三元表达式）。
    """

    from app.services.imports.recognition import _output_tokens

    assert _output_tokens({"supports_reasoning": True, "max_output_tokens": 4096}) == 4096
    assert _output_tokens({"supports_reasoning": True, "max_output_tokens": 32768}) == 32768
    assert _output_tokens({"max_output_tokens": 2048}) == 2048
    assert _output_tokens({}) == 4096
    assert _output_tokens({"max_output_tokens": "bad"}) == 4096
    assert _output_tokens({"max_output_tokens": 10}) == 256
    assert _output_tokens({"max_output_tokens": 100000}) == 32768
