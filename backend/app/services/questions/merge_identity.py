"""正式题归并只比较完整可见题面，不使用旧指纹截断过的规范化文本。"""

from collections import Counter
from collections.abc import Iterable, Mapping
import json
import re
from statistics import median


_MATH = re.compile(r'(?<!\\)\$\$(.+?)(?<!\\)\$\$|(?<!\\)\$([^$]+?)(?<!\\)\$|\\\((.+?)\\\)|\\\[(.+?)\\\]', re.S)
_DELIMITER = re.compile(r'(?<!\\)(?:\$|\\[()\[\]])')
_TEX = re.compile(r'\\[a-zA-Z]+|\\.|[^\s]', re.S)
_TEXT_SPACES = re.compile(r'(?<=[\u3400-\u9fff，。；：？！、（）]) +| +(?=[\u3400-\u9fff，。；：？！、（）])')
_LEVEL = {'简单': 1, '中等': 2, '较难': 3, '极难': 4}


_BLANK_SPACE = r'(?:\s|\\(?:q?quad(?![a-zA-Z])|[,;:! ]|hspace\*?\s*\{[^{}]*\}))'
_UNDERLINE_BLANK = re.compile(r'\\underline\s*\{' + _BLANK_SPACE + r'+\}')
_PAREN_BLANK = re.compile(r'\(' + _BLANK_SPACE + r'+\)')
_DROP_MATH_TOKENS = frozenset({
    r'\left', r'\right', r'\middle', r'\limits', r'\displaystyle', r'\textstyle',
    r'\,', r'\;', r'\:', r'\!', r'\ ', r'\quad', r'\qquad',
})


def _plain(text: str, *, formal: bool = False) -> str:
    text = text.translate(str.maketrans('，；：！？（）．、\u3000【】', ',;:!?()., []'))
    text = _UNDERLINE_BLANK.sub('___', text)
    text = _PAREN_BLANK.sub('()', text)
    text = re.sub(r'\s+', ' ', text)
    text = _TEXT_SPACES.sub('', text)
    # 标识符和转义下划线可能是原题的一部分，不能仅凭长度当作答题位。
    blank = r'(?<![a-zA-Z0-9_\\])_{3,}(?![a-zA-Z0-9_])' if formal else r'_{3,}'
    text = re.sub(blank, '___', text)
    return text.replace('( )', '()')


