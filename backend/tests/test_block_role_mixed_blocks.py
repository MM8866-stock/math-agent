"""真实 MinerU 粗粒度混排块的无模型字段边界回归。"""

import pytest

from app.services.imports.block_field_assembly import assemble_fields
from app.services.imports.mineru_reuse_content import extract_content
from app.services.imports.mineru_reuse_labels import question_block_roles, validate_block_roles
from app.utils.errors import BusinessError
from tests.test_block_role_field_assembly import (
    block, bundle, content, prepared, role_bundle, role_rows,
)


@pytest.mark.parametrize("role", ["question_start", "question_body"])
@pytest.mark.parametrize("separator", ["\n", " "])
def test_explicit_complete_options_split_inside_one_mixed_source_block(role, separator):
    prefix = r"问题中的 $A.B.C.D.$ 是数学原文，选择正确命题。"
    choices = [r"A. $x^{2}=1$", r"B. $x=1$", r"C. $x<y$", r"D. $x^{2}<y^{2}$"]
    text = prefix + separator + separator.join(choices)
    result = assemble_fields(bundle("p1"), content([block("p1", "b1", role, text)]))
    assert result["stem_markdown"] == prefix
    assert result["options"] == [
        {"label": label, "text": text[3:]} for label, text in zip("ABCD", choices)
    ]
    assert result["problems"] == []
    assert result["source_refs"]["stem_markdown"] == ["p1"]
    assert result["source_refs"]["options"] == ["p1"]
    # 同一原块仅按字符边界分字段，不复制或重新生成原文。
    sources = result["assembly"]["field_sources"]
    assert all(row["block_id"] == "b1" for row in sources)
    assert any(row["field"] == "options" and row["option_label"] == "D" for row in sources)


def test_mixed_abc_and_confirmed_cross_page_d_form_four_options():
    blocks = [
        block("p1", "b1", "question_start", "26. 命题的否定是？\nA. 甲\nB. 乙\nC. 丙"),
        block("p2", "b2", "option", "D. 丁", page_no=2, part_role="continuation"),
    ]
    result = assemble_fields(bundle("p1", "p2"), content(blocks))
    assert result["stem_markdown"] == "26. 命题的否定是？"
    assert result["options"] == [
        {"label": label, "text": text} for label, text in zip("ABCD", "甲乙丙丁")
    ]
    assert result["source_refs"]["options"] == ["p1", "p2"]
    assert result["problems"] == []


def test_uncertain_mixed_option_order_keeps_readable_original_and_problem():
    text = "问题\nA. 甲\nC. 丙"
    result = assemble_fields(bundle("p1"), content([block("p1", "b1", "question_start", text)]))
    assert result["stem_markdown"] == text
    assert result["options"] == []
    assert "option_labels_unresolved" in result["problems"]


def test_explicit_manual_role_is_not_reclassified_by_mixed_block_rules():
    text = "人工确认全部属于题干\nA. 甲 B. 乙 C. 丙 D. 丁"
    row = {**block("p1", "b1", "question_body", text), "role_locked": True}
    result = assemble_fields(bundle("p1"), content([row]))
    assert result["stem_markdown"] == text
    assert result["options"] == []
    assert result["problems"] == []


def test_math_and_table_option_like_letters_remain_in_the_stem():
    text = r"证明 $A. B. C. D.$ 与表格" + "<table><tr><td>A. B. C. D.</td></tr></table>"
    result = assemble_fields(bundle("p1"), content([block("p1", "b1", "question_start", text)]))
    assert result["stem_markdown"] == text
    assert result["options"] == []
    assert result["problems"] == []


def test_teacher_annotations_do_not_leak_into_answer_after_explicit_boundary():
    """教师备注独立成 notes_text：不进答案、也不混进解析正文。"""

    text = "【备注】量词说明。\n【答案】（1）假命题；（2）真命题。\n【标注】【知识点】命题的真假判断"
    result = assemble_fields(bundle("p1", "p2"), content([
        block("p1", "b1", "question_start", "13. 判断命题"),
        block("p2", "b2", "solution", text, part_role="solution"),
    ]))
    assert result["answer"] == "（1）假命题；（2）真命题。"
    assert result["solution"] == ""
    assert result["notes_text"] == "【备注】量词说明。\n\n【标注】【知识点】命题的真假判断"
    assert "【备注】量词说明。" not in result["solution"]
    assert result["assembly"]["notes_source_refs"] == ["p2"]
    assert "notes_text" not in result["source_refs"]
    assert result["problems"] == []


@pytest.mark.parametrize("kind,delimiter", [("inline_equation", "$"), ("interline_equation", "$$")])
def test_formula_text_is_preserved_when_mineru_also_returns_an_image_path(kind, delimiter):
    latex = r"- 1, - 2, - 3"
    layout = prepared([[[(10, 10, 40, 20), latex, kind]]])
    next(iter(layout["by_id"].values()))["content_spans"][0]["image_path"] = "redundant-ocr-formula.jpg"
    selected = role_bundle(layout)
    source = extract_content(selected, layout, block_roles=role_rows(layout))
    assert source["issues"] == []
    assert source["blocks"][0]["markdown"] == delimiter + latex + delimiter
    result = assemble_fields(selected, source)
    assert result["formulas"] == [latex]
    assert result["figure_refs"] == []
    assert result["problems"] == []


def test_manual_role_lock_is_sealed_and_strictly_validated():
    part = {"part_id": "p1", "role": "question", "block_ids": ["b1"]}
    question = {"question_key": "q1", "parts": [{"source": "blocks"}]}
    labels = {"b1": {"role": "question_body", "owner_type": "question", "owner_key": "q1"}}
    original = question_block_roles(question, [part], labels, {})
    locked = question_block_roles(question, [part], labels, {
        "block_overrides": [{"block_id": "b1", "role": "question_body"}],
    })
    assert "role_locked" not in original[0]
    assert locked[0]["role_locked"] is True
    assert original != locked  # 进入材料摘要，不能把人工明确分类视为相同输入。
    with pytest.raises(BusinessError):
        validate_block_roles([{**locked[0], "role_locked": "true"}], [part])
