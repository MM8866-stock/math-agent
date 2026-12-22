"""只读候选中的短数学表达式。仅接受完整匹配的受限语法，以精确值比较。"""

from fractions import Fraction
import re


# TeX 无花括号时根号和下标只取一个字符，不能把 \sqrt12 当成 \sqrt{12}。
_ROOT = re.compile(
    r'([+-]?)([0-9]{0,8})(?:\\sqrt([0-9]|\{[0-9]{1,6}\})|√([0-9]{1,6}))(?:/([0-9]{1,8}))?'
)
_LOG = re.compile(r'\\log_([0-9]|\{[0-9]{1,8}\})([0-9]{1,12}|\{[0-9]{1,12}\}|\([0-9]{1,12}\))')
_BOUND = r'[+-]?[0-9]{1,12}(?:\.[0-9]{1,12})?'
_INTERVAL = re.compile(rf'([a-zA-Z])∈([\[(])({_BOUND}),({_BOUND})([\])])')
_CHAIN = re.compile(rf'({_BOUND})([<>≤≥])([a-zA-Z])([<>≤≥])({_BOUND})')
_TERM = re.compile(r'([+-]?)([0-9]{0,12})([a-zA-Z]?)')
_RELATION = re.compile(r'([+a-zA-Z0-9-]+)([=<>≤≥])([+a-zA-Z0-9-]+)')
_SWAP = {'<': '>', '>': '<', '≤': '≥', '≥': '≤', '=': '='}


def _root(match: re.Match) -> tuple | Fraction | None:
    sign, coefficient, tex, unicode_root, denominator = match.groups()
    if denominator is not None and int(denominator) == 0:
        return None
    value = Fraction(int(sign + (coefficient or '1')), int(denominator or '1'))
    number = int(tex.strip('{}') if tex else unicode_root)
    if not number or not value:
        return Fraction(0)
    divisor = 2
    while divisor * divisor <= number:
        square = divisor * divisor
        while number % square == 0:
            value *= divisor
            number //= square
        divisor += 1
    return value if number == 1 else ('root', value, number)


def _integer_log(match: re.Match) -> Fraction | None:
    base, argument = (int(x.strip('{}()')) for x in match.groups())
    if base <= 1 or argument <= 0:
        return None
    power = 0
    while argument % base == 0:
        argument //= base
        power += 1
    return Fraction(power) if argument == 1 else None


def _interval(raw: str) -> tuple | None:
    if match := _INTERVAL.fullmatch(raw):
        var, left, low, high, right = match.groups()
        closed_left, closed_right = left == '[', right == ']'
    elif match := _CHAIN.fullmatch(raw):
        low, left, var, right, high = match.groups()
        if left in '>≥' and right in '>≥':
            low, high, left, right = high, low, _SWAP[right], _SWAP[left]
        if left not in '<≤' or right not in '<≤':
            return None
        closed_left, closed_right = left == '≤', right == '≤'
    else:
        return None
    if Fraction(low) < Fraction(high):
        return 'interval', var, Fraction(low), closed_left, Fraction(high), closed_right
    return None


def _linear(match: re.Match) -> tuple | None:
    lhs, op, rhs = match.groups()
    if len(lhs) == len(rhs) == 1 and lhs.isalpha() and rhs.isalpha():
        if lhs > rhs:
            lhs, rhs, op = rhs, lhs, _SWAP[op]
        return 'compare', lhs, op, rhs

    variable = None
    coefficient = constant = 0
    for side, factor in ((lhs, 1), (rhs, -1)):
        pos = 0
        while pos < len(side):
            term = _TERM.match(side, pos)
            sign, digits, letter = term.groups()
            if (pos and not sign) or not (digits or letter):
                return None
            pos = term.end()
            value = factor * int(sign + (digits or '1'))
            if letter:
                if variable is not None and variable != letter:
                    return None
                variable = letter
                coefficient += value
            else:
                constant += value
    if coefficient == 0:
        return None
    return 'linear', variable, _SWAP[op] if coefficient < 0 else op, Fraction(-constant, coefficient)


def _exact_value(raw: str) -> tuple | Fraction | None:
    if match := _ROOT.fullmatch(raw):
        return _root(match)
    if match := _LOG.fullmatch(raw):
        return _integer_log(match)
    if match := _RELATION.fullmatch(raw):
        return _linear(match)
    return _interval(raw)


def mathematical_candidates(tokens: list) -> tuple:
    """只在正文边界内比较整式。未识别片段保留原 token，禁止子式替换或跨段约分。"""
    if not any(t in ('=', '<', '>', '≤', '≥', '∈', r'\sqrt', '√', r'\log') for t in tokens):
        return tuple(tokens)
    result = []
    start = 0
    for i in range(len(tokens) + 1):
        if i < len(tokens):
            t = tokens[i]
            if t is None or len(t) != 1 or not ('\u3400' <= t <= '\u9fff' or t in ':;!?。'):
                continue
        # 中文逗号已被规范成 ","。只移出分句边缘的标点，保留区间、坐标和参数列的内部逗号。
        left = start + int(start < i and tokens[start] == ',')
        right = i - int(left < i and tokens[i - 1] in (',', '.'))
        result.extend(tokens[start:left])
        part = tokens[left:right]
        value = None
        if 0 < len(part) <= 80 and None not in part and '\\' not in part:
            raw = ''.join(part)
            if len(raw) <= 80:
                value = _exact_value(raw)
        if isinstance(value, Fraction) and value.denominator == 1:
            # 同步于正文中的独立十进制整数，仍保留周围的单位和设问。
            result.extend(str(value.numerator))
        elif value is not None:
            result.append(value)
        else:
            result.extend(part)
        result.extend(tokens[right:i])
        if i < len(tokens):
            result.append(tokens[i])
        start = i + 1
    return tuple(result)
