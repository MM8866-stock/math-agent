"""跨裁片纯图选项关联：只有同题、同原页、已验证来源且双向唯一的未绑定纯图选项才补绑定。

夹具按真实候选 c4552fa9 / q0001 的形态匿名化：A/C 与标签同片，B/D 的图各自落在独立
figure 裁片；保存顺序 A字→A图→B字→B图→D图→C字→C图→D字，D 图并不紧随 D 字。
真实候选可用 MATHAGENT_OPTION_FIXTURE 指向 actual-candidate.json 离线重放。
全部为纯函数验证：不连库、不启动服务、不调用模型、不做发布。
"""

import copy
import hashlib
import json
import os

import pytest

from app.services.imports.block_field_assembly import assemble_fields
from app.services.imports.reuse_versions import BLOCK_FIELDS_VERSION
from app.services.imports.stages.extract import _figure_values, validate_visual_result
from app.services.questions.option_figures import require_option_figure_binding
from app.utils.errors import BusinessError

HASH = "ab" * 32

# 真实样本几何原样保留（只匿名化题号、来源 id、文本与摘要）。
RECTS = {
    "stem": [95.96, 197.27, 420.88, 215.88],
    "A": [119.53, 225.81, 141.41, 240.69],
    "B": [506.73, 225.81, 528.62, 241.94],
    "C": [121.21, 366.0, 141.41, 380.89],
    "D": [508.42, 366.0, 528.62, 380.89],
    "fig-a": [161.62, 222.08, 370.37, 342.43],
    "fig-b": [540.4, 225.81, 730.64, 349.88],
    "fig-c": [159.93, 364.76, 356.9, 459.06],
    "fig-d": [548.82, 362.28, 765.99, 465.26],
}

PARTS = [
    {"part_id": "src-q", "role": "question", "page_no": 1,
     "rect": [87.96, 189.27, 548.62, 366.43], "block_ids": ["b-stem", "b-a", "f-a", "b-b"]},
    {"part_id": "src-fb", "role": "figure", "page_no": 1,
     "rect": [532.4, 217.81, 750.64, 373.88], "block_ids": ["f-b"]},
    {"part_id": "src-fd", "role": "figure", "page_no": 1,
     "rect": [540.82, 354.28, 785.99, 489.26], "block_ids": ["f-d"]},
    {"part_id": "src-cont", "role": "continuation", "page_no": 1,
     "rect": [113.21, 356.76, 548.62, 483.06], "block_ids": ["b-c", "f-c", "b-d"]},
    {"part_id": "src-ans", "role": "answer", "page_no": 1,
     "rect": [104.79, 500.68, 216.97, 550.05], "block_ids": ["b-ans"]},
    {"part_id": "src-sol", "role": "solution", "page_no": 1,
     "rect": [104.79, 527.98, 619.33, 691.55], "block_ids": ["b-sol", "b-notes"]},
]

# (block_id, part_id, role, markdown, part_role, span 规格)
BLOCKS = [
    ("b-stem", "src-q", "question_start", "1. 函数图象选择（）.", "question",
     {"type": "text", "rect": RECTS["stem"]}),
    ("b-a", "src-q", "option", "A.", "question", {"type": "text", "rect": RECTS["A"]}),
    ("f-a", "src-q", "figure", None, "question", {"type": "image", "rect": RECTS["fig-a"], "figure_id": "fig-a"}),
    ("b-b", "src-q", "option", "B.", "question", {"type": "text", "rect": RECTS["B"]}),
    ("f-b", "src-fb", "figure", None, "figure", {"type": "image", "rect": RECTS["fig-b"], "figure_id": "fig-b"}),
    ("f-d", "src-fd", "figure", None, "figure", {"type": "image", "rect": RECTS["fig-d"], "figure_id": "fig-d"}),
    ("b-c", "src-cont", "option", "C.", "continuation", {"type": "text", "rect": RECTS["C"]}),
    ("f-c", "src-cont", "figure", None, "continuation", {"type": "image", "rect": RECTS["fig-c"], "figure_id": "fig-c"}),
    ("b-d", "src-cont", "option", "D.", "continuation", {"type": "text", "rect": RECTS["D"]}),
    ("b-ans", "src-ans", "answer", "【答案】A", "answer", {"type": "text", "rect": [112.79, 508.68, 196.97, 526.05]}),
    ("b-sol", "src-sol", "solution", "【解析】逐项排除．", "solution",
     {"type": "text", "rect": [112.79, 535.98, 552.19, 640.2]}),
    ("b-notes", "src-sol", "solution", "【标注】【知识点】函数图象", "solution",
     {"type": "text", "rect": [112.79, 657.57, 599.33, 676.18]}),
]

