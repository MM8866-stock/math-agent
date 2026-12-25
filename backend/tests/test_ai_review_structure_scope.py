"""T5: 组卷网英语网页原文路线 AI 审核范围（structure-figures-v1）测试。"""

from __future__ import annotations

from types import SimpleNamespace

from app.services.imports.ai_review_adjudication import (
    build_adjudication_request,
    evaluate_and_compose_adjudication,
)
from app.services.imports.ai_review_config import SECONDARY_REVIEW_POLICY_ADJUDICATE
from app.services.imports.ai_review_contract import evaluate_response, review_echo_token
from app.services.imports.ai_review_materials import source_context
from app.services.imports.ai_review_transcription_v7 import (
    TRANSCRIPTION_V7_SCHEMA,
    transcription_v7_system_prompt,
)
from app.services.imports.english_recognition import (
    STRUCTURE_FIGURES_REVIEW_SCOPE,
    STRUCTURE_FIGURES_REVIEW_SUPPLEMENT,
)
from app.services.imports.recognition import PIPELINE_ZJW_QUESTION, ZJW_ENGLISH_HTML_PROMPT_VERSION
from tests.test_transcription_v5_contract import figure_request
from tests.test_transcription_v7_contract import repair, wire


def _structure_request(*, with_options: bool = False) -> dict:
    options = (
        {"options": [{"label": "A", "text": ""}, {"label": "B", "text": "Option B"}]}
        if with_options
        else None
    )
    req = figure_request(options=options)
    req["response_schema"] = TRANSCRIPTION_V7_SCHEMA
    req["source_context"] = {
        "pipeline_version": PIPELINE_ZJW_QUESTION,
        "source_edition": "student",
        "subject": "english",
        "secondary_review_policy": SECONDARY_REVIEW_POLICY_ADJUDICATE,
        "review_scope": STRUCTURE_FIGURES_REVIEW_SCOPE,
    }
    if with_options:
        req["candidate"]["figures"][0]["option_label"] = "B"
    req["echo_token"] = review_echo_token(req)
    req["messages"] = [
        {
            "role": "system",
            "content": transcription_v7_system_prompt(
                pdf_mode=False, source_context=req["source_context"],
            ),
        },
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "descriptor"},
                {"type": "text", "text": '来源图片（按标识核对）：{"image_id":"part:stem"}'},
                {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA=="}},
            ],
        },
    ]
    return req


def test_source_context_and_prompt_include_structure_review_scope():
    html_job = SimpleNamespace(
        stage_inputs={
            "pipeline_version": PIPELINE_ZJW_QUESTION,
            "source_edition": "student",
            "subject": "english",
            "extract_prompt_version": ZJW_ENGLISH_HTML_PROMPT_VERSION,
            "ai_review": {"secondary_review_policy": SECONDARY_REVIEW_POLICY_ADJUDICATE},
        }
    )
    ctx = source_context(html_job)
    assert ctx["review_scope"] == STRUCTURE_FIGURES_REVIEW_SCOPE
    assert ctx["subject"] == "english"

    prompt = transcription_v7_system_prompt(pdf_mode=False, source_context=ctx)
    assert STRUCTURE_FIGURES_REVIEW_SUPPLEMENT in prompt

    # 其他路线（旧英语视觉版、数学学生版）不得写入 review_scope 或结构审核补充提示词。
    legacy_job = SimpleNamespace(
        stage_inputs={
            "pipeline_version": PIPELINE_ZJW_QUESTION,
            "source_edition": "student",
            "subject": "english",
            "extract_prompt_version": "zjw-question-vision-v3",
            "ai_review": {},
        }
    )
    legacy_ctx = source_context(legacy_job)
    assert "review_scope" not in legacy_ctx
    legacy_prompt = transcription_v7_system_prompt(pdf_mode=False, source_context=legacy_ctx)
    assert STRUCTURE_FIGURES_REVIEW_SUPPLEMENT not in legacy_prompt

    # source_context 中的 review_scope 参与审核记录 _source_context 比对。
    assert ctx != legacy_ctx
    assert ctx["review_scope"] == STRUCTURE_FIGURES_REVIEW_SCOPE
    assert "review_scope" not in legacy_ctx


