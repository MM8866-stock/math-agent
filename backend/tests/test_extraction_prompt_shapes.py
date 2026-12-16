"""逐题请求使用真实身份和空骨架，不能向模型示范不存在的资源引用。"""
from __future__ import annotations

from copy import deepcopy
import json
from types import SimpleNamespace

import pytest

from app.services.imports import mineru_reuse
from app.services.imports.reuse_versions import REUSE_POLICY, REUSE_VERSION
from app.services.imports.stages import extract
from app.services.imports.stages.prepare_pdf import ImportStageError
from app.services.zjw import question_llm


def _bundle(*, figures=False):
    parts = [
        {"part_id": "q0037-stem-a", "role": "question", "page_no": 2},
        {"part_id": "q0037-answer-b", "role": "answer", "page_no": 3},
        {"part_id": "q0037-solution-c", "role": "solution", "page_no": 3},
    ]
    assets = [{
        "figure_id": "q0037-diagram-09", "source_part_id": parts[0]["part_id"],
        "artifact_id": "11111111-1111-4111-8111-111111111111",
        "sha256": "ab" * 32, "path": "/api/v1/imports/offline/figures/diagram",
        "kind": "content_asset",
    }] if figures else []
    return {
        "question_key": "q0037", "question_no": "37", "bundle_hash": "cd" * 32,
        "region_revision": 4, "answer_state": "selected", "solution_state": "selected",
        "parts": parts, "figure_assets": assets,
    }


def _schema_from_prompt(prompt):
    """提取实际发送的 JSON 对象，不锁整段中文或依赖新 helper 存在。"""
    decoder = json.JSONDecoder()
    for index, char in enumerate(prompt):
        if char != "{":
            continue
        try:
            value, _ = decoder.raw_decode(prompt[index:])
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict) and "stem_markdown" in value and "figure_refs" in value:
            return value
    raise AssertionError("request must contain a parseable output skeleton")


def _pdf_prompt(bundle):
    request = extract.build_visual_request(bundle, [b"offline-png"] * len(bundle["parts"]))
    assert len(request[0]["content"]) == len(bundle["parts"]) + 1
    return request[0]["content"][0]["text"]


def _assert_empty_shape(schema, bundle):
    assert schema["question_key"] == bundle["question_key"]
    assert schema["question_no"] == ("" if bundle["question_no"] is None else str(bundle["question_no"]))
    assert schema["figure_refs"] == []
    assert schema["options"] == []
    assert schema["source_refs"] == {
        key: [] for key in ("stem_markdown", "options", "answer", "solution", "formulas")
    }


@pytest.mark.parametrize("question_no", [37, "6-2", None])
def test_pdf_request_skeleton_uses_actual_identity_and_no_example_references(question_no):
    bundle = _bundle()
    bundle["question_no"] = question_no
    prompt = _pdf_prompt(bundle)
    _assert_empty_shape(_schema_from_prompt(prompt), bundle)
    assert "f0001" not in prompt and "part01" not in prompt and '"q0001"' not in prompt
    for field in ("source_part_id", "option_label", "JSON", "LaTeX"):
        assert field in prompt


def test_no_assets_with_three_crop_images_never_creates_a_figure_reference():
    bundle = _bundle()
    bundle.update(question_key="q0003", question_no="3")
    prompt = _pdf_prompt(bundle)
    assert "figure_assets count: 0" in prompt
    assert "figure_refs 必须为 []" in prompt
    assert "PNG" in prompt and "UUID" in prompt
    raw = _schema_from_prompt(prompt)
    raw["stem_markdown"] = "比较两个数的大小。"
    raw["source_refs"]["stem_markdown"] = [bundle["parts"][0]["part_id"]]
    result = extract.validate_visual_result(bundle, raw, source_order=3)
    assert result["figure_refs"] == []
    assert result["source_refs"]["stem_markdown"] == [bundle["parts"][0]["part_id"]]


def test_pdf_true_assets_are_listed_as_exact_pairs_but_not_inserted_as_examples():
    bundle = _bundle(figures=True)
    prompt = _pdf_prompt(bundle)
    asset = bundle["figure_assets"][0]
    assert f"figure_id: {asset['figure_id']} source_part_id: {asset['source_part_id']}" in prompt
    assert "完整引用" in prompt and "不得" in prompt
    _assert_empty_shape(_schema_from_prompt(prompt), bundle)


