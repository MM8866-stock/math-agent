"""AI 审核三层闭环防护单元测试（确定性公式防误修、重试思考升档、高风险二轮只读复核）。"""
from __future__ import annotations

import time
from types import SimpleNamespace
import uuid

import pytest

from app.services.imports.ai_review import _Run, _apply_verify_outcome, _effective_base_thinking_level, _next_thinking_level
from app.services.imports.ai_review_contract import Decision, ReviewFailure
from app.services.imports.ai_review_safeguards import (
    POST_REPAIR_VERIFY_SCHEMA,
    build_verification_request,
    escalated_thinking_level,
    evaluate_verification_response,
    high_risk_repair_reasons,
    sanitize_jsonb_payload,
    validate_repair_corrections,
)


def test_validate_repair_corrections_accepts_valid_latex_currency_and_plain_tab():
    validate_repair_corrections({
        "stem_text": (
            r"价格为 $100元，且另一件价格为 $100，另有 $12.50. 与 $1,000元，求 $2 + 3$ 与 $x+1$。已知 $f(x)=\left(\frac{1}{2}\right)^x$，"
            r"求 $\$100$ 元在 $\{a, b\}$ 下的值，且 $x \leftarrow 1$，以及 \(a+b=1\) 和 \[c=2\]。"
            r"编号为 $01,02,\cdots,50$，取 $1, 2, 3$ 与 $0, 1$；"
            r"①长度为 $1.7\mathrm{cm}$；②面积为 $1.1\mathrm{cm}^2$；③体积为 $0.3\mathrm{cm}^3$；棱长为 $1\mathrm{cm}$。"
            "普通文本中的制表符 A\tanswer 不应误判。"
        ),
        "solution_text": r"$$\begin{aligned}a &= 1\\\left(x+1\right) &= 2\end{aligned}$$",
        "options_json": {"options": [{"label": "A", "text": r"$\sqrt{2}$"}, {"label": "B", "text": "B\tanswer"}]},
        "figures": [{"figure_id": "fig-1", "role": "stem", "option_label": None}],
    })


@pytest.mark.parametrize(
    "bad_text,expected_hint",
    [
        ("已知 $\x0crac{1}{2}$", "非法控制字符"),
        ("角度 $\x08eta = 30^\\circ$", "非法控制字符"),
        ("已知 $\theta$ 与 $\theta$ 误转义", "制表符"),
        ("计算 $2 \times 3$", "制表符"),
        ("未闭合行内公式 $x + y = 1", "行内公式 $ 未闭合"),
        ("未闭合块级公式 $$x + y = 1", "块级公式 $$ 未闭合"),
        (r"未闭合圆括号公式 \(x + y = 1", r"\( \) 未闭合"),
        (r"未闭合方括号公式 \[x + y = 1", r"\[ \] 未闭合"),
        (r"括号未闭合 $\frac{1}{2$", "花括号 {} 未闭合"),
        (r"多余右括号 $\frac{1}{2}}$", "多余的右花括号"),
        (r"定界符不配对 $\left(\frac{1}{2})$", r"\left(1) 与 \right(0)"),
        (r"跨片段抵消应被拦截 $\left(x$ 与 $y\right)$", r"\left(1) 与 \right(0)"),
        (r"顺序颠倒应被拦截 $\right)x\left($", r"\right 出现在对应的 \left 之前"),
        (r"甲价 $100，求 $2 + \frac{1}{2$，乙价 $200。", "花括号 {} 未闭合"),
        (r"未闭合环境 $\begin{align} x=1$", r"\begin{align} 未闭合"),
        (r"跨片段环境应被拦截 $\begin{align}x$ 与 $y\end{align}$", r"\begin{align} 未闭合"),
        (r"多余结束环境 $\end{align}$", r"\end{align} 缺少匹配"),
    ],
)
def test_validate_repair_corrections_rejects_corrupted_latex(bad_text, expected_hint):
    with pytest.raises(ReviewFailure) as exc_info:
        validate_repair_corrections({"stem_text": bad_text})
    assert exc_info.value.code == "ai_review_invalid_response"
    assert exc_info.value.diagnostic is not None
    assert expected_hint in exc_info.value.diagnostic


