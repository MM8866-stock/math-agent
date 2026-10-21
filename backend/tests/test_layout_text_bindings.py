"""定位 v6：文本原文绑定、封存贯通与旧协议隔离。无真实模型调用。"""

from copy import deepcopy
import json

import pytest

from app.services.imports.block_field_assembly import assemble_fields
from app.services.imports.layout_config import (
    mineru_layout_config,
    mineru_layout_config_v4,
    mineru_layout_config_v5,
    supported_mineru_layout_config,
)
from app.services.imports.layout_graphic_semantics import (
    GRAPHIC_SEMANTICS_VERSION,
    revise_manual_graphic_binding,
)
from app.services.imports.layout_labels import manifest_from_block_labels
from app.services.imports.layout_labels_v6 import validate_block_labels_v6
from app.services.imports.layout_text_semantics import (
    LABEL_SCHEMA_VERSION_V6 as V6,
    binding_text,
    segment_ranges,
)
from app.services.imports.mineru_reuse_labels import (
    question_block_roles,
    validate_block_roles,
)
from app.services.imports.reuse_versions import BLOCK_FIELDS_VERSION

TEXT = "其中正确的命题个数是（）．A.0个 B.1个 C.2个 D.3个"


def wire():
    blocks = [
        {
            "id": "start",
            "page_no": 1,
            "kind": "text",
            "text": "11. 关于幂函数，以下四个命题。",
            "rect": [10, 10, 100, 30],
            "reading_order": 0,
        },
        {
            "id": "mixed",
            "page_no": 2,
            "kind": "text",
            "text": TEXT,
            "rect": [10, 10, 100, 30],
            "reading_order": 1,
        },
    ]
    segments = [{"field": "stem", "source_text": "其中正确的命题个数是（）．"}] + [
        {
            "field": "option",
            "source_text": f"{label}.{i}个",
            "source_prefix": f"{label}.",
            "option_label": label,
        }
        for i, label in enumerate("ABCD")
    ]
    payload = {
        "schema_version": V6,
        "questions": [
            {
                "question_key": "q11",
                "question_no": "11",
                "section_key": None,
                "shared_material_keys": [],
                "blocks": {"question_start": ["start"], "option": ["mixed"]},
                "graphic_bindings": [],
                "text_bindings": [
                    {
                        "block_id": "start",
                        "segments": [
                            {"field": "stem", "source_text": blocks[0]["text"]}
                        ],
                    },
                    {"block_id": "mixed", "segments": segments},
                ],
            }
        ],
        "shared_materials": [],
        "excluded": [],
        "unresolved": [],
    }
    return blocks, payload


def assembly_sample():
    blocks, payload = wire()
    labels, _, _, error = validate_block_labels_v6(payload, blocks)
    assert error is None
    parts = [
        {
            "part_id": "p1",
            "page_no": 1,
            "role": "question",
            "block_ids": ["start"],
            "rect": [0, 0, 120, 50],
        },
        {
            "part_id": "p2",
            "page_no": 2,
            "role": "continuation",
            "block_ids": ["mixed"],
            "rect": [0, 0, 120, 50],
        },
    ]
    question = {"question_key": "q11", "parts": deepcopy(parts)}
    rows = question_block_roles(question, parts, labels, {})
    bundle = {
        "question_key": "q11",
        "bundle_hash": "a" * 64,
        "block_role_version": BLOCK_FIELDS_VERSION,
        "graphic_semantics_version": GRAPHIC_SEMANTICS_VERSION,
        "block_roles": rows,
        "parts": parts,
        "figure_assets": [],
    }
    content = {
        "version": BLOCK_FIELDS_VERSION,
        "bundle_hash": bundle["bundle_hash"],
        "graphic_semantics_version": GRAPHIC_SEMANTICS_VERSION,
        "blocks": [
            {
                **deepcopy(row),
                "page_no": part["page_no"],
                "part_role": part["role"],
                "markdown": block["text"],
                "spans": [
                    {
                        "source_atom": block["id"],
                        "start": 0,
                        "end": len(block["text"]),
                        "type": "text",
                    }
                ],
            }
            for row, part, block in zip(rows, parts, blocks, strict=True)
        ],
        "issues": [],
        "figure_sources": [],
    }
    return bundle, content


