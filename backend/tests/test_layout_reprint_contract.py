"""定位中的重印提示及模型信封边界；仅离线。"""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.services.imports.layout_labels_v6 import reprint_instruction
from app.services.imports.layout_text_semantics import (
    LABEL_CONTRACT_SOURCE_COMPLETE as V3,
    LABEL_CONTRACT_SOURCE_COMPLETE_V2 as V2,
    SegmentValidationError,
    segment_ranges,
    source_prefix_instruction,
)
from app.services.imports.reprint_review import ReviewBatch
from app.services.imports.stages import layout
from tests.test_reprint_review import decisions, labels_and_payload


@pytest.mark.parametrize("case", [
    "failed", "error", "refusal", "content_filter", "length", "multiple", "malformed", "stop", "missing",
])
def test_reprint_envelope_must_be_successful_before_applying_valid_json(monkeypatch, case):
    labels, raw = labels_and_payload()
    attempt = {"verified_labels": labels, "raw_labels": raw, "stage_inputs": {"layout_config": {"label_contract_version": V3}}}
    message = {"content": json.dumps(decisions())}
    choice = {"message": message}
    payload = {"choices": [choice]}
    if case == "failed":
        payload["status"] = "failed"
    elif case == "error":
        payload["error"] = {"code": "upstream_error"}
    elif case == "refusal":
        message["refusal"] = "refused"
    elif case == "multiple":
        payload["choices"].append(choice)
    elif case == "malformed":
        choice["finish_reason"] = []
    elif case != "missing":
        choice["finish_reason"] = case
    chat = AsyncMock(return_value=payload)
    monkeypatch.setattr(layout, "get_model_http_gateway", lambda: SimpleNamespace(chat=chat))
    monkeypatch.setattr(layout, "_record_label_diagnostic", lambda *a, **kw: None)
    model = SimpleNamespace(
        api_url="https://example.invalid", api_key="", model_name="test", temperature=0, top_p=1,
        max_output_tokens=2048, response_format=None, api_path="/chat", timeout_seconds=15, api_style="openai",
        custom_headers=None, provider_id=None, binding_id=None, revision_id=None,
    )
    batch = ReviewBatch(("q1",), "", ())
    result = layout._call_reprint_batch(None, attempt, model, batch, call_budget=3)
    chat.assert_awaited_once()
    assert chat.await_args.kwargs["context"].allow_fallback is False
    assert layout._FROZEN_CALL.get() is False
    assert attempt["external_calls"] == 1
    valid = case in {"stop", "missing"}
    assert result["q1"] == ("REPRINT_REVIEW_COMPLETED" if valid else "REPRINT_REVIEW_FAILED")
    assert labels["p2g"]["reprint_review"][0]["status"] == ("duplicate" if valid else "uncertain")


def test_current_prompt_and_patch_share_prefix_contract_without_weakening_coverage():
    rules = source_prefix_instruction()
    assert rules in reprint_instruction(V3) and not reprint_instruction(V2)
    assert "question_body" in reprint_instruction(V3)
    plan = {"owners": [], "block_ids": [], "issues": []}
    patch = json.loads(layout._targeted_patch_prompt({}, [], plan, contract=V3))
    assert patch["source_prefix_rule"] == rules
    assert "source_prefix_rule" not in json.loads(layout._targeted_patch_prompt({}, [], plan, contract=V2))
    for text, prefix in (("【点评】方法", "【点评】"), ("要点：分情况", "要点：")):
        with pytest.raises(SegmentValidationError, match="原文前缀"):
            segment_ranges(text, [{"field": "solution", "source_text": text, "source_prefix": prefix}])
    assert segment_ranges("【解析】", [{"field": "solution", "source_text": "【解析】", "source_prefix": "【解析】"}])


