"""Tests for parsing ZJW HTML fixtures into source-question structures."""

from copy import deepcopy
from decimal import Decimal
from pathlib import Path

import pytest

from app.services.imports.stages.prepare_pdf import ImportStageError
from app.services.zjw import question_llm as pipeline
from app.services.zjw.html_sanitizer import sanitize_html_fragment
from app.services.zjw.parser import map_difficulty_hint, parse_zjw_html
from app.services.zjw.question_options import has_duplicate_option_table


FIXTURE_DIR = Path(__file__).parent / "fixtures" / "zjw"


def _read(name: str) -> str:
    return (FIXTURE_DIR / name).read_text(encoding="utf-8")


def test_parser_reads_at_least_50_fixture_questions():
    """验证纯试卷样例整体解析出不少于 50 道题，且判定为规则切分。"""
    papers = [parse_zjw_html(path.read_text(encoding="utf-8")) for path in sorted(FIXTURE_DIR.glob("paper_pure_*.html"))]

    assert sum(len(paper.questions) for paper in papers) >= 50
    assert all(paper.document_type == "pure_paper" for paper in papers)
    assert all(paper.split_strategy == "rule" for paper in papers)


def test_parser_extracts_detail_table_answers_solutions_and_hashes():
    """验证细目表样例卷的标题、题号、题型、难度、答案解析与哈希均被正确解析。"""
    paper = parse_zjw_html(
        _read("paper_pure_001.html"),
        source_url="https://zujuan.xkw.com/gzsx/shijuan/10001p1.html",
    )
    first = paper.questions[0]
    fifteenth = paper.questions[14]

    assert paper.title == "2026 高一数学函数单元卷 A"
    assert len(paper.questions) == 20
    assert first.question_no == "1"
    assert first.question_no_norm == 1
    assert first.section_title == "选择题"
    assert first.question_type_source == "choice"
    assert first.question_type_norm == "choice"
    assert first.difficulty_coefficient == Decimal("0.85")
    assert first.difficulty_hint == "基础"
    assert "集合" in first.knowledge_points
    assert first.answer_html == "<div>A</div>"
    assert fifteenth.solution_html is not None
    assert "x≥-1" in fifteenth.solution_html
    assert first.dom_hash
    assert first.text_hash


def test_parser_preserves_inline_answer_solution_and_missing_warning():
    """验证行内答案与解析被保留，缺失答案或解析的题目标注质量标记。"""
    paper = parse_zjw_html(_read("paper_pure_002_inline_answers.html"))
    first = paper.questions[0]
    missing = paper.questions[-1]

    assert "答案：B" in (first.answer_html or "")
    assert "相邻两项差为 3" in (first.solution_html or "")
    assert "missing_answer" in missing.quality_flags
    assert "missing_solution" in missing.quality_flags


def test_parser_keeps_handout_question_types_without_detail_table():
    """验证无细目表的讲义保留原始题型，并标记为 LLM 切分策略。"""
    paper = parse_zjw_html(_read("handout_mixed_001.html"))

    assert paper.document_type == "handout"
    assert paper.split_strategy == "llm"
    assert [question.question_type_source for question in paper.questions] == [
        "example",
        "practice",
        "practice",
    ]
    assert [question.question_type_norm for question in paper.questions] == [
        "unknown",
        "unknown",
        "unknown",
    ]


def test_difficulty_mapping_direction_matches_source_semantics():
    """验证难度系数按源站语义映射为基础、中等、拔高，缺值返回空。"""
    assert map_difficulty_hint("0.85") == "基础"
    assert map_difficulty_hint("0.65") == "中等"
    assert map_difficulty_hint("0.40") == "拔高"
    assert map_difficulty_hint(None) is None


def test_parser_uses_source_url_host_and_detail_table_difficulty_fallback():
    """验证站点标识取自来源 URL 主机，难度缺失时用细目表回填。"""
    paper = parse_zjw_html(
        """
        <main class="zjw-paper">
          <h1>细目表回填卷</h1>
          <section class="zjw-section" data-section="选择题">
            <article class="zjw-question" data-no="1" data-type="单选题">
              <p>1. 题干</p>
            </article>
          </section>
          <table class="zjw-detail-table">
            <tr><td>1</td><td>单选题</td><td>0.40</td><td>函数</td></tr>
          </table>
        </main>
        """,
        source_url="https://zujuan.com/gzsx/shijuan/123p1.html",
    )

    assert paper.source_site == "zujuan.com"
    assert paper.questions[0].difficulty_coefficient == Decimal("0.40")
    assert paper.questions[0].difficulty_hint == "拔高"


