"""整卷合并、同题原图核对、候选组装与封存回放；纯离线，不写库/不访问模型。"""
import base64
from copy import deepcopy
import json
from types import SimpleNamespace

import pymupdf
import pytest

from app.config import settings
from app.services.imports import mineru_reuse_labels
from app.services.imports.layout_config import mineru_layout_config, supported_mineru_layout_config
from app.services.imports.layout_graphic_semantics import GRAPHIC_SEMANTICS_VERSION
from app.services.imports.layout_labels_v6 import validate_block_labels_v6
from app.services.imports.layout_text_semantics import (
    LABEL_CONTRACT_SOURCE_COMPLETE as CURRENT, LABEL_CONTRACT_SOURCE_COMPLETE_V2 as V2,
    LABEL_SCHEMA_VERSION_V6 as V6,
)
from app.services.imports.layout_windowing import merge_window_payloads_v6, validate_window_payload_v6
from app.services.imports.mineru_reuse import structure
from app.services.imports.mineru_reuse_content import extract_content
from app.services.imports.mineru_reuse_labels import question_block_roles
from app.services.imports.reprint_review import REVIEW_PROMPT, apply_decisions
from app.services.imports.reuse_versions import BLOCK_FIELDS_VERSION, REUSE_POLICY
from app.services.imports.stages import extract, layout
from app.utils.errors import BusinessError
from tests.test_block_role_solution_figures import make_asset, part
from tests.test_label_contract_correction_flow import install_harness, make_attempt
from tests.test_layout_windowing import _block

STEM = "求 $x$ 的值。"
EXTRA = "且整数为正。"


def wire(*, reprint_stem=STEM):
    leaves, windows = [], []
    for page in (1, 2):
        prefix = f"p{page}"
        stem, options, graphic = prefix + "s", prefix + "o", prefix + "g"
        first = page == 1
        start = "1. " + STEM if first else reprint_stem + EXTRA
        segments = [{"field": "stem", "source_text": "1. " + STEM}] if first else [
            {"field": "stem", "source_text": reprint_stem}, {"field": "stem", "source_text": EXTRA},
        ]
        for i, (bid, text, kind) in enumerate(((stem, start, "text"), (options, "A.0 B.1", "text"), (graphic, "", "figure"))):
            block = _block(page, i, text, kind=kind)
            block.update(id=bid, rect=[50, 60 + 200 * i, 700, 205 + 200 * i])
            leaves.append(block)
        q = {
            "question_key": "q1", "question_no": "1", "section_key": None, "shared_material_keys": [],
            "blocks": {"question_start" if first else "question_body": [stem], "option": [options], "figure": [graphic]},
            "graphic_bindings": [{"block_id": graphic, "field": "stem"}],
            "text_bindings": [
                {"block_id": stem, "segments": segments},
                {"block_id": options, "segments": [
                    {"field": "option", "source_text": f"{label}.{i}", "source_prefix": label + ".", "option_label": label}
                    for i, label in enumerate("AB")
                ]},
            ],
        }
        if not first:
            q["reprint_block_ids"] = [stem, options, graphic]
        windows.append({"schema_version": V6, "questions": [q], "shared_materials": [], "excluded": [], "unresolved": []})
    return leaves, windows


def decisions():
    rows = [
        {"block_id": "p2" + suffix, "segment_index": i, "status": "duplicate", "has_additions": False,
         "kept_block_id": "p1" + suffix, "kept_segment_index": i, "reason": "核对原文与原图，无新增"}
        for suffix, i in (("s", 0), ("o", 0), ("o", 1), ("g", None))
    ]
    rows.append({"block_id": "p2s", "segment_index": 1, "status": "distinct", "has_additions": True, "reason": "补充条件"})
    return {"decisions": rows}


def labels_and_payload(*, reprint_stem=STEM):
    leaves, windows = wire(reprint_stem=reprint_stem)
    payload = merge_window_payloads_v6(windows)
    labels, _, _, error = validate_block_labels_v6(payload, leaves, label_contract_version=CURRENT)
    assert error is None
    return labels, payload