def test_v3_local_conflict_patch_never_rewrites_untargeted_fields():
    from copy import deepcopy

    from app.services.imports.layout_label_diagnostics import label_result_diagnostics
    from app.services.imports.layout_labels_v6 import validate_block_labels_v6
    from tests.test_reprint_review import wire

    leaves, _ = wire()
    _, payload = labels_and_payload()
    question = payload["questions"][0]
    question["blocks"]["answer"] = ["p2s"]
    question["blocks"]["solution"] = ["p2s", "title"]
    question["text_bindings"].append({"block_id": "title", "field": "solution", "source_prefix": "【点评】"})
    leaves.append({"id": "title", "text": "【点评】保留分析", "kind": "text"})
    observed = {}
    layout.retain_literal_prefixes(payload, leaves, observed)
    assert observed == {"source_prefix_repairs": {"count": 1, "block_ids": ["title"]}}
    initial = deepcopy(payload)
    diagnostic = label_result_diagnostics(payload, leaves, valid=False)
    plan = layout._build_targeted_patch_plan(payload, leaves, diagnostic)
    prompt = layout._targeted_patch_prompt(payload, leaves, plan, contract=V3)
    assert set(json.loads(prompt)["block_conflicts"]) == {"p2s"}
    answers = {"p2s": {"keep_role": "question_body"}}
    for bad in (
        {**answers, "p1s": {"keep_role": "question_body"}},
        {},
        {**answers, "title": {"keep_literal": False}},
        {**answers, "p2s": {"keep_role": "question_start"}},
    ):
        with pytest.raises(layout.ImportStageError):
            layout._apply_label_patch(payload, bad, plan["owners"], patch_text=prompt)
    fixed = layout._apply_label_patch(payload, answers, plan["owners"], patch_text=prompt)
    assert payload == initial
    q = fixed["questions"][0]
    assert q["text_bindings"][:-1] == question["text_bindings"][:-1]
    assert q["text_bindings"][-1]["segments"] == [{"field": "solution", "source_text": "【点评】保留分析"}]
    assert q["blocks"]["solution"] == ["title"] and "answer" not in q["blocks"]
    assert q["reprint_block_ids"] == question["reprint_block_ids"]
    labels, _, _, error = validate_block_labels_v6(fixed, leaves, label_contract_version=V3)
    assert error is None and labels["title"]["text_segments"][0]["source_text"] == "【点评】保留分析"


def test_all_prior_starts_require_explicit_model_confirmations_then_full_validation():
    from app.services.imports.layout_windowing import validate_window_payload_v6
    from tests.test_reprint_review import _multi_question_fixture

    leaves, windows, _ = _multi_question_fixture(second_has_image=True)
    second = windows[1]
    prior = {}
    for q in second["questions"]:
        groups = q["blocks"]
        groups["question_start"] = groups.pop("question_body")
        prior[q["question_key"]] = "此前的题目"
        extra = "answer" + q["question_key"]
        leaves.append({"id": extra, "page_no": 2, "kind": "text", "text": "解答"})
        groups["solution"] = [extra]
        q["text_bindings"].append({"block_id": extra, "field": "solution"})
    current = [b for b in leaves if b["page_no"] == 2]
    options = dict(prior_question_keys=set(prior), prior_material_keys=set(), label_contract_version=V3)
    ok, _, diag = validate_window_payload_v6(second, current, **options)
    assert not ok and diag["code"] == "DUPLICATE_PRIOR_QUESTION_START"
    plan = layout._build_targeted_patch_plan(second, current, diag)
    plan["prior"] = prior
    text = layout._targeted_patch_prompt(second, current, plan, contract=V3)
    conflicts = json.loads(text)["block_conflicts"]
    assert len(conflicts) == 2 and all(v["prior_stem"] for v in conflicts.values())
    for decision in (True, False):
        answer = {key: {"confirm_reprint": decision} for key in conflicts}
        if not decision:
            with pytest.raises(layout.ImportStageError):
                layout._apply_label_patch(second, answer, plan["owners"], patch_text=text)
            continue
        fixed = layout._apply_label_patch(second, answer, plan["owners"], patch_text=text)
        assert validate_window_payload_v6(fixed, current, **options)[0]
        for q in fixed["questions"]:
            assert set(q["blocks"]["question_body"]) <= set(q["reprint_block_ids"])


def test_checkpoint_invalidates_on_every_part_of_window_identity():
    from copy import deepcopy

    from app.services.imports.layout_window_checkpoint import fingerprint

    original = {"stage_inputs": {"layout_config": {"version": 4}, "layout_binding": {"model_name": "v"}},
                "source_sha256": "abc", "mineru_layout": {"artifact_sha256": "xyz"}}
    expected = fingerprint(original, "input with context", "prompt", [b"first"])
    for kwargs in ({"request_text": "different context"}, {"instruction": "new"}, {"images": [b"second"]}):
        data = {"request_text": "input with context", "instruction": "prompt", "images": [b"first"]}
        assert fingerprint(original, **{**data, **kwargs}) != expected
    for key in ("layout_binding", "layout_config", "source_sha256", "mineru_layout"):
        changed = deepcopy(original)
        if key in changed["stage_inputs"]:
            changed["stage_inputs"][key] = {}
        elif key == "source_sha256":
            changed[key] = "changed"
        else:
            changed[key]["artifact_sha256"] = "changed"
        assert fingerprint(changed, "input with context", "prompt", [b"first"]) != expected


