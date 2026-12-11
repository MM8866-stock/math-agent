"""组卷网 MinerU 解析分流的审核验收：只允许从原图修复短答案。"""

import pytest

from app.services.imports.ai_review_contract import evaluate_response
from app.services.imports.recognition import PIPELINE_ZJW_QUESTION
from tests.test_transcription_v4_contract import _request
from tests.test_transcription_v7_contract import wire


def _annotated_request():
    # 模拟解析 OCR 产出了正文，但漏掉原图独立一行的短答案。
    req = _request(solution_text="原图已有的解析正文。")
    req["source_context"]["pipeline_version"] = PIPELINE_ZJW_QUESTION
    req["bundle"].update(answer_state="selected", solution_state="selected")
    req["images"].append(
        {"image_id": "part:answer", "role": "answer_solution", "mime_type": "image/png"}
    )
    return req


@pytest.mark.parametrize("has_visible_answer", [True, False])
def test_mineru_missing_short_answer_requires_original_image_evidence(has_visible_answer):
    req = _annotated_request()
    data = wire(req)
    evidence = {"image_ids": ["part:answer"], "observation": "解析原图独立一行清楚写有答案 A"}
    if has_visible_answer:
        data["fields"]["answer_text"] = {"value": "A", "evidence": evidence}
    else:
        data["fields"]["answer_text"] = {
            "problem": "source_unreadable",
            "evidence": {**evidence, "observation": "解析原图的独立答案行不可辨认"},
        }
    decision = evaluate_response(data, req, blockers=["answer_expected_missing"])
    assert decision.status == ("passed" if has_visible_answer else "needs_review")
    assert decision.corrections == ({"answer_text": "A"} if has_visible_answer else {})