def candidate(labels, *, change_original=False, reprint_stem=STEM):
    leaves, _ = wire(reprint_stem=reprint_stem)
    parts, assets = [], []
    for b in leaves:
        bid, page, rect = b["id"], b["page_no"], b["rect"]
        graphic = b["kind"] == "figure"
        parts.append(part(bid, "figure" if graphic else "question", rect, [bid], page_no=page))
        if graphic:
            fid = f"f{page}"
            assets.append(make_asset(fid, bid, bid, rect, page_no=page))

    q = {"question_key": "q1", "parts": deepcopy(parts)}
    overrides = [{"block_id": "p1s", "rect": leaves[0]["rect"]}] if change_original else []
    rows = question_block_roles(q, parts, labels, {"block_overrides": overrides})
    bundle = {
        "question_key": "q1", "question_no": "1", "parts": parts, "block_roles": rows, "bundle_hash": "c" * 64,
        "block_role_version": BLOCK_FIELDS_VERSION, "graphic_semantics_version": GRAPHIC_SEMANTICS_VERSION,
        "figure_assets": assets,
    }
    for block in leaves:
        text = block["text"]
        spans = [{"type": "text", "content": text}]
        if block["kind"] == "figure":
            spans = [{"type": "image", "image_path": "source.png"}]
        elif "$x$" in text:
            before, after = text.split("$x$")
            spans = [{"type": "text", "content": before}, {"type": "inline_equation", "content": "x"},
                     {"type": "text", "content": after}]
        locator = f"pdf_info[{block['page_no'] - 1}].para_blocks[{block['reading_order']}].lines[0]"
        block["content_spans"] = [
            {**span, "rect": block["rect"], "source_locator": f"{locator}.spans[{index}]"}
            for index, span in enumerate(spans)
        ]
    content = extract_content(bundle, {"by_id": {b["id"]: b for b in leaves}}, block_roles=rows)
    assert not content["issues"]
    job = SimpleNamespace(id="offline", stage_inputs={
        "layout_config": mineru_layout_config(), "pipeline_version": "mineru-region-v1",
        "reuse_policy": REUSE_POLICY, "reuse_extraction_version": BLOCK_FIELDS_VERSION,
    })
    result = structure(None, job, bundle, content, 1)
    evidence = extract._split_evidence(job, extract._state_result(result), result["figure_refs"], candidate_id="test")
    return result, evidence