@pytest.mark.parametrize("field, source, label, proposed, accepted, expected", [
    ("stem", "附：完整保留", None, "附：", True, None),
    ("solution", "【提示】完整保留", None, "【提示】", True, None),
    ("answer", "【答案】是", None, "【答案】", False, "【答案】"),
    ("option", "（A）设变量", "A", "A.", True, "（A）"),
    ("option", "A. 变量", "A", "B.", False, "B."),
    ("option", "A∩B", "A", "A.", False, "A."),
    ("option", "（B）设变量", "A", "A.", False, "A."),
    ("solution", "【标注】不得借机错归", None, "【标注】", False, "【标注】"),
])
def test_optional_prefix_never_rewrites_text_or_guesses_fields(field, source, label, proposed, accepted, expected):
    binding = {"field": field, "source_text": source, "source_prefix": proposed}
    if label:
        binding["option_label"] = label
    rows = [{"block_id": "id", "segments": [binding]}]
    payload = {"questions": [{"text_bindings": rows}]}
    obs = {}
    layout.retain_literal_prefixes(payload, [{"id": "id", "text": source + "漏段"}], obs)
    assert not obs and rows[0]["segments"][0] == binding
    layout.retain_literal_prefixes(payload, [{"id": "id", "text": source}], obs)
    result = rows[0]["segments"][0]
    assert bool(obs) is accepted
    assert result["source_text"] == source and result["field"] == field
    assert result.get("source_prefix") == expected and result.get("option_label") == label


def test_two_bindings_per_block_reduce_window_size_only_within_budget():
    from app.services.imports.layout_windowing import plan_layout_windows
    from tests.test_layout_windowing import _block

    leaves = [_block(page, index, "文本") for page in range(1, 10) for index in range(5)]
    params = dict(trigger_pages=2, max_pages=6, max_blocks=30)
    full = plan_layout_windows(leaves, **params)
    assert len(full) == 2
    assert plan_layout_windows(leaves, dual_binding_window_limit=2, **params) == full
    smaller = plan_layout_windows(leaves, dual_binding_window_limit=4, **params)
    assert len(smaller) == 3 and all(len(w.blocks) == 15 for w in smaller)
    assert [b for w in smaller for b in w.blocks] == leaves
    assert [p for w in smaller for p in w.page_numbers] == list(range(1, 10))
    assert plan_layout_windows(leaves, enabled=False, dual_binding_window_limit=4, **params) is None


@pytest.mark.parametrize("conflict", ["none", "excluded", "other_owner", "duplicate", "not_an_image"])
def test_restore_only_redundant_graphic_index_with_unique_explicit_binding(conflict):
    from app.services.imports.layout_windowing import restore_graphic_groups, validate_window_payload_v6
    from tests.test_reprint_review import _multi_question_fixture

    leaves, windows, _ = _multi_question_fixture(second_has_image=True)
    current = [b for b in leaves if b["page_no"] == 2]
    payload = windows[1]
    q, other = payload["questions"]
    bid, = q["blocks"].pop("figure")
    if conflict == "excluded":
        payload["excluded"].append({"block_id": bid, "role": "structure", "reason": "题外"})
    if conflict == "other_owner":
        other["blocks"]["figure"].append(bid)
    if conflict == "duplicate":
        other["graphic_bindings"].append({"block_id": bid, "field": "solution"})
    if conflict == "not_an_image":
        next(b for b in current if b["id"] == bid)["kind"] = "text"
    obs = {}
    restore_graphic_groups(payload, current, obs)
    ok, _, _ = validate_window_payload_v6(
        payload, current, prior_question_keys={"q1", "q2"}, prior_material_keys=set(), label_contract_version=V3,
    )
    assert ok is (conflict == "none")
    if ok:
        assert q["blocks"]["figure"] == [bid]
        assert obs["graphic_group_repairs"] == {"count": 1, "block_ids": [bid]}
    else:
        assert "figure" not in q["blocks"] and not obs