def test_escalated_thinking_level_requires_explicit_capabilities_and_never_regresses():
    assert escalated_thinking_level("off", None) is None
    assert escalated_thinking_level("minimal", []) is None
    assert escalated_thinking_level("inherit", ["off", "minimal", "low"]) is None
    assert escalated_thinking_level(None, ["off", "minimal", "low"]) is None

    full = ["off", "minimal", "low", "medium", "high", "xhigh", "max"]
    assert escalated_thinking_level("off", full) == "minimal"
    assert escalated_thinking_level("minimal", full) == "low"
    assert escalated_thinking_level("low", full) == "medium"
    assert escalated_thinking_level("medium", full) == "high"
    assert escalated_thinking_level("high", full) == "xhigh"
    assert escalated_thinking_level("xhigh", full) == "max"
    assert escalated_thinking_level("max", full) is None

    assert escalated_thinking_level("off", ["off", "low", "high"]) == "low"
    assert escalated_thinking_level("low", ["off", "low", "high"]) == "high"
    assert escalated_thinking_level("high", ["off", "low", "high"]) is None

    run = _Run(
        job_id=uuid.uuid4(),
        token="tok",
        owner=None,
        executor="exec",
        config_fingerprint="cfg",
        source_fingerprint="src",
        binding={
            "request_parameters": {"thinking_level": "medium"},
            "model_capabilities": {"thinking_levels": ["low", "medium", "high"]},
        },
        candidate_ids=(),
    )
    model = SimpleNamespace(thinking_level="medium", default_thinking_level="medium")
    # 一审重试不下降；独立二审从自己的冻结绑定读取，不继承此处的升档。
    assert _effective_base_thinking_level(run, model, "high") == "high"
    assert _next_thinking_level(run, model, "high") is None


def test_high_risk_repair_reasons_handles_long_repetitive_text_quickly():
    original = {
        "stem_text": "某工厂甲厂与乙产共同生产零件，已知甲厂每天生产 100 件，求总产量。",
        "answer_text": "200",
        "solution_text": "由题意可得 $100 + 100 = 200$。",
    }
    assert high_risk_repair_reasons(
        original,
        {"stem_text": "某工厂甲厂与乙厂共同生产零件，已知甲厂每天生产 100 件，求总产量。"},
    ) == []
    assert "options_modified" in high_risk_repair_reasons(
        original, {"options_json": {"options": [{"label": "A", "text": "1"}]}},
    )
    assert "figures_modified" in high_risk_repair_reasons(
        original, {"figures": [{"figure_id": "fig-1", "role": "stem", "option_label": "A"}]},
    )
    assert "multi_core_fields_modified" in high_risk_repair_reasons(
        original,
        {"stem_text": original["stem_text"].replace("乙产", "乙厂"), "answer_text": "300"},
    )
    assert "large_rewrite:stem_text" in high_risk_repair_reasons(
        original,
        {"stem_text": "已知函数 $f(x) = x^3 - 3ax^2 + 2bx + c$ 在区间 $[0, 2]$ 上单调递增，求参数 $a, b$ 的取值范围。"},
    )

    # 长重复文本（4000 字仅改中间 1 字）不得阻塞（应毫秒级返回且判为小改）
    long_old = "a" * 2000 + "x" + "a" * 2000
    long_new = "a" * 2000 + "y" + "a" * 2000
    t0 = time.monotonic()
    assert high_risk_repair_reasons({"stem_text": long_old}, {"stem_text": long_new}) == []
    assert time.monotonic() - t0 < 0.2

    # 超长整段改写保守触发复核且不得阻塞
    t1 = time.monotonic()
    assert "large_rewrite:stem_text" in high_risk_repair_reasons(
        {"stem_text": "a" * 4000}, {"stem_text": "b" * 4000},
    )
    assert time.monotonic() - t1 < 0.2


