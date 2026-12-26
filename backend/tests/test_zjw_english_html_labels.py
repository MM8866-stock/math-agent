"""T3 & T4: 组卷网英语网页原文结构标注、组装校验与单次调用防重试测试。"""

from __future__ import annotations

import base64
import hashlib
from pathlib import Path
from types import SimpleNamespace
import uuid

import pytest

from app.services.imports.recognition import PIPELINE_ZJW_QUESTION, ZJW_ENGLISH_HTML_PROMPT_VERSION
from app.services.imports.stages.prepare_pdf import ImportStageError
from app.services.questions.english_group import parse_english_group
from app.services.zjw import question_llm
from app.services.zjw.english_html_blocks import Block, extract_blocks
from app.services.zjw.english_html_labels import (
    LABELS_SCHEMA_VERSION,
    ZJW_HTML_LABELS_INVALID,
    assemble,
    build_labels_prompt,
    labels_content,
    parse_labels,
)
from app.services.zjw.question_figures import FIGURE_CONTRACT, validate_asset_decisions, validate_inline_figure_refs
from app.services.zjw.question_response import parse_question_response

FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures" / "zjw_english_html"
_TINY_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0\x00\x00\x03\x01\x01\x00"
    b"\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _bundle(
    question_key: str = "q0001",
    question_no: str | None = "41-55",
    assets: list[dict] | None = None,
    source_hints: dict | None = None,
) -> dict:
    public_assets = [
        {
            "figure_id": item["figure_id"],
            "source_part_id": item.get("source_part_id", "stem"),
            "sha256": item.get("sha256", hashlib.sha256(_TINY_PNG).hexdigest()),
            "kind": item.get("kind", "content_asset"),
        }
        for item in (assets or [])
    ]
    bundle = {
        "source_type": "zjw_question",
        "figure_contract": FIGURE_CONTRACT,
        "question_key": question_key,
        "question_no": question_no,
        "parts": [
            {
                "part_id": "stem",
                "role": "question",
                "page_no": None,
                "rect": None,
                "image_sha256": hashlib.sha256(_TINY_PNG).hexdigest(),
                "kind": "question_render",
            }
        ],
        "figure_assets": public_assets,
        "answer_state": "not_selected",
        "solution_state": "not_selected",
        "crop_pdf_sha256": None,
        "region_revision": None,
        **({"source_hints": source_hints} if source_hints else {}),
    }
    bundle["bundle_hash"] = question_llm.zjw_bundle_hash(bundle)
    return bundle


def test_parse_labels_rejects_invalid_references_fields_and_extra_text():
    blocks = [
        Block("b0001", "p", "1. Choose the best answer."),
        Block("b0002", "cell", "A．one", row=0, col=0),
        Block("b0003", "cell", "B．two", row=0, col=1),
    ]
    assets = [{"figure_id": "q0001-f0001", "source_part_id": "stem", "kind": "content_asset"}]

    # 引用不存在的块
    with pytest.raises(ImportStageError) as exc:
        parse_labels(
            {
                "schema_version": LABELS_SCHEMA_VERSION,
                "english_question_kind": "single_choice",
                "blocks": [
                    {"block_id": "b0001", "field": "item_stem", "item_no": 1},
                    {"block_id": "b0002", "field": "option", "item_no": 1, "option_label": "A"},
                    {"block_id": "b0003", "field": "option", "item_no": 1, "option_label": "B"},
                    {"block_id": "b9999", "field": "passage"},
                ],
                "figures": [{"figure_id": "q0001-f0001", "placement": "passage"}],
            },
            blocks,
            assets,
        )
    assert exc.value.code == ZJW_HTML_LABELS_INVALID and exc.value.retryable is False

    # 引用不存在的图片
    with pytest.raises(ImportStageError) as exc:
        parse_labels(
            {
                "schema_version": LABELS_SCHEMA_VERSION,
                "english_question_kind": "single_choice",
                "blocks": [
                    {"block_id": "b0001", "field": "item_stem", "item_no": 1},
                    {"block_id": "b0002", "field": "option", "item_no": 1, "option_label": "A"},
                    {"block_id": "b0003", "field": "option", "item_no": 1, "option_label": "B"},
                ],
                "figures": [{"figure_id": "q0001-f9999", "placement": "passage"}],
            },
            blocks,
            assets,
        )
    assert exc.value.code == ZJW_HTML_LABELS_INVALID

    # 未知 field
    with pytest.raises(ImportStageError) as exc:
        parse_labels(
            {
                "schema_version": LABELS_SCHEMA_VERSION,
                "english_question_kind": "single_choice",
                "blocks": [
                    {"block_id": "b0001", "field": "unknown_field"},
                    {"block_id": "b0002", "field": "option", "item_no": 1, "option_label": "A"},
                    {"block_id": "b0003", "field": "option", "item_no": 1, "option_label": "B"},
                ],
                "figures": [{"figure_id": "q0001-f0001", "placement": "passage"}],
            },
            blocks,
            assets,
        )
    assert exc.value.code == ZJW_HTML_LABELS_INVALID

    # option 缺少 item_no 或 option_label
    for bad_option in (
        {"block_id": "b0002", "field": "option", "option_label": "A"},
        {"block_id": "b0002", "field": "option", "item_no": 1},
    ):
        with pytest.raises(ImportStageError) as exc:
            parse_labels(
                {
                    "schema_version": LABELS_SCHEMA_VERSION,
                    "english_question_kind": "single_choice",
                    "blocks": [
                        {"block_id": "b0001", "field": "item_stem", "item_no": 1},
                        bad_option,
                        {"block_id": "b0003", "field": "option", "item_no": 1, "option_label": "B"},
                    ],
                    "figures": [{"figure_id": "q0001-f0001", "placement": "passage"}],
                },
                blocks,
                assets,
            )
        assert exc.value.code == ZJW_HTML_LABELS_INVALID

    # extra="forbid"：禁止模型夹带重写文本
    with pytest.raises(ImportStageError) as exc:
        parse_labels(
            {
                "schema_version": LABELS_SCHEMA_VERSION,
                "english_question_kind": "single_choice",
                "blocks": [
                    {"block_id": "b0001", "field": "item_stem", "item_no": 1, "text": "rewritten"},
                    {"block_id": "b0002", "field": "option", "item_no": 1, "option_label": "A"},
                    {"block_id": "b0003", "field": "option", "item_no": 1, "option_label": "B"},
                ],
                "figures": [{"figure_id": "q0001-f0001", "placement": "passage"}],
            },
            blocks,
            assets,
        )
    assert exc.value.code == ZJW_HTML_LABELS_INVALID