def test_primary_review_converts_stem_text_correction_to_doubt():
    req = _structure_request()
    data = wire(req)
    data["fields"]["stem_text"] = repair("Rewritten stem text from model")

    decision = evaluate_response(data, req, blockers=[])
    assert decision.status == "needs_review"
    assert decision.corrections == {}
    assert any(
        item.get("field") == "stem_text" or item.get("code") == "ambiguous"
        for item in (decision.result or {}).get("unresolved", [])
    )


def test_primary_review_still_applies_figure_correction():
    req = _structure_request(with_options=True)
    data = wire(req)
    data["fields"]["options_json"] = "match"
    data["fields"]["figures"] = {
        "value": [{"figure_id": "f1", "role": "stem", "option_label": "A"}],
        "evidence": {"image_ids": ["part:p1", "figure:f1"], "observation": "原图选项 A 旁对应图 f1"},
    }

    decision = evaluate_response(data, req, blockers=[])
    assert decision.status == "passed"
    assert list(decision.corrections.keys()) == ["figures"]
    assert decision.corrections["figures"][0]["option_label"] == "A"


def test_secondary_adjudication_blocks_text_correction_and_allows_figure_correction():
    req = _structure_request(with_options=True)
    # 先构造一个初审 needs_review 触发增强二审。
    primary_data = wire(req)
    primary_data["fields"]["options_json"] = "match"
    primary_data["fields"]["stem_text"] = repair("Primary attempted stem edit")
    primary_decision = evaluate_response(primary_data, req, blockers=[])
    assert primary_decision.status == "needs_review"
    assert primary_decision.corrections == {}

    sec_request = build_adjudication_request(
        req,
        primary_decision=primary_decision,
        reasons=["primary_needs_review"],
        max_input_chars=64000,
        secondary_model={"model_name": "sec-model", "config_version": 1},
    )
    assert sec_request["source_context"]["review_scope"] == STRUCTURE_FIGURES_REVIEW_SCOPE
    assert STRUCTURE_FIGURES_REVIEW_SUPPLEMENT in sec_request["messages"][0]["content"]

    # 场景 A：二审仍试图改写 stem_text -> 不得应用，保持 needs_review 且 corrections 为空。
    sec_text_edit = wire(sec_request)
    sec_text_edit["fields"]["options_json"] = "match"
    sec_text_edit["fields"]["stem_text"] = repair("Secondary attempted stem edit")
    composed_blocked, meta_blocked = evaluate_and_compose_adjudication(
        req,
        primary_decision,
        sec_request,
        sec_text_edit,
        blockers=[],
        reasons=["primary_needs_review"],
        thinking_level="medium",
    )
    assert composed_blocked.status == "needs_review"
    assert composed_blocked.corrections == {}
    assert meta_blocked["verified"] is False

    # 场景 B：二审确认正文 match，仅修正 figures 映射 -> 正常应用 figures 修正并放行。
    sec_fig_fix = wire(sec_request)
    sec_fig_fix["fields"]["options_json"] = "match"
    sec_fig_fix["fields"]["figures"] = {
        "value": [{"figure_id": "f1", "role": "stem", "option_label": "A"}],
        "evidence": {"image_ids": ["part:p1", "figure:f1"], "observation": "二审确认图 f1 对应选项 A"},
    }
    composed_fig, meta_fig = evaluate_and_compose_adjudication(
        req,
        primary_decision,
        sec_request,
        sec_fig_fix,
        blockers=[],
        reasons=["primary_needs_review"],
        thinking_level="medium",
    )
    assert composed_fig.status == "passed"
    assert list(composed_fig.corrections.keys()) == ["figures"]
    assert composed_fig.corrections["figures"][0]["option_label"] == "A"
    assert meta_fig["verified"] is True