def test_v6_real_question_tail_and_tightly_packed_a_bypass_all_text_guesses(
    monkeypatch,
):
    bundle, content = assembly_sample()
    for name in ("_mixed_option_segments", "_split_options", "_segments"):
        monkeypatch.setattr(
            f"app.services.imports.block_field_assembly.{name}",
            lambda *a, **k: pytest.fail("不得重新猜文字字段"),
        )
    result = assemble_fields(bundle, content)
    assert result["stem_markdown"].endswith("其中正确的命题个数是（）．")
    assert result["options"] == [
        {"label": label, "text": f"{i}个"} for i, label in enumerate("ABCD")
    ]
    assert not result["problems"] and not result["assembly"]["unassigned_content"]
    assert result["assembly"]["text_semantics_version"] == "llm-text-bindings-v1"
    assert result["assembly"]["model_calls"] == 0
    assert result["source_refs"]["stem_markdown"] == ["p1", "p2"]


@pytest.mark.parametrize(
    "case",
    [
        "missing",
        "foreign",
        "duplicate",
        "rewrite",
        "omit",
        "order",
        "label",
        "prefix",
        "extra",
    ],
)
def test_v6_rejects_invalid_text_bindings(case):
    blocks, payload = wire()
    owner = payload["questions"][0]
    bindings = owner["text_bindings"]
    segments = bindings[1]["segments"]
    if case == "missing":
        bindings.pop()
    elif case == "foreign":
        bindings[1]["block_id"] = "other"
    elif case == "duplicate":
        bindings.append(deepcopy(bindings[1]))
    elif case == "rewrite":
        segments[0]["source_text"] = "其中正确的命题个数为（）．"
    elif case == "omit":
        segments.pop(1)
    elif case == "order":
        segments.reverse()
    elif case == "label":
        segments[1]["option_label"] = "I"
    elif case == "prefix":
        segments[1]["source_prefix"] = segments[1]["source_text"]
    else:
        segments[1]["path"] = "/tmp/image"
    assert validate_block_labels_v6(payload, blocks)[0] is None


def test_v6_evidence_keeps_exact_input_for_revalidation():
    blocks, payload = wire()
    manifest, extra = manifest_from_block_labels(
        payload, blocks, label_schema_version=V6
    )
    assert manifest is not None
    from app.services.imports.region_review_v2 import _block_from_evidence

    reconstructed = [_block_from_evidence(b) for b in extra["evidence"]]
    assert validate_block_labels_v6(payload, reconstructed)[0] == extra["labels"]


@pytest.mark.parametrize("role", [{}, [], None, "other"])
def test_malformed_notes_role_is_reported_not_raised(role):
    blocks, payload = wire()
    segment = payload["questions"][0]["text_bindings"][0]["segments"][0]
    segment.update(field="notes", notes_role=role)
    assert validate_block_labels_v6(payload, blocks)[0] is None


def test_formula_wrapping_and_line_breaks_match_reuse_renderer():
    block = {
        "content_spans": [
            {
                "type": "text",
                "content": "函数",
                "source_locator": "pdf_info[0].lines[0].spans[0]",
            },
            {
                "type": "inline_equation",
                "content": "A.x",
                "source_locator": "pdf_info[0].lines[0].spans[1]",
            },
            {
                "type": "text",
                "content": "的图像",
                "source_locator": "pdf_info[0].lines[1].spans[0]",
            },
        ]
    }
    assert binding_text(block) == "函数$A.x$\n的图像"
    text = binding_text(block)
    assert segment_ranges(text, [{"field": "stem", "source_text": text}])


@pytest.mark.parametrize(
    "case", ["unknown", "source_changed", "sealed_changed", "partial_crop"]
)
def test_invalid_binding_keeps_readable_unassigned_text_without_guessing(case):
    bundle, content = assembly_sample()
    block = content["blocks"][1]
    if case == "unknown":
        block["text_segments"] = bundle["block_roles"][1]["text_segments"] = None
    elif case == "source_changed":
        block["markdown"] = "原文被裁掉半句"
    elif case == "sealed_changed":
        block["text_segments"][0]["field"] = "answer"
    else:
        content["issues"] = [{"part_id": "p2", "block_id": "mixed", "recrop": True}]
    result = assemble_fields(bundle, content)
    assert "text_binding_unresolved" in result["problems"]
    assert result["assembly"]["unassigned_content"][0]["markdown"] == block["markdown"]
    assert result["options"] == []


