"""批量预演与日常入库共用的题面归一。严格键用于判同，候选键仅用于召回复核。"""

from fractions import Fraction
from itertools import groupby
import re

from app.services.questions.merge_identity import _MATH, _math_key, formal_display_key
from app.services.questions.preview_math import mathematical_candidates


_SEPARATOR = re.compile(r':?-{3,}:?')


def _table_key(text: str) -> tuple | None:
    """仅解析行首尾有竖线且列数一致的表格。歧义时整题保留原文。"""
    if r'\|' in text or '`' in text or any('|' in m[0] for m in _MATH.finditer(text)):
        return None
    blocks = []
    for is_table, lines in groupby(text.split('\n'), key=lambda line: '|' in line):
        if not is_table:
            prose = formal_display_key('\n'.join(lines))
            if not all(prose[1::2]):
                return None
            blocks.append(('prose', preview_display_key(prose)))
            continue

        rows = []
        for line in lines:
            line = line.strip()
            if not (line.startswith('|') and line.endswith('|')):
                return None
            cells = [cell.strip() for cell in line[1:-1].split('|')]
            if len(cells) < 2 or (rows and len(cells) != len(rows[0])):
                return None
            rows.append(cells)
        if len(rows) < 3 or not all(_SEPARATOR.fullmatch(cell) for cell in rows[1]):
            return None
        grid = []
        for n, row in enumerate(rows):
            if n == 1:
                continue  # 表头固定占一行，分隔线长度和对齐方式不影响数据。
            if all(_SEPARATOR.fullmatch(cell) for cell in row):
                return None
            values = []
            for cell in row:
                key = formal_display_key(cell)
                if not all(key[1::2]) or (cell and key == ('',)):
                    return None
                values.append(preview_display_key(key))
            grid.append(tuple(values))
        blocks.append(('table', tuple(grid)))
    return ('markdown', tuple(blocks))


def preview_display_key(key: tuple) -> tuple:
    """统一数学段边界上的答题空位、冒号、括号条件，仍保留正文与公式的交替结构。"""
    if len(key) == 1:
        if '\n' in key[0] and '|' in key[0]:
            return _table_key(key[0]) or key
        return key
    parts = [key[0]]
    for i in range(1, len(key), 2):
        math, tail = key[i], key[i + 1]
        if 'verbatim' in math:
            parts.extend((math, tail))
            continue
        if '⋯' in math:
            math = tuple('…' if token == '⋯' else token for token in math)
        # 只移动完整空位，不改变下标、带内容的下划线或嵌套公式。
        if math == (r'\blank',) or math[-2:] == ('=', r'\blank'):
            math, tail = math[:-1], '___' + tail
        elif math == ('(', ')') or math[-3:] == ('=', '(', ')'):
            math, tail = math[:-2], '()' + tail
        if not math:
            parts[-1] += tail
            continue

        if len(parts) >= 3 and 'verbatim' not in parts[-2]:
            separator = parts[-1]
            if separator in (':', ',', ';'):
                parts[-2:] = [(*parts[-2], separator, *math), tail]
                continue
            if separator == '(' and tail.startswith(')'):
                parts[-2:] = [(*parts[-2], '(', *math, ')'), tail[1:]]
                continue
        parts.extend((math, tail))
    return tuple(parts)


_PLAIN_TEXT = re.compile(r'(?<!\\)\\text\{\s*([a-zA-Z\u3400-\u9fff]+)\s*\}')
_LETTERS = re.compile(r'[a-zA-Z\u3400-\u9fff]')
_NUMBER = re.compile(r'[+-]?[0-9]+(?:\.[0-9]+|/[0-9]+)?')
_TEX_FRACTION = re.compile(r'([+-]?)\\frac([0-9]|\{[+-]?[0-9]+\})([0-9]|\{[+-]?[0-9]+\})')


def _candidate_math(math: tuple) -> tuple:
    # 逗号、分号可能连接多个原样段。每次只重解析单个段，保留所有段间符号。
    if 'verbatim' in math:
        expanded = []
        source = iter(math)
        for token in source:
            if token != 'verbatim':
                expanded.append(token)
                continue
            raw = next(source)
            body, count = _PLAIN_TEXT.subn(r'\\mathrm{\1}', raw)
            parsed = _math_key(body) if count else ()
            expanded.extend(parsed if parsed and 'verbatim' not in parsed else ('verbatim', raw))
        math = tuple(expanded)
    if r'\mathrm' not in math:
        return math
    # 多字母组可能是指数、下标、根号或分数的完整参数。缺少语法树时不拆分。
    has_arguments = any(t in ('^', '_', r'\sqrt', r'\frac') for t in math)
    tokens = []
    i = 0
    while i < len(math):
        if math[i:i + 2] == (r'\mathrm', '{'):
            end = i + 2
            while end < len(math) and _LETTERS.fullmatch(math[end]):
                end += 1
            if end > i + 2 and end < len(math) and math[end] == '}':
                if has_arguments and end > i + 3:
                    tokens.extend(math[i + 1:end + 1])
                else:
                    tokens.extend(math[i + 2:end])
                i = end + 1
                continue
        tokens.append(math[i])
        i += 1
    return tuple(tokens)


