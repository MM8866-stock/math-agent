"""审核纠错、JPEG 裁片编码、并发上限及定位级联修补。"""
from __future__ import annotations

import hashlib
import json
from types import SimpleNamespace
import uuid

import pymupdf
import pytest

from app.services.imports.ai_review import _ai_review_max_concurrency
from app.services.imports.ai_review_contract import ReviewFailure, evaluate_response, parse_response
from app.services.imports.ai_review_materials import _encode_image_for_llm
from app.services.imports.ai_review_transcription_v6 import SYSTEM_PROMPT, TRANSCRIPTION_V6_SCHEMA
from app.services.imports.layout_text_semantics import LABEL_SCHEMA_VERSION_V6
from app.services.imports.stages.layout import _build_targeted_patch_plan


def _sample_v6_request() -> dict:
    digest = "a" * 64
    return {
        "candidate_id": str(uuid.uuid4()),
        "bundle_hash": digest,
        "input_content_hash": "b" * 64,
        "response_schema": TRANSCRIPTION_V6_SCHEMA,
        "source_context": {"pipeline_version": "mineru-region-v1", "source_edition": None},
        "candidate": {
            "question_type": "fill_blank",
            "stem_text": "求 $2^x$ 的值。",
            "options_json": None,
            "answer_text": "1",
            "solution_text": "解析正文【标注】指数函数",
            "notes_text": None,
            "formulas": ["2^x"],
            "figures": [],
        },
        "bundle": {
            "question_key": "q0001",
            "parts": [{"part_id": "p1", "role": "stem", "page_no": 1, "rect": [0, 0, 100, 100], "image_sha256": digest}],
            "figure_assets": [],
            "answer_state": "selected",
            "solution_state": "selected",
            "answer_in_source": True,
            "solution_in_source": True,
            "problems": [],
        },
        "images": [{"image_id": "part:p1", "role": "stem", "sha256": digest, "mime_type": "image/png", "data": b"png"}],
        "model": {"purpose": "question_review", "model_name": "test"},
    }


def test_ai_review_parse_and_semantic_failures_preserve_diagnostic_without_leaking_public_message():
    req = _sample_v6_request()
    assert "needs_correction" in SYSTEM_PROMPT and "field_checks" in SYSTEM_PROMPT
    assert "notes_text" in SYSTEM_PROMPT and "resolved_by" in SYSTEM_PROMPT

    # 1. Pydantic 枚举错误（如 field_checks 错写 needs_correction）保留精准诊断。
    bad_enum = {
        "schema_version": TRANSCRIPTION_V6_SCHEMA,
        "candidate_id": req["candidate_id"],
        "bundle_hash": req["bundle_hash"],
        "input_content_hash": req["input_content_hash"],
        "inspected_image_ids": ["part:p1"],
        "content_checks": {"source_completeness": "complete", "transcription": "needs_correction", "figure_correspondence": "not_applicable"},
        "source_content": {"answer": "present", "solution": "present", "notes": "absent"},
        "field_checks": {
            "stem_text": "needs_correction",
            "options_json": "not_applicable",
            "answer_text": "ok",
            "solution_text": "ok",
            "figures": "not_applicable",
            "notes_text": "not_applicable",
            "formulas": "ok",
        },
        "corrections": [],
        "unresolved": [],
        "source_conflicts": [],
        "issues": [],
        "solution_regeneration": None,
    }
    with pytest.raises(ReviewFailure) as exc_info:
        parse_response(json.dumps(bad_enum), response_schema=TRANSCRIPTION_V6_SCHEMA)
    assert exc_info.value.code == "ai_review_invalid_response"
    assert exc_info.value.message == "AI 审核返回格式不完整或无效，请人工核对"
    assert exc_info.value.diagnostic and "field_checks.stem_text" in exc_info.value.diagnostic

    # 2. 语义错误（source_content.notes=present 但候选 notes_text 为空却标 ok）保留精准诊断。
    bad_notes = {
        **bad_enum,
        "field_checks": {
            "stem_text": "ok",
            "options_json": "not_applicable",
            "answer_text": "ok",
            "solution_text": "ok",
            "figures": "not_applicable",
            "notes_text": "ok",
            "formulas": "ok",
        },
        "source_content": {"answer": "present", "solution": "present", "notes": "present"},
        "content_checks": {"source_completeness": "complete", "transcription": "consistent", "figure_correspondence": "not_applicable"},
    }
    with pytest.raises(ReviewFailure) as sem_exc:
        evaluate_response(bad_notes, req, blockers=[])
    assert sem_exc.value.code == "ai_review_invalid_response"
    assert sem_exc.value.message == "AI 图文审核返回存在遗漏或矛盾，请人工核对"
    assert sem_exc.value.diagnostic and "notes_text" in sem_exc.value.diagnostic and "missing" in sem_exc.value.diagnostic


