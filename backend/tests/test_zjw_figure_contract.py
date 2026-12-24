"""编号单图输入与完整配图去向的反例。"""
import fitz
import pytest

from app.services.zjw.question_figures import FIGURE_CONTRACT, source_image_kind, validate_asset_decisions, vision_content
from app.services.imports.stages.prepare_pdf import ImportStageError
from app.services.zjw import question_llm as pipeline
from app.services.zjw.question_llm import normalize_png


def bundle():
    """构造带配图契约的来源包，含一个公式资源与一个正文资源。"""
    return {"figure_contract": FIGURE_CONTRACT, "figure_assets": [
        {"figure_id": "q0018-f0001", "kind": "formula_asset", "source_part_id": "stem"},
        {"figure_id": "q0018-f0010", "kind": "content_asset", "source_part_id": "stem"},
    ]}


def result():
    """构造识别结果样例，包含一条正文配图决策及其引用。"""
    return {"stem_markdown": "$P-ABCD$", "options": [], "asset_decisions": [{"figure_id": "q0018-f0010", "kind": "figure"}],
            "figure_refs": [{"figure_id": "q0018-f0010", "source_part_id": "stem", "role": "stem"}]}


def test_complete_geometry_is_accepted():
    """验证配图决策与引用完整一致时校验通过并原样返回决策列表。"""
    assert validate_asset_decisions(bundle(), result()) == result()["asset_decisions"]


@pytest.mark.parametrize("change", ["missing_decision", "missing_figure", "formula_replaces_figure", "wrong_id", "cross_question", "duplicate", "wrong_part", "wrong_role", "formula_without_text", "formula_in_refs"])
def test_invalid_asset_mapping_is_rejected(change):
    """验证决策缺失、编号错配、重复、空公式转写或公式图误入配图引用一律拒绝。"""
    raw = result()
    if change == "missing_decision":
        raw["asset_decisions"] = []
    if change == "missing_figure":
        raw["figure_refs"] = []
    if change == "formula_replaces_figure":
        raw["figure_refs"][0]["figure_id"] = "q0018-f0001"
    if change == "wrong_id":
        raw["figure_refs"][0]["figure_id"] = "missing"
    if change == "cross_question":
        raw["figure_refs"][0]["figure_id"] = "q0017-f0010"
    if change == "duplicate":
        raw["figure_refs"] *= 2
    if change == "wrong_part":
        raw["figure_refs"][0]["source_part_id"] = "answer"
    if change == "wrong_role":
        raw["figure_refs"][0]["role"] = "solution"
    if change == "formula_without_text":
        raw["figure_refs"] = []
        raw["asset_decisions"][0].update(kind="formula", transcription="   ")
    if change == "formula_in_refs":
        raw["asset_decisions"][0].update(kind="formula", transcription="\\alpha")
    with pytest.raises(ImportStageError):
        validate_asset_decisions(bundle(), raw)


def test_uncertain_blocks_publication_without_retry_loop():
    """验证配图去向不确定时报不可重试的发布阻断错误，不进入重试循环。"""
    raw = result()
    raw["asset_decisions"][0]["kind"] = "uncertain"
    with pytest.raises(ImportStageError) as exc:
        validate_asset_decisions(bundle(), raw)
    assert exc.value.code == "ZJW_FIGURE_UNCERTAIN" and not exc.value.retryable


def _two_content_asset_bundle():
    value = bundle()
    value["figure_assets"].append({"figure_id": "q0018-f0011", "kind": "content_asset", "source_part_id": "stem"})
    return value


@pytest.mark.parametrize("second", [
    {"figure_id": "q0018-f0011", "kind": "diagram"},
    {"figure_id": "q0018-f0011", "kind": "formula", "transcription": "   "},
])
def test_uncertain_first_asset_does_not_short_circuit_later_structure_errors(second):
    """首张 uncertain 不得掩盖后续非法 kind 或空公式转写，结构错误应报可重试的提取错误。"""
    raw = result()
    raw["asset_decisions"] = [{"figure_id": "q0018-f0010", "kind": "uncertain"}, second]
    raw["figure_refs"] = []
    with pytest.raises(ImportStageError) as exc:
        validate_asset_decisions(_two_content_asset_bundle(), raw)
    assert exc.value.code == "QUESTION_EXTRACT_INVALID" and exc.value.retryable