EXPECTED = {"A": "fig-a", "B": "fig-b", "C": "fig-c", "D": "fig-d"}
SPAN_SPECS = {row[0]: row[5] for row in BLOCKS}


def atom(name):
    return hashlib.sha256(name.encode()).hexdigest()


def image_markdown(figure_id):
    return f"![{figure_id}](/api/v1/figures/{figure_id}.png)"


def make_block(block_id, part_id, role, markdown, part_role, *, page_no=1, owner="q0001"):
    if markdown is None:
        markdown = image_markdown(block_id.removeprefix("f-"))
    spec = SPAN_SPECS[block_id]
    span = {"source_atom": atom(f"{block_id}:0"), "source_locator": f"pdf_info[0].para_blocks[0].spans[{block_id}]",
            "type": spec["type"], "rect": list(spec["rect"]), "start": 0,
            "end": len(markdown), "figure_id": spec.get("figure_id")}
    return {"part_id": part_id, "block_id": block_id, "role": role, "owner_type": "question",
            "owner_key": owner, "page_no": page_no, "part_role": part_role,
            "markdown": markdown, "spans": [span]}


def make_asset(figure_id, part_id, block_id, rect):
    return {"figure_id": figure_id, "source_part_id": part_id, "block_ids": [block_id],
            "rect": list(rect), "path": f"/api/v1/figures/{figure_id}.png",
            "artifact_id": f"artifact-{figure_id}",
            "sha256": hashlib.sha256(figure_id.encode()).hexdigest(),
            "page_no": 1, "kind": "figure", "asset_kind": "question_figure"}


def sample():
    """真实形态匿名夹具；每次返回一份全新（可安全变异）的 bundle/content。"""
    blocks = [make_block(*row[:5]) for row in BLOCKS]
    assets = [
        make_asset("fig-a", "src-q", "f-a", RECTS["fig-a"]),
        make_asset("fig-b", "src-fb", "f-b", RECTS["fig-b"]),
        make_asset("fig-d", "src-fd", "f-d", RECTS["fig-d"]),
        make_asset("fig-c", "src-cont", "f-c", RECTS["fig-c"]),
    ]
    roles = [{"part_id": b["part_id"], "block_id": b["block_id"], "owner_type": "question",
              "owner_key": "q0001", "role": b["role"]} for b in blocks]
    figure_sources = [{"part_id": b["part_id"], "block_id": b["block_id"],
                       "figure_id": b["spans"][0]["figure_id"], "source_atom": b["spans"][0]["source_atom"]}
                      for b in blocks if b["spans"][0]["figure_id"]]
    bundle = {
        "question_key": "q0001", "question_no": "1", "bundle_hash": HASH,
        "block_role_version": BLOCK_FIELDS_VERSION, "region_revision": 1,
        "answer_state": "selected", "solution_state": "selected",
        "parts": copy.deepcopy(PARTS), "figure_assets": assets, "block_roles": roles,
        "shared_material_refs": [], "problems": [],
    }
    content = {"blocks": blocks, "parts": [], "source_atoms": [], "issues": [],
               "figure_sources": figure_sources, "version": BLOCK_FIELDS_VERSION, "bundle_hash": HASH}
    return bundle, content


def assemble(bundle, content, edition=None):
    return assemble_fields(bundle, content, source_edition=edition)


def bound(out):
    return {ref["option_label"]: ref["figure_id"] for ref in out["figure_refs"] if ref.get("option_label")}


def ref(out, figure_id):
    return next(row for row in out["figure_refs"] if row["figure_id"] == figure_id)


def block_of(content, block_id):
    return next(row for row in content["blocks"] if row["block_id"] == block_id)


