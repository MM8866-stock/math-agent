"""试卷元数据（年份、精确区属、年级、学期、考试类型）识别与详情页提取测试。"""

from types import SimpleNamespace

from app.services.papers.metadata_inference import (
    apply_inferred_paper_metadata,
    infer_paper_exam_type,
    infer_paper_exam_year,
    infer_paper_grade,
    infer_paper_metadata,
    infer_paper_region,
    infer_paper_school,
    infer_paper_semester,
    resolve_school_search_terms,
)
from app.services.zjw.collector import parse_detail_page


def test_infer_exam_year_handles_academic_year_cohort_and_info_date():
    assert infer_paper_exam_year("上海市闵行区2025-2026学年高三上学期学业质量调研数学试卷") == 2025
    assert infer_paper_exam_year("上海市徐汇区2025-2026学年第二学期学习能力诊断高三数学试卷") == 2026
    assert infer_paper_exam_year("上海市崇明区2026届高三上学期第一次模拟考试数学试卷") == 2025
    assert infer_paper_exam_year("上海市黄浦区2026届高三二模考试数学试卷") == 2026
    assert infer_paper_exam_year("2015年全国普通高等学校招生统一考试理科数学（上海卷）") == 2015
    assert infer_paper_exam_year("第十一章 知识点三 对称性的应用", info_date="2026/01/18") == 2026


def test_infer_region_exact_to_shanghai_district_and_branch_schools():
    assert infer_paper_region("上海市杨浦区2025-2026学年高三期中考试数学试卷") == "上海杨浦区"
    assert infer_paper_region("上海交通大学附属中学2025-2026学年高二第二学期期末数学") == "上海杨浦区"
    assert infer_paper_region("上海交通大学附属中学嘉定分校2026-2027学年高三上学期调研") == "上海嘉定区"
    assert infer_paper_region("上海财经大学附属北郊高级中学2025-2026学年高三上学期期中") == "上海虹口区"
    assert infer_paper_region("上海市育才中学2025-2026学年高三上学期期中数学试题") == "上海静安区"
    assert infer_paper_region("华东师范大学第三附属中学2026-2027学年高三期中") == "上海金山区"
    assert infer_paper_region("上海市市东实验学校2025-2026学年高二期中") == "上海杨浦区"
    assert infer_paper_region("上海市闵行区、嘉定区、松江区三校联合模拟") == "上海"
    assert infer_paper_region("湖北省武汉市部分重点中学2026届高三联考", province="湖北") == "湖北武汉"
    assert infer_paper_region("湖北省武汉市部分重点中学2026届高三联考") == "湖北武汉"
    assert infer_paper_region("北京市海淀区2026届高三期末数学试卷") == "北京"
    assert (
        infer_paper_region(
            "上海市北京外国语大学附属上海闵行田园高级中学2026-2027学年高三上学期期中考试数学试题"
        )
        == "上海闵行区"
    )
    assert (
        infer_paper_region(
            "上海市闵行区北京外国语大学附属上海闵行田园高级中学2025-2026学年高三上学期期中考试数学试题",
            province="上海",
        )
        == "上海闵行区"
    )
    assert (
        infer_paper_region(
            "北京外国语大学附属上海闵行田园高级中学2025-2026学年高三上学期期中考试数学试题",
            province="上海",
        )
        == "上海闵行区"
    )
    assert (
        infer_paper_region("2025年江苏盐城中学对比上海卷专题练习", province="江苏")
        == "江苏"
    )


def test_infer_grade_semester_and_exam_type():
    title = "上海市控江中学2025-2026学年高二下学期期中考试数学试题"
    assert infer_paper_grade(title) == "高二"
    assert infer_paper_semester(title) == "下学期"
    assert infer_paper_exam_type(title) == "期中"
    assert infer_paper_exam_type("上海市华东师范大学附属东昌中学高一上学期月考") == "阶段检测"
    assert infer_paper_exam_type("2025年普通高等学校招生全国统一考试（上海卷）") == "高考真题"


def test_parse_detail_page_extracts_info_list_metadata():
    html = """
    <html><head><title>上海市延安中学2024届高三下学期5月三模数学试卷-组卷网</title></head>
    <body>
      <div class="info-list">
        <span class="item"><b>上海</b></span>
        <span class="item"><b>高三</b></span>
        <span class="item"><b>三模</b></span>
        <span class="item"><b>2024/06/13</b></span>
      </div>
    </body></html>
    """
    parsed = parse_detail_page(html, "https://zujuan.xkw.com/11p1234567.html")
    assert parsed.source_title == "上海市延安中学2024届高三下学期5月三模数学试卷"
    assert parsed.province == "上海"
    assert parsed.grade == "高三"
    assert parsed.exam_type == "三模"
    assert parsed.info_date == "2024/06/13"


