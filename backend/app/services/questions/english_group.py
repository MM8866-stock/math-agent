"""按英语题组转写协议生成只读分区，保留整组原文作为唯一编辑、审核和存储依据。"""

import re


_NUMBER = re.compile(r"^[ \t　]*([1-9][0-9]{0,2})[.．](?![0-9])", re.MULTILINE)
_OPTION = re.compile(r"(?:^[^\S\r\n]*|[^\S\r\n]{2}|\t)([A-H])[.．](?=\s|$)", re.MULTILINE)
_INLINE_OPTION = re.compile(r"(?<!\S)([A-H])[.．](?=\s|$)")
_BLANK = re.compile(r"(?<!_)_{3,}([1-9][0-9]{0,2})_{3,}(?!_)")


def with_english_group(payload: dict) -> dict:
    """只扩展可分区的题面展示副本；不写入候选证据、正式题或组卷快照。"""
    group = parse_english_group(payload.get("english_question_kind"), payload.get("stem_text"))
    return {**payload, "english_group": group} if group is not None else payload


def parse_english_group(kind: object, stem_text: object) -> dict | None:
    """只接受可完整核验的阅读/完形题组。任何歧义都让调用方继续显示完整原文。"""
    if kind not in ("reading_comprehension", "cloze") or not isinstance(stem_text, str):
        return None
    numbers = list(_NUMBER.finditer(stem_text))
    items = []
    passage = ""
    for index, number in enumerate(numbers):
        end = numbers[index + 1].start() if index + 1 < len(numbers) else len(stem_text)
        block = stem_text[number.end():end]
        markers = list(_OPTION.finditer(block))
        # 文章本身可含 1. / 2. 等小标题。首个有局部选项的编号才可能开始题区。
        if not items and not markers:
            continue
        if [m[1] for m in markers] != ["A", "B", "C", "D"]:
            # 旧版完形有整行选项仅隔一个空格的情况。只在已出现选项的题块里核对，
            # 避免把文章中的英文人名缩写（如 Janet B. Jones）解析成选项。
            markers = list(_INLINE_OPTION.finditer(block))
            if [m[1] for m in markers] != ["A", "B", "C", "D"]:
                return None
        if not items:
            passage = stem_text[:number.start()].strip()
            if not passage or _OPTION.search(passage):
                return None
            # 紧邻的前一题只有题干而整组选项缺失时，不能把它折入文章。
            if index and int(numbers[index - 1][1]) + 1 == int(number[1]):
                return None
        elif int(items[-1]["number"]) + 1 != int(number[1]):
            return None
        stem = block[:markers[0].start()].strip()
        if bool(stem) != (kind == "reading_comprehension"):
            return None
        options = []
        for pos, marker in enumerate(markers):
            stop = markers[pos + 1].start() if pos + 1 < len(markers) else len(block)
            text = block[marker.end():stop].strip()
            if not text:
                return None
            options.append({"label": marker[1], "text": text})
        items.append({"number": number[1], "stem": stem, "options": options})
    if not items:
        return None
    if kind == "cloze" and _BLANK.findall(passage) != [item["number"] for item in items]:
        return None
    return {"passage": passage, "items": items}