def test_prior_stem_with_solution_only_nominates_for_review_without_exclusion():
    from app.services.imports.layout_windowing import nominate_continued_material
    from tests.test_reprint_review import _multi_question_fixture

    _, windows, _ = _multi_question_fixture(second_has_image=True)
    second = windows[1]
    for q in second["questions"]:
        q.pop("reprint_block_ids")
    q, other = second["questions"]
    assert nominate_continued_material(second, {"q1", "q2"}) == []  # 纯跨页续题
    q["text_bindings"].append({"block_id": "a", "field": "answer"})
    q["blocks"]["answer"] = ["a"]
    q["text_bindings"].append({"block_id": "sub", "field": "stem"})
    q["blocks"]["subquestion"] = ["sub"]
    assert nominate_continued_material(second, set()) == []
    q["graphic_bindings"].append({"block_id": "new", "field": "solution"})
    q["blocks"]["figure"].append("new")
    assert nominate_continued_material(second, {"q1"}) == ["p2q1s", "sub", "p2q1g"]
    assert nominate_continued_material(second, {"q1"}) == []
    assert "reprint_block_ids" not in other
    assert q["blocks"]["figure"] == ["p2q1g", "new"]


@pytest.mark.parametrize("field,bad", [("question_no", "3"), ("section_key", "another_section")])
def test_prior_identity_conflicts_cannot_be_patched_even_as_reprints(field, bad):
    from app.services.imports.layout_windowing import validate_window_payload_v6
    from tests.test_reprint_review import _multi_question_fixture

    leaves, windows, _ = _multi_question_fixture(second_has_image=True)
    current = [b for b in leaves if b["page_no"] == 2]
    second = windows[1]
    first = windows[0]["questions"][0]
    first["section_key"] = "original"
    q = second["questions"][0]
    q[field] = bad
    opts = dict(prior_question_keys={"q1", "q2"}, prior_material_keys=set(),
                prior_context={"prior_questions": [first]}, label_contract_version=V3)
    for with_start in (False, True):
        if with_start:
            q["blocks"]["question_start"] = q["blocks"].pop("question_body")
        ok, _, diag = validate_window_payload_v6(second, current, **opts)
        assert not ok and diag["code"] == "PRIOR_QUESTION_IDENTITY_CONFLICT"
        assert layout._build_targeted_patch_plan(second, leaves, diag) is None


def test_prior_without_reliable_context_never_falls_back_to_broad_patch():
    from app.services.imports.layout_windowing import validate_window_payload_v6
    from tests.test_reprint_review import wire

    leaves, windows = wire()
    q = windows[1]["questions"][0]
    q["blocks"]["question_start"] = q["blocks"].pop("question_body")
    _, _, diag = validate_window_payload_v6(windows[1], leaves[3:], prior_question_keys={"q1"},
                                           prior_material_keys=set(), label_contract_version=V3)
    plan = layout._build_targeted_patch_plan(windows[1], leaves, diag)
    plan["prior"] = {"q1": ""}
    assert layout._targeted_patch_prompt(windows[1], leaves, plan, contract=V3) is None
    plan["prior"]["q1"] = "题面"
    q["blocks"]["question_start"].append("p2o")
    assert layout._targeted_patch_prompt(windows[1], leaves, plan, contract=V3) is None


def test_v3_generic_patch_may_only_edit_named_text_in_original_owner():
    from copy import deepcopy

    from tests.test_reprint_review import wire

    leaves, _ = wire()
    _, payload = labels_and_payload()
    q = payload["questions"][0]
    q["blocks"]["solution"] = ["answer"]
    q["text_bindings"].append({"block_id": "answer", "field": "solution"})
    plan = {"owners": [("questions", 0)], "block_ids": ["p2s"], "issues": [{"code": "NONEMPTY_SOURCE_NULL"}]}
    text = layout._targeted_patch_prompt(payload, leaves, plan, contract=V3)
    patch = {"collection": "questions", "index": 0, "blocks": {"question_start": ["answer"]},
             "text_bindings": [{"block_id": "p2s", "field": "stem"}, {"block_id": "answer", "field": "stem"}]}
    response = {"patches": [patch]}
    fixed = layout._apply_label_patch(payload, response, plan["owners"], patch_text=text)
    expected = deepcopy(q)
    expected["text_bindings"][2] = {"block_id": "p2s", "field": "stem"}
    assert fixed["questions"][0] == expected
    patch["index"] = 1
    with pytest.raises(layout.ImportStageError):
        layout._apply_label_patch(payload, response, plan["owners"], patch_text=text)


