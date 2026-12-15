"""只重放本地归题/坐标，不调用真实 OCR 或模型；样本不是准确率评估。"""
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
from types import SimpleNamespace

import fitz
import httpx
import pytest

from app.pipeline.mineru_client import MinerUClient, MinerUError
from app.services.imports.mineru_reuse_content import ReuseUnavailable, extract_content, prepare_layout
from app.services.imports.recognition import REUSE_POLICY, REUSE_VERSION, recognition_fields
from app.services.imports.review_mode import automatic_review_enabled
from app.services.imports.reprocessing import reprocess_plan


def fixture():
    doc = fitz.open()
    doc.new_page(width=100, height=100)
    pdf = doc.tobytes()
    doc.close()
    spans = [{"bbox": [10, 10, 35, 20], "type": "text", "content": "1. 题干"},
             {"bbox": [40, 10, 60, 20], "type": "inline_equation", "content": r"x^{2} \leq 3"},
             {"bbox": [10, 50, 60, 60], "type": "text", "content": "2. 框外另一题"}]
    block = {"type": "text", "bbox": [10, 10, 60, 60], "lines": [{"spans": spans}]}
    raw = {"_version_name": "3.4.4", "_backend": "hybrid", "pdf_info": [{"page_idx": 0, "page_size": [100, 100], "para_blocks": [block], "preproc_blocks": [block], "discarded_blocks": []}]}
    prepared = prepare_layout(raw, pdf)
    parts = [{"part_id": "part1", "page_no": 1, "rect": [90, 90, 610, 210], "role": "question", "block_ids": [b["block_id"] for b in prepared["by_id"].values()]}]
    return {"question_key": "q1", "parts": parts, "figure_assets": []}, prepared


def test_confirmed_rect_selects_spans_not_whole_block():
    bundle, prepared = fixture()
    text = extract_content(bundle, prepared)["parts"][0]["markdown"]
    assert "题干" in text and r"$x^{2} \leq 3$" in text
    assert "框外" not in text


def test_cut_span_requires_recrop_no_guess():
    bundle, prepared = fixture()
    bundle["parts"][0]["rect"][2] = 550
    with pytest.raises(ReuseUnavailable) as error:
        extract_content(bundle, prepared)
    assert error.value.recrop and error.value.code == "REUSE_CROP_CUT"


def test_duplicate_atoms_and_declared_shared_material():
    bundle, prepared = fixture()
    bundle["parts"][0]["role"] = "shared"
    bundle["parts"].append({**bundle["parts"][0], "part_id": "part2"})
    other = deepcopy(bundle)
    other["question_key"] = "q2"
    text = extract_content(bundle, prepared, other_bundles=[other])
    assert "".join(p["markdown"] for p in text["parts"]).count("题干") == 1
    other["parts"][0]["role"] = "question"
    with pytest.raises(ReuseUnavailable, match="多题"):
        extract_content(bundle, prepared, other_bundles=[other])


def test_historical_snapshots_are_not_upgraded_and_reuse_closes_automatic():
    def _binding(requested_purpose: str) -> dict:
        return {
            "purpose": "question_extract_vision",
            "requested_purpose": requested_purpose,
            "provider_version": 1,
            "process_policy_version": 1,
            "request_parameters": {},
        }

    legacy = {
        "pipeline_version": "mineru-region-v1",
        "recognition_mode": "vision_llm",
        "review_policy": "two-human-gates-v1",
        "layout_binding": _binding("question_layout"),
        "extract_binding": _binding("question_extract_vision"),
        "mineru_config": {},
        "layout_config": {},
    }
    original = deepcopy(legacy)
    fields = recognition_fields(legacy)
    assert "reuse_policy" not in fields
    assert fields["recognition_mode"] == "vision_llm"
    # 这里只规划路线；完整配置继承由 execution_config 独立校验，
    # 不再用已移除的 copy_parent_snapshot 标记推断可继承性。
    assert reprocess_plan(legacy, None, "reparse") == {"pipeline_version": "mineru-region-v1"}
    assert legacy == original
    current = {
        **legacy,
        "recognition_mode": "mineru_llm",
        "extract_binding": _binding("question_extract_text"),
        "reuse_policy": REUSE_POLICY,
        "reuse_extraction_version": REUSE_VERSION,
        "review_mode": "automatic",
    }
    assert recognition_fields(current)["review_mode"] == "manual"
    assert not automatic_review_enabled(SimpleNamespace(stage_inputs=current))


