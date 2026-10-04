"""数据表格展示不能破坏原始行列或误识别选项。"""
from app.services.questions.review_text import clean_option_list, clean_review_markdown, present_review_content


TABLE = (
    '<table>\n'
    '<tr><td>颗粒物密度</td><td>101.02</td><td>87.02</td><td>57.47</td><td>21.85</td>'
    '<td>11.76</td><td>8.86</td><td>5.03</td><td>4.63</td><td>3.86</td></tr>\n'
    '<tr><td>二氧化硫密度</td><td>119.47</td><td>81.94</td><td>53.20</td><td>9.16</td>'
    '<td>6.60</td><td>4.40</td><td>3.31</td><td>3.35</td><td>3.86</td></tr>\n'
    '</table>'
)


def test_review_preserves_original_two_by_ten_table():
    """校验评审视图完整保留题干中的原始表格。"""
    stem = '17. 数据如下：\n\n' + TABLE + '\n\n(1)求概率。'
    view = present_review_content(stem, stem_text=stem, question_no='17')
    assert TABLE in view['stem_text']
    assert view['stem_text'].startswith('数据如下：')
    assert view['stem_text'].endswith('(1)求概率。')
    assert view['options'] == []
    assert clean_review_markdown(TABLE) == TABLE


def test_table_contents_are_not_mistaken_for_options():
    """校验表格内容不会被误判为选项。"""
    table = '<table><tr><td>\nA. 数据A\nB. 数据B\n</td></tr></table>'
    view = present_review_content('数据如下：\n' + table + '\n请比较。')
    assert table in view['stem_text']
    assert view['options'] == []


def test_table_question_numbers_do_not_cut_option_contents():
    """校验表格内的题号不会切断选项内容。"""
    table = '<table><tr><td>\n1. 数据一\n2. 数据二\n</td></tr></table>'
    view = present_review_content('选择：\nA. ' + table + '\nB. 无表格')
    assert view['options'] == [table, '无表格']


def test_option_table_keeps_formula_and_merged_cells():
    """校验选项表格保留公式与合并单元格。"""
    table = '<table><tr><th colspan="2">值</th></tr><tr><td>$x^2$</td><td></td></tr></table>'
    assert clean_option_list([{'label': 'A', 'text': table}]) == [table]


def test_markdown_data_table_is_unchanged():
    """校验 markdown 数据表格原样保留。"""
    table = '| 项目 | 值 |\n| --- | --- |\n| $x$ | 1 |'
    assert clean_review_markdown(table) == table
