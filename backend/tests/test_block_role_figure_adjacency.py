"""独立选项标签与配图只能通过有界、唯一的来源邻接关系绑定。"""

import pytest

from app.services.imports.block_field_assembly import assemble_fields
from tests.test_block_role_field_assembly import asset, block, bundle, content, span


def assemble_graphics(label_rect, graphic_rects, *, second_anchor=None):
    blocks = [
        block("p1", "stem", "question_start", "题干"),
        block("p1", "label-a", "option", "A.",
              spans=[span(0, 2, atom="label-a:0", rect=label_rect)]),
    ]
    figures = []
    for index, rect in enumerate(graphic_rects):
        figure_id = f"figure-{index}"
        block_id = f"graphic-{index}"
        markdown = f"![{figure_id}](/api/v1/figures/{figure_id}.png)"
        blocks.append(block("p1", block_id, "figure", markdown,
                            spans=[span(0, len(markdown), atom=f"{block_id}:0",
                                        figure_id=figure_id, rect=rect)]))
        figures.append(asset(figure_id, "p1", block_ids=(block_id,), rect=rect))
    if second_anchor is not None:
        blocks.append(block("p1", "label-b", "option", "B.",
                            spans=[span(0, 2, atom="label-b:0", rect=second_anchor)]))
        blocks.append(block("p1", "remaining", "option", "C. 丙 D. 丁"))
    else:
        blocks.append(block("p1", "remaining", "option", "B. 乙 C. 丙 D. 丁"))
    return assemble_fields(bundle("p1", figures=figures), content(blocks))


@pytest.mark.parametrize("graphic_rect", [
    (10, 40, 20, 50),  # 评审复现：相隔很远且不在同栏。
    (0, 40, 10, 50),  # 同栏但远在下方。
    (10, 3, 20, 4),   # 同行但跨越数个标签高度，不能猜为右侧选项图。
])
def test_distant_graphic_remains_visible_without_an_option_binding(graphic_rect):
    result = assemble_graphics((0, 3, 1, 4), [graphic_rect])
    assert result["figure_refs"] == [{
        "figure_id": "figure-0", "source_part_id": "p1", "role": "stem",
    }]
    assert result["options"] == [
        {"label": "A", "text": ""}, {"label": "B", "text": "乙"},
        {"label": "C", "text": "丙"}, {"label": "D", "text": "丁"},
    ]
    assert "figure_binding_unresolved" in result["problems"]
    assert result["stem_markdown"] == "题干"


@pytest.mark.parametrize("graphic_rect", [
    (12, 25, 60, 60),  # 同栏紧接下方。
    (35, 8, 75, 35),  # 同行紧接右侧。
])
def test_unique_adjacent_graphic_preserves_pure_image_option(graphic_rect):
    result = assemble_graphics((10, 10, 30, 20), [graphic_rect])
    assert result["figure_refs"] == [{
        "figure_id": "figure-0", "source_part_id": "p1", "role": "stem", "option_label": "A",
    }]
    assert result["problems"] == []


def test_graphic_adjacent_to_two_labels_is_not_bound_by_reading_order():
    result = assemble_graphics((10, 10, 30, 20), [(35, 15, 65, 28)],
                               second_anchor=(10, 22, 30, 32))
    assert all("option_label" not in ref for ref in result["figure_refs"])
    assert len(result["figure_refs"]) == 1
    assert "figure_binding_unresolved" in result["problems"]


def test_two_graphics_adjacent_to_one_label_are_retained_as_unresolved():
    result = assemble_graphics((10, 10, 30, 20), [(12, 25, 40, 40), (14, 26, 55, 50)])
    assert {ref["figure_id"] for ref in result["figure_refs"]} == {"figure-0", "figure-1"}
    assert all("option_label" not in ref for ref in result["figure_refs"])
    assert "figure_binding_unresolved" in result["problems"]