def test_windowed_real_crops_review_and_replay_into_candidate(monkeypatch):
    leaves, windows = wire()
    attempt = make_attempt()
    records = install_harness(monkeypatch, layout._DEFAULT_REQUEST_LABELS, input_blocks=leaves)
    monkeypatch.setattr(settings, "LLM_LAYOUT_WINDOW_TRIGGER_PAGES", 2)
    monkeypatch.setattr(settings, "LLM_LAYOUT_WINDOW_MAX_PAGES", 1)
    monkeypatch.setattr(settings, "LLM_LAYOUT_WINDOW_ENABLED", True)
    sent = []

    async def review(model, instruction, content, **kw):
        if instruction != REVIEW_PROMPT:
            assert "reprint_block_ids" in instruction
            assert "每道自动题恰好一个 question_start" not in instruction
            assert "prior_questions 已有的题目在本窗必须为零个" in instruction
            assert "本窗新出现的题目" in instruction and "恰好包含 1 个 question_start" in instruction
            assert "不得把选项并入 stem" in instruction
            sent.append(instruction)
            return deepcopy(windows[len(sent) - 1])
        assert len(sent) == 2 and model.images and kw["reject_duplicate_keys"] and kw["label_call"]
        items = json.loads(content[0]["text"])["items"]
        assert {i["page"] for i in items} == {1, 2}
        assert [c["text"] for c in content[1:] if c["type"] == "text"] == ["block_id=p1g", "block_id=p2g"]
        pictures = [base64.b64decode(c["image_url"]["url"].split(",")[1]) for c in content if c["type"] == "image_url"]
        assert len(pictures) == 2 and all(image.startswith(b"\x89PNG") for image in pictures)
        assert pictures[0] != pictures[1]  # 两张独立从合成 PDF 渲染的源图，不复用旧缩略图。
        return decisions()

    monkeypatch.setattr(layout, "_chat", review)
    with pymupdf.open() as pdf:
        for position in (120, 140):
            page = pdf.new_page(width=300, height=300)
            page.draw_circle((position, 160), 12)
        manifest = layout._locate_mineru(None, attempt, pdf.tobytes())
    assert attempt["external_calls"] == 3 and attempt["layout_stats"]["window_count"] == 2
    assert records[-1]["code"] == "REPRINT_REVIEW_COMPLETED"
    assert records[-1]["observation"]["reference_images"] == 2
    assert attempt["layout_stats"]["reprint_review"]["duplicate"] == 4
    raw = attempt["raw_labels"]
    assert raw["questions"][0]["reprint_block_ids"] == ["p2s", "p2o", "p2g"]
    assert raw["questions"][0]["text_bindings"][2]["segments"][1]["source_text"] == EXTRA

    regions = {"manifest_artifact_id": "manifest", "source_sha256": "sha", "page_count": 2, "revision": 1}
    saved = {"manifest": manifest}

    def store(db, job, payload, source_sha, *, artifact_type, **kw):
        saved[artifact_type] = deepcopy(payload)
        return SimpleNamespace(id=artifact_type)

    def read(db, job, pointer, **kwargs):
        artifact = SimpleNamespace(artifact_metadata={"source_sha256": "sha", "revision": 1})
        return artifact, None, json.dumps(saved[pointer]).encode()

    job = SimpleNamespace(stage_inputs=attempt["stage_inputs"])
    monkeypatch.setattr(layout, "_store_payload", store)
    layout._attach_mineru_evidence(None, job, attempt, manifest, "sha", regions)
    monkeypatch.setattr(mineru_reuse_labels, "read_verified_artifact", read)
    replay = mineru_reuse_labels.read_label_context(None, job, regions)
    result, evidence = candidate(replay["labels"])
    assert result["stem_markdown"] == "1. " + STEM + "\n" + EXTRA
    assert result["formulas"] == ["x"] and result["source_refs"]["formulas"] == ["p1s"]
    assert result["options"] == [{"label": "A", "text": "0"}, {"label": "B", "text": "1"}]
    assert {ref["figure_id"] for ref in evidence["figure_refs"]} == {"f1", "f2"}
    graph, = [r for r in evidence["reprint_review"] if r["kind"] == "figure"]
    assert (graph["figure_id"], graph["kept_figure_id"], graph["status"]) == ("f2", "f1", "duplicate")
    assert (graph["source_part_id"], graph["kept_source_part_id"]) == ("p2g", "p1g")
    assert not evidence["problems"]
    saved["question_block_labels"]["labels"]["p2s"]["reprint_review"][0]["kept_block_id"] = "p1o"
    with pytest.raises(BusinessError):
        mineru_reuse_labels.read_label_context(None, job, regions)


def test_suspect_is_not_permission_to_drop_and_frozen_contract_is_isolated():
    labels, payload = labels_and_payload()
    result, evidence = candidate(labels)
    assert result["stem_markdown"].count(STEM) == 2 and result["formulas"] == ["x", "x"]
    assert "reprint_unresolved" in evidence["problems"]
    leaves, windows = wire()
    assert validate_block_labels_v6(payload, leaves, label_contract_version=V2)[0] is None
    assert supported_mineru_layout_config({**mineru_layout_config(), "label_contract_version": V2})
    assert "reprint_block_ids" not in layout._label_instruction(V6, V2)
    assert layout._window_instruction(V2) == (
        layout.WINDOWED_V6_SOURCE_COMPLETE_INSTRUCTION + layout.notes_binding_instruction(V2)
    )
    windows[1]["questions"][0]["reprint_block_ids"] = ["p1s"]
    ok, _, _ = validate_window_payload_v6(windows[1], leaves[3:], prior_question_keys={"q1"},
                                         prior_material_keys=set(), is_final_window=True, label_contract_version=CURRENT)
    assert not ok


