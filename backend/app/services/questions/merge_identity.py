"""正式题归并只比较完整可见题面，不使用旧指纹截断过的规范化文本。"""

from collections import Counter
from collections.abc import Iterable, Mapping
from hashlib import sha256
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
_MATH_SPACE_TOKENS = frozenset({r'\,', r'\;', r'\:', r'\!', r'\ ', r'\quad', r'\qquad', r'\ws'})
_DROP_MATH_TOKENS = frozenset({
    r'\left', r'\right', r'\middle', r'\limits', r'\displaystyle', r'\textstyle',
    *_MATH_SPACE_TOKENS,
})
_DIGIT_TOKENS = frozenset('0123456789')
_MATH_PUNCT = str.maketrans('，、；：（）【】．\u3000', ',,;:()[]. ')
_PROSE_NUMBER = re.compile(r'(?<![a-zA-Z0-9_\\.])\d+(?:\.\d+)?(?![a-zA-Z0-9_\\.])')
_UNESCAPED_WS = re.compile(r'(?<!\\)\s+')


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
# 保留 \phi/\varphi、\epsilon/\varepsilon 等可能区分不同变量的字形变体；
# 不去除字体、重音、向量记号，也不据字形推断 i 是虚数单位。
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
    r'\epsilon': 'ε', r'\varepsilon': 'ϵ', r'\zeta': 'ζ', r'\eta': 'η',
    r'\theta': 'θ', r'\iota': 'ι', r'\kappa': 'κ', r'\lambda': 'λ',
    r'\mu': 'μ', r'\nu': 'ν', r'\xi': 'ξ', r'\rho': 'ρ', r'\sigma': 'σ',
    r'\tau': 'τ', r'\upsilon': 'υ', r'\phi': 'φ', r'\varphi': 'ϕ',
    r'\chi': 'χ', r'\psi': 'ψ', r'\omega': 'ω',
    r'\Gamma': 'Γ', r'\Delta': 'Δ', r'\Theta': 'Θ', r'\Lambda': 'Λ',
    r'\Xi': 'Ξ', r'\Pi': 'Π', r'\Sigma': 'Σ', r'\Phi': 'Φ', r'\Psi': 'Ψ', r'\Omega': 'Ω',
}
_ARGUMENTS = {'^': 1, '_': 1, r'\sqrt': 1, r'\frac': 2}
# \begin{cases}/\begin{matrix} 由 _TEX 显式保留 \\ 和 & token，允许内部常规符号归一。
_OPAQUE = re.compile(r'\\(?:text\w*|mbox|verb|operatorname|hbox)\b|%')
_LEGACY_OPAQUE = re.compile(
    r'(?<=\d)(?:\s|\\[,;:! ]|\\q?quad)+(?=\d)|\\(?:text\w*|mbox|verb|operatorname|begin|hbox)\b|%'
)


def _strip_drop_tokens_protect_digits(raw_tokens: list[str]) -> list[str]:
    """去除纯排版/伸缩命令，但在 token 层严格保护夹在两数字间的显式间隔（\frac 单字符双参除外）。"""
    tokens: list[str] = []
    n = len(raw_tokens)
    i = 0
    while i < n:
        tok = raw_tokens[i]
        if tok == r'\digitgap':
            tokens.append('<dgap>')
            i += 1
            continue
        if tok in _DROP_MATH_TOKENS:
            j = i
            has_space = False
            while j < n and (raw_tokens[j] in _DROP_MATH_TOKENS or raw_tokens[j] == r'\digitgap'):
                if raw_tokens[j] in _MATH_SPACE_TOKENS or raw_tokens[j] == r'\digitgap':
                    has_space = True
                j += 1
            if (
                has_space
                and tokens
                and tokens[-1] in _DIGIT_TOKENS
                and j < n
                and raw_tokens[j] in _DIGIT_TOKENS
                and not (len(tokens) >= 2 and tokens[-2] == r'\frac')
            ):
                tokens.append('<dgap>')
            i = j
            continue
        tokens.append(tok)
        i += 1
    return tokens