def test_prompt_and_labels_content_include_blocks_and_figures_without_render_png():
    render_png = _TINY_PNG + b"FULL_RENDER_SENTINEL"
    figure_png = _TINY_PNG
    assets = [
        {
            "figure_id": "q0018-f0001",
            "source_part_id": "stem",
            "sha256": hashlib.sha256(figure_png).hexdigest(),
            "image": figure_png,
            "kind": "content_asset",
        }
    ]
    blocks = [
        Block("b0001", "p", "Read the passage carefully."),
        Block("b0002", "img", "", None, None, "q0018-f0001"),
    ]
    bundle = _bundle("q0018", "56", assets=assets, source_hints={"question_type_source": "阅读理解"})
    prompt = build_labels_prompt(bundle, blocks, bundle["source_hints"])
    assert "b0001" in prompt and "Read the passage carefully." in prompt
    assert "q0018-f0001" in prompt
    assert "阅读理解" in prompt

    prepared = {"bundle": bundle, "images": [render_png], "assets": assets}
    content = labels_content(prepared, blocks, prompt)
    image_blocks = [item for item in content if item["type"] == "image_url"]
    assert len(image_blocks) == 1
    assert content[1]["type"] == "text" and "q0018-f0001" in content[1]["text"]
    render_b64 = base64.b64encode(render_png).decode("ascii")
    assert all(render_b64 not in str(item) for item in content)


def test_content_filter_goes_manual_with_single_call():
    blocks = [Block("b0001", "p", "72. 穿着睡衣去超市不太合适，不是吗? (It)")]
    bundle = _bundle("q0022", "72")
    calls = 0

    def invoke(_correction):
        nonlocal calls
        calls += 1
        return parse_question_response({
            "choices": [{"finish_reason": "content_filter", "message": {"role": "assistant", "content": ""}}]
        })

    with pytest.raises(ImportStageError) as exc:
        question_llm._recognize_prepared(
            bundle,
            invoke,
            source_order=1,
            edition="student",
            allow_format_retry=False,
            english_html_route=True,
            html_blocks=blocks,
            html_assets=[],
            subject="english",
        )
    assert calls == 1
    assert exc.value.code == "ZJW_QUESTION_CONTENT_FILTERED"
    assert exc.value.code in question_llm._RECOVERABLE_RESPONSE_CODES
    manual = question_llm._manual_result(bundle, 1, exc.value)
    assert manual["recognition_failure"]["code"] == "ZJW_QUESTION_CONTENT_FILTERED"
    assert "missing_stem" in manual["problems"]


def test_invalid_json_never_retries_on_english_html_route():
    blocks = [Block("b0001", "p", "72. Translate this sentence.")]
    bundle = _bundle("q0022", "72")
    calls = 0

    def invoke(_correction):
        nonlocal calls
        calls += 1
        return parse_question_response({
            "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": "{not json"}}]
        })

    with pytest.raises(ImportStageError) as exc:
        question_llm._recognize_prepared(
            bundle,
            invoke,
            source_order=1,
            edition="student",
            allow_format_retry=False,
            english_html_route=True,
            html_blocks=blocks,
            html_assets=[],
            subject="english",
        )
    assert calls == 1
    assert exc.value.code == "ZJW_QUESTION_RESPONSE_INVALID"