def role_of(bundle, block_id):
    return next(row for row in bundle["block_roles"] if row["block_id"] == block_id)


def asset_of(bundle, figure_id):
    return next(row for row in bundle["figure_assets"] if row["figure_id"] == figure_id)


def part_of(bundle, part_id):
    return next(row for row in bundle["parts"] if row["part_id"] == part_id)


def add_figure(bundle, content, *, block_id, figure_id, part_id, part_role, rect, after="f-d", valid=True):
    """追加一个图块/资产/角色/来源，用于构造竞争与坏证据反例。"""
    markdown = image_markdown(figure_id)
    block = {"part_id": part_id, "block_id": block_id, "role": "figure", "owner_type": "question",
             "owner_key": "q0001", "page_no": 1, "part_role": part_role, "markdown": markdown,
             "spans": [{"source_atom": atom(f"{block_id}:0"),
                        "source_locator": f"pdf_info[0].para_blocks[0].spans[{block_id}]",
                        "type": "image", "rect": list(rect), "start": 0,
                        "end": len(markdown), "figure_id": figure_id}]}
    if after is None:
        content["blocks"].append(block)
    else:
        position = next(index for index, row in enumerate(content["blocks"]) if row["block_id"] == after)
        content["blocks"].insert(position + 1, block)
    part_of(bundle, part_id)["block_ids"].append(block_id)
    row = make_asset(figure_id, part_id, block_id, rect)
    if not valid:
        # 资产证据不完整：不能把它当“不存在”而让别的图变成唯一。
        row.update(artifact_id=None, sha256=None, path="https://example.invalid/private.png")
    bundle["figure_assets"].append(row)
    bundle["block_roles"].append({"part_id": part_id, "block_id": block_id, "owner_type": "question",
                                  "owner_key": "q0001", "role": "figure"})
    content["figure_sources"].append({"part_id": part_id, "block_id": block_id, "figure_id": figure_id,
                                      "source_atom": atom(f"{block_id}:0")})
    return block


def add_label(content, bundle, *, block_id, markdown, part_id, part_role, rect, after):
    """追加一个标签块（保持 A—D 合法顺序），用于构造一图多标签反例。"""
    block = {"part_id": part_id, "block_id": block_id, "role": "option", "owner_type": "question",
             "owner_key": "q0001", "page_no": 1, "part_role": part_role, "markdown": markdown,
             "spans": [{"source_atom": atom(f"{block_id}:0"),
                        "source_locator": f"pdf_info[0].para_blocks[0].spans[{block_id}]",
                        "type": "text", "rect": list(rect), "start": 0,
                        "end": len(markdown), "figure_id": None}]}
    position = next(index for index, row in enumerate(content["blocks"]) if row["block_id"] == after)
    content["blocks"].insert(position + 1, block)
    part_of(bundle, part_id)["block_ids"].append(block_id)
    bundle["block_roles"].append({"part_id": part_id, "block_id": block_id, "owner_type": "question",
                                  "owner_key": "q0001", "role": "option"})
    return block


def publish_gate(out, bundle, *, edition=None):
    """离线走识别校验与选项配图发布门禁；不写库、不发布。门禁失败如实返回错误。"""
    result = validate_visual_result(bundle, out, source_order=1, source_edition=edition,
                                    preserve_source_text=True)
    figures = _figure_values(result, None)
    try:
        require_option_figure_binding(result["options"], figures)
        blocked = None
    except BusinessError as exc:
        blocked = str(exc.message)
    return result, figures, blocked


# ---------------------------------------------------------------------------
# 真实形态：B/D 跨片补全、A/C 保持
# ---------------------------------------------------------------------------


def test_cross_part_pure_image_options_bind_all_four():
    bundle, content = sample()
    out = assemble(bundle, content)
    assert out["options"] == [{"label": label, "text": ""} for label in "ABCD"]
    assert bound(out) == EXPECTED
    assert all(row["role"] == "stem" for row in out["figure_refs"])
    assert out["problems"] == []
    assert out["assembly"]["model_calls"] == 0
    assert out["assembly"]["version"] == BLOCK_FIELDS_VERSION