def _normalize_single_char_args(tokens: list[str], *, strict: bool) -> list[str] | None:
    """仅在明确的参数位置省略单一字符的花括号。不能将 \\sqrt[3]{x}、\\frac{12}{3} 等拆成单字符参数。"""
    result: list[str] = []
    i = 0
    while i < len(tokens):
        token = tokens[i]
        result.append(token)
        i += 1
        for _ in range(_ARGUMENTS.get(token, 0)):
            if i >= len(tokens):
                return None if strict else result
            if (
                tokens[i] == '{'
                and i + 2 < len(tokens)
                and tokens[i + 2] == '}'
                and re.fullmatch('[a-zA-Z0-9]', tokens[i + 1])
            ):
                result.append(tokens[i + 1])
                i += 3
            elif re.fullmatch('[a-zA-Z0-9]', tokens[i]):
                result.append(tokens[i])
                i += 1
            else:
                break
    return result


def _math_key(math: str) -> tuple:
    # 空元组标记无效数学段，正式归并不会接受含此标记的题面。
    if _DELIMITER.search(math):
        return ()
    # 用 lambda 并附加尾空格，既避免 \b 退格字符，又防止与紧邻字母拼成 \blankx。
    math = _UNDERLINE_BLANK.sub(lambda _: r'\blank ', math)
    math_norm = _UNESCAPED_WS.sub(lambda _: r' \ws ', math.translate(_MATH_PUNCT))
    raw_tokens = [_SYMBOLS.get(t, t) for t in _TEX.findall(math_norm)]
    depth = 0
    for token in raw_tokens:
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
    tokens = _strip_drop_tokens_protect_digits(raw_tokens)
    if not tokens:
        return ()
    normalized = _normalize_single_char_args(tokens, strict=True)
    return tuple(normalized) if normalized else ()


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
        elif _LEGACY_OPAQUE.search(math):
            parts.append((math,))
        else:
            parts.append(tuple(r'\frac' if token in (r'\dfrac', r'\tfrac') else token
                               for token in _TEX.findall(math)
                               if token != r'\displaystyle'))
        pos = match.end()
    tail = _plain(text[pos:], formal=formal).strip()
    parts.append(re.sub(r'\s*[.。]$', '', tail).strip() if formal else re.sub(r'[.。]$', '', tail))
    if formal:
        if not all(parts[1::2]):
            return (text, (), '')
        expanded: list = []
        # 统一正文标点，并将孤立无修饰数值提升为数学段（保持 "1 2" != "12"）。
        for idx, segment in enumerate(parts):
            if idx % 2 == 1:
                expanded.append(segment)
                continue
            if _DELIMITER.search(segment):
                return (text, (), '')
            segment = re.sub(r'(?<!\d)。|。(?!\d)', '.', segment)
            segment = re.sub(r'(?<!\d) *\.(?!\d) *', '.', segment)
            segment = re.sub(r' *([,;:!?()]) *', r'\1', segment)
            sub_pos = 0
            for num_match in _PROSE_NUMBER.finditer(segment):
                expanded.append(segment[sub_pos:num_match.start()])
                expanded.append(_math_key(num_match.group(0)))
                sub_pos = num_match.end()
            expanded.append(segment[sub_pos:])

        # 恢复严格交替的 (正文, 数学段, 正文, ...) 奇偶结构。
        norm: list = []
        for item in expanded:
            if isinstance(item, str):
                if norm and isinstance(norm[-1], str):
                    norm[-1] += item
                else:
                    norm.append(item)
            else:
                if not norm:
                    norm.append('')
                elif isinstance(norm[-1], tuple):
                    norm.append('')
                norm.append(item)
        if not norm or isinstance(norm[-1], tuple):
            norm.append('')

        # 仅当两段已平衡数学段之间恰好只有逗号或分号时合并，保持 "$x$ $y$" != "$xy$"。
        coalesced: list = []
        i = 0
        while i < len(norm):
            if (
                len(coalesced) >= 2
                and isinstance(norm[i], tuple)
                and coalesced[-1] in (',', ';')
                and isinstance(coalesced[-2], tuple)
            ):
                sep = coalesced.pop()
                prev_math = coalesced.pop()
                coalesced.append((*prev_math, sep, *norm[i]))
                i += 1
            else:
                coalesced.append(norm[i])
                i += 1
        parts = coalesced
    return (text,) if table else tuple(parts)