def replay_samples(root):
    manifest = json.loads((root / "frozen.json").read_text())
    source = (root / "source.pdf").read_bytes()
    layout = (root / "whole-layout.json").read_bytes()
    assert hashlib.sha256(source).hexdigest() == manifest["source_sha256"]
    assert hashlib.sha256(layout).hexdigest() == manifest["whole_layout_sha256"]
    prepared = prepare_layout(json.loads(layout), source)
    outputs = {}
    for sample in manifest["samples"]:
        parts, figures = [], []
        for index, part in enumerate(sample["parts"]):
            keys = [b["block_id"] for b in prepared["by_id"].values() if b["page_no"] == part["page_no"] and any(b["source_locator"].startswith(f"pdf_info[{s['page']-1}].para_blocks[{s['para_index']}]") for s in sample["blocks"] if s["page"] == part["page_no"])]
            pid = f"part{index}"
            parts.append({**part, "part_id": pid, "role": "question", "block_ids": keys})
            for key in keys:
                block = prepared["by_id"][key]
                if any(s.get("image_path") and s.get("type") != "table" for s in block["content_spans"]):
                    figures.append({"figure_id": f"f{len(figures)}", "source_part_id": pid, "block_ids": [key], "rect": block["rect"], "path": "/api/v1/verified-figure", "artifact_id": "offline", "sha256": "offline"})
        bundle = {"question_key": f"q{sample['question']}", "parts": parts, "figure_assets": figures}
        outputs[sample["question"]] = extract_content(bundle, prepared)
    return outputs


def test_saved_six_questions_actual_span_mapping():
    root = Path(os.environ.get("PI_SCRATCH_DIR", "/nonexistent")) / "mineru-reuse-eval"
    if not root.joinpath("source.pdf").exists():
        pytest.skip("本地六题离线产物未提供")
    outputs = replay_samples(root)
    text = {n: "\n".join(p["markdown"] for p in result["parts"]) for n, result in outputs.items()}
    assert set(text) == {5, 9, 14, 17, 19, 21}
    assert "平均数" in text[9].replace("\n", "")
    assert text[19].count("<table>") == 1
    for number in (8, 12, 2, 3):
        assert f"<td>{number}</td>" in text[19]
    assert text[17].index("![") < text[17].index("17.")
    assert "\\begin{cases}" in text[5]
    assert "![" in text[14]
    for n, content in text.items():
        (root / f"q{n}" / "automapped.md").write_text(content)


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["POST", "PUT", "GET"])
async def test_no_retry_option_delivers_only_one_http_attempt(method, monkeypatch):
    calls = []
    client = MinerUClient(token="test", request_attempts=1)
    async def safe(url, **kwargs):
        return httpx.AsyncClient(transport=httpx.MockTransport(lambda request: calls.append(request.method) or httpx.Response(503)))
    monkeypatch.setattr(client, "_safe_client", safe)
    with pytest.raises(MinerUError):
        await client._request_with_retry(None, method, "https://mineru.net/api/v4/file-urls/batch")
    assert calls == [method]
    assert MinerUClient(token="test").request_attempts == 3


@pytest.mark.asyncio
async def test_download_no_retry_and_cleanup(tmp_path, monkeypatch):
    calls = []
    client = MinerUClient(token="test", request_attempts=1)
    async def safe(url, **kwargs):
        return httpx.AsyncClient(transport=httpx.MockTransport(lambda request: calls.append(request.method) or httpx.Response(503)))
    monkeypatch.setattr(client, "_safe_client", safe)
    with pytest.raises(MinerUError):
        await client._download_bounded(None, "https://mineru.net/archive", None, tmp_path)
    assert calls == ["GET"] and list(tmp_path.iterdir()) == []