def test_cross_part_bindings_pass_publish_gate_offline():
    bundle, content = sample()
    out = assemble(bundle, content)
    result, figures, blocked = publish_gate(out, bundle)
    # 离线只做纯图选项门禁：四标签都有有效题干图，不触发真实发布。
    assert blocked is None
    assert "option_figure_missing" not in result["problems"]
    assert "figure_binding_unresolved" not in result["problems"]
    assert sorted(figure["option_label"] for figure in figures) == list("ABCD")
    # 关联仍落在图自己的来源裁片，不改成标签所在裁片。
    assert {figure["option_label"]: figure["path"] for figure in figures} == {
        label: f"/api/v1/figures/{figure_id}.png" for label, figure_id in EXPECTED.items()}


def test_cross_part_binding_keeps_stem_answer_solution_and_notes_separate():
    bundle, content = sample()
    out = assemble(bundle, content)
    assert out["stem_markdown"] == "1. 函数图象选择（）."
    assert out["answer"] == "A"
    assert out["solution"] == "逐项排除．"
    assert out["notes_text"] == "【标注】【知识点】函数图象"
    assert "排除" not in out["stem_markdown"]
    assert out["source_refs"]["answer"] == ["src-ans"]
    assert out["source_refs"]["solution"] == ["src-sol"]
    assert out["assembly"]["notes_source_refs"] == ["src-sol"]
    # 图保持原来源片段：B 图仍在 src-fb，D 图仍在 src-fd。
    assert ref(out, "fig-b")["source_part_id"] == "src-fb"
    assert ref(out, "fig-d")["source_part_id"] == "src-fd"


def test_cross_part_images_do_not_enter_the_textual_option_stream():
    bundle, content = sample()
    out = assemble(bundle, content)
    label_parts = {block_of(content, block_id)["part_id"] for block_id in ("b-a", "b-b", "b-c", "b-d")}
    assert label_parts <= set(out["source_refs"]["options"])
    # 文本选项流里只有空文本的标签；图片原文不得混入选项正文。
    assert out["options"] == [{"label": label, "text": ""} for label in "ABCD"]
    anchors = [row for row in out["assembly"]["field_sources"]
               if row["field"] == "options" and row.get("is_label")]
    # 标签锚点只指向标签原块，不指向图块。
    assert {row["block_id"] for row in anchors} == {"b-a", "b-b", "b-c", "b-d"}
    assert not {"f-a", "f-b", "f-c", "f-d"} & {row["block_id"] for row in anchors}
    # 直接绑定必须把图块记到对应标签的选项来源：D 的证据只能是 f-d，不能是 B 图。
    figure_rows = [row for row in out["assembly"]["field_sources"]
                   if row["field"] == "options" and row["block_id"].startswith("f-")]
    assert {(row["block_id"], row["option_label"]) for row in figure_rows} == {
        ("f-a", "A"), ("f-b", "B"), ("f-c", "C"), ("f-d", "D")}
    assert out["assembly"]["field_sources"] == [
        row for row in out["assembly"]["field_sources"]
        if row["block_id"] not in {"f-a", "f-b", "f-c", "f-d"} or row["field"] == "options"]


@pytest.mark.parametrize("variant", ["assets", "parts_roles", "blocks", "all"])
def test_cross_part_binding_is_stable_under_figure_and_asset_order(variant):
    bundle, content = sample()
    if variant in {"assets", "all"}:
        bundle["figure_assets"] = list(reversed(bundle["figure_assets"]))
    if variant in {"parts_roles", "all"}:
        bundle["parts"] = list(reversed(bundle["parts"]))
        bundle["block_roles"] = list(reversed(bundle["block_roles"]))
    if variant in {"blocks", "all"}:
        # 只交换两张图块的先后；标签 A—D 的文本顺序保持不变。
        b_at = next(index for index, row in enumerate(content["blocks"]) if row["block_id"] == "f-b")
        d_at = next(index for index, row in enumerate(content["blocks"]) if row["block_id"] == "f-d")
        blocks = content["blocks"]
        blocks[b_at], blocks[d_at] = blocks[d_at], blocks[b_at]
    out = assemble(bundle, content)
    assert bound(out) == EXPECTED
    assert out["options"] == [{"label": label, "text": ""} for label in "ABCD"]
    assert out["problems"] == []
    # 新绑定不依赖 list 顺序：证据全部来自区间与唯一性，而非遍历位置。
    assert {row["block_id"]: row["option_label"] for row in out["assembly"]["field_sources"]
            if row["field"] == "options" and row["block_id"].startswith("f-")} == {
        "f-a": "A", "f-b": "B", "f-c": "C", "f-d": "D"}