def test_content_asset_claimed_as_formula_requires_downstream_confirmation():
    """正文资源判为 formula 时须附带非空转写并移出 figure_refs，同时上游必须加未确认门禁不得静默放行。"""
    raw = result()
    raw["figure_refs"] = []
    raw["asset_decisions"][0].update(kind="formula", transcription="\\alpha")
    decisions = validate_asset_decisions(bundle(), raw)
    assert decisions[0]["kind"] == "formula" and decisions[0]["transcription"] == "\\alpha"

    full_bundle = {
        **bundle(),
        "question_key": "q0018",
        "question_no": "18",
        "bundle_hash": "a" * 64,
        "answer_state": "not_selected",
        "solution_state": "not_selected",
        "parts": [{"part_id": "stem", "role": "question"}],
    }
    full_raw = {
        **raw,
        "question_key": "q0018",
        "question_no": "18",
        "answer": "",
        "solution": "",
        "formulas": [],
        "source_refs": {"stem_markdown": ["stem"], "options": [], "answer": [], "solution": [], "formulas": []},
        "problems": [],
    }
    recognized = pipeline._recognize_prepared(full_bundle, lambda _corr: full_raw, source_order=18, edition="student")
    assert recognized["figure_refs"] == []
    assert "content_asset_formula_unconfirmed" in recognized["problems"]


def test_uncertain_figure_preserves_validated_text_and_requires_human_review():
    """主识别正文已有效但配图用途 uncertain 时保留识别正文并附带无角色原图，强制转人工不清空题干。"""
    full_bundle = {
        **bundle(),
        "question_key": "q0018",
        "question_no": "18",
        "bundle_hash": "b" * 64,
        "answer_state": "not_selected",
        "solution_state": "not_selected",
        "parts": [{"part_id": "stem", "role": "question"}],
    }
    full_raw = {
        "question_key": "q0018",
        "question_no": "18",
        "stem_markdown": "已知四棱锥 $P-ABCD$。",
        "options": [],
        "answer": "",
        "solution": "",
        "formulas": [],
        "figure_refs": [],
        "asset_decisions": [{"figure_id": "q0018-f0010", "kind": "uncertain"}],
        "source_refs": {"stem_markdown": ["stem"], "options": [], "answer": [], "solution": [], "formulas": []},
        "problems": [],
    }
    errors = []
    recognized = pipeline._recognize_prepared(
        full_bundle, lambda _corr: full_raw, source_order=18, edition="student",
        on_error=lambda err, n: errors.append((err.code, n)),
    )
    assert errors == [("ZJW_FIGURE_UNCERTAIN", 1)]
    assert recognized["stem_markdown"] == "已知四棱锥 $P-ABCD$。"
    assert "missing_stem" not in recognized["problems"]
    assert "figure_asset_uncertain" in recognized["problems"]
    assert recognized["requires_human_review"] is True
    assert recognized["figure_refs"] == [{"figure_id": "q0018-f0010", "source_part_id": "stem", "role": None}]


def test_formula_namespace_not_dimensions_or_arbitrary_path():
    """验证仅站点公式命名空间下的图片判为公式资源，其他主机或路径不算。"""
    assert source_image_kind("https://staticzujuan.xkw.com/quesimg/Upload/formula/a.png") == "formula_asset"
    assert source_image_kind("https://img.xkw.com/editorImg/a.png") == "content_asset"
    assert source_image_kind("https://other.test/quesimg/Upload/formula/a.png") == "content_asset"


def test_each_image_has_adjacent_server_owned_label():
    """验证每个图片消息后紧跟服务端生成的资产标签，供模型按编号引用。"""
    prepared = {"bundle": {"parts": [{"part_id": "stem", "role": "question"}]}, "images": [b"whole"],
                "assets": [{**a, "image": a["figure_id"].encode()} for a in bundle()["figure_assets"]]}
    content = vision_content(prepared, "prompt")
    assert len(content) == 5
    assert "q0018-f0010" in content[3]["text"]
    assert content[4]["image_url"]["url"].endswith("cTAwMTgtZjAwMTA=")


def test_runtime_contract_invalidates_old_prompt_snapshot_cache():
    """验证契约版本变化后旧提示词快照指纹失效，不再复用缓存。"""
    b = {"bundle_hash": "same"}
    old = {"extract_prompt_version": "zjw-question-vision-v2"}
    fingerprint = pipeline._input_fingerprint(b, "hash", old)
    assert fingerprint != __import__('hashlib').sha256(pipeline._canonical({"bundle_hash": "same", "content_hash": "hash", "prompt": old['extract_prompt_version'], "binding": None, "edition": None}).encode()).hexdigest()


def test_prepare_deduplicates_bytes_but_preserves_all_dom_images():
    """验证准备阶段按字节去重图片资产，同时保留 DOM 中全部重复图片标签。"""
    document = fitz.open()
    page = document.new_page(width=10, height=10)
    png = page.get_pixmap().tobytes("png")
    document.close()

    class Fetcher:
        def fetch_image(self, *_):
            return png
    rendered = []
    def renderer(html, **_):
        rendered.append(html)
        return png
    question = {"question_key": "q0007", "question_no": "7", "content_hash": "hash",
                "content_html": '<img src="https://img.xkw.com/a.png"><img src="https://img.xkw.com/a.png">'}
    prepared = pipeline._prepare_question(question, edition="student", jar=None, fetcher=Fetcher(), renderer=renderer, cancel_requested=lambda: False)
    assert len(prepared["assets"]) == 1
    assert prepared["assets"][0]["figure_id"] == "q0007-f0001"
    assert rendered[0].count("<img") == 2
    assert prepared["bundle"]["figure_contract"] == FIGURE_CONTRACT


