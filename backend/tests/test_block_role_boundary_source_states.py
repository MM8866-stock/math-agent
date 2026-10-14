"""粗片段缺独立答案/解析块时，只按已确认的跨字段原文证据解析状态。"""
from copy import deepcopy
from types import SimpleNamespace
import uuid

import pytest

from app.services.imports.block_field_assembly import assemble_fields
from app.services.imports.stages.extract import validate_visual_result
from app.services.questions.source_review import build_source_comparison
from tests.test_block_role_field_assembly import block, bundle, content


def mixed_source(field="answer", state="source_absent"):
    opposite = "solution" if field == "answer" else "answer"
    blocks = [
        block("p1", "b1", "question_start", "1. 求值"),
        block("p2", "b2", opposite, "【答案】42【解析】因为原条件。", part_role=opposite),
    ]
    target = bundle("p1", "p2", roles=[("p2", opposite)], block_roles=[
        {k: row[k] for k in ("part_id", "block_id", "owner_type", "owner_key", "role")}
        for row in blocks
    ])
    for part in target["parts"]:
        part["block_ids"] = [b["block_id"] for b in blocks if b["part_id"] == part["part_id"]]
    target.update({f"{field}_state": state, f"{opposite}_state": "selected"})
    return target, assemble_fields(target, content(blocks), source_edition="annotated")


def validate(target, raw):
    return validate_visual_result(target, raw, source_order=1, source_edition="annotated", preserve_source_text=True)


@pytest.mark.parametrize("field", ["answer", "solution"])
def test_explicit_boundary_in_confirmed_opposite_field_resolves_coarse_absence(field):
    target, raw = mixed_source(field)
    before = deepcopy(target)
    result = validate(target, raw)
    assert result["answer"] == "42" and result["solution"] == "因为原条件。"
    assert result["problems"] == []
    assert result[f"{field}_state"] == "selected"
    assert target == before and target[f"{field}_state"] == "source_absent"
    candidate = SimpleNamespace(id=uuid.uuid4(), version=1, split_evidence={**result, "assembly": raw["assembly"]})
    comparison = build_source_comparison(candidate, uuid.uuid4(), target)
    assert comparison[f"{field}_state"] == "selected"
    assert target == before


@pytest.mark.parametrize("field", ["answer", "solution"])
def test_explicit_not_selected_state_remains_a_conflict(field):
    target, raw = mixed_source(field, state="not_selected")
    result = validate(target, raw)
    assert result[field].strip(), "原文仍保留可读，不能为消除冲突而删除"
    assert f"{field}_source_state_conflict" in result["problems"]
    assert result[f"{field}_state"] == "not_selected"


@pytest.mark.parametrize("damage", ["no_mappings", "no_atoms", "wrong_block", "wrong_part", "other_owner", "unknown_method"])
def test_absence_is_not_overridden_without_exact_confirmed_block_evidence(damage):
    target, raw = mixed_source()
    mappings = raw["assembly"]["field_sources"]
    answer = next(m for m in mappings if m["field"] == "answer")
    if damage == "no_mappings":
        raw["assembly"]["field_sources"] = []
    elif damage == "no_atoms":
        answer["source_atoms"] = []
    elif damage == "wrong_block":
        answer["block_id"] = "unconfirmed-block"
    elif damage == "wrong_part":
        answer["part_id"] = "p1"
        raw["source_refs"]["answer"] = ["p1"]
    elif damage == "other_owner":
        target["block_roles"][1]["owner_key"] = "other-question"
    else:
        raw["assembly"]["method"] = "unverified"
    result = validate(target, raw)
    assert result["answer"] == "42"
    assert "answer_source_state_conflict" in result["problems"]
    assert result["answer_state"] == "source_absent"
    candidate = SimpleNamespace(id=uuid.uuid4(), version=1, split_evidence={**result, "assembly": raw["assembly"]})
    assert build_source_comparison(candidate, uuid.uuid4(), target)["answer_state"] == "source_absent"


def test_model_result_without_program_evidence_keeps_original_absence_contract():
    target, raw = mixed_source()
    raw.pop("assembly")
    result = validate_visual_result(target, raw, source_order=1, source_edition="annotated")
    assert result["answer"] == ""
    assert result["answer_state"] == "source_absent"