def test_shuffling_label_parts_still_falls_back_to_manual_review():
    bundle, content = sample()
    # 标签顺序被打乱（A、C、D、B）时旧规则本来就无法可靠切分，不得用新通道“修好”。
    moved = [row for row in content["blocks"] if row["block_id"] in {"b-c", "b-d"}]
    rest = [row for row in content["blocks"] if row["block_id"] not in {"b-c", "b-d"}]
    position = next(index for index, row in enumerate(rest) if row["block_id"] == "b-a")
    content["blocks"] = rest[:position + 1] + moved + rest[position + 1:]
    out = assemble(bundle, content)
    assert "option_labels_unresolved" in out["problems"]
    assert out["options"] == []
    assert not bound(out)
    assert "figure_binding_unresolved" in out["problems"]


def test_unrelated_unbound_figure_keeps_the_problem_after_success():
    bundle, content = sample()
    # 证据完整、几何上不邻接任何标签的独立图：补 B/D 成功，但它自己仍待人工。
    add_figure(bundle, content, block_id="f-x", figure_id="fig-x", part_id="src-q",
               part_role="question", rect=[300.0, 280.0, 500.0, 340.0], after="b-d")
    out = assemble(bundle, content)
    assert bound(out) == EXPECTED
    assert "figure_binding_unresolved" in out["problems"]
    assert "option_label" not in ref(out, "fig-x")
    assert "fig-x" in {row["figure_id"] for row in out["figure_refs"]}


def test_partial_success_keeps_the_remaining_figure_unresolved():
    bundle, content = sample()
    # B 图证据完整但离标签过远（仍在自己的裁片内）：只补已确证的 D，B 仍转人工。
    far = [600.0, 330.0, 700.0, 368.0]
    block_of(content, "f-b")["spans"][0]["rect"] = list(far)
    asset_of(bundle, "fig-b")["rect"] = list(far)
    out = assemble(bundle, content)
    assert bound(out) == {"A": "fig-a", "C": "fig-c", "D": "fig-d"}
    assert "figure_binding_unresolved" in out["problems"]
    result, _figures, blocked = publish_gate(out, bundle)
    # 组装不谎报成功，未绑定的 B 由下游发布门禁继续拦。
    assert "option_figure_missing" in result["problems"]
    assert blocked and "B" in blocked


def test_existing_inline_image_binding_is_not_stolen_by_a_cross_part_label():
    bundle, content = sample()
    # A 选项自带内联图：f-a 已有明确关联，几何上贴着它的 B 标签不得抢走它。
    a_block = block_of(content, "b-a")
    a_block["markdown"] = f"A. {image_markdown('fig-a')}"
    a_block["spans"] = [
        {"source_atom": atom("b-a:0"), "source_locator": "pdf_info[0].para_blocks[0].spans[a]",
         "type": "text", "rect": list(RECTS["A"]), "start": 0, "end": 2, "figure_id": None},
        {"source_atom": atom("b-a:1"), "source_locator": "pdf_info[0].para_blocks[0].spans[a-img]",
         "type": "image", "rect": list(RECTS["fig-a"]), "start": 3,
         "end": 3 + len(image_markdown("fig-a")), "figure_id": "fig-a"},
    ]
    # 移除独立 A 图块，只保留选项内联图。
    content["blocks"] = [row for row in content["blocks"] if row["block_id"] != "f-a"]
    bundle["parts"][0]["block_ids"].remove("f-a")
    bundle["block_roles"] = [row for row in bundle["block_roles"] if row["block_id"] != "f-a"]
    content["figure_sources"] = [row for row in content["figure_sources"] if row["block_id"] != "f-a"]
    asset_of(bundle, "fig-a")["block_ids"] = ["b-a"]
    # B 标签紧贴 A 图右侧，几何上确实对着同一张已绑定的图。
    block_of(content, "b-b")["spans"][0]["rect"] = [376.0, 225.81, 398.0, 240.69]
    out = assemble(bundle, content)
    assert bound(out).get("A") == "fig-a"
    assert bound(out).get("B") != "fig-a"
    assert [row for row in out["figure_refs"] if row["figure_id"] == "fig-a"][0]["option_label"] == "A"
    assert "figure_binding_unresolved" in out["problems"]