def test_assemble_cloze_matches_group_format():
    html = (FIXTURE_DIR / "cloze.html").read_text(encoding="utf-8")
    blocks = extract_blocks(html, [])
    block_labels = []
    # b0001..b0003 are 3 passage paragraphs
    for blk in blocks[:3]:
        block_labels.append({"block_id": blk.block_id, "field": "passage"})
    # 15 items (41..55): each has 1 item number p block + 4 option cell blocks
    idx = 3
    for item_no in range(41, 56):
        block_labels.append({"block_id": blocks[idx].block_id, "field": "excluded", "reason": "完形小题号"})
        idx += 1
        for opt_label in ("A", "B", "C", "D"):
            block_labels.append({
                "block_id": blocks[idx].block_id,
                "field": "option",
                "item_no": item_no,
                "option_label": opt_label,
            })
            idx += 1

    labels = parse_labels(
        {
            "schema_version": LABELS_SCHEMA_VERSION,
            "english_question_kind": "cloze",
            "blocks": block_labels,
            "figures": [],
            "problems": [],
        },
        blocks,
        [],
    )
    bundle = _bundle("q0016", "41-55")
    assembled = assemble(blocks, labels, bundle=bundle)
    assert assembled["options"] == []
    assert assembled["source_refs"]["stem_markdown"] == ["stem"]

    group = parse_english_group("cloze", assembled["stem_markdown"])
    assert group is not None
    assert len(group["items"]) == 15
    assert [item["number"] for item in group["items"]] == [str(n) for n in range(41, 56)]
    for item in group["items"]:
        assert [opt["label"] for opt in item["options"]] == ["A", "B", "C", "D"]
        assert all(opt["text"] for opt in item["options"])

    validated = question_llm._validate_english_html_response(
        bundle, blocks, [], {
            "schema_version": LABELS_SCHEMA_VERSION,
            "english_question_kind": "cloze",
            "blocks": block_labels,
            "figures": [],
            "problems": [],
        }, source_order=1, edition="student",
    )
    assert validated["english_question_kind"] == "cloze"
    assert validated["options"] == []


def test_assemble_reading_inlines_option_figures():
    assets = [
        {"figure_id": f"q0018-f{i:04d}", "source_part_id": "stem", "sha256": hashlib.sha256(f"f{i}".encode()).hexdigest(), "kind": "content_asset"}
        for i in range(1, 6)
    ]
    blocks = [
        Block("b0001", "p", "Seals swim smoothly through cold ocean currents."),
        Block("b0002", "img", "", None, None, "q0018-f0001"),
        Block("b0003", "p", "62. Which picture best shows how the seal moves?"),
        Block("b0004", "cell", "A．", 0, 0),
        Block("b0005", "img", "", 0, 0, "q0018-f0002"),
        Block("b0006", "cell", "B．", 0, 1),
        Block("b0007", "img", "", 0, 1, "q0018-f0003"),
        Block("b0008", "cell", "C．", 1, 0),
        Block("b0009", "img", "", 1, 0, "q0018-f0004"),
        Block("b0010", "cell", "D．", 1, 1),
        Block("b0011", "img", "", 1, 1, "q0018-f0005"),
    ]
    raw = {
        "schema_version": LABELS_SCHEMA_VERSION,
        "english_question_kind": "reading_comprehension",
        "blocks": [
            {"block_id": "b0001", "field": "passage"},
            {"block_id": "b0003", "field": "item_stem", "item_no": 62},
            {"block_id": "b0004", "field": "option", "item_no": 62, "option_label": "A"},
            {"block_id": "b0006", "field": "option", "item_no": 62, "option_label": "B"},
            {"block_id": "b0008", "field": "option", "item_no": 62, "option_label": "C"},
            {"block_id": "b0010", "field": "option", "item_no": 62, "option_label": "D"},
        ],
        "figures": [
            {"figure_id": "q0018-f0001", "placement": "passage"},
            {"figure_id": "q0018-f0002", "placement": "option", "item_no": 62, "option_label": "A"},
            {"figure_id": "q0018-f0003", "placement": "option", "item_no": 62, "option_label": "B"},
            {"figure_id": "q0018-f0004", "placement": "option", "item_no": 62, "option_label": "C"},
            {"figure_id": "q0018-f0005", "placement": "option", "item_no": 62, "option_label": "D"},
        ],
        "problems": [],
    }
    bundle = _bundle("q0018", "62", assets=assets)
    labels = parse_labels(raw, blocks, assets)
    assembled = assemble(blocks, labels, bundle=bundle)

    assert "![](q0018-f0001)" in assembled["stem_markdown"]
    for label, fid in (
        ("A", "q0018-f0002"),
        ("B", "q0018-f0003"),
        ("C", "q0018-f0004"),
        ("D", "q0018-f0005"),
    ):
        assert f"{label}. ![]({fid})" in assembled["stem_markdown"]

    group = parse_english_group("reading_comprehension", assembled["stem_markdown"])
    assert group is not None and len(group["items"]) == 1
    assert group["items"][0]["number"] == "62"
    assert [opt["text"] for opt in group["items"][0]["options"]] == [
        "![](q0018-f0002)",
        "![](q0018-f0003)",
        "![](q0018-f0004)",
        "![](q0018-f0005)",
    ]

    validate_inline_figure_refs(assembled["stem_markdown"], assembled["figure_refs"])
    validate_asset_decisions(bundle, assembled)
    validated = question_llm._validate_english_html_response(
        bundle, blocks, assets, raw, source_order=1, edition="student",
    )
    assert len(validated["figure_refs"]) == 5


