"""独立原文备注的纯值合同：不连库、不发模型请求。"""
import hashlib
import importlib.util
import json
from pathlib import Path

import pytest

from app.schemas.candidates import CandidatePatch
from app.schemas.question import QuestionPatch
from app.services.imports.block_field_assembly import assemble_fields
from app.services.questions.fingerprint import question_fingerprint
from app.services.questions.source_review import candidate_content_hash
from tests.test_block_role_field_assembly import block, bundle, content


def _fields():
    return {
        "question_type": "choice", "stem_text": "选择正确命题", "options_json": ["甲", "乙"],
        "answer_text": "A", "solution_text": "原解析", "formulas": [], "figures": [],
    }


@pytest.mark.parametrize("notes", [None, ""])
def test_empty_notes_preserve_exact_legacy_hash(notes):
    fields = _fields()
    payload = {**fields, "figures": []}
    expected = hashlib.sha256(json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str,
    ).encode("utf-8")).hexdigest()
    assert candidate_content_hash(**fields, notes_text=notes) == expected


def test_notes_change_approval_hash_but_not_same_question_fingerprint():
    fields = _fields()
    first = {**fields, "notes_text": "【备注】原文甲"}
    second = {**fields, "notes_text": "【备注】原文乙"}
    assert candidate_content_hash(**first) != candidate_content_hash(**second)
    assert question_fingerprint(first) == question_fingerprint(second)
    assert question_fingerprint(first) == question_fingerprint(fields)


def test_explicit_notes_are_independent_of_answer_and_solution():
    result = assemble_fields(bundle("p1", "p2"), content([
        block("p1", "b1", "question_start", "1. 判断命题"),
        block("p2", "b2", "solution", "【备注】教师备注。\n【答案】A\n【解析】原解析。\n【标注】知识点", part_role="solution"),
    ]))
    assert result["answer"] == "A"
    assert result["solution"] == "原解析。"
    assert result["notes_text"] == "【备注】教师备注。\n\n【标注】知识点"
    assert result["assembly"]["notes_source_refs"] == ["p2"]
    assert "notes_text" not in result["source_refs"]  # 历史五键来源协议不扩展。
    assert result["assembly"]["model_calls"] == 0
    assert result["problems"] == []


def test_heading_only_note_continues_across_coarse_roles_until_explicit_solution():
    result = assemble_fields(bundle("p1", "p2", "p3"), content([
        block("p1", "b1", "question_start", "1. 求值"),
        block("p1", "b2", "question_body", "【备注】"),
        block("p2", "b3", "solution", "原文备注第一行", page_no=2, part_role="solution"),
        block("p3", "b4", "answer", "备注续行\n【解析】正式解析", page_no=3, part_role="answer"),
    ]))
    assert result["notes_text"] == "【备注】\n原文备注第一行\n备注续行"
    assert result["solution"] == "正式解析"
    assert result["answer"] == ""
    assert result["assembly"]["notes_source_refs"] == ["p1", "p2", "p3"]


@pytest.mark.parametrize("role", ["question_start", "subquestion", "material", "option", "unknown"])
def test_note_continuation_does_not_cross_structure_boundaries(role):
    text = "A. 甲" if role == "option" else "边界后正文"
    result = assemble_fields(bundle("p1", "p2"), content([
        block("p1", "b1", "question_start", "1. 求值"),
        block("p1", "b2", "solution", "【备注】只属于原备注", part_role="solution"),
        block("p2", "b3", role, text),
    ]))
    assert result["notes_text"] == "【备注】只属于原备注"
    assert text not in result["notes_text"]


def test_student_keeps_stem_notes_but_hides_teacher_notes():
    result = assemble_fields(bundle("p1", "p2"), content([
        block("p1", "b1", "question_start", "1. 求值\n【备注】题干条件"),
        block("p2", "b2", "solution", "【备注】教师提示\n【答案】A\n【解析】教师解析", part_role="solution"),
    ]), source_edition="student")
    assert result["notes_text"] == "【备注】题干条件"
    assert result["answer"] == result["solution"] == ""
    assert "教师" not in result["notes_text"]


@pytest.mark.parametrize("schema", [CandidatePatch, QuestionPatch])
def test_notes_patch_distinguishes_omitted_value_and_explicit_clear(schema):
    assert "notes_text" not in schema(version=1).model_fields_set
    assert schema(version=1, notes_text="原文备注").model_dump(exclude_unset=True) == {
        "version": 1, "notes_text": "原文备注",
    }
    assert schema(version=1, notes_text=None).model_dump(exclude_unset=True) == {
        "version": 1, "notes_text": None,
    }


def test_notes_migration_only_adds_nullable_columns_without_backfill(monkeypatch):
    file = Path(__file__).resolve().parents[1] / "alembic/versions/0045_question_notes.py"
    spec = importlib.util.spec_from_file_location("notes_migration_contract", file)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.down_revision == "0044_question_review_retry"
    assert len(module.revision) <= 32
    added, dropped = [], []
    monkeypatch.setattr(module.op, "add_column", lambda table, column: added.append((table, column)))
    monkeypatch.setattr(module.op, "drop_column", lambda table, column: dropped.append((table, column)))
    monkeypatch.setattr(module.op, "execute", lambda *_: pytest.fail("nullable notes migration must not backfill"))
    module.upgrade()
    assert [(table, column.name, column.nullable, str(column.type)) for table, column in added] == [
        ("question_candidates", "notes_text", True, "TEXT"), ("questions", "notes_text", True, "TEXT"),
    ]
    module.downgrade()
    assert dropped == [("questions", "notes_text"), ("question_candidates", "notes_text")]
