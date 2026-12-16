"""正式题归并只比较完整可见题面，不使用旧指纹截断过的规范化文本。"""

from collections import Counter
import json
import re
from statistics import median


_MATH = re.compile(r'(?<!\\)\$\$(.+?)(?<!\\)\$\$|(?<!\\)\$([^$]+?)(?<!\\)\$|\\\((.+?)\\\)|\\\[(.+?)\\\]', re.S)
_TEX = re.compile(r'\\[a-zA-Z]+|\\.|[^\s]', re.S)
_TEXT_SPACES = re.compile(r'(?<=[\u3400-\u9fff，。；：？！、（）]) +| +(?=[\u3400-\u9fff，。；：？！、（）])')
_LEVEL = {'简单': 1, '中等': 2, '较难': 3, '极难': 4}


def _plain(text: str) -> str:
    text = text.translate(str.maketrans('，；：！？（）．', ',;:!?().'))
    text = re.sub(r'\s+', ' ', text)
    text = _TEXT_SPACES.sub('', text)
    text = re.sub(r'_{3,}', '___', text)
    return text.replace('( )', '()')


def display_key(text: str) -> tuple:
    """保留 TeX 命令边界、大小写、括号、数字和选项顺序；排版命令只在数学模式处理。"""
    text = text.strip().replace('\r\n', '\n')
    if re.search(r'(?m)^\s*\||\|[-: ]+\|', text) and '\n' in text:
        return (text,)
    parts = []
    pos = 0
    for match in _MATH.finditer(text):
        parts.append(_plain(text[pos:match.start()]).strip())
        math = next(x for x in match.groups() if x is not None)
        if re.search(r'(?<=\d)\s+(?=\d)|\\(?:text\w*|mbox|verb|operatorname|begin|hbox)\b|%', math):
            parts.append((math,))
        else:
            parts.append(tuple(r'\frac' if token in (r'\dfrac', r'\tfrac') else token
                               for token in _TEX.findall(math)
                               if token != r'\displaystyle'))
        pos = match.end()
    parts.append(re.sub(r'[.。]$', '', _plain(text[pos:]).strip()))
    return tuple(parts)


def identity(row, images: tuple) -> tuple | None:
    stem = row['stem_text']
    has_main_image = any(label is None for label, _ in images)
    if not stem.strip() or (not has_main_image and re.search(r'如图|下图|图示|上图|见图', stem)):
        return None
    if not has_main_image and '|' not in stem and re.search(r'如表|下表|表格如下', stem):
        return None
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