def test_unlabeled_or_duplicate_block_goes_manual():
    blocks = [
        Block("b0001", "p", "Paragraph one."),
        Block("b0002", "p", "Paragraph two."),
    ]
    bundle = _bundle("q0001", "71")

    for bad_blocks in (
        [{"block_id": "b0001", "field": "passage"}],  # 漏标 b0002
        [
            {"block_id": "b0001", "field": "passage"},
            {"block_id": "b0001", "field": "passage"},
            {"block_id": "b0002", "field": "passage"},
        ],  # 重复标注 b0001
    ):
        calls = 0

        def invoke(_correction, payload_blocks=bad_blocks):
            nonlocal calls
            calls += 1
            return {
                "schema_version": LABELS_SCHEMA_VERSION,
                "english_question_kind": "summary_writing",
                "blocks": payload_blocks,
                "figures": [],
                "problems": [],
            }

        with pytest.raises(ImportStageError) as exc:
            question_llm._recognize_prepared(
                bundle,
                invoke,
                source_order=1,
                edition="student",
                allow_format_retry=False,
                english_html_route=True,
                html_blocks=blocks,
                html_assets=[],
                subject="english",
            )
        assert calls == 1
        assert exc.value.code == ZJW_HTML_LABELS_INVALID
        assert exc.value.retryable is False
        manual = question_llm._manual_result(bundle, 1, exc.value)
        assert manual["recognition_failure"]["code"] == ZJW_HTML_LABELS_INVALID


def test_item_numbers_must_be_contiguous():
    blocks = [
        Block("b0001", "p", "A short reading passage."),
        Block("b0002", "p", "56. First question?"),
        Block("b0003", "cell", "A．One", 0, 0),
        Block("b0004", "cell", "B．Two", 0, 1),
        Block("b0005", "p", "58. Third question skipping 57?"),
        Block("b0006", "cell", "A．Three", 0, 0),
        Block("b0007", "cell", "B．Four", 0, 1),
    ]
    labels = parse_labels(
        {
            "schema_version": LABELS_SCHEMA_VERSION,
            "english_question_kind": "reading_comprehension",
            "blocks": [
                {"block_id": "b0001", "field": "passage"},
                {"block_id": "b0002", "field": "item_stem", "item_no": 56},
                {"block_id": "b0003", "field": "option", "item_no": 56, "option_label": "A"},
                {"block_id": "b0004", "field": "option", "item_no": 56, "option_label": "B"},
                {"block_id": "b0005", "field": "item_stem", "item_no": 58},
                {"block_id": "b0006", "field": "option", "item_no": 58, "option_label": "A"},
                {"block_id": "b0007", "field": "option", "item_no": 58, "option_label": "B"},
            ],
            "figures": [],
        },
        blocks,
        [],
    )
    with pytest.raises(ImportStageError) as exc:
        assemble(blocks, labels)
    assert exc.value.code == ZJW_HTML_LABELS_INVALID
    assert "不连续" in exc.value.safe_message


def test_option_order_follows_labels_not_columns():
    # 2x2 表格按列排列：第 0 行为 A、C，第 1 行为 B、D；必须按模型标注的 option_label 排序为 A, B, C, D。
    blocks = [
        Block("b0001", "p", "Reading passage."),
        Block("b0002", "p", "56. Which statement is true?"),
        Block("b0003", "cell", "A．Alpha", 0, 0),
        Block("b0004", "cell", "C．Charlie", 0, 1),
        Block("b0005", "cell", "B．Bravo", 1, 0),
        Block("b0006", "cell", "D．Delta", 1, 1),
    ]
    labels = parse_labels(
        {
            "schema_version": LABELS_SCHEMA_VERSION,
            "english_question_kind": "reading_comprehension",
            "blocks": [
                {"block_id": "b0001", "field": "passage"},
                {"block_id": "b0002", "field": "item_stem", "item_no": 56},
                {"block_id": "b0003", "field": "option", "item_no": 56, "option_label": "A"},
                {"block_id": "b0004", "field": "option", "item_no": 56, "option_label": "C"},
                {"block_id": "b0005", "field": "option", "item_no": 56, "option_label": "B"},
                {"block_id": "b0006", "field": "option", "item_no": 56, "option_label": "D"},
            ],
            "figures": [],
        },
        blocks,
        [],
    )
    assembled = assemble(blocks, labels)
    group = parse_english_group("reading_comprehension", assembled["stem_markdown"])
    assert group is not None
    assert group["items"][0]["options"] == [
        {"label": "A", "text": "Alpha"},
        {"label": "B", "text": "Bravo"},
        {"label": "C", "text": "Charlie"},
        {"label": "D", "text": "Delta"},
    ]


