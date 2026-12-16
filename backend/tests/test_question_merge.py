"""正式题归并的题面边界与选取规则。"""

import pytest

from app.services.questions.merge_identity import choose, display_key, identity


@pytest.mark.parametrize(('left','right'), [
    (r'已知 $x + 1$，求值______。', r'已知\(x+1\),求值___'),
    (r'$\dfrac{1}{2}$', r'$$\frac{1}{2}$$'),
    ('填空（　）．', '填空()'),
])
def test_only_layout(left, right):
    assert display_key(left) == display_key(right)


@pytest.mark.parametrize(('left','right'), [
    (r'$1\quad 2$', '$12$'), (r'$1\,2$', '$12$'), ('$1 2$', '$12$'),
    (r'$x\quad y$', '$xy$'), (r'$\sin x$', r'$\sinx$'), ('$x$', '$X$'),
    ('$x<1$', '$x≤1$'), ('$(-1,2]$', '$[-1,2]$'), ('已知x，求值', '已知y，求值'),
    ('$2^3$', '$2^4$'), ('已知A.求a', '已知A.求b'),
])
def test_keep_math_and_full_stem(left, right):
    assert display_key(left) != display_key(right)


def test_fingerprint_cannot_override_options_or_images():
    opts = [{'label':'A', 'text':'1'}, {'label':'B', 'text':'2'}]
    row = dict(stem_text='如图，选出正确选项', subject='数学', question_type='choice',
               options_json={'options':opts}, content_fingerprint='same')
    imgs = ((None, 'stem1'), ('A', 'hash1'))
    first = identity(row, imgs)
    assert first and identity(row, ()) is None
    assert identity(row, (('A', 'hash1'),)) is None
    assert first != identity(row, ((None, 'stem1'), ('B', 'hash1')))
    assert first != identity(row, ((None, 'stem1'), ('A', 'hash2')))
    assert first != identity(row, ((None, 'stem2'), ('A', 'hash1')))
    assert first != identity(dict(row, options_json={'options':opts[::-1]}), imgs)


def test_keep_consistent_complete_result():
    rows = [dict(question_number=n, manual=False, ready=True, assessed=True, difficulty=True, knowledge=True,
                 linked=True, edited=False, has_solution=True, level=level, difficulty_label=None)
            for n,level in enumerate(['简单','较难','中等'])]
    assert choose(rows) == rows[2]
    assert choose(rows[::-1]) == rows[2]
    rows[2]['ready'] = False
    assert choose(rows) == rows[0]
    rows[1]['manual'] = True
    assert choose(rows) == rows[1]