def test_encode_review_image_for_llm_compresses_large_png_without_mutating_original():
    with pymupdf.open() as doc:
        page = doc.new_page(width=595, height=400)
        for idx in range(25):
            page.insert_text((36, 20 + idx * 14), f"Question {idx + 1}: f(x) = 2^(x^2 - mx + 4) > (1/2)^x")
        png_bytes = page.get_pixmap(dpi=150, alpha=False).tobytes("png")
    sha = hashlib.sha256(png_bytes).hexdigest()
    image = {"image_id": "part:p1", "role": "stem", "sha256": sha, "mime_type": "image/png", "data": png_bytes}

    encoded_mime, encoded_bytes = _encode_image_for_llm(image)
    assert encoded_mime == "image/jpeg"
    assert encoded_bytes.startswith(b"\xff\xd8\xff")
    assert len(encoded_bytes) < len(png_bytes)
    # 原始 image 字节与摘要不被修改
    assert image["mime_type"] == "image/png"
    assert hashlib.sha256(image["data"]).hexdigest() == sha

    # 极小 PNG 保持原样
    tiny = {"image_id": "part:tiny", "role": "stem", "sha256": "0" * 64, "mime_type": "image/png", "data": b"\x89PNG\r\n\x1a\n" + b"0" * 20}
    assert _encode_image_for_llm(tiny) == ("image/png", tiny["data"])

    # 细条单行公式/选项裁片（高度 < 200px）即使体积超过 32KB 也保持无损 PNG，保护上划线/角标精度
    with pymupdf.open() as doc:
        strip_page = doc.new_page(width=600, height=70)
        for idx in range(5):
            strip_page.insert_text((10, 12 + idx * 12), f"A_bar + B_bar = 1 - P(A cap B) #{idx}")
        strip_png = strip_page.get_pixmap(dpi=150, alpha=False).tobytes("png")
    strip_img = {
        "image_id": "part:strip", "role": "stem",
        "sha256": hashlib.sha256(strip_png).hexdigest(),
        "mime_type": "image/png", "data": strip_png,
    }
    assert _encode_image_for_llm(strip_img) == ("image/png", strip_png)