def test_parser_reads_current_zjw_exam_detail_dom():
    """验证解析器可读取现行站点的试卷详情 DOM，提取题号、题型、难度与知识点。"""
    paper = parse_zjw_html(
        """
        <main class="page exam-detail">
          <h2><span class="txt">真实页面样例卷</span></h2>
          <section class="exam-list">
            <div class="sec-item">
              <h4 class="sec-title"><span>一、解答题</span></h4>
              <div class="sec-list">
                <div class="tk-quest-item quesroot" questionid="30151948">
                  <div class="msg-box">
                    <div class="left-msg">
                      <span class="addi-info"><span class="info-cnt">解答题-证明题</span></span>
                      <span class="addi-info"><span class="info-cnt">适中 (0.65)</span></span>
                    </div>
                  </div>
                  <div class="wrapper quesdiv">
                    <div class="exam-item__cnt">1. 如图，求证：AB 平面 C。</div>
                    <div hidden class="exam-item__opt">
                      <div class="item knowlegde">
                        <a class="knowledge-name" cname="证明线面平行">证明线面平行</a>
                      </div>
                    </div>
                  </div>
                </div>
              </div>
            </div>
          </section>
        </main>
        """,
        source_url="https://zujuan.xkw.com/11p3337755.html",
    )

    assert len(paper.questions) == 1
    question = paper.questions[0]
    assert question.external_question_id == "30151948"
    assert question.question_no == "1"
    assert question.section_title == "解答题"
    assert question.question_type_source == "解答题-证明题"
    assert question.question_type_norm == "proof"
    assert question.difficulty_coefficient == Decimal("0.65")
    assert question.difficulty_hint == "中等"
    assert question.knowledge_points == ["证明线面平行"]


def test_sanitizer_removes_scripts_events_and_keeps_mathml():
    """校验清洗移除脚本与事件属性，同时保留 MathML。"""
    result = sanitize_html_fragment(
        """
        <div onclick="evil()">
          <script>alert(1)</script>
          <p style="color:red;background:url(https://evil.test/a.png)">题干</p>
          <math><mrow><mi>x</mi><mo>+</mo><mn>1</mn></mrow></math>
          <img src="https://zujuan.xkw.com/assets/q1.png" onerror="evil()" alt="图">
          <img src="http://127.0.0.1/private.png">
        </div>
        """,
        base_url="https://zujuan.xkw.com/gzsx/shijuan/10001p1.html",
    )

    assert "<script" not in result.html
    assert "onclick" not in result.html
    assert "onerror" not in result.html
    assert "background" not in result.html
    assert "<math>" in result.html
    assert "https://zujuan.xkw.com/assets/q1.png" in result.asset_urls
    assert "127.0.0.1" not in result.html
    assert "removed_tag:script" in result.warnings
    assert "removed_event_attr:onclick" in result.warnings
    assert "blocked_image_src:unsupported_host" in result.warnings


def test_sanitizer_records_relative_same_site_assets_without_downloading():
    """校验同站相对资源只记录链接而不下载。"""
    result = sanitize_html_fragment(
        '<p><img src="/assets/q2.png" alt="图"></p>',
        base_url="https://zujuan.xkw.com/gzsx/shijuan/10001p1.html",
    )

    assert '<img alt="图" src="/assets/q2.png"/>' in result.html
    assert result.asset_urls == ["https://zujuan.xkw.com/assets/q2.png"]


def test_sanitizer_blocks_unsafe_image_schemes_and_path_traversal():
    """校验不安全的图片协议与路径穿越被阻断。"""
    result = sanitize_html_fragment(
        '<img src="javascript:alert(1)"><img src="../secret.png"><img src="data:image/png;base64,AA==">'
    )

    assert "javascript:" not in result.html
    assert "../secret.png" not in result.html
    assert "data:image" not in result.html
    assert result.warnings.count("blocked_image_src:unsafe_scheme") == 2
    assert "blocked_image_src:path_traversal" in result.warnings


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


@pytest.mark.offline_e2e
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
    tables = BeautifulSoup(sanitize_html_fragment(source).html, "html.parser").select("table")
    assert "ques-option" in tables[0].get("class", [])
    assert all("ques-option" not in table.get("class", []) for table in tables[1:])
    assert all("name" not in table.attrs for table in tables)