def display_key(text: str) -> tuple:
    """旧排版规则继续用于重放已冻结的研究快照。"""
    return _display_key(text, formal=False)


def formal_display_key(text: str) -> tuple:
    """保留数学模式边界、命令、字形变体、分组及独立数字间距。"""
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


def formal_stem_key(text: str | None) -> tuple | None:
    # 纯标点、孤立命令、无内容的填空线不提供可确认同题的题面证据。
    if not text:
        return None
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
    qtype = getattr(row['question_type'], 'value', row['question_type'])
    if not qtype or qtype == 'unknown' or not _has_material(row, images, formal=True):
        return None
    stem = formal_stem_key(row['stem_text'])
    if stem is None:
        return None
    entries = formal_options_key(row['options_json'], choice=qtype == 'choice', images=images)
    if entries is None:
        return None
    return row['subject'], qtype, stem, entries, images


def formal_options_key(options, *, choice: bool, images: tuple = ()) -> tuple | None:
    """保留选项标签、顺序与正文。只有已绑定题图的选项可以缺少文字。"""
    if isinstance(options, dict):
        if set(options) != {'options'} or not isinstance(options['options'], list):
            return None
        options = options['options']
    if options is None:
        options = []
    if not isinstance(options, list) or (choice and len(options) < 2):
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
    return tuple(entries)


def answer_key(text: str | None) -> tuple | None:
    """仅消除表示差异（含无 $ 包裹的纯 LaTeX 答案），不对等式移项、解集或单位做数学推断。"""
    if not text or not text.strip():
        return None
    stripped = re.sub(r'\s*[.。．]$', '', text.strip())
    if stripped and not _DELIMITER.search(stripped) and not re.search(r'[\u3400-\u9fff]', stripped):
        mk = _math_key(stripped)
        if mk:
            return ('', mk, '')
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


def stem_option_math_keys(row: Mapping) -> Counter[tuple]:
    """按原始数学段计数，避免正文数字提升或相邻数学段拼接产生额外抵扣凭证。"""
    keys: Counter[tuple] = Counter()
    texts: list[str] = []
    stem = row.get('stem_text')
    if isinstance(stem, str) and stem:
        texts.append(stem)
    texts.extend(_option_text_map(row.get('options_json')).values())
    for text in texts:
        if _DELIMITER.search(_MATH.sub('', text)):
            continue
        for match in _MATH.finditer(text):
            key = _math_key(next(part for part in match.groups() if part is not None))
            if key:
                keys[key] += 1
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
        match = _MATH.fullmatch(item.strip())
        body = next(part for part in match.groups() if part is not None) if match else item
        key = _math_key(body)
        if key and present[key] > 0:
            present[key] -= 1
            continue
        remaining.append(item)
    return formula_key(remaining)


_CHOICE_PREFIX = r'(?:(?:故?选|答案(?:为|是)?)\s*[:：]?\s*)?'
_CHOICE_ANSWER_PAREN_RE = re.compile(
    r'^\s*' + _CHOICE_PREFIX + r'\$?\s*([A-H])\s*\$?\s*(?:[.．。、:：]\s*)?(?:[（(](.+?)[）)]\s*)?[.．。]?\s*$',
    re.S,
)
_CHOICE_ANSWER_COMMA_RE = re.compile(
    r'^\s*' + _CHOICE_PREFIX + r'\$?\s*([A-H])\s*\$?\s*[，,、:：.．。]\s*(.+?)\s*[.．。]?\s*$',
    re.S,
)
_CHOICE_LEADING_LETTER_RE = re.compile(
    r'^\s*' + _CHOICE_PREFIX + r'\$?\s*([A-H])(?![a-zA-Z])(?:\s*\$)?(?:$|[\s.．。、,，;；:：（(])'
)
_CHOICE_MENTION_RE = re.compile(
    r'(不(?:可|能|应|宜|得)?|未|勿|莫|排除|并非|不是|误|错)?'
    r'(?:故?选|答案(?:为|是)|则为|应选|改选)\s*[:：]?\s*\$?\s*([A-H])(?![a-zA-Z])'
)
_CHOICE_CONTINGENT_RE = re.compile(r'(?:否则|或选|另有限定|待定|无法确定)')