@pytest.mark.parametrize("case", ["timeout", "http_503", "stream", "decode", "oversize", "io"])
def test_unknown_delivery_never_auto_repeats_v3(monkeypatch, case):
    import httpx

    from tests.test_label_contract_correction_flow import install_harness, make_attempt

    calls = []

    async def request(*args, **kwargs):
        calls.append(1)
        if case == "timeout":
            raise httpx.ReadTimeout("timeout")
        if case == "decode":
            raise httpx.DecodingError("invalid encoding")
        if case == "oversize":
            raise ValueError("response_too_large")
        if case == "io":
            raise OSError("no response")
        if case == "stream":
            raise ValueError("incomplete_sse_stream")
        raise httpx.HTTPStatusError("failed", request=httpx.Request("POST", "https://example.invalid"),
                                    response=httpx.Response(503))

    records = install_harness(monkeypatch, request)
    attempt = make_attempt()
    with pytest.raises(layout.ImportStageError) as error:
        layout._locate_mineru(None, attempt, b"pdf")
    assert error.value.code == "REGION_LAYOUT_DELIVERY_UNKNOWN"
    assert not error.value.retryable and calls == [1] and attempt["external_calls"] == 1
    assert records[-1]["code"] == "REGION_LAYOUT_DELIVERY_UNKNOWN"


@pytest.mark.parametrize("contract,expected", [(V3, False), (V2, True)])
def test_gateway_obeys_exact_frozen_binding_during_transport_failures(monkeypatch, contract, expected):
    import httpx

    gateway = AsyncMock(side_effect=httpx.ReadTimeout("unknown delivery"))
    monkeypatch.setattr(layout, "get_model_http_gateway", lambda: SimpleNamespace(chat=gateway))
    model = SimpleNamespace(
        api_url="https://example.invalid", api_key="", model_name="test", temperature=0, top_p=1,
        max_output_tokens=2048, response_format=None, api_path="/chat", timeout_seconds=15, api_style="openai",
        custom_headers=None, provider_id=None, binding_id=None, revision_id=None,
    )
    attempt = {"stage_inputs": {"layout_config": {"label_contract_version": contract}}}
    with pytest.raises(layout.ImportStageError if contract == V3 else httpx.ReadTimeout):
        layout._call(attempt, lambda: layout._chat(model, "primary / patch", [], label_call=True))
    gateway.assert_awaited_once()
    assert gateway.await_args.kwargs["context"].allow_fallback is expected
    assert layout._FROZEN_CALL.get() is False and attempt["external_calls"] == 1


def test_expired_worker_cannot_reset_its_outstanding_reservation():
    from tests.test_label_contract_correction_flow import DiagnosticDb, diagnostic_job, make_attempt

    job = diagnostic_job(make_attempt())
    job.stage_inputs["pipeline_version"] = "mineru-region-v1"
    state = job.stage_states["locating_questions"]
    state.update(external_calls=2, attempt_expires_at="2000-01-01T00:00:00+00:00",
                 label_attempt_diagnostics=[{"call": 1, "code": "WINDOW_LABELS_ACCEPTED"}])
    assert layout._claim(DiagnosticDb(job), "job") is None
    current = job.stage_states["locating_questions"]
    assert current["external_calls"] == 2 and current["label_attempt_diagnostics"] == state["label_attempt_diagnostics"]
    assert job.error_code == "REGION_LAYOUT_DELIVERY_UNKNOWN" and not job.error_detail["retryable"]


def test_checkpoint_covers_complete_non_tail_prior_material():
    from app.services.imports.layout_window_checkpoint import fingerprint

    attempt = {"stage_inputs": {"layout_config": {}, "layout_binding": {}}, "source_sha256": "s",
               "mineru_layout": {"artifact_sha256": "m"}}
    first = fingerprint(attempt, "same abbreviated context", "prompt", [], prior_payload={"conditions": ["A", "B"]})
    other = fingerprint(attempt, "same abbreviated context", "prompt", [], prior_payload={"conditions": ["B", "A"]})
    assert first != other