@pytest.mark.parametrize("case", ["option", "formula", "manual", "addition", "missing", "cycle"])
def test_conflict_or_new_information_is_never_dropped(case):
    labels, payload = labels_and_payload()
    response = decisions()
    rows = response["decisions"]
    if case == "option":
        rows[1]["kept_segment_index"] = 1
    if case == "formula":
        rows[-1].update(status="duplicate", kept_block_id="p1s", kept_segment_index=0, has_additions=False)
    if case == "addition":
        rows[3].update(status="distinct", kept_block_id=None, has_additions=True, reason="多一条辅助线")
        labels["p2g"]["graphic_field"] = "solution"
    if case == "missing":
        rows.pop()
    if case == "cycle":
        rows[3]["kept_block_id"] = "p2g"
    if case in {"missing", "cycle"}:
        with pytest.raises(ValueError):
            apply_decisions(labels, payload["questions"], response)
    else:
        apply_decisions(labels, payload["questions"], response)
    result, evidence = candidate(labels, change_original=case == "manual")
    assert EXTRA in result["stem_markdown"]
    assert [r["figure_id"] for r in result["figure_refs"]] == ["f1", "f2"]
    if case == "addition":
        assert result["figure_refs"][1]["role"] == "solution"
        assert evidence["reprint_review"][-1]["status"] == "distinct"
    else:
        assert "reprint_unresolved" in result["problems"]
    if case in {"manual", "missing", "cycle"}:
        assert result["stem_markdown"].count(STEM) == 2 and result["formulas"] == ["x", "x"]
    if case == "option":
        assert result["options"][0]["text"] == "0\n0"


@pytest.mark.parametrize("route", ["text_only", "unavailable", "no_budget", "unmarked", "bad_response"])
def test_only_marked_questions_are_sent_within_existing_budget(monkeypatch, route):
    leaves, windows = wire()
    if route in {"text_only", "bad_response"}:
        leaves = [b for b in leaves if b["kind"] == "text"]
        for window in windows:
            q = window["questions"][0]
            q["blocks"].pop("figure")
            q["graphic_bindings"] = []
            if "reprint_block_ids" in q:
                q["reprint_block_ids"].remove("p2g")
    if route == "unmarked":
        windows[1]["questions"][0].pop("reprint_block_ids")
    payload = merge_window_payloads_v6(windows)
    unrelated = _block(2, 5, "2. 另一道题，无需额外提供。")
    unrelated.update(id="other", rect=[60, 750, 800, 870])
    leaves.append(unrelated)
    payload["questions"].append({
        "question_key": "other", "question_no": "2", "section_key": None, "shared_material_keys": [],
        "blocks": {"question_start": ["other"]}, "text_bindings": [{"block_id": "other", "field": "stem"}],
        "graphic_bindings": [],
    })

    async def locate(*args, **kw):
        return deepcopy(payload)

    async def compare(model, instruction, content, **kw):
        assert route in {"text_only", "bad_response"}
        assert instruction == REVIEW_PROMPT and not model.images
        assert {row["question_key"] for row in json.loads(content)["items"]} == {"q1"}
        if route == "bad_response":
            return {"decisions": [], "debug": "供应商原始报错不得进入审计"}
        return {"decisions": [d for d in decisions()["decisions"] if d["block_id"] != "p2g"]}

    attempt = make_attempt()
    if route == "no_budget":
        attempt["external_calls"] = 2
    records = install_harness(monkeypatch, locate, input_blocks=leaves)
    monkeypatch.setattr(layout, "frozen_binding_images_ok", lambda *_: (False, "禁用图像"))
    monkeypatch.setattr(layout, "_chat", compare)
    layout._locate_mineru(None, attempt, b"no-image-rendering")
    assert attempt["external_calls"] == {"text_only": 2, "bad_response": 2, "no_budget": 3}.get(route, 1)
    if route == "unmarked":
        assert "reprint_review" not in attempt["layout_stats"]
    elif route == "text_only":
        assert attempt["layout_stats"]["reprint_review"]["duplicate"] == 3
    else:
        assert attempt["layout_stats"]["reprint_review"]["uncertain"] >= 4
        assert "供应商原始报错" not in repr(records)