def _rational(tokens: tuple) -> Fraction | None:
    """仅比较整个字段就是有理数的写法，不在表达式内部猜测除法范围。"""
    if not tokens or len(tokens) > 80 or tokens[0] not in ('+', '-', r'\frac', *'0123456789'):
        return None
    if None in tokens:
        return None
    raw = ''.join(tokens)
    if len(raw) > 80:
        return None
    if match := _TEX_FRACTION.fullmatch(raw):
        sign, top, bottom = match.groups()
        denominator = int(bottom.strip('{}'))
        if denominator:
            return Fraction(int(top.strip('{}')) * (-1 if sign == '-' else 1), denominator)
    elif _NUMBER.fullmatch(raw):
        if '/' not in raw or int(raw.split('/')[1]):
            return Fraction(raw)
    return None


def _candidate_boundaries(tokens: list) -> list:
    """保留正常的分段和数字间隔，只消去语法已确定的边界。"""
    output = []
    closing = -1
    for i, token in enumerate(tokens):
        if i == closing:
            continue
        # 构造集合时，分隔符后的纯中文说明可能来自 \text，也可能直接写在正文。
        # 只处理完整中文组，不能拆掉指数、分母等数学参数的花括号。
        if token == '{' and i and tokens[i - 1] in ('|', ',', ';'):
            end = i + 1
            while end < len(tokens) and isinstance(tokens[end], str) and re.fullmatch(r'[\u3400-\u9fff]', tokens[end]):
                end += 1
            if end > i + 1 and end < len(tokens) and tokens[end] == '}':
                closing = end
                continue
        if (token == '<dgap>' and i >= 3 and tokens[i - 3:i - 1] == [r'\log', '_']
                and tokens[i - 1] in tuple('23456789')):
            # TeX 无括号下标只取一个字符，后面的数字属于真数。
            continue
        if (token is None and i and tokens[i - 1] in (')', ']') and tokens[i + 1:i + 2] == ['(']):
            # 独立的括号条件：(θ,1) (0≤θ≤π/2)。不连接两个相邻变量或数字。
            condition = tokens[i + 2:i + 82]
            if ')' in condition and any(t in ('<', '>', '≤', '≥') for t in condition[:condition.index(')')]):
                continue
        if token == '。' and tokens[i + 1:i + 9] == [r'\end', '{', *'cases', '}']:
            token = '.'
        output.append(token)
    return output


def _question_wording(tokens: list) -> list:
    """只在复核层对齐常用引导语和提问句式，保留数字、量词、对象与否定词。"""
    if tokens[:2] == ['已', '知'] and ',' in tokens:
        tokens[:2] = ['若']
    if '求' in tokens:
        for i in range(len(tokens) - 1, 0, -1):
            if tokens[i - 1:i + 1] == ['试', '求'] and (i == 1 or tokens[i - 2] in (',', ';', ':')):
                del tokens[i - 1]
        if tokens[-2:] == ['的', '值']:
            start = len(tokens) - 3
            while start >= 0 and not (isinstance(tokens[start], str) and len(tokens[start]) == 1
                                      and '\u3400' <= tokens[start] <= '\u9fff'):
                start -= 1
            if 0 <= start < len(tokens) - 3 and tokens[start] == '求':
                del tokens[-2:]
    if tokens[-1:] == ['?'] and '还' in tokens:
        # “还有几个”与“还剩几个球”仅在题面里已有同一计数单位与对象时配对。
        for i in range(len(tokens) - 4, 0, -1):
            if tokens[i - 1] not in (',', ';', ':') or tokens[i:i + 2] not in (['还', '有'], ['还', '剩']):
                continue
            if tokens[i + 2] != '几':
                continue
            unit, noun = tokens[i + 3], tokens[i + 4:-1]
            if noun and any(tokens[j:j + 1 + len(noun)] == [unit, *noun] for j in range(i)):
                del tokens[i + 4:-1]
            tokens[i + 1] = '剩'
            break
    return tokens


def candidate_display_key(key: tuple) -> tuple:
    """仅作复核候选。保留命令、数字间隔、标点和所有单位，放宽字体和文数分段。"""
    if len(key) == 2 and key[0] == 'markdown':
        blocks = []
        for kind, part in key[1]:
            if kind == 'table':
                part = tuple(tuple(candidate_display_key(cell) for cell in row) for row in part)
            else:
                part = candidate_display_key(part)
            blocks.append((kind, part))
        return ('markdown', tuple(blocks))
    if len(key) == 1 and '\n' in key[0] and '|' in key[0]:
        # 多行题中嵌套绝对值也可能出现表格标记 |-|
        if '|' in _MATH.sub('', key[0]) or '`' in key[0]:
            return key
        key = preview_display_key(formal_display_key(key[0].replace('\n', ' ')))
    tokens = []
    for i, part in enumerate(key):
        if i % 2:
            for token in _candidate_math(part):
                if token == r'\blank':
                    tokens.extend('___')
                else:
                    tokens.append('…' if token == '⋯' else token)
        elif not part and 0 < i < len(key) - 1:
            # 相邻的两个公式段不能拼成另一个数字或标识符。
            tokens.append(None)
        else:
            tokens.extend(part.replace('⋯', '…'))
    normalized = mathematical_candidates(_question_wording(_candidate_boundaries(tokens)))
    value = _rational(normalized) if all(isinstance(t, str) for t in normalized) else None
    return (value,) if value is not None else normalized