def test_apply_inferred_metadata_refines_coarse_shanghai_without_overwriting_custom_fields():
    paper = SimpleNamespace(exam_year=None, region="上海", school=None, grade=None, semester=None, exam_type=None)
    inferred = infer_paper_metadata("上海市杨浦高级中学2025-2026学年高二上学期期中数学试题")
    assert apply_inferred_paper_metadata(paper, inferred) is True
    assert paper.exam_year == 2025
    assert paper.region == "上海杨浦区"
    assert paper.school == "杨浦高级中学"
    assert paper.grade == "高二"
    assert paper.semester == "上学期"
    assert paper.exam_type == "期中"

    custom = SimpleNamespace(
        exam_year=2024, region="上海徐汇区", school="控江中学", grade="高三", semester="下学期", exam_type="模拟"
    )
    assert apply_inferred_paper_metadata(custom, inferred) is False
    assert custom.exam_year == 2024 and custom.region == "上海徐汇区" and custom.school == "控江中学"


def test_infer_school_handles_aliases_branches_preserves_university_and_rejects_noise():
    assert infer_paper_school("上海市复旦附中2025届高三三模数学试卷") == "复旦大学附属中学"
    assert infer_paper_school("上海市浦东复旦附中分校2023-2024学年高三下学期3月月考数学试题") == "复旦大学附属中学浦东分校"
    assert infer_paper_school("上海市上海交通大学附属中学嘉定分校2026-2027学年高三上学期第一次调研测试数学试卷") == "上海交通大学附属中学嘉定分校"
    assert infer_paper_school("2026届华师大二附中紫竹分校高二上月考数学试题") == "华东师范大学第二附属中学紫竹分校"
    assert infer_paper_school("上海市嘉定区第一中学2026-2027学年高三上学期期中考试数学试卷") == "上海市嘉定区第一中学"
    assert infer_paper_school("上海市闵行区实验高级中学2025届高三上学期期中考试数学试卷") == "上海市闵行区实验高级中学"
    assert infer_paper_school("上海理工大学附属中学2026-2027学年高三上学期期中考试数学试题") == "上海理工大学附属中学"
    assert infer_paper_school("上海市上海中学2026届高三一模数学试卷") == "上海中学"
    assert infer_paper_school("2015年全国普通高等学校招生统一考试理科数学（上海卷）") is None
    assert infer_paper_school("2011年上海市普通高中招生考试理科数学") is None
    assert infer_paper_school("上海市部分重点中学2025届高三联考数学试题") is None
    assert infer_paper_school("上海市闵行交大实验学校、交大附中嘉定分校、松江三校2025-2026学年高一上学期12月学情调研数学试题") is None
    assert infer_paper_school("2026年上海市崇明区高考数学一模试卷") is None
    assert "复旦大学附属中学" in resolve_school_search_terms("复旦附中")


def test_zjw_exam_type_mapping_beats_conflicting_title_keywords():
    for raw in (
        "期中", "期末", "一模", "二模", "三模", "模拟预测", "高考真题",
        "阶段检测", "专题练习", "开学考试", "一轮复习", "二轮复习",
    ):
        title = "高三期末模拟质量调研" if raw == "高考真题" else "春季高考真题"
        assert infer_paper_exam_type(title, raw_exam_type=raw) == raw
    for title, raw, expected in (
        ("【基础卷】期中测试 单元测试C", "期中", "期中"),
        ("【基础卷】期中测试 单元测试", "阶段检测", "阶段检测"),
        ("高二下学期期末模拟质量调研数学试题", "期末", "期末"),
        ("高三第二学期模拟质量调研数学试卷", "二模", "二模"),
        ("春季高考仿真模拟卷", "模拟预测", "模拟预测"),
        ("高一期末考试", "学业考试", "学业水平考试"),
        ("学业水平考试", "学业考试模拟", "模拟预测"),
    ):
        assert infer_paper_exam_type(title, raw_exam_type=raw) == expected
    assert infer_paper_grade("高三一模", raw_grade="高一") == "高一"


def test_unknown_raw_classification_warns_and_uses_title_only(caplog):
    inferred = infer_paper_metadata("高二月考", raw_grade="未分级", raw_exam_type="新分类含高考真题")
    assert (inferred.grade, inferred.exam_type) == ("高二", "阶段检测")
    assert "zjw_unknown_raw_grade" in caplog.text
    assert "zjw_unknown_raw_exam_type" in caplog.text
    assert "新分类含高考真题" not in caplog.text
    assert infer_paper_exam_type(None, raw_exam_type="新增类型") is None
    caplog.clear()
    assert infer_paper_exam_type("模拟质量调研", raw_exam_type="") == "一模"
    assert not caplog.records


def test_detail_info_empty_items_keep_their_positions():
    for items, expected in (
        (["", "高一", "期末"], (None, "高一", "期末")),
        (["上海", "", "期中"], ("上海", None, "期中")),
        (["高三", "期末"], (None, "高三", "期末")),
        (["上海", "高二", ""], ("上海", "高二", None)),
        (["全国", "高二", "新分类"], ("全国", "高二", "新分类")),
    ):
        spans = "".join(f'<span class="item">{item}</span>' for item in [*items, "2026/2/3"])
        parsed = parse_detail_page(f'<div class="info-list">{spans}</div>', "https://zujuan.xkw.com/11p1234567.html")
        assert (parsed.province, parsed.grade, parsed.exam_type) == expected
        assert parsed.info_date == "2026/2/3"