# 使用完整 TeX token 做替换，不将 \infty、\subseteq 等按命令前缀切开。
# 不去除字体、重音、向量记号或显式间隔，也不据字形推断 i 是虚数单位。
_SYMBOLS = {
    r'\dfrac': r'\frac', r'\tfrac': r'\frac',
    r'\le': '≤', r'\leq': '≤', r'\leqslant': '≤', '⩽': '≤',
    r'\ge': '≥', r'\geq': '≥', r'\geqslant': '≥', '⩾': '≥',
    r'\ne': '≠', r'\neq': '≠', r'\lt': '<', r'\gt': '>',
    r'\in': '∈', r'\notin': '∉', r'\emptyset': '∅', r'\varnothing': '∅',
    r'\subset': '⊂', r'\subseteq': '⊆', r'\supset': '⊃', r'\supseteq': '⊇',
    r'\cap': '∩', r'\cup': '∪', r'\infty': '∞', r'\times': '×',
    r'\pm': '±', r'\perp': '⊥', r'\parallel': '∥', r'\pi': 'π', '−': '-',
    r'\vert': '|', r'\lvert': '|', r'\rvert': '|', r'\mid': '|',
    r'\Vert': '‖', r'\lVert': '‖', r'\rVert': '‖', r'\|': '‖',
    r'\lbrace': r'\{', r'\rbrace': r'\}',
    r'\colon': ':', r'\cdot': '·', r'\cdots': '…', r'\ldots': '…', r'\dots': '…',
    r'\to': '→', r'\rightarrow': '→', r'\leftarrow': '←', r'\leftrightarrow': '↔',
    r'\Rightarrow': '⇒', r'\Leftarrow': '⇐', r'\iff': '⇔', r'\Leftrightarrow': '⇔',
    r'\forall': '∀', r'\exists': '∃', r'\approx': '≈', r'\equiv': '≡',
    r'\angle': '∠', r'\triangle': '△', r'\div': '÷',
    r'\land': '∧', r'\wedge': '∧', r'\lor': '∨', r'\vee': '∨',
    r'\alpha': 'α', r'\beta': 'β', r'\gamma': 'γ', r'\delta': 'δ',
    r'\epsilon': 'ε', r'\varepsilon': 'ε', r'\zeta': 'ζ', r'\eta': 'η',
    r'\theta': 'θ', r'\iota': 'ι', r'\kappa': 'κ', r'\lambda': 'λ',
    r'\mu': 'μ', r'\nu': 'ν', r'\xi': 'ξ', r'\rho': 'ρ', r'\sigma': 'σ',
    r'\tau': 'τ', r'\upsilon': 'υ', r'\phi': 'φ', r'\varphi': 'φ',
    r'\chi': 'χ', r'\psi': 'ψ', r'\omega': 'ω',
    r'\Gamma': 'Γ', r'\Delta': 'Δ', r'\Theta': 'Θ', r'\Lambda': 'Λ',
    r'\Xi': 'Ξ', r'\Pi': 'Π', r'\Sigma': 'Σ', r'\Phi': 'Φ', r'\Psi': 'Ψ', r'\Omega': 'Ω',
}
_ARGUMENTS = {'^': 1, '_': 1, r'\sqrt': 1, r'\frac': 2}
_OPAQUE = re.compile(
    r'(?<=\d)(?:\s|\\[,;:! ]|\\q?quad)+(?=\d)|\\(?:text\w*|mbox|verb|operatorname|begin|hbox)\b|%'
)


def _math_key(math: str) -> tuple:
    # 空元组标记无效数学段，正式归并不会接受含此标记的题面。
    if _DELIMITER.search(math):
        return ()
    math = _UNDERLINE_BLANK.sub(r'\blank', math)
    tokens = [_SYMBOLS.get(t, t) for t in _TEX.findall(math)]
    depth = 0
    for token in tokens:
        if token == '{':
            depth += 1
        elif token == '}':
            depth -= 1
            if depth < 0:
                return ()
    if depth:
        return ()
    if _OPAQUE.search(math):
        return ('verbatim', math)
    # 去除纯排版/伸缩定界符与非数字间显式微距（数字间间隔已由 _OPAQUE 保护）。
    tokens = [t for t in tokens if t not in _DROP_MATH_TOKENS]
    if not tokens:
        return ()
    # 仅在明确的参数位置省略单一字符的花括号。不能全局删除分组，
    # 也不能将 \sqrt[3]{x}、\frac{12}{3} 等拆成若干单字符参数。
    result = []
    i = 0
    while i < len(tokens):
        token = tokens[i]
        result.append(token)
        i += 1
        for _ in range(_ARGUMENTS.get(token, 0)):
            if i >= len(tokens):
                return ()
            if tokens[i] == '{' and i + 2 < len(tokens) and tokens[i + 2] == '}' and re.fullmatch('[a-zA-Z0-9]', tokens[i + 1]):
                result.append(tokens[i + 1])
                i += 3
            elif re.fullmatch('[a-zA-Z0-9]', tokens[i]):
                result.append(tokens[i])
                i += 1
            else:
                break
    return tuple(result)