@pytest.mark.parametrize("figures", [False, True])
def test_text_reuse_user_message_has_actual_empty_schema_and_asset_allowlist(figures):
    bundle = _bundle(figures=figures)
    job = SimpleNamespace(stage_inputs={
        "pipeline_version": "mineru-region-v1", "reuse_policy": REUSE_POLICY,
        "reuse_extraction_version": REUSE_VERSION,
    })
    captured = []

    def extractor(_bundle, _content, messages):
        captured.extend(messages)
        raw = _schema_from_prompt(messages[0]["content"])
        # 模拟忠实模型输出；测试不调用网络或依赖新 helper 才能收集。
        raw.update(question_key=bundle["question_key"], question_no=bundle["question_no"],
                   stem_markdown="比较大小。", figure_refs=[], options=[])
        raw["source_refs"] = {key: [] for key in ("stem_markdown", "options", "answer", "solution", "formulas")}
        return raw

    mineru_reuse.structure(None, job, bundle, {"parts": bundle["parts"]}, 37, extractor=extractor)
    payload = json.loads(captured[1]["content"])
    _assert_empty_shape(payload["output_schema"], bundle)
    assert [(f["figure_id"], f["source_part_id"]) for f in payload["figures"]] == [
        (f["figure_id"], f["source_part_id"]) for f in bundle["figure_assets"]
    ]
    prompt = captured[0]["content"]
    assert "f0001" not in prompt and "part01" not in prompt
    for term in ("figures=[]", "source_part_id", "option_label", "PNG", "JSON", "LaTeX"):
        assert term in prompt


@pytest.mark.parametrize("kinds", [[], ["content_asset"], ["formula_asset"], ["content_asset", "formula_asset"]])
def test_zjw_request_keeps_empty_schema_and_explicit_resource_decisions(kinds):
    bundle = _bundle()
    bundle["figure_assets"] = [
        {"figure_id": f"q0037-asset-{index + 8}", "source_part_id": bundle["parts"][0]["part_id"], "kind": kind}
        for index, kind in enumerate(kinds)
    ]
    prompt = question_llm._vision_prompt(bundle)
    schema = _schema_from_prompt(prompt)
    _assert_empty_shape(schema, bundle)
    assert schema["asset_decisions"] == []
    content_assets = [asset for asset in bundle["figure_assets"] if asset["kind"] != "formula_asset"]
    formula_assets = [asset for asset in bundle["figure_assets"] if asset["kind"] == "formula_asset"]
    assert f"content_asset count: {len(content_assets)}" in prompt
    assert "f0001" not in prompt and "part01" not in prompt
    for asset in content_assets:
        assert f"figure_id: {asset['figure_id']} source_part_id: {asset['source_part_id']} kind: {asset['kind']}" in prompt
    for asset in formula_assets:
        assert asset["figure_id"] not in prompt
    for term in ("content_asset", "已知公式资源", "asset_decisions", "uncertain", "role 必须为 stem", "JSON", "LaTeX"):
        assert term in prompt


@pytest.mark.parametrize("invalid_refs", [
    "not-an-array",
    [{"figure_id": "f0001", "source_part_id": "q0037-stem-a"}],
    [{"figure_id": "q0038-diagram-09", "source_part_id": "q0037-stem-a"}],
    [{"figure_id": "q0037-diagram-09", "source_part_id": "q0037-answer-b"}],
    # 识别材料身份（图片产物 UUID、片段 part_id）不能充当 figure_id。
    [{"figure_id": "11111111-1111-4111-8111-111111111111", "source_part_id": "q0037-stem-a"}],
    [{"figure_id": "q0037-stem-a", "source_part_id": "q0037-stem-a"}],
])
def test_invalid_figure_references_are_still_rejected(invalid_refs):
    bundle = _bundle(figures=True)
    raw = _schema_from_prompt(_pdf_prompt(bundle))
    raw.update(stem_markdown="比较大小。", figure_refs=deepcopy(invalid_refs))
    with pytest.raises(ImportStageError) as error:
        extract.validate_visual_result(bundle, raw, source_order=37)
    assert error.value.code == "QUESTION_EXTRACT_INVALID"
    assert error.value.retryable


def test_real_image_only_option_keeps_server_asset_and_option_identity():
    bundle = _bundle(figures=True)
    asset = bundle["figure_assets"][0]
    raw = _schema_from_prompt(_pdf_prompt(bundle))
    raw.update(stem_markdown="选择正确的图。", options=[{"label": "B", "text": ""}],
               figure_refs=[{"figure_id": asset["figure_id"], "source_part_id": asset["source_part_id"],
                             "role": "stem", "option_label": "B"}])
    result = extract.validate_visual_result(bundle, raw, source_order=37)
    assert result["figure_refs"][0]["artifact_id"] == asset["artifact_id"]
    assert result["figure_refs"][0]["option_label"] == "B"
    assert "option_figure_missing" not in result["problems"]