# ---------------------------------------------------------------------------
# 反例：跨页、跨题、一对多、多对一、坏坐标、未验证/被排除素材
# ---------------------------------------------------------------------------


def test_cross_page_figure_is_not_bound():
    bundle, content = sample()
    # 图块/资产/裁片一致落在第 2 页，标签在第 1 页：证据本身有效但跨页无邻接边，
    # 因此只拒绝 B，同题同页的 D 仍可补。
    block_of(content, "f-b")["page_no"] = 2
    asset_of(bundle, "fig-b")["page_no"] = 2
    part_of(bundle, "src-fb")["page_no"] = 2
    block_of(content, "f-b")["spans"][0]["source_locator"] = "pdf_info[1].para_blocks[6].blocks[0].lines[0].spans[0]"
    out = assemble(bundle, content)
    assert bound(out) == {"A": "fig-a", "C": "fig-c", "D": "fig-d"}
    assert "option_label" not in ref(out, "fig-b")
    assert "figure_binding_unresolved" in out["problems"]


def test_cross_question_figure_is_not_bound():
    bundle, content = sample()
    # 归属证据自相矛盾（内容块与封存角色都指向 q0002）：属于无效证据，
    # 按契约关闭整题补充通道，D 也不借机补绑。
    block_of(content, "f-b")["owner_key"] = "q0002"
    role_of(bundle, "f-b")["owner_key"] = "q0002"
    out = assemble(bundle, content)
    assert bound(out) == {"A": "fig-a", "C": "fig-c"}
    assert "fig-b" not in {row["figure_id"] for row in out["figure_refs"]}
    assert "figure_binding_unresolved" in out["problems"]


def test_two_valid_figures_for_one_label_stay_unresolved():
    bundle, content = sample()
    # 第二张图同样紧贴 B 标签：不得按距离/顺序挑一张绑上。
    add_figure(bundle, content, block_id="f-b2", figure_id="fig-b2", part_id="src-fb",
               part_role="figure", rect=[540.4, 220.0, 700.0, 238.0], after="f-b")
    out = assemble(bundle, content)
    assert bound(out) == {"A": "fig-a", "C": "fig-c", "D": "fig-d"}
    assert "option_label" not in ref(out, "fig-b")
    assert "option_label" not in ref(out, "fig-b2")
    assert "figure_binding_unresolved" in out["problems"]


def test_one_figure_adjacent_to_two_labels_is_not_bound():
    bundle, content = sample()
    # D 标签也挪到 B 图旁边：同一张图同时对着 B、D 两个标签。
    block_of(content, "b-d")["spans"][0]["rect"] = [532.0, 232.0, 552.0, 247.0]
    out = assemble(bundle, content)
    assert "B" not in bound(out) and "D" not in bound(out)
    assert bound(out).get("A") == "fig-a"
    assert "option_label" not in ref(out, "fig-b")
    assert "figure_binding_unresolved" in out["problems"]


@pytest.mark.parametrize("rival", ["unverifiable_figure", "invalid_rect_label"])
def test_invalid_rival_evidence_still_blocks_the_binding(rival):
    """坏证据的竞争者不能被过滤掉，从而把原本一对多伪装成唯一。"""
    bundle, content = sample()
    if rival == "unverifiable_figure":
        # 第二张图紧贴 B 标签，但资产缺少受控路径与校验摘要。
        add_figure(bundle, content, block_id="f-b2", figure_id="fig-b2", part_id="src-fb",
                   part_role="figure", rect=[540.4, 220.0, 700.0, 238.0], after="f-b", valid=False)
    else:
        # 第二个竞争标签紧贴 B 图，但标签 rect 零高（坏坐标）。
        add_label(content, bundle, block_id="b-e", markdown="E.", part_id="src-cont",
                  part_role="continuation", rect=[532.0, 228.0, 552.0, 228.0], after="b-d")
    out = assemble(bundle, content)
    # 坏证据的竞争者不能被过滤掉制造假唯一：整题关闭补充通道，只留旧的 A/C。
    assert bound(out) == {"A": "fig-a", "C": "fig-c"}
    assert "option_label" not in ref(out, "fig-b")
    assert "figure_binding_unresolved" in out["problems"]