def _display_key(text: str, *, formal: bool) -> tuple:
    text = text.strip().replace('\r\n', '\n')
    table = '\n' in text and re.search(r'(?m)^\s*\||\|[-: ]+\|', text)
    if table and not formal:
        return (text,)
    parts = []
    pos = 0
    for match in _MATH.finditer(text):
        parts.append(_plain(text[pos:match.start()], formal=formal).strip())
        math = next(x for x in match.groups() if x is not None)
        if formal:
            parts.append(_math_key(math))
        elif _OPAQUE.search(math):
            parts.append((math,))
        else:
            parts.append(tuple(r'\frac' if token in (r'\dfrac', r'\tfrac') else token
                               for token in _TEX.findall(math)
                               if token != r'\displaystyle'))
        pos = match.end()
    parts.append(re.sub(r'[.。]$', '', _plain(text[pos:], formal=formal).strip()))
    if formal:
        # 只统一正文标点。小数点两侧的数字和数学模式里的内容不改写。
        for i in range(0, len(parts), 2):
            if _DELIMITER.search(parts[i]):
                return (text, (), '')
            parts[i] = re.sub(r'(?<!\d)。|。(?!\d)', '.', parts[i])
            parts[i] = re.sub(r' *([,;:!?]) *', r'\1', parts[i])
        if not all(parts[1::2]):
            return (text, (), '')
    return (text,) if table else tuple(parts)


def display_key(text: str) -> tuple:
    """旧排版规则继续用于重放已冻结的研究快照。"""
    return _display_key(text, formal=False)


def formal_display_key(text: str) -> tuple:
    """保留数学模式边界、命令、大小写、分组及独立数字间距。"""
    return _display_key(text, formal=True)


def _has_material(row, images: tuple, *, formal: bool = False) -> bool:
    stem = row['stem_text']
    if formal:
        stem = re.sub(r'\s+', '', stem)
    has_main_image = any(label is None for label, _ in images)
    if not stem.strip() or (not has_main_image and re.search(r'如图|下图|图示|上图|见图', stem)):
        return False
    return has_main_image or '|' in stem or not re.search(r'如表|下表|表格如下', stem)


def identity(row, images: tuple) -> tuple | None:
    if not _has_material(row, images):
        return None
    stem = row['stem_text']
    options = row['options_json']
    if isinstance(options, dict) and set(options) == {'options'} and isinstance(options['options'], list):
        entries = options['options']
        if not all(isinstance(x, dict) and set(x) == {'label', 'text'} and isinstance(x['text'], str)
                   and isinstance(x['label'], str) for x in entries):
            return None
        labels = [x['label'] for x in entries]
        if not labels or any(not label.strip() for label in labels) or len(set(labels)) != len(labels) or any(not x['text'].strip() and x['label'] not in {
            label for label, _ in images} for x in entries):
            return None
        opts = tuple((x['label'], display_key(x['text'])) for x in entries)
    else:
        opts = json.dumps(options, ensure_ascii=False, sort_keys=True)
    if row['question_type'] == 'choice' and not options:
        return None
    return row['subject'], row['question_type'], display_key(stem), opts, images


def _complete_key(text: str) -> tuple | None:
    # 纯标点、孤立命令、无内容的填空线不提供可确认同题的题面证据。
    visible = re.sub(r'\\hspace\*?\s*\{[^{}]*\}|\\[a-zA-Z]+', '', text)
    if not re.search(r'[^\W_]', visible):
        return None
    key = formal_display_key(text)
    if any(not segment for segment in key[1::2]):
        return None
    return key