def choice_option_letter(answer_text: str | None, options_json) -> str | None:
    """选择题答案仅含选项字母（可带“选/答案：”前缀），或后附该选项原文括注/逗号说明时，归约为单字母。"""
    if not answer_text or not answer_text.strip():
        return None
    stripped = answer_text.strip()
    match = _CHOICE_ANSWER_PAREN_RE.fullmatch(stripped)
    if match:
        letter, note = match.group(1), match.group(2)
        if note is None:
            return letter
    else:
        match = _CHOICE_ANSWER_COMMA_RE.fullmatch(stripped)
        if not match:
            return None
        letter, note = match.group(1), match.group(2)
    opt_map = _option_text_map(options_json)
    opt_text = opt_map.get(letter)
    if opt_text is None:
        return None
    note_key = answer_key(note)
    opt_key = answer_key(opt_text)
    if note_key is not None and opt_key is not None and note_key == opt_key and all(note_key[1::2]):
        return letter
    return None


def extract_choice_decision(answer_text: str | None, options_json=None) -> tuple[str, str | None]:
    """面向硬拦截的选择题结论识别：区分 empty / single / contingent / unparsed。"""
    if not answer_text or not answer_text.strip():
        return ('empty', None)
    stripped = answer_text.strip()
    direct = choice_option_letter(stripped, options_json)
    if direct is not None and not _CHOICE_CONTINGENT_RE.search(stripped):
        return ('single', direct)

    claimed: set[str] = set()
    lead = _CHOICE_LEADING_LETTER_RE.match(stripped)
    if lead:
        claimed.add(lead.group(1))
    for hit in _CHOICE_MENTION_RE.finditer(stripped):
        neg, letter = hit.groups()
        if not neg:
            claimed.add(letter)

    if len(claimed) > 1:
        return ('contingent', None)
    if len(claimed) == 1:
        if _CHOICE_CONTINGENT_RE.search(stripped):
            return ('contingent', None)
        return ('single', next(iter(claimed)))

    if options_json is not None:
        ans_k = answer_key(stripped)
        if ans_k is not None and all(ans_k[1::2]):
            matched_opts = [
                label
                for label, opt_text in _option_text_map(options_json).items()
                if (ok := answer_key(opt_text)) is not None and all(ok[1::2]) and ok == ans_k
            ]
            if len(matched_opts) == 1 and not _CHOICE_CONTINGENT_RE.search(stripped):
                return ('single', matched_opts[0])
    return ('unparsed', None)


def distinct_choice_letters(
    rows: Iterable[Mapping],
    *,
    question_type: object = None,
    options_json: object = None,
) -> set[str]:
    """提取选择题组内主记录与历史别名所有已确定的选项字母；出现 >=2 个不同字母即构成硬冲突。"""
    qtype = getattr(question_type, 'value', question_type)
    letters: set[str] = set()
    for row in rows:
        eff_qtype = qtype or getattr(row.get('question_type'), 'value', row.get('question_type'))
        if eff_qtype != 'choice':
            continue
        raw = row.get('answer_text')
        if not raw or not str(raw).strip():
            continue
        eff_opts = options_json if options_json is not None else row.get('options_json')
        kind, letter = extract_choice_decision(str(raw), eff_opts)
        if kind == 'single' and letter is not None:
            letters.add(letter)
    return letters


def count_nonempty_answers(rows: Iterable[Mapping]) -> int:
    return sum(1 for row in rows if row.get('answer_text') and str(row['answer_text']).strip())