def test_image_is_shown_and_model_transcription_is_rejected():
    assets = [{"figure_id": "q0026-f0001", "source_part_id": "stem", "kind": "content_asset"}]
    blocks = [
        Block("b0001", "p", "Directions: Write an essay based on the poster below."),
        Block("b0002", "img", "", None, None, "q0026-f0001"),
        Block("b0003", "p", "Write 120-150 words."),
    ]
    raw = {
        "schema_version": LABELS_SCHEMA_VERSION,
        "english_question_kind": "guided_writing",
        "blocks": [
            {"block_id": "b0001", "field": "directions"},
            {"block_id": "b0003", "field": "directions"},
        ],
        "figures": [{"figure_id": "q0026-f0001", "placement": "directions"}],
    }
    stem = assemble(blocks, parse_labels(raw, blocks, assets))["stem_markdown"]
    assert stem == (
        "Directions: Write an essay based on the poster below.\n\n![](q0026-f0001)\n\nWrite 120-150 words."
    )
    with pytest.raises(ImportStageError):
        parse_labels(
            {**raw, "image_text": [{"figure_id": "q0026-f0001", "text": "Green Campus Week"}]}, blocks, assets,
        )


def test_vocabulary_bank_and_single_choice_full_validation():
    vocab_html = (FIXTURE_DIR / "vocabulary_bank.html").read_text(encoding="utf-8")
    v_blocks = extract_blocks(vocab_html, [])
    v_raw = {
        "schema_version": LABELS_SCHEMA_VERSION,
        "english_question_kind": "vocabulary_bank",
        "blocks": [
            {"block_id": v_blocks[0].block_id, "field": "directions"},
            {"block_id": v_blocks[1].block_id, "field": "bank"},
            {"block_id": v_blocks[2].block_id, "field": "passage"},
            {"block_id": v_blocks[3].block_id, "field": "passage"},
        ],
        "figures": [],
    }
    v_validated = question_llm._validate_english_html_response(
        _bundle("q0015", "31-32"), v_blocks, [], v_raw, source_order=1, edition="student",
    )
    assert v_validated["options"] == []
    assert "K. inspiring" in v_validated["stem_markdown"]
    assert "___31___" in v_validated["stem_markdown"]

    sc_html = (FIXTURE_DIR / "single_choice.html").read_text(encoding="utf-8")
    sc_blocks = extract_blocks(sc_html, [])
    sc_raw = {
        "schema_version": LABELS_SCHEMA_VERSION,
        "english_question_kind": "single_choice",
        "blocks": [
            {"block_id": sc_blocks[0].block_id, "field": "item_stem", "item_no": 1},
            {"block_id": sc_blocks[1].block_id, "field": "item_stem", "item_no": 1},
            {"block_id": sc_blocks[2].block_id, "field": "option", "item_no": 1, "option_label": "A"},
            {"block_id": sc_blocks[3].block_id, "field": "option", "item_no": 1, "option_label": "B"},
            {"block_id": sc_blocks[4].block_id, "field": "option", "item_no": 1, "option_label": "C"},
            {"block_id": sc_blocks[5].block_id, "field": "option", "item_no": 1, "option_label": "D"},
        ],
        "figures": [],
    }
    sc_validated = question_llm._validate_english_html_response(
        _bundle("q0001", "1"), sc_blocks, [], sc_raw, source_order=1, edition="student",
    )
    assert [opt["label"] for opt in sc_validated["options"]] == ["A", "B", "C", "D"]
    assert sc_validated["options"][2]["text"] == "within"