def formal_identity(row, images: tuple) -> tuple | None:
    """完整题面相等才产生候选。题图须由调用者核验文件和归属后按原顺序传入。"""
    if row['subject'] not in ('math', '数学'):
        return identity(row, images)
    if not row['question_type'] or row['question_type'] == 'unknown' or not _has_material(row, images, formal=True):
        return None
    stem = _complete_key(row['stem_text'])
    if stem is None:
        return None
    options = row['options_json']
    if isinstance(options, dict):
        if set(options) != {'options'} or not isinstance(options['options'], list):
            return None
        options = options['options']
    if options is None:
        options = []
    if not isinstance(options, list) or (row['question_type'] == 'choice' and len(options) < 2):
        return None
    bound = {label for label, _ in images if label is not None}
    legacy = all(isinstance(item, str) for item in options)
    if legacy and bound:  # 旧字符串数组无显式标签，不能猜测图的归属。
        return None
    labels = set()
    entries = []
    for index, item in enumerate(options):
        if legacy:
            label, body = chr(65 + index), item
        elif isinstance(item, dict) and set(item) == {'label', 'text'}:
            label, body = item['label'], item['text']
        else:
            return None
        if not isinstance(label, str) or not re.fullmatch('[A-H]', label) or label in labels:
            return None
        if not isinstance(body, str) or (not body.strip() and label not in bound):
            return None
        body_key = formal_display_key(body)
        if any(not segment for segment in body_key[1::2]):
            return None
        entries.append((label, body_key))
        labels.add(label)
    if not bound.issubset(labels):
        return None
    return row['subject'], row['question_type'], stem, tuple(entries), images


def answer_key(text: str | None) -> tuple | None:
    """仅消除表示差异，不对等式移项、解集、单位或选项顺序做数学推断。"""
    if not text or not text.strip():
        return None
    key = formal_display_key(text)
    if len(key) == 1 and re.fullmatch(r'[+-]?[0-9]+(?:\.[0-9]+)?|[A-H]', key[0]):
        return ('', _math_key(key[0]), '')
    return key


def formula_key(formulas) -> tuple:
    """独立公式可能承载题干未包含的条件，保留其顺序、重复次数和未知字段。"""
    if formulas is None or formulas == {} or formulas == []:
        return ()
    items = formulas['items'] if isinstance(formulas, dict) and set(formulas) == {'items'} else formulas
    if isinstance(items, list) and all(isinstance(item, str) and item.strip() for item in items):
        return tuple(formal_display_key(item) if re.search(r'\$|\\[()\[\]]', item)
                     else ('', _math_key(item), '') for item in items)
    return ('raw', json.dumps(formulas, ensure_ascii=False, sort_keys=True))


def compatibility_issue(rows: Iterable[Mapping]) -> str | None:
    """一次核对主记录与全部归档别名。空答案不能在两个不同的非空答案间搭桥。"""
    answers, formulas = set(), set()
    for row in rows:
        answer = answer_key(row['answer_text'])
        if answer is not None:
            if not all(answer[1::2]):
                return 'answer_conflict'
            answers.add(answer)
        independent = formula_key(row['formulas'])
        if any(isinstance(item, tuple) and not all(item[1::2]) for item in independent):
            return 'formula_conflict'
        formulas.add(independent)
    if len(answers) > 1:
        return 'answer_conflict'
    if len(formulas) > 1:
        return 'formula_conflict'
    return None


def _option_text_map(options_json) -> dict[str, str]:
    options = options_json
    if isinstance(options, dict):
        if set(options) != {'options'} or not isinstance(options['options'], list):
            return {}
        options = options['options']
    if not isinstance(options, list):
        return {}
    mapping: dict[str, str] = {}
    for index, item in enumerate(options):
        if isinstance(item, str) and index < 8:
            mapping[chr(65 + index)] = item
        elif isinstance(item, dict) and isinstance(item.get('label'), str) and isinstance(item.get('text'), str):
            mapping[item['label']] = item['text']
    return mapping


def stem_option_math_keys(row: Mapping) -> set[tuple]:
    """提取题干与选项中所有有效完整数学段的规范键，仅用于识别纯冗余独立公式。"""
    keys: set[tuple] = set()
    texts: list[str] = []
    stem = row.get('stem_text')
    if isinstance(stem, str) and stem:
        texts.append(stem)
    texts.extend(_option_text_map(row.get('options_json')).values())
    for text in texts:
        parsed = formal_display_key(text)
        for seg in parsed[1::2]:
            if seg:
                keys.add(seg)
    return keys


