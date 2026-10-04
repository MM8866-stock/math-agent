"""Offline regression coverage: option tables are not question-body data tables."""
from copy import deepcopy

import pytest

from app.services.zjw import question_llm as pipeline
from app.services.zjw.question_options import has_duplicate_option_table
from app.services.zjw.html_sanitizer import sanitize_html_fragment
from app.services.imports.stages.prepare_pdf import ImportStageError


OPTIONS = [{"label": label, "text": f"${index}$"} for index, label in enumerate("ABCD")]
DUPLICATE = "| A | B | C | D |\n| --- | --- | --- | --- |\n| $0$ | $1$ | $2$ | $3$ |"
DATA = "| x | 0 | 1 |\n| --- | --- | --- |\n| y | 2 | 3 |"


@pytest.mark.parametrize("table", [
    DUPLICATE,
    "| A．$0$ | B．$1$ | C．$2$ | D．$3$ |\n| --- | --- | --- | --- |",
    "| A. $0$ | B. $1$ |\n| --- | --- |\n| C. $2$ | D. $3$ |",
])
def test_exact_option_table_is_detected_without_mutation(table):
    """验证与选项完全一致的表格被识别为重复选项表，且检测过程不修改输入。"""
    raw = {"stem_markdown": f"求结果。\n{DATA}\n\n{table}", "options": OPTIONS}
    before = deepcopy(raw)
    assert has_duplicate_option_table(raw)
    assert raw == before


@pytest.mark.parametrize("stem", [
    DATA,
    DUPLICATE.replace("$3$", "$30$"),
    DUPLICATE + "\n| 4 | 5 | 6 | 7 |",
    "```text\n" + DUPLICATE + "\n```",
    "| A | B | C | D |\n| --- | --- | --- | --- |\n| $0$ | $1$ | $2$ | $3$ |\n| $4$ | $5$ | $6$ | $7$ |",
    "A. $0$ B. $1$ 是题干中的已知条件。",
])
def test_genuine_or_ambiguous_body_is_never_removed(stem):
    """验证真实或语义不明的题干表格不被判为重复选项表，输入也保持不变。"""
    raw = {"stem_markdown": stem, "options": OPTIONS}
    before = deepcopy(raw)
    assert not has_duplicate_option_table(raw)
    assert raw == before


def test_duplicate_gets_one_correction_and_preserves_real_data(monkeypatch):
    """验证重复选项表格只给一次纠正机会，纠正后按修正结果校验且原始数据不被改动。"""
    bundle = {"figure_assets": []}
    bad = {"stem_markdown": DATA + "\n\n" + DUPLICATE, "options": OPTIONS}
    good = {"stem_markdown": DATA, "options": OPTIONS}
    calls = []
    validated = []

    def invoke(correction):
        calls.append(correction)
        return bad if correction is None else good

    def validate(bundle, raw, **kwargs):
        validated.append(deepcopy(raw))
        return raw

    monkeypatch.setattr(pipeline, "validate_visual_result", validate)
    result = pipeline._recognize_prepared(bundle, invoke, source_order=1, edition="student")
    assert result["stem_markdown"] == DATA
    assert validated == [good]
    assert len(calls) == 2 and "只写入 options" in calls[1]
    assert bad["stem_markdown"].endswith(DUPLICATE)


def test_unchanged_duplicate_is_not_published_or_silently_deleted():
    """验证模型未修正的重复选项表格触发导入错误，既不发布也不静默删除。"""
    calls = []
    def invoke(correction):
        calls.append(correction)
        return {"stem_markdown": DUPLICATE, "options": OPTIONS}
    with pytest.raises(ImportStageError, match="重复包含选项表格"):
        pipeline._recognize_prepared({"figure_assets": []}, invoke, source_order=1, edition="student")
    assert len(calls) == 2


def test_prompt_separates_layout_options_from_mathematical_tables():
    """验证视觉提示词要求选项不重复写入题干，同时保留题干中真正的数据表格。"""
    prompt = pipeline._vision_prompt({"question_key": "q0001", "parts": [], "figure_assets": []})
    assert "不要在 stem_markdown 中重复" in prompt
    assert "题干中真正的数据表格必须保留" in prompt
    assert "对应选项 text" in prompt


def test_document_preserves_sanitized_option_and_nested_data_markup():
    """验证预览文档原样嵌入清洗后的选项表与嵌套数据表标记。"""
    source = '<table class="ques-option"><tr><td class="op-item">A．<table><tr><td>1</td></tr></table></td><td>B．2</td></tr></table>'
    clean = sanitize_html_fragment(source).html
    document = pipeline._document(clean)
    assert clean in document
    assert document.count("<table") == 2
    assert document.count('class="question-preview"') == 1


def test_real_chromium_fd_renderer_preserves_full_question():
    """验证真实 Chromium 渲染整题 HTML 时输出完整尺寸的 PNG。"""
    import fitz
    from app.services.zjw.question_render import render_question_png

    html = pipeline._document('<p>Question</p><table class="ques-option"><tr><td>A. 1</td><td>B. 2</td></tr></table><table><tr><td>Data</td></tr></table>')
    png = render_question_png(html)
    image = fitz.Pixmap(png)
    assert image.width == 1832  # 884px content + 32px padding, at deviceScaleFactor 2
    assert image.height > 100


def test_real_site_options_table_marker_survives_sanitization():
    """验证站点选项表标记清洗后保留为 ques-option，其他表格不继承该标记与 name 属性。"""
    from bs4 import BeautifulSoup
    source = '<table name="optionsTable" style="width:100%;table-layout:fixed;"><tr><td>A．<table><tr><td>1</td></tr></table></td><td>B．2</td></tr></table><table name="other"><tr><td>data</td></tr></table>'
    tables = BeautifulSoup(sanitize_html_fragment(source).html, 'html.parser').select('table')
    assert 'ques-option' in tables[0].get('class', [])
    assert all('ques-option' not in table.get('class', []) for table in tables[1:])
    assert all('name' not in table.attrs for table in tables)