def test_reprint_layout_change_keeps_original_formula_and_extra_condition():
    reprint = "求  $x$  的值."
    labels, payload = labels_and_payload(reprint_stem=reprint)
    apply_decisions(labels, payload["questions"], decisions())
    result, evidence = candidate(labels, reprint_stem=reprint)
    assert result["stem_markdown"] == "1. " + STEM + "\n" + EXTRA
    assert result["formulas"] == ["x"] and result["source_refs"]["formulas"] == ["p1s"]
    assert "reprint_unresolved" not in evidence["problems"]


@pytest.mark.parametrize(("original", "reprint"), [
    (r"数列 $\{a_{n}\}$。", r"数列 $\left\{a_{n}\right\}$."),
    (r"$a_{n} = 2n - 1(n \in \mathbf{N}^{*})$", r"$a_{n}=2n-1\left(n\in\mathbf{N}^{*}\right)$"),
    (r"函数 $y=\sqrt{\log_{2}(x-2)}$", r"函数 $y = \sqrt{\log_{2}(x - 2)}$"),
    ("焦点在 x 轴上，求 m", "焦点在 $x$ 轴上, 求 $m$"),
    ("$f(x) = x^{2} + e^{x} + e^{-x}$", "$f(x) = x^2 + e^x + e^{-x}$"),
    ("平行的（）", "平行的 ( )"),
    ("三点共线.若存在", "三点共线。若存在"),
    ("$A_{1}B$ 与 $AC$", "$A_{1} B$ 与 $A C$"),
    ("已知 $m \\perp n$。\n(1) 求角 A 的大小;", "已知 $m \\perp n$\n(1) 求角 A 的大小;"),
    (r"已知 $m \perp n$。", r"已知 $m \perp n$"),
    (r"已知 $m \perp n$", r"已知 $m \perp n$."),
    (r"$P(x_{0}, y_{0})$", r"$P\left(x_0,y_0\right)$"),
])
def test_model_confirmed_reprint_can_differ_in_typesetting(original, reprint):
    labels, payload = labels_and_payload()
    labels["p1s"]["text_segments"][0]["source_text"] = "1. " + original
    labels["p2s"]["text_segments"][0]["source_text"] = reprint
    apply_decisions(labels, payload["questions"], decisions())
    assert labels["p2s"]["reprint_review"][0]["status"] == "duplicate"


@pytest.mark.parametrize(("original", "reprint"), [
    ("数列为 1 2", "数列为 12"),
    ("观测值 3.14", "观测值 3 .14"),
    ("取值为 3.", "取值为 3"),
    ("取值为 $3.14$", "取值为 $314$"),
    ("三点共线.若存在 $x=3.14$", "三点共线。若存在 $x=3。14$"),
    ("$a<b$！", "$a<b!$"),
    (r"$A\quad B$", "$AB$"),
    (r"$\text{I AM}$", r"$\text{IAM}$"),
    (r"$n \in \mathbf{N}^{*}$", r"$n\in\mathbf{N}$"),
    (r"$\left(x\right)$", r"$\left(x)$"),
    (r"$\sqrt 2$", r"$\sqrt\,2$"),
    ("$x>0$", "$x<0$"),
    ("$x-2$", "$x+2$"),
    ("$x^{12}$", "$x^12$"),
    ("$x^{2+1}$", "$x^2+1$"),
    (r"$\sqrt{x+1}$", r"$\sqrt{x}+1$"),
    (r"$\cos A$", r"$\cosA$"),
    ("$AB=2$", "$AB=2$，且为直角三角形"),
    ("（1）求值", "（2）求值"),
])
def test_model_cannot_drop_changed_math_or_conditions(original, reprint):
    labels, payload = labels_and_payload()
    labels["p1s"]["text_segments"][0]["source_text"] = "1. " + original
    labels["p2s"]["text_segments"][0]["source_text"] = reprint
    apply_decisions(labels, payload["questions"], decisions())
    assert labels["p2s"]["reprint_review"][0]["status"] == "uncertain"


