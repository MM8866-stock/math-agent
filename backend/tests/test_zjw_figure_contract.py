"""编号单图输入与完整配图去向的反例。"""
import pytest

from app.services.zjw.question_figures import FIGURE_CONTRACT, source_image_kind, validate_asset_decisions, vision_content
from app.services.imports.stages.prepare_pdf import ImportStageError
from app.services.zjw import question_llm as pipeline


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


@pytest.mark.parametrize("change", ["missing_decision", "missing_figure", "formula_replaces_figure", "wrong_id", "cross_question", "duplicate", "wrong_part", "wrong_role", "formula_without_text"])
def test_invalid_asset_mapping_is_rejected(change):
    """验证决策缺失、编号错配、重复或角色错误等配图映射一律拒绝。"""
    raw = result()
    if change == "missing_decision": raw["asset_decisions"] = []
    if change == "missing_figure": raw["figure_refs"] = []
    if change == "formula_replaces_figure": raw["figure_refs"][0]["figure_id"] = "q0018-f0001"
    if change == "wrong_id": raw["figure_refs"][0]["figure_id"] = "missing"
    if change == "cross_question": raw["figure_refs"][0]["figure_id"] = "q0017-f0010"
    if change == "duplicate": raw["figure_refs"] *= 2
    if change == "wrong_part": raw["figure_refs"][0]["source_part_id"] = "answer"
    if change == "wrong_role": raw["figure_refs"][0]["role"] = "solution"
    if change == "formula_without_text":
        raw["figure_refs"] = []
        raw["asset_decisions"][0].update(kind="formula", transcription="x+y")
    with pytest.raises(ImportStageError): validate_asset_decisions(bundle(), raw)


def test_uncertain_blocks_publication_without_retry_loop():
    """验证配图去向不确定时报不可重试的发布阻断错误，不进入重试循环。"""
    raw = result(); raw["asset_decisions"][0]["kind"] = "uncertain"
    with pytest.raises(ImportStageError) as exc: validate_asset_decisions(bundle(), raw)
    assert exc.value.code == "ZJW_FIGURE_UNCERTAIN" and not exc.value.retryable


def test_content_asset_claimed_as_formula_is_not_silently_dropped():
    """站点没标成公式资源的图片，即使模型给出正文里可见的标签，也不能当作公式丢弃。"""
    raw = result(); raw["figure_refs"] = []
    raw["asset_decisions"][0].update(kind="formula", transcription="P-ABCD")
    with pytest.raises(ImportStageError) as exc: validate_asset_decisions(bundle(), raw)
    assert exc.value.retryable


def test_formula_decision_on_content_asset_still_requires_reference():
    """验证正文资源被判为公式时仍须保留对应的图片引用。"""
    raw = result(); raw["asset_decisions"][0].update(kind="formula", transcription="P-ABCD")
    validate_asset_decisions(bundle(), raw)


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
    import fitz
    document = fitz.open(); page = document.new_page(width=10, height=10)
    png = page.get_pixmap().tobytes("png"); document.close()
    class Fetcher:
        def fetch_image(self, *_): return png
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