def test_post_repair_verification_projects_figures_checks_budget_nul_and_outcomes():
    base_request = {
        "candidate_id": "cand-1",
        "bundle_hash": "a" * 64,
        "question_key": "q-1",
        "bundle": {
            "parts": [{"part_id": "p1", "role": "question"}],
            "figure_assets": [{"figure_id": "fig-1", "artifact_id": "art-secret-1", "source_part_id": "p1", "sha256": "c" * 64}],
        },
        "images": [
            {"image_id": "part:p1", "role": "question", "sha256": "b" * 64},
            {"image_id": "figure:fig-1", "role": "figure:p1", "sha256": "c" * 64},
        ],
        "_max_input_chars": 20000,
        "messages": [
            {"role": "system", "content": "sys"},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "orig"},
                    {"type": "text", "text": "img label"},
                    {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}},
                ],
            },
        ],
    }
    original = {
        "stem_text": "旧题干",
        "options_json": {"options": [{"label": "A", "text": "1"}]},
        "figures": [{"artifact_id": "art-secret-1", "role": "stem", "option_label": None}],
    }
    corrections = {"options_json": {"options": [{"label": "A", "text": "2"}]}}
    reasons = ["options_modified"]

    v_req = build_verification_request(base_request, original=original, corrections=corrections, reasons=reasons)
    assert v_req["schema"] == POST_REPAIR_VERIFY_SCHEMA
    assert len(v_req["echo_token"]) == 12
    user_text = v_req["messages"][1]["content"][0]["text"]
    assert "art-secret-1" not in user_text
    assert '"figure_id":"fig-1"' in user_text

    tight_req = {**base_request, "_max_input_chars": 50}
    with pytest.raises(ReviewFailure) as size_err:
        build_verification_request(tight_req, original=original, corrections=corrections, reasons=reasons)
    assert size_err.value.code == "ai_review_post_repair_verify_input_too_large"

    ok_raw = {
        "schema_version": POST_REPAIR_VERIFY_SCHEMA,
        "echo_token": v_req["echo_token"],
        "inspected_image_ids": ["part:p1", "figure:fig-1"],
        "verified": True,
        "issues": [],
    }
    verified, issues = evaluate_verification_response(ok_raw, v_req)
    assert verified is True and issues == []

    base_decision = Decision("passed", {"transcription": {"status": "passed"}}, [], {}, {"raw": 1}, {"schema_version": "question-ai-review-transcription-v6"}, corrections)
    final_ok, meta_ok = _apply_verify_outcome(
        base_decision, reasons=reasons, thinking_level="low", verified=verified, issues=issues,
    )
    assert final_ok.status == "passed"
    assert final_ok.corrections == corrections
    assert final_ok.result == base_decision.result
    assert meta_ok["verified"] is True

    nr_decision = Decision("needs_review", {"transcription": {"status": "failed"}}, [{"code": "x", "message": "m"}], {}, {"raw": 1}, {"schema_version": "question-ai-review-transcription-v6"}, corrections)
    final_nr_ok, _ = _apply_verify_outcome(
        nr_decision, reasons=reasons, thinking_level="low", verified=True, issues=[],
    )
    assert final_nr_ok.status == "needs_review"
    assert final_nr_ok.corrections == corrections

    bad_raw = {
        "schema_version": POST_REPAIR_VERIFY_SCHEMA,
        "echo_token": v_req["echo_token"],
        "inspected_image_ids": ["part:p1", "figure:fig-1"],
        "verified": False,
        "issues": [{"field": "options_json", "message": "选项 A 原图应为 3 而非 2"}],
    }
    verified2, issues2 = evaluate_verification_response(bad_raw, v_req)
    assert verified2 is False and len(issues2) == 1
    final_bad, meta_bad = _apply_verify_outcome(
        base_decision, reasons=reasons, thinking_level="low", verified=verified2, issues=issues2,
    )
    assert final_bad.status == "needs_review"
    assert final_bad.corrections == {}
    assert final_bad.result is None
    assert any(item["code"] == "ai_review_post_repair_verify_failed" for item in final_bad.issues)
    assert meta_bad["verified"] is False

    # 含 \u0000 或孤立代理码位 \ud800 的响应均须拒绝，且 sanitize_jsonb_payload 转义后可安全写入 JSONB
    for bad_char, escaped in (("\x00", "\\u0000"), ("\ud800", "\\ud800")):
        unsafe_raw = {
            "schema_version": POST_REPAIR_VERIFY_SCHEMA,
            "echo_token": v_req["echo_token"],
            "inspected_image_ids": ["part:p1", "figure:fig-1"],
            "verified": False,
            "issues": [{"field": "stem_text", "message": f"含非法{bad_char}字符"}],
        }
        with pytest.raises(ReviewFailure) as unsafe_err:
            evaluate_verification_response(unsafe_raw, v_req)
        assert unsafe_err.value.code == "ai_review_post_repair_verify_invalid"
        sanitized = sanitize_jsonb_payload(unsafe_raw)
        assert bad_char not in sanitized["issues"][0]["message"]
        assert escaped in sanitized["issues"][0]["message"]

    dup_json = (
        f'{{"schema_version":"{POST_REPAIR_VERIFY_SCHEMA}","echo_token":"{v_req["echo_token"]}",'
        f'"inspected_image_ids":["part:p1","figure:fig-1"],"verified":false,"verified":true,"issues":[]}}'
    )
    with pytest.raises(ReviewFailure) as dup_err:
        evaluate_verification_response(dup_json, v_req)
    assert dup_err.value.code == "ai_review_post_repair_verify_invalid"

    with pytest.raises(ReviewFailure) as err:
        evaluate_verification_response({**ok_raw, "echo_token": "000000000000"}, v_req)
    assert err.value.code == "ai_review_post_repair_verify_mismatch"
