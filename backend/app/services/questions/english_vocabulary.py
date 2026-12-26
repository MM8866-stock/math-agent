"""英语正式题题面角色划分、中文注释提取、句子切分与逐次实词还原纯函数模块。"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from functools import cache
import gzip
import hashlib
import json
from pathlib import Path
import re
import threading
from typing import TYPE_CHECKING, Literal

from app.services.questions.english_collocations import (
    CollocationOccurrence,
    extract_sentence_collocations,
    is_preposition_phrase,
)
from app.services.questions.english_group import parse_english_group
from app.services.subjects import is_english_subject

if TYPE_CHECKING:
    from spacy.language import Language
    from spacy.tokens import Doc, Token

# 清洗规则、题面角色划分、词性过滤、显式修正表或固定搭配规则变化时必须递增，驱动幂等重算。
ANALYZER_VERSION = 11

SegmentRole = Literal[
    "passage",
    "item_stem",
    "option",
    "word_bank",
    "given_word",
    "unclassified",
]
VALID_SEGMENT_ROLES: frozenset[str] = frozenset(
    {"passage", "item_stem", "option", "word_bank", "given_word", "unclassified"}
)

CONTENT_POS_TAGS: frozenset[str] = frozenset({"NOUN", "VERB", "ADJ", "ADV"})
EXCLUDED_ENTITY_TYPES: frozenset[str] = frozenset(
    {"PERSON", "GPE", "LOC", "FAC", "NORP"}
)
EXCLUDED_ENGLISH_VOCABULARY_KINDS: frozenset[str] = frozenset(
    {"translation", "guided_writing"}
)

# 仅针对 spaCy en_core_web_sm-3.8.0 已核实的词表/后缀误还原维护显式修正表：
# key 为 (粗词性 POS, 小写原词)，value 为目标小写原形。
LEMMA_OVERRIDES: dict[tuple[str, str], str] = {
    # spaCy 3.8 将形容词比较级 better (JJR) 误还原为副词词根 well，与 best -> good 不一致。
    ("ADJ", "better"): "good",
    # spaCy 3.8 后缀规则将 farthest / furthest 误截断为不存在的 farth / furth。
    ("ADJ", "farthest"): "far",
    ("ADV", "farthest"): "far",
    ("ADJ", "furthest"): "far",
    ("ADV", "furthest"): "far",
    # species（物种）单复数同形；spaCy NNS 规则误去 -s 变为 specie（金属硬币）。
    ("NOUN", "species"): "species",
    # clothes（衣服）为复数形态名词；spaCy NNS 规则误还原为动词 clothe。
    ("NOUN", "clothes"): "clothes",
    # 高中英语词表与现代英语以 data 为独立名词词条，避免归入罕见单数 datum。
    ("NOUN", "data"): "data",
    # spaCy 把 singing / swinging 还原成 singe（烧焦）/ swinge，二者的现在分词实际写作 -eing。
    ("VERB", "singing"): "sing",
    ("VERB", "swinging"): "swing",
    ("VERB", "fling"): "fling",
    ("NOUN", "fling"): "fling",
    # 以 -ics 结尾的学科/不可数名词并非形容词词根的复数。
    ("NOUN", "physics"): "physics",
    ("NOUN", "mathematics"): "mathematics",
    ("NOUN", "economics"): "economics",
    ("NOUN", "politics"): "politics",
    ("NOUN", "electronics"): "electronics",
    # spaCy 3.8 词表将 install 的屈折形还原为罕见单 l 拼写 instal，导致与原形 install 分裂。
    ("VERB", "installed"): "install",
    ("VERB", "installing"): "install",
    ("VERB", "installs"): "install",
}

WordOccurrenceTuple = tuple[str, str, list[str], int]


@dataclass(frozen=True)
class AnalyzedSentence:
    """清洗后的单句结果（sentence_index 在单题内从 0 单调递增）。"""

    sentence_index: int
    segment_role: SegmentRole
    text: str


@dataclass(frozen=True)
class WordTokenOccurrence:
    """单个实词 token 的逐次出现明细（偏移相对所属句子 text）。"""

    sentence_index: int
    char_start: int
    char_end: int
    lemma: str
    pos: str
    surface: str
    segment_role: SegmentRole
    glossed: bool = False
    gloss_text: str | None = None


@dataclass(frozen=True)
class EnglishQuestionAnalysis:
    """单道英语正式题的结构化句子、逐次分词与固定搭配分析结果。"""

    sentences: tuple[AnalyzedSentence, ...]
    word_occurrences: tuple[WordTokenOccurrence, ...]
    collocation_occurrences: tuple[CollocationOccurrence, ...] = ()


@dataclass(frozen=True)
class _RawRoleBlock:
    role: SegmentRole
    text: str
    extract_grammar_given_words: bool = False
    strip_item_or_option_prefixes: bool = True


@dataclass(frozen=True)
class _TrackedSpan:
    start: int
    end: int
    kind: Literal["gloss", "given_word"]
    payload: str | None = None


@dataclass(frozen=True)
class _PreparedSegment:
    role: SegmentRole
    text: str
    spans: tuple[_TrackedSpan, ...]


_DIRECTIONS_FIRST_LINE_RE = re.compile(
    r"^\s*(?:[*_]{1,3}\s*)?directions\s*[:：][^\n]*",
    re.IGNORECASE,
)
_SENTENCE_END_RE = re.compile(r"[.!?。！？][*_\"'”’)\]]*\s*$")
_PASSAGE_HEADING_RE = re.compile(
    r"^\s*(?:\([A-Z]\)|（[A-Z]）|passage\s+[A-Z])\s*(?=\n|$)",
    re.IGNORECASE,
)
_BR_TAG_RE = re.compile(r"<br\s*/?>", re.IGNORECASE)
# Markdown 图片（含受控路径与 alt）不是题面英文，整体去掉，避免路径片段或图注混入词频。
_MD_IMAGE_RE = re.compile(r"!\[[^\]\n]*\]\((?:<[^>\n]*>|[^)\s]*)\)")
_INLINE_HTML_TAG_RE = re.compile(
    r"</?(?:u|b|i|em|strong|span|sub|sup|font|mark)\b(?:\s+[^<>]*)*/?>",
    re.IGNORECASE,
)
_HTML_TAG_RE = re.compile(r"</?[A-Za-z][A-Za-z0-9-]*(?:\s+[^<>]*)*/?>")
_PARA_REF_RE = re.compile(r"[（(]\s*para\.?\s*\d+\s*[）)]", re.IGNORECASE)

# 语法填空提示词不变量：仅当英文括号词形紧跟在空格横线或题号标记之后时才识别为 given_word。
_GRAMMAR_GIVEN_WORD_RE = re.compile(
    r"(?P<blank>_{2,}\s*\d{0,3}\s*_{2,}|_{2,}|\(\s*\d{1,3}\s*\)|（\s*\d{1,3}\s*）"
    r"|(?:^|(?<=[\s\u3000]))\d{1,3}(?=[\s\u3000]*[（(]))"
    r"[\s\u3000]*[（(]\s*(?P<prompt>(?:not\s+)?[A-Za-z][A-Za-z'-]*(?:\s+[A-Za-z][A-Za-z'-]*)?)\s*[）)]"
)

# 原卷紧邻英文词后的中文括号注释（允许闭合强调符/引号或大写缩写括号介入，如 ultraviolet (UV) (紫外线的)）。
_WORD_CJK_GLOSS_RE = re.compile(
    r"(?P<word>[A-Za-z][A-Za-z'-]*)"
    r"(?P<mid>(?:[*_\"'`]+)?(?:[ \t]*\([A-Z]{2,8}\))?[ \t]*)"
    r"(?P<paren>[（(](?P<gloss>[^()（）\n]*[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff][^()（）\n]*)[）)])"
)
_CJK_PAREN_RE = re.compile(
    r"[（(][^()（）\n]*[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff][^()（）\n]*[）)]"
)
_CJK_CHARS_RE = re.compile(
    r"[\u2e80-\u2eff\u3001-\u303f\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]+"
)
_CIRCLED_NUMBER_RE = re.compile(r"[①②③④⑤⑥⑦⑧⑨⑩]")
_BLANK_MARKER_RE = re.compile(
    r"_{2,}\s*\d{0,3}\s*_{2,}|_{2,}|(?<=\u3000)\d{1,3}(?=\u3000)"
)
_MD_TABLE_SEP_OR_HR_RE = re.compile(
    r"^\s*\|?(?:\s*:?-{2,}:?\s*\|)+\s*:?-{2,}:?\s*\|?\s*$"
    r"|^\s*(?:-{3,}|\*{3,}|_{3,})\s*$",
    re.MULTILINE,
)
_MD_HEADING_RE = re.compile(r"^\s*#{1,6}\s+")
_MD_EMPHASIS_RE = re.compile(r"\*{1,3}|`+|~~|(?<!\w)_{1,3}|_{1,3}(?!\w)")
_MULTI_SPACE_RE = re.compile(r"[ \t]{2,}")

_LEADING_QNO_RE = re.compile(r"^\s*\d{1,3}\s*[.．、)）](?!\d)\s*")
_LEADING_OPT_LABEL_RE = re.compile(
    r"^\s*(?:[A-K][.．、)）]|\([A-K]\)|（[A-K]）)(?=\s|$)\s*"
)
_WIDE_INLINE_OPT_SPLIT_RE = re.compile(
    r"(?:[ \t]{2,}|\t)(?=(?:[A-K][.．、)）]|\([A-K]\)|（[A-K]）)(?:\s|$))"
)
_SINGLE_SPACE_ABCD_CHECK_RE = re.compile(
    r"^\s*(?:A[.．、)）]|\(A\))\s+\S.*?\s+(?:B[.．、)）]|\(B\))\s+\S.*?\s+(?:C[.．、)）]|\(C\))\s+\S.*?\s+(?:D[.．、)）]|\(D\))\s+"
)
_SINGLE_SPACE_OPT_SPLIT_RE = re.compile(
    r"\s+(?=(?:[B-K][.．、)）]|\([B-K]\)|（[B-K]）)(?:\s|$))"
)

_WORD_BANK_CELL_RE = re.compile(
    r"^\s*(?:[*_]{1,3}\s*)?(?:(?P<label>[A-K])[.．、)）]|\((?P<p_label>[A-K])\)|（(?P<fw_label>[A-K])）)\s*(?P<entry>.+?)\s*$"
)
_INLINE_BOX_ITEM_RE = re.compile(
    r"(?:^|(?<=\s))(?:[*_]{1,3}\s*)?(?P<label>[A-K])[.．、)）]\s*(?P<entry>\S.*?)(?=(?:\s+[A-K][.．、)）]\s)|$)"
)
_SENT_RESTORE_OPTION_LINE_RE = re.compile(
    r"^\s*(?:[*_]{1,3}\s*)?(?P<label>[A-G])[.．、)）]\s+(?P<entry>\S.+?)\s*$"
)

# 仅保留至少 2 个小写英文字母（允许内部连字符）的词形，排除数字混合项、符号、缩写碎屑及单字母标签。
_VALID_WORD_RE = re.compile(r"^[a-z]{2,}(?:-[a-z]+)*$")
_ASCII_LETTER_RE = re.compile(r"[A-Za-z]")

_NLP_LOCK = threading.Lock()
_NLP_INSTANCE: Language | None = None

_PTB_TO_UPOS: dict[str, str] = {
    "NN": "NOUN",
    "NNS": "NOUN",
    "VB": "VERB",
    "VBD": "VERB",
    "VBG": "VERB",
    "VBN": "VERB",
    "VBP": "VERB",
    "VBZ": "VERB",
    "JJ": "ADJ",
    "JJR": "ADJ",
    "JJS": "ADJ",
    "RB": "ADV",
    "RBR": "ADV",
    "RBS": "ADV",
    "PRP": "PRON",
    "PRP$": "PRON",
    "WP": "PRON",
    "WP$": "PRON",
    "DT": "DET",
    "PDT": "DET",
    "WDT": "DET",
    "CC": "CCONJ",
    "MD": "AUX",
    "TO": "PART",
    "UH": "INTJ",
}
_HYPHEN_PARTICLES = frozenset({"by", "in", "law", "off", "on", "out", "up"})
_UPOS_TO_WN_KEY: dict[str, str] = {
    "NOUN": "noun",
    "VERB": "verb",
    "ADJ": "adj",
    "ADV": "adv",
}
_ISOLATED_LOWER_PROPN_CACHE: dict[str, tuple[str, str, str] | None] = {}
_ISOLATED_TITLE_OPTION_CACHE: dict[str, tuple[str, str, str] | None] = {}


def _get_nlp() -> Language:
    """进程内懒加载并缓存一次 en_core_web_sm（保留 parser 以保证句界与 AUX/VERB 依存区分）。"""
    global _NLP_INSTANCE
    if _NLP_INSTANCE is None:
        with _NLP_LOCK:
            if _NLP_INSTANCE is None:
                import spacy

                _NLP_INSTANCE = spacy.load("en_core_web_sm")
    return _NLP_INSTANCE


def _is_wordnet_attested(nlp: Language, surface: str, upos: str) -> bool:
    """利用 spaCy 内置 WordNet 词形还原表校验小写词形是否具备指定实词词性的词典依据。"""
    wn_pos = _UPOS_TO_WN_KEY.get(upos)
    if wn_pos is None:
        return False
    lemmatizer = nlp.get_pipe("lemmatizer")
    lemma_index = lemmatizer.lookups.get_table("lemma_index")
    lemma_exc = lemmatizer.lookups.get_table("lemma_exc")
    lemma_rules = lemmatizer.lookups.get_table("lemma_rules")
    str_key = nlp.vocab.strings[wn_pos]
    idx_tbl = lemma_index.get(str_key, lemma_index.get(wn_pos, {}))
    exc_tbl = lemma_exc.get(str_key, lemma_exc.get(wn_pos, {}))
    rules_tbl = lemma_rules.get(str_key, lemma_rules.get(wn_pos, []))

    if surface in exc_tbl or surface in idx_tbl:
        return True
    for old_suffix, new_suffix in rules_tbl:
        if surface.endswith(old_suffix):
            candidate = surface[: len(surface) - len(old_suffix)] + new_suffix
            if candidate in idx_tbl:
                return True
    if upos == "ADJ" and surface.startswith("un") and len(surface) >= 5:
        stem = surface[2:]
        if _is_wordnet_attested(nlp, stem, "ADJ") or _is_wordnet_attested(
            nlp, stem, "VERB"
        ):
            return True
    return False


def _recover_isolated_lowercase_propn(
    nlp: Language,
    surface: str,
) -> tuple[str, str, str] | None:
    """为缺失句法上下文而被误标为 PROPN 的全小写孤立词项恢复 (pos, tag, raw_lemma)。"""
    if surface in _ISOLATED_LOWER_PROPN_CACHE:
        return _ISOLATED_LOWER_PROPN_CACHE[surface]

    doc = nlp.make_doc(surface)
    nlp.get_pipe("tok2vec")(doc)
    tagger = nlp.get_pipe("tagger")
    scores = tagger.model.predict([doc])[0][0]
    ranked = sorted(enumerate(scores), key=lambda item: -float(item[1]))
    tag_labels = list(tagger.labels)

    attested_pos = {
        upos
        for upos in ("NOUN", "VERB", "ADJ", "ADV")
        if _is_wordnet_attested(nlp, surface, upos)
    }
    chosen_ptb: str | None = None
    for label_idx, _score in ranked:
        ptb = tag_labels[label_idx]
        if ptb in ("NNP", "NNPS"):
            continue
        upos = _PTB_TO_UPOS.get(ptb)
        if upos is None:
            continue
        if upos not in CONTENT_POS_TAGS:
            # 封闭类代词/功能词（如 theirs -> PRP）无实词词典依据时维持过滤。
            if not attested_pos:
                _ISOLATED_LOWER_PROPN_CACHE[surface] = None
                return None
            continue
        if attested_pos and upos not in attested_pos:
            continue
        chosen_ptb = ptb
        break

    if chosen_ptb is None:
        _ISOLATED_LOWER_PROPN_CACHE[surface] = None
        return None

    doc[0].tag_ = chosen_ptb
    nlp.get_pipe("attribute_ruler")(doc)
    nlp.get_pipe("lemmatizer")(doc)
    recovered = (doc[0].pos_, chosen_ptb, doc[0].lemma_)
    _ISOLATED_LOWER_PROPN_CACHE[surface] = recovered
    return recovered


def _recover_titlecase_single_option(
    nlp: Language,
    raw_word: str,
) -> tuple[str, str, str] | None:
    """对仅因选项首字母大写而被标为专名/实体的孤立单词选项做小写重标与词表核验。"""
    if raw_word in _ISOLATED_TITLE_OPTION_CACHE:
        return _ISOLATED_TITLE_OPTION_CACHE[raw_word]

    lower_word = raw_word.lower()
    lower_doc = nlp(lower_word)
    _merge_hyphen_tokens(lower_doc)
    if len(lower_doc) != 1:
        _ISOLATED_TITLE_OPTION_CACHE[raw_word] = None
        return None
    tok = lower_doc[0]
    # 小写后仍为 PROPN（如 Bob/Ada/Calheta/London）或命中专名实体（含 ORG，如 French/Japanese/Machico）的一律排除；
    # 未在 WordNet 实词表出现的外来专名/品牌名（如 Zimride/Prainha）同样排除。
    if (
        tok.pos_ not in CONTENT_POS_TAGS
        or tok.ent_type_ in (EXCLUDED_ENTITY_TYPES | {"ORG"})
        or not _is_wordnet_attested(nlp, lower_word, tok.pos_)
    ):
        _ISOLATED_TITLE_OPTION_CACHE[raw_word] = None
        return None

    recovered = (tok.pos_, tok.tag_, tok.lemma_)
    _ISOLATED_TITLE_OPTION_CACHE[raw_word] = recovered
    return recovered


def is_english_vocabulary_eligible(
    *,
    subject: object,
    english_question_kind: str | None,
    merged_into_id: object = None,
) -> bool:
    """判断正式题是否纳入英语词汇统计范围。"""
    if merged_into_id is not None:
        return False
    if not is_english_subject(subject):
        return False
    if english_question_kind in EXCLUDED_ENGLISH_VOCABULARY_KINDS:
        return False
    return True


def _normalize_newlines_and_quotes(text: str) -> str:
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    return (
        normalized.replace("\u2018", "'")
        .replace("\u2019", "'")
        .replace("\u201c", '"')
        .replace("\u201d", '"')
    )


def _strip_leading_directions(stem_text: str) -> str:
    """移除题干开头以 Directions: 起始的首段作答说明文字。"""
    match = _DIRECTIONS_FIRST_LINE_RE.match(stem_text)
    if match is None:
        return stem_text
    first_line = match.group(0)
    rest = stem_text[match.end() :]
    if not rest:
        return ""
    if not _SENTENCE_END_RE.search(first_line):
        blank_sep = re.search(r"\n\s*\n", rest)
        if blank_sep is not None:
            between = rest[: blank_sep.start()]
            if not re.search(r"(?m)^\s*(?:[|#]|\d{1,3}[.．]|[A-K][.．])", between):
                return rest[blank_sep.end() :].lstrip()
    return rest.lstrip("\n \t")


def extract_option_texts(options_json: object) -> tuple[str, ...]:
    """从正式题 options_json 提取纯选项正文，忽略选项字母标签。"""
    if options_json is None:
        return ()
    raw_items: Iterable[object]
    if isinstance(options_json, Mapping):
        if isinstance(options_json.get("options"), list):
            raw_items = options_json["options"]
        else:
            raw_items = [
                options_json[key]
                for key in sorted(options_json, key=lambda item: str(item))
            ]
    elif isinstance(options_json, list | tuple):
        raw_items = options_json
    elif isinstance(options_json, str):
        raw_items = [options_json]
    else:
        return ()

    extracted: list[str] = []
    for item in raw_items:
        if isinstance(item, Mapping):
            text_val = item.get("text")
            if isinstance(text_val, str) and text_val.strip():
                extracted.append(text_val.strip())
        elif isinstance(item, str) and item.strip():
            extracted.append(item.strip())
    return tuple(extracted)


def _is_contiguous_labels(labels: list[str], *, min_len: int, max_len: int) -> bool:
    if not (min_len <= len(labels) <= max_len):
        return False
    return labels == [chr(ord("A") + idx) for idx in range(len(labels))]


def _try_partition_vocabulary_bank(body: str) -> list[_RawRoleBlock] | None:
    """按选词填空连续 A..J/K（8~11 项）顶部词框不变量切分 word_bank 与 passage。"""
    lines = body.splitlines()
    idx = 0
    while idx < len(lines):
        stripped = lines[idx].strip()
        if not stripped:
            idx += 1
            continue
        if _PASSAGE_HEADING_RE.match(stripped) or stripped.startswith("#"):
            idx += 1
            continue
        break
    if idx >= len(lines):
        return None

    cells: list[tuple[str, str]] = []
    first = lines[idx].strip()
    if "|" in first:
        while idx < len(lines):
            raw_line = lines[idx].strip()
            if not raw_line:
                if cells:
                    idx += 1
                    break
                idx += 1
                continue
            if "|" not in raw_line:
                break
            if _MD_TABLE_SEP_OR_HR_RE.match(raw_line):
                idx += 1
                continue
            for raw_cell in raw_line.strip("|").split("|"):
                cell = raw_cell.strip()
                if not cell:
                    continue
                m = _WORD_BANK_CELL_RE.match(cell)
                if m is None:
                    return None
                label = m.group("label") or m.group("p_label") or m.group("fw_label")
                entry = _MD_EMPHASIS_RE.sub("", m.group("entry")).strip()
                if not label or not entry:
                    return None
                cells.append((label, entry))
            idx += 1
    else:
        while idx < len(lines):
            raw_line = lines[idx].strip()
            if not raw_line:
                if cells:
                    idx += 1
                    break
                idx += 1
                continue
            normalized_line = raw_line.replace("\u3000", " ")
            matches = list(_INLINE_BOX_ITEM_RE.finditer(normalized_line))
            if not matches or matches[0].start() != 0:
                break
            for m in matches:
                entry = _MD_EMPHASIS_RE.sub("", m.group("entry")).strip()
                if not entry:
                    return None
                cells.append((m.group("label"), entry))
            idx += 1

    labels = [label for label, _ in cells]
    if not _is_contiguous_labels(labels, min_len=8, max_len=11):
        return None
    rest_passage = "\n".join(lines[idx:]).strip()
    if not rest_passage or not _ASCII_LETTER_RE.search(rest_passage):
        return None

    blocks = [
        _RawRoleBlock(
            role="word_bank",
            text=entry,
            strip_item_or_option_prefixes=False,
        )
        for _label, entry in cells
    ]
    blocks.append(_RawRoleBlock(role="passage", text=rest_passage))
    return blocks


def _try_partition_sentence_restoration(body: str) -> list[_RawRoleBlock] | None:
    """按句子还原（六选四/小标题匹配）顶部或底部唯一连续 A..D~G 选项块切分。"""
    nonempty: list[tuple[int, str]] = [
        (i, line) for i, line in enumerate(body.splitlines()) if line.strip()
    ]
    if len(nonempty) < 5:
        return None
    all_lines = body.splitlines()

    # 1. 常规句还原：末尾连续选项行
    tail_opts: list[tuple[str, str]] = []
    tail_first_line_idx: int | None = None
    for line_idx, raw_line in reversed(nonempty):
        m = _SENT_RESTORE_OPTION_LINE_RE.match(raw_line)
        if m is None:
            break
        tail_opts.append((m.group("label"), m.group("entry").strip()))
        tail_first_line_idx = line_idx
    tail_opts.reverse()
    if (
        tail_first_line_idx is not None
        and _is_contiguous_labels(
            [lbl for lbl, _ in tail_opts], min_len=4, max_len=7
        )
    ):
        passage = "\n".join(all_lines[:tail_first_line_idx]).strip()
        if (
            passage
            and _ASCII_LETTER_RE.search(passage)
            and not any(
                _SENT_RESTORE_OPTION_LINE_RE.match(ln)
                for ln in passage.splitlines()
            )
        ):
            blocks = [_RawRoleBlock(role="passage", text=passage)]
            blocks.extend(
                _RawRoleBlock(
                    role="option",
                    text=opt_text,
                    strip_item_or_option_prefixes=False,
                )
                for _lbl, opt_text in tail_opts
            )
            return blocks

    # 2. 小标题匹配型：顶部（跳过可选 Markdown 标题后）连续选项行
    start_pos = 0
    while start_pos < len(nonempty) and (
        nonempty[start_pos][1].strip().startswith("#")
        or _PASSAGE_HEADING_RE.match(nonempty[start_pos][1].strip())
    ):
        start_pos += 1
    head_opts: list[tuple[str, str]] = []
    head_last_line_idx: int | None = None
    for line_idx, raw_line in nonempty[start_pos:]:
        m = _SENT_RESTORE_OPTION_LINE_RE.match(raw_line)
        if m is None:
            break
        head_opts.append((m.group("label"), m.group("entry").strip()))
        head_last_line_idx = line_idx
    if (
        head_last_line_idx is not None
        and _is_contiguous_labels(
            [lbl for lbl, _ in head_opts], min_len=4, max_len=7
        )
    ):
        passage = "\n".join(all_lines[head_last_line_idx + 1 :]).strip()
        if (
            passage
            and _ASCII_LETTER_RE.search(passage)
            and not any(
                _SENT_RESTORE_OPTION_LINE_RE.match(ln)
                for ln in passage.splitlines()
            )
        ):
            blocks = [
                _RawRoleBlock(
                    role="option",
                    text=opt_text,
                    strip_item_or_option_prefixes=False,
                )
                for _lbl, opt_text in head_opts
            ]
            blocks.append(_RawRoleBlock(role="passage", text=passage))
            return blocks

    return None


def _partition_raw_role_blocks(
    stem_text: str | None,
    options_json: object = None,
    *,
    english_question_kind: str | None = None,
) -> list[_RawRoleBlock]:
    """将题干与结构化选项按题型协议确定性地划分为带 segment_role 的原始文本块。"""
    blocks: list[_RawRoleBlock] = []
    if isinstance(stem_text, str) and stem_text.strip():
        if english_question_kind in ("reading_comprehension", "cloze"):
            # 严格复用单一事实源 parse_english_group；返回 None 时显式落为 unclassified。
            group = parse_english_group(english_question_kind, stem_text)
            if group is not None:
                passage = _strip_leading_directions(
                    _normalize_newlines_and_quotes(group["passage"])
                )
                passage = _PASSAGE_HEADING_RE.sub("", passage, count=1).strip()
                if passage:
                    blocks.append(
                        _RawRoleBlock(
                            role="passage",
                            text=passage,
                            strip_item_or_option_prefixes=False,
                        )
                    )
                for item in group["items"]:
                    item_stem = item.get("stem", "")
                    if isinstance(item_stem, str) and item_stem.strip():
                        blocks.append(
                            _RawRoleBlock(
                                role="item_stem",
                                text=_normalize_newlines_and_quotes(item_stem),
                                strip_item_or_option_prefixes=False,
                            )
                        )
                    for opt in item.get("options", ()):
                        opt_text = opt.get("text", "") if isinstance(opt, Mapping) else ""
                        if isinstance(opt_text, str) and opt_text.strip():
                            blocks.append(
                                _RawRoleBlock(
                                    role="option",
                                    text=_normalize_newlines_and_quotes(opt_text),
                                    strip_item_or_option_prefixes=False,
                                )
                            )
            else:
                fallback = _strip_leading_directions(
                    _normalize_newlines_and_quotes(stem_text)
                )
                fallback = _PASSAGE_HEADING_RE.sub("", fallback, count=1).strip()
                if fallback:
                    blocks.append(_RawRoleBlock(role="unclassified", text=fallback))
        else:
            normalized_stem = _strip_leading_directions(
                _normalize_newlines_and_quotes(stem_text)
            )
            normalized_stem = _PASSAGE_HEADING_RE.sub(
                "", normalized_stem, count=1
            ).strip()
            if normalized_stem:
                if english_question_kind == "vocabulary_bank":
                    vb_blocks = _try_partition_vocabulary_bank(normalized_stem)
                    if vb_blocks is not None:
                        blocks.extend(vb_blocks)
                    else:
                        blocks.append(
                            _RawRoleBlock(role="unclassified", text=normalized_stem)
                        )
                elif english_question_kind == "sentence_restoration":
                    sr_blocks = _try_partition_sentence_restoration(normalized_stem)
                    if sr_blocks is not None:
                        blocks.extend(sr_blocks)
                    else:
                        blocks.append(
                            _RawRoleBlock(role="unclassified", text=normalized_stem)
                        )
                elif english_question_kind == "grammar_fill":
                    blocks.append(
                        _RawRoleBlock(
                            role="passage",
                            text=normalized_stem,
                            extract_grammar_given_words=True,
                        )
                    )
                elif english_question_kind == "summary_writing":
                    blocks.append(
                        _RawRoleBlock(role="passage", text=normalized_stem)
                    )
                elif english_question_kind in ("single_choice", "blank_filling"):
                    blocks.append(
                        _RawRoleBlock(role="item_stem", text=normalized_stem)
                    )
                else:
                    blocks.append(
                        _RawRoleBlock(role="unclassified", text=normalized_stem)
                    )

    for opt_text in extract_option_texts(options_json):
        normalized_opt = _normalize_newlines_and_quotes(opt_text).strip()
        if normalized_opt:
            blocks.append(_RawRoleBlock(role="option", text=normalized_opt))
    return blocks


def _project_spans(
    spans: list[_TrackedSpan],
    char_map: list[int],
) -> list[_TrackedSpan]:
    projected: list[_TrackedSpan] = []
    max_len = len(char_map)
    for sp in spans:
        lo = max(0, min(sp.start, max_len))
        hi = max(lo, min(sp.end, max_len))
        kept = [char_map[idx] for idx in range(lo, hi) if char_map[idx] >= 0]
        if kept:
            projected.append(
                _TrackedSpan(
                    start=kept[0],
                    end=kept[-1] + 1,
                    kind=sp.kind,
                    payload=sp.payload,
                )
            )
    return projected


def _apply_regex_tracked(
    text: str,
    spans: list[_TrackedSpan],
    pattern: re.Pattern[str],
    repl: str | Callable[[re.Match[str], int], tuple[str, list[_TrackedSpan], list[tuple[int, int]]]],
) -> tuple[str, list[_TrackedSpan]]:
    """执行正则替换，并通过逐字符坐标映射无损平移既有标注区间。"""
    if not text:
        return text, spans
    matches = list(pattern.finditer(text))
    if not matches:
        return text, spans

    char_map = [-1] * len(text)
    out_parts: list[str] = []
    out_len = 0
    cursor = 0
    added_spans: list[_TrackedSpan] = []

    for m in matches:
        if m.start() > cursor:
            chunk = text[cursor : m.start()]
            for offset in range(len(chunk)):
                char_map[cursor + offset] = out_len + offset
            out_parts.append(chunk)
            out_len += len(chunk)

        if isinstance(repl, str):
            rep_text = repl
            extra_spans: list[_TrackedSpan] = []
            preserved_slices: list[tuple[int, int]] = []
        else:
            rep_text, extra_spans, preserved_slices = repl(m, out_len)

        for orig_rel_pos, rep_rel_pos in preserved_slices:
            char_map[m.start() + orig_rel_pos] = out_len + rep_rel_pos
        added_spans.extend(extra_spans)
        out_parts.append(rep_text)
        out_len += len(rep_text)
        cursor = m.end()

    if cursor < len(text):
        chunk = text[cursor:]
        for offset in range(len(chunk)):
            char_map[cursor + offset] = out_len + offset
        out_parts.append(chunk)

    new_spans = _project_spans(spans, char_map)
    new_spans.extend(added_spans)
    return "".join(out_parts), new_spans


def _slice_tracked(
    text: str,
    spans: list[_TrackedSpan],
    start: int,
    end: int,
) -> tuple[str, list[_TrackedSpan]]:
    sub = text[start:end]
    shifted: list[_TrackedSpan] = []
    for sp in spans:
        s = max(sp.start, start)
        e = min(sp.end, end)
        if e > s:
            shifted.append(
                _TrackedSpan(
                    start=s - start,
                    end=e - start,
                    kind=sp.kind,
                    payload=sp.payload,
                )
            )
    return sub, shifted


def _strip_tracked(text: str, spans: list[_TrackedSpan]) -> tuple[str, list[_TrackedSpan]]:
    if not text:
        return "", []
    ltrim = len(text) - len(text.lstrip())
    rtrim = len(text.rstrip())
    if rtrim <= ltrim:
        return "", []
    return _slice_tracked(text, spans, ltrim, rtrim)


def _split_tracked_by_regex(
    text: str,
    spans: list[_TrackedSpan],
    pattern: re.Pattern[str],
) -> list[tuple[str, list[_TrackedSpan]]]:
    parts: list[tuple[str, list[_TrackedSpan]]] = []
    cursor = 0
    for m in pattern.finditer(text):
        parts.append(_slice_tracked(text, spans, cursor, m.start()))
        cursor = m.end()
    parts.append(_slice_tracked(text, spans, cursor, len(text)))
    return parts


def _clean_role_block_to_prepared_segments(
    block: _RawRoleBlock,
) -> list[_PreparedSegment]:
    """在追踪中文注释与语法填空提示词区间的前提下完成版式清洗。"""
    text = block.text
    spans: list[_TrackedSpan] = []

    text, spans = _apply_regex_tracked(text, spans, _BR_TAG_RE, "\n")
    text, spans = _apply_regex_tracked(text, spans, _MD_IMAGE_RE, " ")
    text, spans = _apply_regex_tracked(text, spans, _INLINE_HTML_TAG_RE, "")
    text, spans = _apply_regex_tracked(text, spans, _HTML_TAG_RE, " ")

    if block.extract_grammar_given_words:
        def _replace_given_word(
            m: re.Match[str], out_pos: int
        ) -> tuple[str, list[_TrackedSpan], list[tuple[int, int]]]:
            prompt = re.sub(r"\s+", " ", m.group("prompt").strip())
            rep = f" ({prompt})"
            extra = [
                _TrackedSpan(
                    start=out_pos + 2,
                    end=out_pos + 2 + len(prompt),
                    kind="given_word",
                    payload=None,
                )
            ]
            return rep, extra, []

        text, spans = _apply_regex_tracked(
            text, spans, _GRAMMAR_GIVEN_WORD_RE, _replace_given_word
        )

    # 中文括号注释必须在剔除中文字符前识别并挂载到紧邻英文词上。
    def _replace_word_gloss(
        m: re.Match[str], out_pos: int
    ) -> tuple[str, list[_TrackedSpan], list[tuple[int, int]]]:
        word = m.group("word")
        mid = m.group("mid")
        gloss = re.sub(r"\s+", " ", m.group("gloss").strip())
        kept_prefix = word + mid
        need_sep = (
            m.end() < len(m.string)
            and m.string[m.end()].isalnum()
            and not kept_prefix.endswith((" ", "\t"))
        )
        rep = kept_prefix + (" " if need_sep else "")
        preserved = [(idx, idx) for idx in range(len(kept_prefix))]
        extra = (
            [
                _TrackedSpan(
                    start=out_pos,
                    end=out_pos + len(word),
                    kind="gloss",
                    payload=gloss,
                )
            ]
            if gloss
            else []
        )
        return rep, extra, preserved

    text, spans = _apply_regex_tracked(
        text, spans, _WORD_CJK_GLOSS_RE, _replace_word_gloss
    )
    text, spans = _apply_regex_tracked(text, spans, _PARA_REF_RE, " ")
    text, spans = _apply_regex_tracked(text, spans, _CJK_PAREN_RE, " ")
    text, spans = _apply_regex_tracked(text, spans, _BLANK_MARKER_RE, " ")
    text, spans = _apply_regex_tracked(text, spans, _CIRCLED_NUMBER_RE, " ")
    text, spans = _apply_regex_tracked(text, spans, re.compile("\u3000"), " ")
    text, spans = _apply_regex_tracked(text, spans, _CJK_CHARS_RE, " ")
    text, spans = _apply_regex_tracked(text, spans, _MD_TABLE_SEP_OR_HR_RE, "\n")
    text, spans = _apply_regex_tracked(text, spans, re.compile(r"\|"), "\n")

    prepared: list[_PreparedSegment] = []
    line_slices = _split_tracked_by_regex(text, spans, re.compile(r"\n"))
    for line_text, line_spans in line_slices:
        line_text, line_spans = _apply_regex_tracked(
            line_text, line_spans, _MD_HEADING_RE, ""
        )
        line_text, line_spans = _strip_tracked(line_text, line_spans)
        if not line_text:
            continue
        line_text, line_spans = _apply_regex_tracked(
            line_text, line_spans, _MD_EMPHASIS_RE, ""
        )
        line_text, line_spans = _strip_tracked(line_text, line_spans)
        if not line_text:
            continue

        if block.strip_item_or_option_prefixes:
            qno_match = _LEADING_QNO_RE.match(line_text)
            if qno_match is not None and qno_match.end() < len(line_text):
                line_text, line_spans = _slice_tracked(
                    line_text, line_spans, qno_match.end(), len(line_text)
                )

            if _LEADING_OPT_LABEL_RE.match(line_text):
                split_re = (
                    _SINGLE_SPACE_OPT_SPLIT_RE
                    if _SINGLE_SPACE_ABCD_CHECK_RE.match(line_text)
                    else _WIDE_INLINE_OPT_SPLIT_RE
                )
                for part_text, part_spans in _split_tracked_by_regex(
                    line_text, line_spans, split_re
                ):
                    part_text, part_spans = _apply_regex_tracked(
                        part_text, part_spans, _LEADING_OPT_LABEL_RE, ""
                    )
                    part_text, part_spans = _apply_regex_tracked(
                        part_text, part_spans, _MULTI_SPACE_RE, " "
                    )
                    part_text, part_spans = _strip_tracked(part_text, part_spans)
                    if part_text and _ASCII_LETTER_RE.search(part_text):
                        prepared.append(
                            _PreparedSegment(
                                role=block.role,
                                text=part_text,
                                spans=tuple(part_spans),
                            )
                        )
                continue

            wide_parts = _split_tracked_by_regex(
                line_text, line_spans, _WIDE_INLINE_OPT_SPLIT_RE
            )
            for idx, (part_text, part_spans) in enumerate(wide_parts):
                if idx > 0:
                    part_text, part_spans = _apply_regex_tracked(
                        part_text, part_spans, _LEADING_OPT_LABEL_RE, ""
                    )
                part_text, part_spans = _apply_regex_tracked(
                    part_text, part_spans, _MULTI_SPACE_RE, " "
                )
                part_text, part_spans = _strip_tracked(part_text, part_spans)
                if part_text and _ASCII_LETTER_RE.search(part_text):
                    prepared.append(
                        _PreparedSegment(
                            role=block.role,
                            text=part_text,
                            spans=tuple(part_spans),
                        )
                    )
        else:
            # 已经由协议解析器拆出的干净块，仅剥离冗余行首标签（如 options_json 中的 "A. xxx"）并折叠多余空格。
            if block.role == "option":
                line_text, line_spans = _apply_regex_tracked(
                    line_text, line_spans, _LEADING_OPT_LABEL_RE, ""
                )
            line_text, line_spans = _apply_regex_tracked(
                line_text, line_spans, _MULTI_SPACE_RE, " "
            )
            line_text, line_spans = _strip_tracked(line_text, line_spans)
            if line_text and _ASCII_LETTER_RE.search(line_text):
                prepared.append(
                    _PreparedSegment(
                        role=block.role,
                        text=line_text,
                        spans=tuple(line_spans),
                    )
                )
    return prepared


def _prepare_segments(
    stem_text: str | None,
    options_json: object = None,
    *,
    english_question_kind: str | None = None,
) -> list[_PreparedSegment]:
    raw_blocks = _partition_raw_role_blocks(
        stem_text,
        options_json,
        english_question_kind=english_question_kind,
    )
    prepared: list[_PreparedSegment] = []
    for block in raw_blocks:
        prepared.extend(_clean_role_block_to_prepared_segments(block))
    return prepared


def extract_english_vocabulary_segments(
    stem_text: str | None,
    options_json: object = None,
    *,
    english_question_kind: str | None = None,
) -> tuple[str, ...]:
    """提取参与词汇统计的全部规范化文本片段（仅题干与选项正文）。"""
    return tuple(
        seg.text
        for seg in _prepare_segments(
            stem_text,
            options_json,
            english_question_kind=english_question_kind,
        )
    )


def prepare_english_vocabulary_text(
    stem_text: str | None,
    options_json: object = None,
    *,
    english_question_kind: str | None = None,
) -> str:
    """生成包含题型分区角色、清洗后正文与中文注释元数据的规范化签名文本。"""
    segments = _prepare_segments(
        stem_text,
        options_json,
        english_question_kind=english_question_kind,
    )
    lines: list[str] = [f"kind={english_question_kind or ''}"]
    for seg in segments:
        span_sig = ";".join(
            f"{sp.kind}:{sp.start}:{sp.end}:{sp.payload or ''}"
            for sp in seg.spans
        )
        lines.append(f"[{seg.role}|{span_sig}]{seg.text}")
    return "\n".join(lines)


def compute_vocabulary_text_hash(
    stem_text: str | None,
    options_json: object = None,
    *,
    english_question_kind: str | None = None,
) -> str:
    """计算参与统计规范化文本（含角色与注释元数据）的 SHA-256 十六进制摘要。"""
    canonical = prepare_english_vocabulary_text(
        stem_text,
        options_json,
        english_question_kind=english_question_kind,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@cache
def _inflections():
    data_dir = Path(__file__).resolve().parents[2] / "data/english"
    with gzip.open(data_dir / "english_inflections.json.gz", "rb") as stream:
        data = json.load(stream)
    with gzip.open(data_dir / "english_audit_lemma_fixes.json.gz", "rb") as stream:
        fixes = json.load(stream)
    return data["ie"], data["comparatives"], frozenset(data["unambiguous"]), fixes


@cache
def _attested_lemmas() -> frozenset[str]:
    """spaCy 内置 WordNet 词表与复判表里确实存在的原形。"""
    index = _get_nlp().get_pipe("lemmatizer").lookups.get_table("lemma_index")
    data_dir = Path(__file__).resolve().parents[2] / "data/english"
    with gzip.open(data_dir / "reviewed_families.json.gz", "rt", encoding="utf-8") as stream:
        words = set(json.load(stream))
    words.update(_inflections()[3].values())
    for pos in _UPOS_TO_WN_KEY.values():
        words.update(index.get(pos, ()))
    return frozenset(words)


def _merge_hyphen_tokens(doc: Doc) -> None:
    """把无空格连写的连字符词并成一个词，并只还原其中发生屈折的部分。"""
    spans: list[tuple[int, int]] = []
    start = 0
    while start < len(doc):
        end = start + 1
        while (
            end + 1 < len(doc)
            and doc[end - 1].is_alpha
            and not doc[end - 1].whitespace_
            and doc[end].text == "-"
            and not doc[end].whitespace_
            and doc[end + 1].is_alpha
        ):
            end += 2
        if end > start + 1:
            spans.append((start, end))
        start = end

    with doc.retokenize() as retokenizer:
        for start, end in spans:
            parts = [doc[i] for i in range(start, end, 2)]
            words = [part.lower_ for part in parts]
            # passers-by、brothers-in-law 的复数落在第一个词上；hands-on 不是这种结构。
            at = len(parts) - 1
            if (
                words[at] in _HYPHEN_PARTICLES
                and words[0].endswith("ers")
                and parts[0].tag_ == "NNS"
            ):
                at = 0
            inflected = parts[at]
            base = _resolve_token_lemma(
                inflected.pos_, inflected.tag_, words[at], inflected.lemma_
            )
            # 作定语的 high-stakes、custom-made 是固定写法，保留原样。
            if doc[start:end].root.dep_ in {"acomp", "amod", "compound", "nmod", "npadvmod"}:
                pass
            elif inflected.tag_ == "NNS":
                words[at] = base
            elif inflected.pos_ == "VERB" and at == len(parts) - 1:
                # well-known 之类的复合形容词不能切回 well-know，仅还原词典里确有的复合动词。
                index = _get_nlp().get_pipe("lemmatizer").lookups.get_table("lemma_index")
                if "-".join([*words[:-1], base]) in index.get("verb", ()):
                    words[at] = base
            head = inflected if inflected.pos_ in CONTENT_POS_TAGS else doc[start:end].root
            retokenizer.merge(
                doc[start:end],
                attrs={"LEMMA": "-".join(words), "POS": head.pos, "TAG": head.tag},
            )


def _resolve_token_lemma(pos: str, tag: str, surface: str, raw_lemma: str) -> str:
    override = LEMMA_OVERRIDES.get((pos, surface))
    if override is not None:
        return override
    lemma = raw_lemma.lower().strip()
    _, _, _, fixes = _inflections()
    if lemma in fixes:
        return fixes[lemma]
    if surface in fixes:
        return fixes[surface]
    if (
        tag in {"VBZ", "NNS", "VBD", "VBN"}
        and surface.endswith(("ies", "ied"))
        and lemma == surface[:-1]
    ):
        # NNS 与 VBZ 在孤立词项上可能互相误标，保留句中词性，仅纠正有词典依据的原形。
        return _inflections()[0].get(lemma, lemma)
    if surface.endswith(("er", "est")) and (not lemma or lemma == surface):
        _, degrees, unambiguous, _ = _inflections()
        if tag in {"JJR", "JJS", "RBR", "RBS"} or surface in unambiguous:
            return degrees.get(surface, lemma or surface)
    # 被标为原级形容词（JJ）的分词形容词（如 interested / surprising）保持原词形，不回退到动词。
    if pos == "ADJ" and tag not in {"JJR", "JJS"}:
        return surface
    # spaCy 对词表外词按后缀规则硬切，会拼出不存在的 -e 原形（storytelle、woode）。
    if (
        lemma.endswith("e")
        and surface.endswith(("ing", "ed"))
        and surface in (lemma + "d", lemma[:-1] + "ing")
        and lemma not in _attested_lemmas()
    ):
        stem = lemma[:-1]
        if stem[-1:] == stem[-2:-1] and stem not in _attested_lemmas():
            stem = stem[:-1]
        return stem if stem in _attested_lemmas() else surface
    return lemma or surface


def _spans_overlapping(
    spans: tuple[_TrackedSpan, ...],
    start: int,
    end: int,
) -> tuple[bool, str | None]:
    is_given_word = False
    gloss_text: str | None = None
    for sp in spans:
        if sp.end <= start or sp.start >= end:
            continue
        if sp.kind == "given_word":
            is_given_word = True
        elif sp.kind == "gloss" and sp.payload:
            gloss_text = sp.payload
    return is_given_word, gloss_text


def _prepositional_participle(token: Token) -> bool:
    """只过滤分词介词；仅有后接介词不足以排除 walking to school 等。"""
    if token.tag_ not in {"VBG", "VBN"}:
        return False
    children = list(token.children)
    if any(
        c.dep_ in {"nsubj", "nsubjpass", "aux", "auxpass", "dobj", "dative", "oprd"}
        for c in children
    ):
        return False
    # 依附在标点上的 prep 是破损挂接（如插入语 originating in ...），不能单独作证。
    if (token.dep_ == "prep" and token.head.pos_ != "PUNCT") or any(
        c.dep_ == "pobj" for c in children
    ):
        return True
    # 残句、并列与状语中的复合介词可能没有 prep 标签。要求相邻介词直接挂接，
    # 并用已有词典核验完整表面形式，不能仅凭 VBG + 介词推断。
    if token.dep_ not in {"ROOT", "conj", "advcl"} or any(
        c.dep_ == "npadvmod" for c in children
    ):
        return False
    if (
        token.dep_ == "conj"
        and token.head.tag_ in {"VBG", "VBN"}
        and any(c.dep_ in {"aux", "auxpass"} for c in token.head.children)
    ):
        return False
    return any(
        c.dep_ == "prep"
        and c.i == token.i + 1
        and is_preposition_phrase(token.lemma_.lower(), f"{token.lower_} {c.lower_}")
        for c in children
    )


def analyze_english_question_content(
    stem_text: str | None,
    options_json: object = None,
    *,
    english_question_kind: str | None = None,
) -> EnglishQuestionAnalysis:
    """对单道英语题执行题面角色划分、中文注释提取、句子切分与逐次实词还原。"""
    prepared = _prepare_segments(
        stem_text,
        options_json,
        english_question_kind=english_question_kind,
    )
    if not prepared:
        return EnglishQuestionAnalysis(sentences=(), word_occurrences=())

    nlp = _get_nlp()
    sentences: list[AnalyzedSentence] = []
    occurrences: list[WordTokenOccurrence] = []
    collocations: list[CollocationOccurrence] = []

    for seg, doc in zip(prepared, nlp.pipe([item.text for item in prepared]), strict=True):
        _merge_hyphen_tokens(doc)
        raw_sents = list(doc.sents) if doc.has_annotation("SENT_START") else [doc[:]]
        for raw_sent in raw_sents:
            raw_slice = doc.text[raw_sent.start_char : raw_sent.end_char]
            if not raw_slice.strip():
                continue
            lead_ws = len(raw_slice) - len(raw_slice.lstrip())
            sent_doc_start = raw_sent.start_char + lead_ws
            sent_doc_end = raw_sent.start_char + len(raw_slice.rstrip())
            sent_text = doc.text[sent_doc_start:sent_doc_end]
            if not sent_text or not _ASCII_LETTER_RE.search(sent_text):
                continue

            sent_idx = len(sentences)
            sentences.append(
                AnalyzedSentence(
                    sentence_index=sent_idx,
                    segment_role=seg.role,
                    text=sent_text,
                )
            )

            non_punct_tokens = [
                tok
                for tok in raw_sent
                if not tok.is_space
                and not tok.is_punct
                and tok.idx >= sent_doc_start
                and tok.idx + len(tok.text) <= sent_doc_end
            ]
            is_single_token_sent = len(non_punct_tokens) == 1
            token_overrides: dict[int, tuple[str, str]] = {}

            for token in non_punct_tokens:
                if token.like_num:
                    continue
                tok_doc_start = token.idx
                tok_doc_end = tok_doc_start + len(token.text)
                surface = token.text.lower()
                if not _VALID_WORD_RE.fullmatch(surface):
                    continue

                is_given_word, gloss_text = _spans_overlapping(
                    seg.spans, tok_doc_start, tok_doc_end
                )
                tok_role: SegmentRole = "given_word" if is_given_word else seg.role
                raw_text = token.text
                orig_is_lower = raw_text.islower()
                is_title_word = (
                    len(raw_text) >= 2
                    and raw_text[0].isupper()
                    and raw_text[1:].islower()
                )

                pos = token.pos_
                tag = token.tag_
                raw_lemma = token.lemma_

                if (
                    is_single_token_sent
                    and tok_role in ("option", "word_bank")
                    and is_title_word
                ):
                    # 孤立单词选项/词框首字母大写无正字法区分度：统一按小写重标并核验 WordNet 实词依据，
                    # 既挽救 Imaginary/Regretful/Popularizing，又剔除被误标为 NOUN/VERB 的外来专名（如 Prainha/Machico/Zimride）。
                    if token.pos_ == "PROPN" and token.ent_type_ in (
                        EXCLUDED_ENTITY_TYPES | {"ORG"}
                    ):
                        continue
                    recovered = _recover_titlecase_single_option(nlp, raw_text)
                    if recovered is None:
                        continue
                    pos, tag, raw_lemma = recovered
                elif pos == "PROPN":
                    if orig_is_lower and (is_single_token_sent or is_given_word):
                        recovered = _recover_isolated_lowercase_propn(nlp, surface)
                        if recovered is None:
                            continue
                        pos, tag, raw_lemma = recovered
                    else:
                        continue
                elif pos not in CONTENT_POS_TAGS:
                    continue
                elif not orig_is_lower and token.ent_type_ in EXCLUDED_ENTITY_TYPES:
                    continue

                lemma = _resolve_token_lemma(pos, tag, surface, raw_lemma)
                if not _VALID_WORD_RE.fullmatch(lemma):
                    continue
                token_overrides[token.i] = (pos, lemma)
                # 搭配识别消费完整句子和修正表，过滤只作用于下方的单词出现记录。
                if _prepositional_participle(token):
                    continue

                char_start = tok_doc_start - sent_doc_start
                char_end = tok_doc_end - sent_doc_start

                occurrences.append(
                    WordTokenOccurrence(
                        sentence_index=sent_idx,
                        char_start=char_start,
                        char_end=char_end,
                        lemma=lemma,
                        pos=pos,
                        surface=surface,
                        segment_role=tok_role,
                        glossed=gloss_text is not None,
                        gloss_text=gloss_text,
                    )
                )

            if not is_single_token_sent:
                collocations.extend(
                    extract_sentence_collocations(
                        raw_sent=raw_sent,
                        sentence_index=sent_idx,
                        sent_doc_start=sent_doc_start,
                        sent_doc_end=sent_doc_end,
                        sent_text=sent_text,
                        segment_role=seg.role,
                        token_overrides=token_overrides or None,
                    )
                )

    return EnglishQuestionAnalysis(
        sentences=tuple(sentences),
        word_occurrences=tuple(occurrences),
        collocation_occurrences=tuple(collocations),
    )


def analyze_english_text(
    stem_text: str | None,
    options_json: object = None,
    *,
    english_question_kind: str | None = None,
) -> list[WordOccurrenceTuple]:
    """基于逐次分词结果折叠生成按 ``(lemma, pos)`` 汇总的 ``[(lemma, pos, surface_forms, count)]``。"""
    analysis = analyze_english_question_content(
        stem_text,
        options_json=options_json,
        english_question_kind=english_question_kind,
    )
    if not analysis.word_occurrences:
        return []

    counts: dict[tuple[str, str], int] = defaultdict(int)
    surfaces: dict[tuple[str, str], set[str]] = defaultdict(set)
    for occ in analysis.word_occurrences:
        key = (occ.lemma, occ.pos)
        counts[key] += 1
        surfaces[key].add(occ.surface)

    return [
        (lemma, pos, sorted(surfaces[(lemma, pos)]), count)
        for (lemma, pos), count in sorted(counts.items())
    ]
