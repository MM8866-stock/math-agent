"""纯 Markdown 规则切题的边界测试。"""

from app.services.zjw.paper_rule_splitter import split_markdown_candidates


def test_split_markdown_candidates_skips_overlong_faux_question_anchor():
    """校验超长的伪题号锚点不会被当作新题起点。"""
    faux_anchor = "甲" * 65
    markdown = f"1. 第一题\n\n{faux_anchor}. 这不是题号\n\n2. 第二题"

    chunks = split_markdown_candidates(markdown)

    assert [chunk.question_no for chunk in chunks] == ["1", "2"]
    assert all(chunk.question_no is None or len(chunk.question_no) <= 64 for chunk in chunks)


def test_split_markdown_candidates_requires_a_real_question_marker():
    """校验只有真实题号标记才切分，标题行不算。"""
    markdown = """## 题型三：元素的互异性中的参数问题

涉及一个集合是另一个集合的子集,一个集合与另一个集合相等或某个元素属于集合时,求一些参数的值,注意遇到有重复元素时应舍去对应值.两个或多个集合运算后求元素的个数时重复元素按一个计算

【例 3】已知集合 A 中含有三个元素。

【变式1】．若集合 A 中有三个元素。

在集合运算(如补集运算)以及集合的包含关系等问题中,需要注意端点值能否取到,否则容易出现错误

【例 4】.已知集合 B 中含有三个元素。"""

    chunks = split_markdown_candidates(markdown)

    assert [chunk.question_no for chunk in chunks] == ["【例 3】", "【变式1】", "【例 4】"]
    assert all(
        "涉及一个集合" not in (chunk.question_no or "")
        and "在集合运算" not in (chunk.question_no or "")
        for chunk in chunks
    )