@pytest.mark.parametrize("case", ["missing_copy_prefix", "missing_original_prefix", "changed_number", "other_label"])
def test_reprint_missing_option_prefix_requires_verified_matching_original(case):
    labels, payload = labels_and_payload()
    original = labels["p1o"]["text_segments"][0]
    copy = labels["p2o"]["text_segments"][0]
    original["source_text"] = copy["source_text"] = "A. 0个 "
    if case == "missing_original_prefix":
        original.pop("source_prefix")
    else:
        copy.pop("source_prefix")
    if case == "changed_number":
        copy["source_text"] = "A. 1个 "
    if case == "other_label":
        copy["option_label"] = "B"
    apply_decisions(labels, payload["questions"], decisions())
    assert labels["p2o"]["reprint_review"][0]["status"] == (
        "duplicate" if case == "missing_copy_prefix" else "uncertain"
    )


def test_reprint_options_preserve_interval_endpoint_changes():
    labels, payload = labels_and_payload()
    for item in labels["p1o"]["text_segments"]:
        item["source_text"] = item["source_prefix"] + "$(-1,1)$"
    for item, body in zip(labels["p2o"]["text_segments"], ("$(-1, 1)$", "$(-1, 1]$"), strict=True):
        item["source_text"] = item["source_prefix"] + body
    apply_decisions(labels, payload["questions"], decisions())
    assert [item["status"] for item in labels["p2o"]["reprint_review"]] == ["duplicate", "uncertain"]


def test_no_cross_question_pair_even_for_identical_text_and_aliases():
    labels, payload = labels_and_payload()
    labels["p1s"]["owner_key"] = "unrelated"
    labels["p1g"]["owner_key"] = "unrelated"
    apply_decisions(labels, payload["questions"], decisions())
    assert labels["p2s"]["reprint_review"][0]["status"] == "uncertain"
    assert labels["p2g"]["reprint_review"][0]["status"] == "uncertain"


def test_a_split_formula_never_loses_a_partial_expression():
    labels, payload = labels_and_payload()
    for bid, prefix in (("p1s", "1. "), ("p2s", "")):
        labels[bid]["text_segments"] = [
            {"field": "stem", "source_text": prefix + "求 $x"},
            {"field": "stem", "source_text": "$ 的值。" + (EXTRA if bid == "p2s" else "")},
        ]
    apply_decisions(labels, payload["questions"], decisions())
    result, evidence = candidate(labels)
    assert result["formulas"] == ["x", "x"]
    assert "reprint_unresolved" in evidence["problems"]