def test_manual_reassignment_invalidates_text_and_original_version_stays_frozen():
    blocks, payload = wire()
    labels = validate_block_labels_v6(payload, blocks)[0]
    old = labels["mixed"]
    revised = {**old, "role": "solution"}
    revise_manual_graphic_binding(revised, old)
    assert revised["text_segments"] is None
    assert old["text_segments"]
    for config in (
        mineru_layout_config(),
        mineru_layout_config_v4(),
        mineru_layout_config_v5(),
    ):
        assert supported_mineru_layout_config(config)
    assert mineru_layout_config()["label_schema_version"] == V6
    assert (
        mineru_layout_config_v5()["label_schema_version"] == "question-block-labels-v5"
    )


def test_shared_material_binding_is_explicit_and_does_not_accept_option_fields():
    blocks, payload = wire()
    blocks.append(
        {
            "id": "material",
            "kind": "text",
            "text": "公共条件 $x>0$",
            "page_no": 1,
            "rect": [10, 40, 100, 60],
            "reading_order": 2,
        }
    )
    payload["questions"][0]["shared_material_keys"] = ["m1"]
    payload["shared_materials"] = [
        {
            "material_key": "m1",
            "blocks": {"material": ["material"]},
            "graphic_bindings": [],
            "text_bindings": [
                {
                    "block_id": "material",
                    "segments": [{"field": "stem", "source_text": "公共条件 $x>0$"}],
                }
            ],
        }
    ]
    assert (
        validate_block_labels_v6(payload, blocks)[0]["material"]["text_segments"][0][
            "field"
        ]
        == "stem"
    )
    segment = payload["shared_materials"][0]["text_bindings"][0]["segments"][0]
    segment.update(field="option", option_label="A")
    assert validate_block_labels_v6(payload, blocks)[0] is None


def test_v6_pure_picture_and_mixed_options_reuse_explicit_image_channel(monkeypatch):
    from tests.test_explicit_graphic_contract import explicit_sample, no_legacy_guesses
    from tests.test_block_role_cross_part_image_options import sample

    bundle, content = explicit_sample(sample, field="option")
    rows = {(r["part_id"], r["block_id"]): r for r in bundle["block_roles"]}
    for block in content["blocks"]:
        row = rows[(block["part_id"], block["block_id"])]
        row["label_schema_version"] = block["label_schema_version"] = V6
        if "graphic_field" not in block:
            if block["role"] == "option":
                # 标签块只负责原文标签；图是实际选项正文。
                label = block["markdown"].strip()[0]
                segments = [
                    {
                        "field": "option",
                        "option_label": label,
                        "source_text": block["markdown"],
                        "source_prefix": block["markdown"],
                    }
                ]
            else:
                segments = [{"field": "stem", "source_text": block["markdown"]}]
            row["text_segments"] = block["text_segments"] = segments
    no_legacy_guesses(monkeypatch)
    out = assemble_fields(bundle, content)
    assert out["options"] == [{"label": label, "text": ""} for label in "ABCD"]
    assert {f["option_label"] for f in out["figure_refs"]} == set("ABCD")
    # 同一选项可同时有原文与配图，不按位置抢占其它标签。
    block = next(b for b in content["blocks"] if b["role"] == "option")
    block["markdown"] += "图示函数"
    block["text_segments"][0]["source_text"] = block["markdown"]
    block["spans"][0]["end"] = len(block["markdown"])
    out = assemble_fields(bundle, content)
    assert out["options"][0]["text"] == "图示函数"
    assert {f["option_label"] for f in out["figure_refs"]} == set("ABCD")


def test_student_text_fields_do_not_expose_answer_or_solution():
    bundle, content = assembly_sample()
    block = content["blocks"][1]
    segments = [{"field": "answer", "source_text": TEXT}]
    block["text_segments"] = bundle["block_roles"][1]["text_segments"] = segments
    assert assemble_fields(bundle, content)["answer"] == TEXT
    student = assemble_fields(bundle, content, source_edition="student")
    assert not student["answer"] and not student["options"]
    assert TEXT not in student["stem_markdown"]


def test_v6_text_bindings_are_part_of_sealed_roles_and_reject_mixed_versions():
    bundle, _ = assembly_sample()
    restored = json.loads(json.dumps(bundle["block_roles"], ensure_ascii=False))
    assert validate_block_roles(restored, bundle["parts"]) == bundle["block_roles"]
    restored[0].pop("label_schema_version")
    from app.utils.errors import BusinessError

    with pytest.raises(BusinessError):
        validate_block_roles(restored, bundle["parts"])