def test_concurrent_pipeline_uses_html_route_and_disables_format_retry(monkeypatch):
    job_id = uuid.uuid4()
    frozen_inputs = {
        "pipeline_version": PIPELINE_ZJW_QUESTION,
        "subject": "english",
        "source_edition": "student",
        "extract_prompt_version": ZJW_ENGLISH_HTML_PROMPT_VERSION,
        "extract_binding": {"model": "test"},
    }
    questions = [
        {
            "question_key": "q0001",
            "source_order": 1,
            "question_no": "72",
            "content_html": "<div><p>72. First translation.</p></div>",
            "content_hash": "h1",
            "detail_url": None,
        },
        {
            "question_key": "q0002",
            "source_order": 2,
            "question_no": "73",
            "content_html": "<div><p>73. Second translation.</p></div>",
            "content_hash": "h2",
            "detail_url": None,
        },
    ]
    fake_job = SimpleNamespace(
        id=job_id,
        stage_inputs=frozen_inputs,
        stage_states={"extracting_questions": {"questions": {}}},
        stage_outputs={},
        cancel_requested=False,
        status=None,
    )

    class _FakeDb:
        def get(self, _model, _id, **_kwargs):
            return fake_job

        def scalars(self, _stmt):
            return SimpleNamespace(all=lambda: [])

        def rollback(self):
            return None

        def commit(self):
            return None

    saved: dict[str, dict] = {}
    gateway_calls: list[dict] = []

    class _FakeGateway:
        async def chat(self, **kwargs):
            gateway_calls.append(kwargs)
            prompt_text = kwargs["messages"][0]["content"][0]["text"]
            if "First translation." in prompt_text:
                # 故意返回被内容过滤拦截，验证只调用 1 次且转人工草稿。
                return {
                    "choices": [{"finish_reason": "content_filter", "message": {"role": "assistant", "content": ""}}]
                }
            # 第 2 题返回合法标注。
            return {
                "choices": [{
                    "finish_reason": "stop",
                    "message": {
                        "role": "assistant",
                        "content": {
                            "schema_version": LABELS_SCHEMA_VERSION,
                            "english_question_kind": "translation",
                            "blocks": [{"block_id": "b0001", "field": "passage"}],
                            "figures": [],
                            "problems": [],
                        },
                    },
                }]
            }

    fake_model = SimpleNamespace(
        api_url="https://example.invalid/v1",
        api_key="k",
        model_name="test-vision",
        max_output_tokens=2048,
        api_path="/chat/completions",
        timeout_seconds=30,
        api_style="chat_completions",
        custom_headers={},
        thinking_level=None,
        thinking_levels=(),
    )
    monkeypatch.setattr(question_llm, "get_model_http_gateway", lambda: _FakeGateway())
    monkeypatch.setattr(question_llm, "load_frozen_model", lambda *_args, **_kwargs: fake_model)
    monkeypatch.setattr(question_llm, "_locked", lambda *_args, **_kwargs: fake_job)
    monkeypatch.setattr(question_llm, "_cancel_requested", lambda *_args, **_kwargs: False)
    monkeypatch.setattr(question_llm, "_cached", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(question_llm, "_set_substage", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(question_llm, "_reserve_question_call", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(question_llm, "_settle_question_call", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(question_llm, "_record_question_error", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(
        question_llm,
        "_save_question",
        lambda _db, _jid, _tok, key, _prep, result, _fi: saved.__setitem__(key, result),
    )

    ordered, _calls = question_llm._run_concurrent_pipeline(
        _FakeDb(),
        job_id,
        "tok",
        questions,
        frozen_inputs=frozen_inputs,
        edition="student",
        jar=None,
        fetcher=None,
        active_renderer=lambda _doc, cancel_requested=None: _TINY_PNG,
        use_pooled_batch_render=False,
        policy={},
        sleeper=lambda _s: None,
        page_host_keys=set(),
        image_cache={},
        concurrency=2,
    )
    assert len(gateway_calls) == 2  # 每题恰好 1 次调用，绝无格式重试
    # 确认没有把整题渲染图发给模型
    for call in gateway_calls:
        content = call["messages"][0]["content"]
        assert all(block["type"] != "image_url" for block in content)
    assert ordered[0]["recognition_failure"]["code"] == "ZJW_QUESTION_CONTENT_FILTERED"
    assert ordered[1]["english_question_kind"] == "translation"
    assert ordered[1]["stem_markdown"] == "73. Second translation."
    assert set(saved.keys()) == {"q0001", "q0002"}


def test_assemble_passage_ad_table_with_colspan_rowspan_and_breaks():
    html = (
        "<div>"
        "<p>Read the camp schedule below:</p>"
        "<table><tbody>"
        "<tr><th colspan='2'>Summer Camp <i>2025</i></th></tr>"
        "<tr><td rowspan='2'>Session A<br/>July 1-7</td><td>Fee: $120 &amp; up</td></tr>"
        "<tr><td>Bring <u>mint</u> badge</td></tr>"
        "</tbody></table>"
        "<p>56. How much does Session A cost?</p>"
        "<table><tbody><tr><td>A．$120 &amp; up</td><td>B．$80</td><td>C．$50</td><td>D．Free</td></tr></tbody></table>"
        "</div>"
    )
    blocks = extract_blocks(html, [])
    raw = {
        "schema_version": LABELS_SCHEMA_VERSION,
        "english_question_kind": "reading_comprehension",
        "blocks": [
            {"block_id": "b0001", "field": "directions"},
            {"block_id": "b0002", "field": "passage"},
            {"block_id": "b0003", "field": "passage"},
            {"block_id": "b0004", "field": "passage"},
            {"block_id": "b0005", "field": "passage"},
            {"block_id": "b0006", "field": "item_stem", "item_no": 56},
            {"block_id": "b0007", "field": "option", "item_no": 56, "option_label": "A"},
            {"block_id": "b0008", "field": "option", "item_no": 56, "option_label": "B"},
            {"block_id": "b0009", "field": "option", "item_no": 56, "option_label": "C"},
            {"block_id": "b0010", "field": "option", "item_no": 56, "option_label": "D"},
        ],
        "figures": [],
    }
    labels = parse_labels(raw, blocks, [])
    assembled = assemble(blocks, labels, bundle=_bundle("q0017", "56"))
    expected_table = (
        "<table>"
        '<tr><th colspan="2">Summer Camp &lt;i&gt;2025&lt;/i&gt;</th></tr>'
        '<tr><td rowspan="2">Session A<br>July 1-7</td><td>Fee: $120 &amp; up</td></tr>'
        "<tr><td>Bring &lt;u&gt;mint&lt;/u&gt; badge</td></tr>"
        "</table>"
    )
    assert expected_table in assembled["stem_markdown"]
    group = parse_english_group("reading_comprehension", assembled["stem_markdown"])
    assert group is not None
    assert expected_table in group["passage"]
    assert group["items"][0]["number"] == "56"


def test_assemble_table_cell_icons_do_not_split_table_and_follow_table():
    icon1 = b"\x89PNG\r\n\x1a\nicon1"
    icon2 = b"\x89PNG\r\n\x1a\nicon2"
    sha1 = hashlib.sha256(icon1).hexdigest()
    sha2 = hashlib.sha256(icon2).hexdigest()
    src1 = "data:image/png;base64," + base64.b64encode(icon1).decode("ascii")
    src2 = "data:image/png;base64," + base64.b64encode(icon2).decode("ascii")
    assets = [
        {"figure_id": "q0019-f0001", "source_part_id": "stem", "sha256": sha1, "kind": "content_asset"},
        {"figure_id": "q0019-f0002", "source_part_id": "stem", "sha256": sha2, "kind": "content_asset"},
    ]
    html = (
        "<div>"
        "<table><tbody>"
        "<tr><th>Item</th><th>Details</th></tr>"
        f"<tr><td><img src='{src1}'/></td><td>Open daily</td></tr>"
        f"<tr><td>Bus <img src='{src2}'/> Line 5</td><td>Every 10 mins</td></tr>"
        "</tbody></table>"
        "</div>"
    )
    blocks = extract_blocks(html, assets)
    raw = {
        "schema_version": LABELS_SCHEMA_VERSION,
        "english_question_kind": "guided_writing",
        "blocks": [
            {"block_id": b.block_id, "field": "directions"}
            for b in blocks
            if b.kind != "img"
        ],
        "figures": [
            {"figure_id": "q0019-f0001", "placement": "directions"},
            {"figure_id": "q0019-f0002", "placement": "directions"},
        ],
    }
    labels = parse_labels(raw, blocks, assets)
    assembled = assemble(blocks, labels, bundle=_bundle("q0019", "76", assets=assets))
    stem = assembled["stem_markdown"]
    assert stem.count("<table>") == 1
    expected_table = (
        "<table>"
        "<tr><th>Item</th><th>Details</th></tr>"
        "<tr><td></td><td>Open daily</td></tr>"
        "<tr><td>Bus Line 5</td><td>Every 10 mins</td></tr>"
        "</table>"
    )
    assert stem == f"{expected_table}\n\n![](q0019-f0001)\n\n![](q0019-f0002)"


def test_assemble_consecutive_tables_and_single_cell_box_as_paragraph():
    html = (
        "<div>"
        "<table><tbody><tr><td>Boxed instruction line 1<br/>Line 2</td></tr></tbody></table>"
        "<table><tbody><tr><td>A1</td><td>B1</td></tr></tbody></table>"
        "<table><tbody><tr><td>A2</td><td>B2</td></tr></tbody></table>"
        "</div>"
    )
    blocks = extract_blocks(html, [])
    raw = {
        "schema_version": LABELS_SCHEMA_VERSION,
        "english_question_kind": "guided_writing",
        "blocks": [
            {"block_id": "b0001", "field": "directions"},
            {"block_id": "b0002", "field": "passage"},
            {"block_id": "b0003", "field": "passage"},
            {"block_id": "b0004", "field": "passage"},
            {"block_id": "b0005", "field": "passage"},
        ],
        "figures": [],
    }
    labels = parse_labels(raw, blocks, [])
    assembled = assemble(blocks, labels, bundle=_bundle("q0020", "76"))
    assert assembled["stem_markdown"] == (
        "Boxed instruction line 1\nLine 2\n\n"
        "<table><tr><td>A1</td><td>B1</td></tr></table>\n\n"
        "<table><tr><td>A2</td><td>B2</td></tr></table>"
    )


def test_assemble_rejects_figure_without_img_block():
    blocks = [Block("b0001", "p", "Write a letter based on the poster.")]
    assets = [{"figure_id": "q0026-f0001", "source_part_id": "stem", "kind": "content_asset"}]
    labels = parse_labels(
        {
            "schema_version": LABELS_SCHEMA_VERSION,
            "english_question_kind": "guided_writing",
            "blocks": [{"block_id": "b0001", "field": "directions"}],
            "figures": [{"figure_id": "q0026-f0001", "placement": "directions"}],
        },
        blocks,
        assets,
    )
    with pytest.raises(ImportStageError) as exc:
        assemble(blocks, labels)
    assert exc.value.code == ZJW_HTML_LABELS_INVALID
    assert "图片块" in exc.value.safe_message



def test_excluding_a_block_with_words_goes_manual():
    from app.services.zjw.english_html_labels import assemble, parse_labels

    blocks = [
        Block(block_id="b0001", kind="p", text="Fiction Reading"),
        Block(block_id="b0002", kind="p", text="Summarize the passage."),
        Block(block_id="b0003", kind="p", text="____________"),
    ]
    raw = {
        "schema_version": LABELS_SCHEMA_VERSION, "english_question_kind": "summary_writing",
        "blocks": [
            {"block_id": "b0001", "field": "excluded", "reason": "标题"},
            {"block_id": "b0002", "field": "passage"},
            {"block_id": "b0003", "field": "excluded", "reason": "作答横线"},
        ],
    }
    with pytest.raises(ImportStageError) as caught:
        assemble(blocks, parse_labels(raw, blocks, []))
    assert caught.value.code == "ZJW_HTML_LABELS_INVALID" and "b0001" in caught.value.safe_message
    raw["blocks"][0] = {"block_id": "b0001", "field": "passage"}
    assert assemble(blocks, parse_labels(raw, blocks, []))["stem_markdown"] == "Fiction Reading\n\nSummarize the passage."


def test_inline_tags_do_not_make_an_answer_line_count_as_text():
    blocks = [Block("b0001", "p", "Summarize the passage."), Block("b0002", "p", "<i>____________</i>")]
    raw = {
        "schema_version": LABELS_SCHEMA_VERSION, "english_question_kind": "summary_writing",
        "blocks": [
            {"block_id": "b0001", "field": "passage"},
            {"block_id": "b0002", "field": "excluded", "reason": "作答横线"},
        ],
    }
    assert assemble(blocks, parse_labels(raw, blocks, []))["stem_markdown"] == "Summarize the passage."


def test_option_letter_and_caption_split_by_picture_merge_only_within_one_cell():
    assets = [{"figure_id": f"q0011-f{i:04d}", "source_part_id": "stem", "kind": "content_asset"} for i in (1, 2)]
    blocks = [Block("b0001", "p", "A governess story."), Block("b0002", "p", "40. Which picture fits?")]
    labels = [
        {"block_id": "b0001", "field": "passage"},
        {"block_id": "b0002", "field": "item_stem", "item_no": 40},
    ]
    for col, letter in enumerate("AB"):
        base = 3 + col * 3
        blocks += [
            Block(f"b{base:04d}", "cell", f"{letter}．", 0, col, table_id=1),
            Block(f"b{base + 1:04d}", "img", "", 0, col, f"q0011-f{col + 1:04d}", table_id=1),
            Block(f"b{base + 2:04d}", "cell", f"caption {letter}", 0, col, table_id=1),
        ]
        labels += [
            {"block_id": f"b{n:04d}", "field": "option", "item_no": 40, "option_label": letter}
            for n in (base, base + 2)
        ]
    raw = {
        "schema_version": LABELS_SCHEMA_VERSION, "english_question_kind": "reading_comprehension",
        "blocks": labels,
        "figures": [
            {"figure_id": f"q0011-f{i:04d}", "placement": "option", "item_no": 40, "option_label": letter}
            for i, letter in ((1, "A"), (2, "B"))
        ],
    }
    stem = assemble(blocks, parse_labels(raw, blocks, assets))["stem_markdown"]
    assert "A. caption A ![](q0011-f0001)\nB. caption B ![](q0011-f0002)" in stem

    blocks[4] = Block("b0005", "cell", "caption A", 1, 0, table_id=1)
    with pytest.raises(ImportStageError) as caught:
        assemble(blocks, parse_labels(raw, blocks, assets))
    assert "被重复标注" in caught.value.safe_message


def test_repeated_picture_is_registered_at_every_occurrence_for_the_html_route():
    import fitz

    picture = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 4, 4), False).tobytes("png")
    src = "https://img.xkw.com/dksih/logo.png"
    question = {
        "question_key": "q0005", "source_order": 1, "question_no": "41", "detail_url": None, "content_hash": "0" * 64,
        "content_html": f'<p>41.</p><img src="{src}"/><p>42.</p><img src="{src}"/>',
    }

    def material(per_occurrence):
        return question_llm._prepare_question_material(
            question, edition="student", jar=None, fetcher=None, cancel_requested=lambda: False,
            image_cache={src: picture}, per_occurrence_figures=per_occurrence,
        )

    assert [a["figure_id"] for a in material(False)["assets"]] == ["q0005-f0001"]
    each = material(True)
    assert [a["figure_id"] for a in each["assets"]] == ["q0005-f0001", "q0005-f0002"]
    blocks = extract_blocks(each["localized_html"], each["assets"])
    assert [b.figure_id for b in blocks if b.kind == "img"] == ["q0005-f0001", "q0005-f0002"]


def test_decimal_resize_width_is_rounded_before_download():
    from app.services.zjw.question_fetch import _integer_resize_width

    url = "https://img.xkw.com/a/b.png?resizew=96.998"
    assert _integer_resize_width(url) == "https://img.xkw.com/a/b.png?resizew=97"
    assert _integer_resize_width(url.replace("96.998", "120")) == url.replace("96.998", "120")