def test_unverified_source_block_is_not_bound():
    bundle, content = sample()
    # 资产指向的源块在提取内容与封存角色里都不存在：不能凭资产自带 rect 绑定。
    content["blocks"] = [row for row in content["blocks"] if row["block_id"] != "f-b"]
    bundle["block_roles"] = [row for row in bundle["block_roles"] if row["block_id"] != "f-b"]
    content["figure_sources"] = [row for row in content["figure_sources"] if row["block_id"] != "f-b"]
    out = assemble(bundle, content)
    assert bound(out) == {"A": "fig-a", "C": "fig-c"}
    assert "figure_binding_unresolved" in out["problems"]
    assert out["assembly"]["unassigned_figures"] == [
        {"figure_id": "fig-b", "source_part_id": "src-fb", "reason": "source_block_unverified"}]


def test_selection_rect_exclusion_blocks_the_new_channel():
    bundle, content = sample()
    role_of(bundle, "f-b")["selection_rect"] = [500.0, 200.0, 560.0, 300.0]
    out = assemble(bundle, content)
    assert bound(out) == {"A": "fig-a", "C": "fig-c"}
    assert out["assembly"]["unassigned_figures"] == [
        {"figure_id": "fig-b", "source_part_id": "src-fb", "reason": "outside_effective_selection"}]
    assert "figure_binding_unresolved" in out["problems"]


def test_owner_conflict_issue_blocks_the_new_channel():
    bundle, content = sample()
    content["issues"].append({"code": "REUSE_OWNER_CONFLICT", "message": "来源归属冲突",
                              "part_id": "src-fb", "block_id": "f-b", "recrop": True})
    out = assemble(bundle, content)
    assert bound(out) == {"A": "fig-a", "C": "fig-c"}
    assert "fig-b" not in {row["figure_id"] for row in out["figure_refs"]}
    reasons = [row.get("reason") for row in out["assembly"]["unassigned_figures"]]
    assert "source_owner_conflict" in reasons
    assert "figure_binding_unresolved" in out["problems"]


def test_shared_material_without_verified_reference_is_not_bound():
    bundle, content = sample()
    part_of(bundle, "src-fb")["role"] = "shared"
    block_of(content, "f-b")["owner_type"] = "shared_material"
    block_of(content, "f-b")["owner_key"] = "mat-1"
    role_of(bundle, "f-b").update(owner_type="shared_material", owner_key="mat-1")
    out = assemble(bundle, content)
    assert bound(out) == {"A": "fig-a", "C": "fig-c"}
    reasons = [row.get("reason") for row in out["assembly"]["unassigned_figures"]]
    assert "outside_effective_selection" in reasons
    assert "figure_binding_unresolved" in out["problems"]


@pytest.mark.parametrize("target", ["label", "figure"])
def test_invalid_rect_is_never_bound(target):
    bundle, content = sample()
    if target == "label":
        block_of(content, "b-b")["spans"][0]["rect"] = [506.73, 240.0, 528.62, 240.0]  # 零高标签
    else:
        inverted = [730.64, 349.88, 540.4, 225.81]  # 倒置图框
        block_of(content, "f-b")["spans"][0]["rect"] = list(inverted)
        asset_of(bundle, "fig-b")["rect"] = list(inverted)
    out = assemble(bundle, content)
    assert "B" not in bound(out)
    assert "option_label" not in ref(out, "fig-b")
    assert bound(out) == {"A": "fig-a", "C": "fig-c"}
    assert "figure_binding_unresolved" in out["problems"]


