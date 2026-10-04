"""Tests for parsing ZJW HTML fixtures into source-question structures."""

from decimal import Decimal
from pathlib import Path

from app.services.zjw.parser import map_difficulty_hint, parse_zjw_html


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