def _multi_question_fixture(*, second_has_image):
    """两道题的原题、复印内容均分居两个窗口；可让第二题只有文字。"""
    leaves, windows = [], []
    with pymupdf.open() as pdf:
        for page in (1, 2):
            sheet = pdf.new_page(width=300, height=300)
            window = {"schema_version": V6, "questions": [], "shared_materials": [], "excluded": [], "unresolved": []}
            for n in (1, 2):
                prefix = f"p{page}q{n}"
                base = 50 + (n - 1) * 450
                text = f"{n}. 设正整数，求值。" if page == 1 else "设正整数，求值。"
                stem = _block(page, n * 2, text)
                stem.update(id=prefix + "s", rect=[80, base, 800, base + 100])
                leaves.append(stem)
                question = {
                    "question_key": f"q{n}", "question_no": str(n), "section_key": None, "shared_material_keys": [],
                    "blocks": {"question_start" if page == 1 else "question_body": [stem["id"]]},
                    "text_bindings": [{"block_id": stem["id"], "field": "stem"}], "graphic_bindings": [],
                }
                if n == 1 or second_has_image:
                    image = _block(page, n * 2 + 1, "", kind="figure")
                    image.update(id=prefix + "g", rect=[80, base + 140, 800, base + 350])
                    sheet.draw_circle((60 + 15 * page, (base + 245) * 0.3), 12)
                    leaves.append(image)
                    question["blocks"]["figure"] = [image["id"]]
                    question["graphic_bindings"].append({"block_id": image["id"], "field": "stem"})
                if page == 2:
                    question["reprint_block_ids"] = [bid for ids in question["blocks"].values() for bid in ids]
                window["questions"].append(question)
            windows.append(window)
        return leaves, windows, pdf.tobytes()