@pytest.mark.parametrize("edition,visible", [("annotated", True), ("student", False)])
def test_answer_part_figure_is_never_an_option_image(edition, visible):
    bundle, content = sample()
    # D 图声明在解答裁片：几何再贴近也不能作为选项图，学生版整体不出现。
    block_of(content, "f-d")["part_id"] = "src-sol"
    block_of(content, "f-d")["part_role"] = "solution"
    role_of(bundle, "f-d")["part_id"] = "src-sol"
    asset_of(bundle, "fig-d")["source_part_id"] = "src-sol"
    part_of(bundle, "src-sol")["block_ids"].append("f-d")
    part_of(bundle, "src-fd")["block_ids"].remove("f-d")
    next(row for row in content["figure_sources"] if row["figure_id"] == "fig-d")["part_id"] = "src-sol"
    out = assemble(bundle, content, edition=edition)
    assert "D" not in bound(out)
    assert ("fig-d" in {row["figure_id"] for row in out["figure_refs"]}) is visible
    if visible:
        assert ref(out, "fig-d")["role"] == "solution"
    else:
        assert all(row["role"] != "solution" for row in out["figure_refs"])
    assert "figure_binding_unresolved" in out["problems"]


def test_aliased_assets_are_deduplicated_without_duplicate_labels():
    bundle, content = sample()
    alias = make_asset("fig-a-alias", "src-q", "f-a", RECTS["fig-a"])
    bundle["figure_assets"].append(alias)
    content["figure_sources"].append({"part_id": "src-q", "block_id": "f-a",
                                      "figure_id": "fig-a-alias", "source_atom": atom("f-a:0")})
    out = assemble(bundle, content)
    assert sorted(bound(out)) == list("ABCD")
    assert bound(out)["A"] in {"fig-a", "fig-a-alias"}
    assert len([row for row in out["figure_refs"] if row["figure_id"].startswith("fig-a")]) == 1
    dedup = out["assembly"]["deduplicated_figures"]
    assert len(dedup) == 1
    assert {dedup[0]["figure_id"], dedup[0]["kept_figure_id"]} == {"fig-a", "fig-a-alias"}
    # 别名不得再占用另一个标签。
    assert len(bound(out)) == 4
    assert out["problems"] == []


# ---------------------------------------------------------------------------
# 真实只读候选离线重放（夹具由主代理采集，不提交私有原文）
# ---------------------------------------------------------------------------

FIXTURE = os.environ.get("MATHAGENT_OPTION_FIXTURE")


@pytest.mark.skipif(not FIXTURE or not os.path.exists(FIXTURE),
                    reason="需要 MATHAGENT_OPTION_FIXTURE 指向真实候选离线夹具")
def test_real_candidate_replays_four_bindings_without_changing_existing_ones():
    with open(FIXTURE, encoding="utf-8") as handle:
        data = json.load(handle)
    out = assemble_fields(data["bundle"], data["content"], source_edition=data["source_edition"])
    expected = {
        "A": "fbd4a693163e20836",
        "B": "f6cf784980870893d",
        "C": "fe1f55c61d53bd3f1",
        "D": "f9a190a8bbb91a209",
    }
    assert bound(out) == expected
    assert out["options"] == [{"label": label, "text": ""} for label in "ABCD"]
    assert out["problems"] == []
    assert out["assembly"]["unassigned_figures"] == []
    # 原 asset 路径与来源裁片保持不变。
    assert {row["figure_id"]: row["source_part_id"] for row in out["figure_refs"]} == {
        "fbd4a693163e20836": "pa07dd81101f3f3a3",
        "f6cf784980870893d": "pb37b0f2e00091321",
        "fe1f55c61d53bd3f1": "pea8f02b7f8f2df12",
        "f9a190a8bbb91a209": "pd24c9c9a8c9786d2",
    }
    result, figures, blocked = publish_gate(out, data["bundle"], edition=data["source_edition"])
    assert result["problems"] == []
    assert blocked is None
    assert sorted(figure["option_label"] for figure in figures) == list("ABCD")
    assert result["stem_markdown"].startswith("1. 函数")
    assert result["answer"] == "A"
    assert "单调递减" in result["solution"]
    assert "知识点" in result["notes_text"]