def test_valid_png_is_returned_without_reencoding():
    source = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 20, 20), False)
    source.clear_with(127)
    raw = source.tobytes("png")

    result = normalize_png(raw)

    assert result is raw


@pytest.mark.parametrize("damage", ["truncated", "crc"])
def test_damaged_png_is_rejected_even_when_decoder_is_lenient(damage):
    source = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 20, 20), False)
    source.clear_with(127)
    raw = source.tobytes("png")
    broken = raw[:-12] if damage == "truncated" else raw[:-1] + bytes([raw[-1] ^ 1])

    with pytest.raises(ImportStageError, match="题目图片无效或过大"):
        normalize_png(broken)


def test_non_png_bitmap_and_svg_are_still_transcoded_to_png():
    source = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 20, 20), False)
    source.clear_with(127)
    jpeg = source.tobytes("jpeg")
    svg = b'<svg xmlns="http://www.w3.org/2000/svg" width="20" height="20"><rect width="20" height="20"/></svg>'

    assert normalize_png(jpeg).startswith(b"\x89PNG\r\n\x1a\n")
    assert normalize_png(svg).startswith(b"\x89PNG\r\n\x1a\n")


@pytest.mark.parametrize("width,height", [(1768, 4818), (2000, 5001), (2000, 10000)])
def test_long_bitmap_is_normalized_at_original_dimensions(width, height):
    source = fitz.Pixmap(fitz.csGRAY, fitz.IRect(0, 0, width, height), False)
    source.clear_with(255)

    result = fitz.Pixmap(normalize_png(source.tobytes("png")))

    assert (result.width, result.height) == (width, height)


def test_bitmap_above_normalization_pixel_limit_is_rejected():
    source = fitz.Pixmap(fitz.csGRAY, fitz.IRect(0, 0, 2000, 10001), False)
    source.clear_with(255)

    with pytest.raises(ImportStageError, match="题目图片无效或过大"):
        normalize_png(source.tobytes("png"))


def test_svg_above_normalization_pixel_limit_is_rejected():
    svg = b'<svg xmlns="http://www.w3.org/2000/svg" width="2000" height="10001"></svg>'

    with pytest.raises(ImportStageError, match="题目图片无效或过大"):
        normalize_png(svg)


def test_inline_figure_ids_are_bound_to_candidate_paths_only_when_registered():
    from app.services.zjw.question_figures import bind_inline_figure_paths

    paths = {"q0018-f0002": "/api/v1/question-candidates/c1/figures/a2"}
    stem = "A. ![](q0018-f0002)\nB. ![图](q0018-f0003)"
    assert bind_inline_figure_paths(stem, paths) == (
        "A. ![](/api/v1/question-candidates/c1/figures/a2)\nB. ![图](q0018-f0003)"
    )


def _stem_refs(*ids, role="stem"):
    return [{"figure_id": i, "source_part_id": "stem", "role": role} for i in ids]


@pytest.mark.parametrize("target", ["q0018-f0009", "fda737d1-6c7f-45fe-832b-59b8dd028b02", "/api/v1/x/figures/y"])
def test_inline_figure_ref_must_be_registered_stem_figure(target):
    from app.services.zjw.question_figures import validate_inline_figure_refs

    with pytest.raises(ImportStageError) as exc:
        validate_inline_figure_refs(f"62. Which?\nA. ![]({target})", _stem_refs("q0018-f0002"))
    assert exc.value.code == "QUESTION_EXTRACT_INVALID"


def test_inline_figure_ref_rejects_solution_role_and_duplicates():
    from app.services.zjw.question_figures import validate_inline_figure_refs

    with pytest.raises(ImportStageError):
        validate_inline_figure_refs("A. ![](q1-f0001)", _stem_refs("q1-f0001", role="solution"))
    with pytest.raises(ImportStageError):
        validate_inline_figure_refs("A. ![](q1-f0001)\nB. ![](<q1-f0001>)", _stem_refs("q1-f0001"))


def test_inline_figure_ref_accepts_partial_inline_and_plain_stems():
    from app.services.zjw.question_figures import validate_inline_figure_refs

    refs = _stem_refs(*(f"q0018-f000{i}" for i in range(1, 6)))
    stem = "\n".join(f"{label}. ![](q0018-f000{i})" for label, i in zip("ABCD", range(2, 6)))
    validate_inline_figure_refs(stem, refs)
    validate_inline_figure_refs("Choose the best answer.", refs)