@pytest.mark.parametrize("case", [
    "single", "omitted", "invalid_row", "char_split", "byte_split", "token_split", "transport_failure", "budget",
    "char_overflow", "byte_overflow", "image_token_overflow", "images_disabled",
])
def test_multimodal_review_is_atomic_per_question_and_bounded(monkeypatch, case):
    from app.services.imports.reprint_review import ReviewLimits, review_batches

    small_second = case.endswith("overflow") or case == "images_disabled"
    leaves, windows, pdf = _multi_question_fixture(second_has_image=not small_second)
    labels, _, _, error = validate_block_labels_v6(
        merge_window_payloads_v6(windows), leaves, label_contract_version=CURRENT,
    )
    assert not error
    threshold_input = [b for b in leaves if not small_second or "q1" in b["id"]]
    sample, = review_batches(labels, threshold_input, pdf, images_ok=True, limits=ReviewLimits(32000, 1 << 20), outcomes={})
    chars = sample.input_chars - 1 if case in {"char_split", "char_overflow", "budget", "transport_failure"} else 32000
    png_bytes = sum(len(image) for _, image in sample.images) - 1 if case.startswith("byte_") else 1 << 20
    input_tokens = sample.estimated_input_tokens - 1 if case in {"token_split", "image_token_overflow"} else 30000
    if case == "image_token_overflow":
        # 图片压缩后的字节数并不代表视觉上下文。只有加上图片估算才会越界。
        assert len(REVIEW_PROMPT.encode()) + len(sample.text.encode()) + 128 < input_tokens
    attempt = make_attempt()
    if case == "budget":
        attempt["external_calls"] = 3  # 两个窗口通过后只余一次。
    attempt["stage_inputs"]["layout_config"]["budgets"]["max_reference_bytes"] = png_bytes
    records = install_harness(monkeypatch, layout._DEFAULT_REQUEST_LABELS, input_blocks=leaves)
    monkeypatch.setattr(settings, "LLM_LAYOUT_WINDOW_TRIGGER_PAGES", 2)
    monkeypatch.setattr(settings, "LLM_LAYOUT_WINDOW_MAX_PAGES", 1)
    monkeypatch.setattr(settings, "LLM_LAYOUT_WINDOW_ENABLED", True)
    if case == "images_disabled":
        monkeypatch.setattr(layout, "frozen_binding_images_ok", lambda *_: (False, "无图像权限"))
    window_calls, reviews = [], []

    def model(db, snapshot, *, images, purpose):
        return SimpleNamespace(max_input_chars=chars if len(window_calls) == 2 else 32000,
                               images=images, context_window=input_tokens + 512, max_output_tokens=512)

    async def locate(model, window, pages, **kw):
        window_calls.append(window.index)
        return deepcopy(windows[window.index])

    async def compare(model, instruction, content, **kw):
        assert instruction == REVIEW_PROMPT
        items = json.loads(content[0]["text"] if isinstance(content, list) else content)["items"]
        owners = sorted({item["question_key"] for item in items})
        reviews.append(owners)
        assert len(window_calls) == 2
        expected = {b["id"] for b in leaves if b["id"][2:4] in owners}
        assert {i["block_id"] for i in items} == expected
        if isinstance(content, list):
            assert model.images
            ids = {c["text"].split("=")[1] for c in content[1:] if c["type"] == "text"}
            pictures = [base64.b64decode(c["image_url"]["url"].split(",")[1]) for c in content if c["type"] == "image_url"]
            assert ids == {bid for bid in expected if bid.endswith("g")}
            assert len(pictures) == len(ids) and sum(map(len, pictures)) <= png_bytes
        if case == "transport_failure" and owners == ["q1"]:
            raise TimeoutError("不可重试同一批")
        answers = []
        for item in items:
            bid = item["block_id"]
            if not item["suspect"] or (case == "omitted" and bid == "p2q1s"):
                continue
            answers.append({"block_id": bid, "segment_index": item["segment_index"], "status": "duplicate",
                            "kept_block_id": bid.replace("p2", "p1"), "kept_segment_index": item["segment_index"],
                            "has_additions": case == "invalid_row" and bid == "p2q1s", "reason": "已对照"})
        return {"decisions": answers}

    monkeypatch.setattr(layout, "load_frozen_model", model)
    monkeypatch.setattr(layout, "_request_window_labels", locate)
    monkeypatch.setattr(layout, "_chat", compare)
    layout._locate_mineru(None, attempt, pdf)
    assert window_calls == [0, 1]
    if small_second:
        assert reviews == [["q2"]]
    elif case in {"single", "omitted", "invalid_row"}:
        assert reviews == [["q1", "q2"]]
    elif case == "budget":
        assert reviews == [["q1"]] and attempt["external_calls"] == 6
    else:
        assert reviews == [["q1"], ["q2"]]
    stats = attempt["layout_stats"]["reprint_review"]
    assert stats["calls"] == len(reviews) and stats["questions"] == 2
    for record in records[-len(reviews):]:
        assert record["observation"]["estimated_input_tokens"] <= input_tokens
        assert record["observation"]["input_chars"] <= chars
    failed_first = small_second or case in {"omitted", "invalid_row", "transport_failure"}
    for row in attempt["verified_labels"].values():
        if "reprint_review" not in row:
            continue
        pending = failed_first if row["owner_key"] == "q1" else case == "budget"
        assert row["reprint_review"][0]["status"] == ("uncertain" if pending else "duplicate")


def test_reprint_review_splits_multi_question_batches_by_soft_batch_caps():
    from app.services.imports.reprint_review import ReviewLimits, review_batches

    leaves, windows, pdf = _multi_question_fixture(second_has_image=True)
    labels, _, _, error = validate_block_labels_v6(
        merge_window_payloads_v6(windows), leaves, label_contract_version=CURRENT,
    )
    assert not error
    limits = ReviewLimits(
        max_chars=100_000, max_bytes=1 << 20, input_tokens=100_000,
        max_batch_questions=1, max_batch_images=2, max_batch_tokens=50_000,
    )
    batches = list(review_batches(labels, leaves, pdf, images_ok=True, limits=limits, outcomes={}))
    assert [batch.owners for batch in batches] == [("q1",), ("q2",)]
    image_capped = ReviewLimits(
        max_chars=100_000, max_bytes=1 << 20, input_tokens=100_000,
        max_batch_questions=10, max_batch_images=2, max_batch_tokens=50_000,
    )
    batches_img = list(review_batches(labels, leaves, pdf, images_ok=True, limits=image_capped, outcomes={}))
    assert [batch.owners for batch in batches_img] == [("q1",), ("q2",)]