def effective_formula_key(row: Mapping) -> tuple:
    """过滤仅重复题干/选项完整数学段的独立公式项；未完整命中或附带额外字段的公式原样保留。"""
    formulas = row.get('formulas')
    if formulas is None or formulas == {} or formulas == []:
        return ()
    is_wrapped = isinstance(formulas, dict) and set(formulas) == {'items'}
    items = formulas['items'] if is_wrapped else formulas
    if not (isinstance(items, list) and all(isinstance(item, str) and item.strip() for item in items)):
        return formula_key(formulas)
    present = stem_option_math_keys(row)
    if not present:
        return formula_key(formulas)
    remaining: list[str] = []
    for item in items:
        parsed = (
            formal_display_key(item)
            if re.search(r'\$|\\[()\[\]]', item)
            else ('', _math_key(item), '')
        )
        if len(parsed) == 3 and not parsed[0] and not parsed[2] and parsed[1] and parsed[1] in present:
            continue
        remaining.append(item)
    return formula_key(remaining)


_CHOICE_ANSWER_RE = re.compile(
    r'^\s*\$?\s*([A-H])\s*\$?\s*(?:[.．。、:：]\s*)?(?:[（(](.+?)[）)]\s*)?[.．。]?\s*$',
    re.S,
)


def choice_option_letter(answer_text: str | None, options_json) -> str | None:
    """选择题答案仅含选项字母，或选项字母后附带该选项原文括注时，归约为单字母。"""
    if not answer_text or not answer_text.strip():
        return None
    match = _CHOICE_ANSWER_RE.fullmatch(answer_text.strip())
    if not match:
        return None
    letter, note = match.group(1), match.group(2)
    if note is None:
        return letter
    opt_map = _option_text_map(options_json)
    opt_text = opt_map.get(letter)
    if opt_text is None:
        return None
    note_key = formal_display_key(note)
    opt_key = formal_display_key(opt_text)
    if note_key == opt_key and all(note_key[1::2]):
        return letter
    return None


def extended_compatibility_issue(
    rows: Iterable[Mapping],
    *,
    question_type: object = None,
    options_json: object = None,
) -> str | None:
    """升级版兼容校验：忽略题干内完整数学段的冗余公式，并识别选择题选项原文括注。"""
    qtype = getattr(question_type, 'value', question_type)
    answers, formulas = set(), set()
    for row in rows:
        raw_answer = row.get('answer_text')
        if raw_answer and str(raw_answer).strip():
            eff_qtype = qtype or getattr(row.get('question_type'), 'value', row.get('question_type'))
            eff_opts = options_json if options_json is not None else row.get('options_json')
            letter = choice_option_letter(str(raw_answer), eff_opts) if eff_qtype == 'choice' else None
            if letter is not None:
                answers.add(('choice', letter))
            else:
                answer = answer_key(str(raw_answer))
                if answer is not None:
                    if not all(answer[1::2]):
                        return 'answer_conflict'
                    answers.add(answer)
        independent = effective_formula_key(row)
        if any(isinstance(item, tuple) and not all(item[1::2]) for item in independent):
            return 'formula_conflict'
        formulas.add(independent)
    if len(answers) > 1:
        return 'answer_conflict'
    if len(formulas) > 1:
        return 'formula_conflict'
    return None


def choose(rows):
    """保留一整套原有结果。优先人工和完整双卡，难度票数相同时选靠近中位数的已有档位。"""
    levels = [r['level'] for r in rows if r['level'] in _LEVEL]
    counts = Counter(levels)
    center = median(_LEVEL[label] for label in levels) if levels else 0

    def rank(r):
        return (r['manual'], r['ready'], r['assessed'], r['difficulty'], r['knowledge'], r['linked'], r['edited'], r['has_solution'],
                counts[r['level']], -abs(_LEVEL.get(r['level'], 0) - center),
                bool(r['difficulty_label']), -r['question_number'])

    return max(rows, key=rank)