def test_encode_review_image_for_llm_flattens_small_and_large_transparent_pngs_on_white():
    # 1. 小尺寸透明底黑色线条配图（复现组卷网 #13 Q2 152x137 / #14 Q25 177x114 全黑误报）
    small_samples = bytearray(152 * 137 * 4)
    small_samples[0:4] = b"\x00\x00\x00\xff"      # 黑色实线
    small_samples[4:8] = b"\x00\x00\x00\x80"      # 半透明抗锯齿边缘
    # 其余像素均为 (0, 0, 0, 0) 全透明
    small_rgba = pymupdf.Pixmap(pymupdf.csRGB, 152, 137, bytes(small_samples), True).tobytes("png")
    assert len(small_rgba) < 32 * 1024
    small_sha = hashlib.sha256(small_rgba).hexdigest()
    small_img = {
        "image_id": "figure:q0002-f0011",
        "role": "figure:stem",
        "sha256": small_sha,
        "mime_type": "image/png",
        "data": small_rgba,
    }
    small_mime, small_encoded = _encode_image_for_llm(small_img)
    assert small_mime == "image/png"
    small_pix = pymupdf.Pixmap(small_encoded)
    assert not small_pix.alpha
    assert small_pix.pixel(0, 0) == (0, 0, 0)
    assert small_pix.pixel(1, 0) == (126, 126, 126)
    assert small_pix.pixel(2, 0) == (255, 255, 255)
    # 原始证据字节与摘要保持不变，不影响 image_manifest 与 recheck_materials
    assert small_img["data"] is small_rgba
    assert hashlib.sha256(small_img["data"]).hexdigest() == small_sha

    # 2. 大尺寸透明底 PNG（>=32KB 且 >=480x200）：修复原 Pixmap.copy alpha 不一致抛 ValueError 回退透明原图缺陷
    with pymupdf.open() as doc:
        page = doc.new_page(width=600, height=360)
        for idx in range(20):
            page.insert_text((24, 20 + idx * 15), f"Transparent overlay line {idx + 1}: sin(x)^2 + cos(x)^2 = 1")
        opaque_src = page.get_pixmap(dpi=150, alpha=False)
    rgba_buf = bytearray(opaque_src.width * opaque_src.height * 4)
    src_bytes = opaque_src.samples
    for i in range(0, len(src_bytes), 3):
        r, g, b = src_bytes[i], src_bytes[i + 1], src_bytes[i + 2]
        out = (i // 3) * 4
        if r > 245 and g > 245 and b > 245:
            rgba_buf[out:out + 4] = b"\x00\x00\x00\x00"
        else:
            rgba_buf[out:out + 4] = bytes((r, g, b, 255))
    large_rgba = pymupdf.Pixmap(
        pymupdf.csRGB, opaque_src.width, opaque_src.height, bytes(rgba_buf), True,
    ).tobytes("png")
    assert len(large_rgba) >= 32 * 1024
    large_img = {
        "image_id": "figure:large-alpha",
        "role": "figure:stem",
        "sha256": hashlib.sha256(large_rgba).hexdigest(),
        "mime_type": "image/png",
        "data": large_rgba,
    }
    large_mime, large_encoded = _encode_image_for_llm(large_img)
    assert large_mime in {"image/jpeg", "image/png"}
    large_pix = pymupdf.Pixmap(large_encoded)
    assert not large_pix.alpha
    assert large_pix.pixel(0, 0)[0] > 245 and large_pix.pixel(0, 0)[1] > 245 and large_pix.pixel(0, 0)[2] > 245


def test_ai_review_default_concurrency_is_ten(monkeypatch):
    monkeypatch.delenv("AI_REVIEW_MAX_CONCURRENCY", raising=False)
    assert _ai_review_max_concurrency() == 10


@pytest.mark.parametrize("override,expected", [(" 12 ", 12), ("17", 16), ("0", 1), ("invalid", 10), (" ", 10)])
def test_ai_review_concurrency_environment_override(monkeypatch, override, expected):
    monkeypatch.setenv("AI_REVIEW_MAX_CONCURRENCY", override)
    assert _ai_review_max_concurrency() == expected


def test_ai_review_dispatch_weight_counts_delivered_visual_material():
    from app.services.imports.ai_review import _review_dispatch_weight

    candidate = SimpleNamespace(split_evidence={"question_key": "q1"}, stem_text="已知 x", options_json=None,
                                formulas=None, figures=[])

    def zjw_weight(*kinds):
        bundle = {"parts": [{"part_id": "stem"}], "figure_assets": [{"kind": kind} for kind in kinds]}
        return _review_dispatch_weight(candidate, {"q1": {"bundle": bundle}})

    assert zjw_weight("formula_asset", "formula_asset") == zjw_weight() < zjw_weight("content_asset") < zjw_weight(
        "content_asset", "unknown",
    )
    candidate.split_evidence = {"materials": {"image_sha256": ["one"]}, "figure_refs": []}
    single_part_weight = _review_dispatch_weight(candidate, {})
    candidate.split_evidence["materials"]["image_sha256"].append("two")
    assert _review_dispatch_weight(candidate, {}) > single_part_weight


def test_targeted_patch_plan_reports_issue_count_for_cascade_convergence():
    leaves = [{"id": f"b{i}", "page_no": 1, "kind": "text", "rect": [0, i * 10, 100, i * 10 + 9], "text": f"t{i}"} for i in range(1, 8)]
    payload = {
        "schema_version": LABEL_SCHEMA_VERSION_V6,
        "questions": [
            {
                "blocks": {"question_start": ["b1"], "question_body": ["b2", "b3", "b4", "b5", "b6", "b7"]},
                "graphic_bindings": [],
                "text_bindings": [],
            }
        ],
        "shared_materials": [],
    }
    plan1 = _build_targeted_patch_plan(
        payload,
        leaves,
        {"issues": [{"code": "TEXT_BINDING_MISSING", "count": 3, "block_ids": ["b2", "b3", "b4"]}]},
    )
    plan2 = _build_targeted_patch_plan(
        payload,
        leaves,
        {"issues": [{"code": "TEXT_BINDING_MISSING", "count": 1, "block_ids": ["b4"]}]},
    )
    assert plan1 is not None and plan2 is not None
    assert plan1["issue_count"] == 3
    assert plan2["issue_count"] == 1
    assert plan2["issue_count"] < plan1["issue_count"]