def has_hard_answer_conflict(
    rows: Iterable[Mapping],
    *,
    question_type: object = None,
    options_json: object = None,
) -> bool:
    """不可由 LLM 豁免的确定性硬冲突：选择题存在异字母、前提分叉答案或无法归约的非一致多答案。"""
    row_list = list(rows)
    qtype = getattr(question_type, 'value', question_type)
    single_letters: set[str] = set()
    nonempty_choice_keys: set[object] = set()
    nonempty_choice_count = 0
    has_unparsed = False
    for row in row_list:
        eff_qtype = qtype or getattr(row.get('question_type'), 'value', row.get('question_type'))
        if eff_qtype != 'choice':
            continue
        raw = row.get('answer_text')
        if not raw or not str(raw).strip():
            continue
        nonempty_choice_count += 1
        eff_opts = options_json if options_json is not None else row.get('options_json')
        kind, letter = extract_choice_decision(str(raw), eff_opts)
        if kind == 'contingent':
            return True
        if kind == 'single' and letter is not None:
            single_letters.add(letter)
        else:
            has_unparsed = True
        ak = answer_key(str(raw))
        nonempty_choice_keys.add(ak if ak is not None else str(raw).strip())
    if len(single_letters) > 1:
        return True
    if has_unparsed and nonempty_choice_count >= 2 and len(nonempty_choice_keys) > 1:
        return True
    return False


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


_SKELETON_PUNCT = str.maketrans("。．，、；：！？（）【】“”‘’\u3000", "..,,;:!?()[]\"\"'' ")
_SKELETON_BLANK = re.compile(
    r"\\underline\s*\{(?:\s|\\(?:q?quad(?![a-zA-Z])|[,;:! ]|hspace\*?\s*\{[^{}]*\}))+\}"
    r"|(?<![\\_])_{3,}"
    r"|\((?:\s|\\(?:q?quad(?![a-zA-Z])|[,;:! ]|hspace\*?\s*\{[^{}]*\}))*\)"
)


def _skeleton_text(text_val: str) -> str:
    """高召回、运算符保真的候选配对骨架（仅用于导入去重阶段配对，不直接作为合并凭证）。"""
    s = (text_val or "").strip().replace("\r\n", "\n").replace(r"\\", "\u2064")
    s = _UNDERLINE_BLANK.sub("□", s)
    s = _DELIMITER.sub("", s.translate(_SKELETON_PUNCT))
    s = _SKELETON_BLANK.sub("□", s)
    s = _UNESCAPED_WS.sub(lambda _: r" \ws ", s)
    raw = [_SYMBOLS.get(tok, tok) for tok in _TEX.findall(s)]
    tokens = _strip_drop_tokens_protect_digits(raw)
    normalized = _normalize_single_char_args(tokens, strict=False) or []
    return "".join(normalized).replace("\u2064", r"\\").removesuffix(".")


def semantic_skeleton_key(row: Mapping, images: tuple) -> str | None:
    """仅用于导入 deduplicating 阶段的候选配对骨架，严格保留运算符、数字间距、字形变体与题图签名。"""
    qtype = getattr(row.get('question_type'), 'value', row.get('question_type'))
    subject = row.get('subject')
    if subject not in ('math', '数学') or not qtype or qtype == 'unknown':
        return None
    if not _has_material(row, images, formal=True):
        return None
    options = row.get('options_json')
    if isinstance(options, dict):
        if set(options) != {'options'} or not isinstance(options['options'], list):
            return None
        options = options['options']
    if options is None:
        options = []
    if not isinstance(options, list) or (qtype == 'choice' and len(options) < 2):
        return None
    bound = {label for label, _ in images if label is not None}
    legacy = all(isinstance(item, str) for item in options)
    if legacy and bound:
        return None
    entries = []
    seen = set()
    for index, item in enumerate(options):
        if legacy:
            label, body = chr(65 + index), item
        elif isinstance(item, dict) and set(item) == {'label', 'text'}:
            label, body = item['label'], item['text']
        else:
            return None
        if not isinstance(label, str) or not re.fullmatch('[A-H]', label) or label in seen:
            return None
        if not isinstance(body, str) or (not body.strip() and label not in bound):
            return None
        seen.add(label)
        entries.append((label, _skeleton_text(body)))
    if not bound.issubset(seen):
        return None
    payload = [subject, qtype, _skeleton_text(row.get('stem_text') or ''), entries, list(images)]
    return sha256(json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode('utf-8')).hexdigest()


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
