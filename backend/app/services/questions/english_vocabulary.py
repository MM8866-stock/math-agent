"""英语正式题分词、词性过滤与词形还原纯函数模块。"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping
import hashlib
import re
import threading
from typing import TYPE_CHECKING

from app.services.subjects import is_english_subject

if TYPE_CHECKING:
    from spacy.language import Language

# 清洗规则、词性过滤或显式修正表变化时必须递增，驱动幂等重算。
ANALYZER_VERSION = 1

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
_HTML_TAG_RE = re.compile(r"</?[A-Za-z][A-Za-z0-9-]*(?:\s+[^<>]*)*/?>")
_PARA_REF_RE = re.compile(r"[（(]\s*para\.?\s*\d+\s*[）)]", re.IGNORECASE)
_CJK_PAREN_TIGHT_RE = re.compile(
    r"(?<=[A-Za-z])[（(][^()（）A-Za-z]*[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff][^()（）A-Za-z]*[）)](?![A-Za-z])"
)
_CJK_PAREN_RE = re.compile(
    r"[（(][^()（）A-Za-z]*[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff][^()（）A-Za-z]*[）)]"
)
_CJK_CHARS_RE = re.compile(
    r"[\u2e80-\u2eff\u3001-\u303f\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]+"
)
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

# 仅保留至少 2 个小写英文字母（允许内部连字符）的词形，排除数字混合项、符号、缩写碎屑及单字母标签。
_VALID_WORD_RE = re.compile(r"^[a-z]{2,}(?:-[a-z]+)*$")

_NLP_LOCK = threading.Lock()
_NLP_INSTANCE: Language | None = None


def _get_nlp() -> Language:
    """进程内懒加载并缓存一次 en_core_web_sm（保留 parser 以保证 AUX/VERB 依存区分）。"""
    global _NLP_INSTANCE
    if _NLP_INSTANCE is None:
        with _NLP_LOCK:
            if _NLP_INSTANCE is None:
                import spacy

                _NLP_INSTANCE = spacy.load("en_core_web_sm")
    return _NLP_INSTANCE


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


def _strip_leading_directions(stem_text: str) -> str:
    """移除题干开头以 Directions: 起始的首段作答说明文字。"""
    match = _DIRECTIONS_FIRST_LINE_RE.match(stem_text)
    if match is None:
        return stem_text
    first_line = match.group(0)
    rest = stem_text[match.end() :]
    if not rest:
        return ""
    # 若首行尚未以句末标点收束且后续存在空行分段，则将硬换行续行一并视作首段说明剔除。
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


def _clean_block_to_segments(text: str, *, strip_directions: bool) -> list[str]:
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    normalized = (
        normalized.replace("\u2018", "'")
        .replace("\u2019", "'")
        .replace("\u201c", '"')
        .replace("\u201d", '"')
    )
    if strip_directions:
        normalized = _strip_leading_directions(normalized)
        normalized = _PASSAGE_HEADING_RE.sub("", normalized, count=1)

    normalized = _BR_TAG_RE.sub("\n", normalized)
    normalized = _HTML_TAG_RE.sub(" ", normalized)
    normalized = _PARA_REF_RE.sub(" ", normalized)
    normalized = _CJK_PAREN_TIGHT_RE.sub("", normalized)
    normalized = _CJK_PAREN_RE.sub(" ", normalized)
    normalized = _BLANK_MARKER_RE.sub(" ", normalized)
    normalized = normalized.replace("\u3000", " ")
    normalized = _CJK_CHARS_RE.sub(" ", normalized)
    normalized = _MD_TABLE_SEP_OR_HR_RE.sub("\n", normalized)
    # 表格管道符拆分为独立行，避免选词填空词框跨格拼接成伪句干扰词性标注。
    normalized = normalized.replace("|", "\n")

    segments: list[str] = []
    for raw_line in normalized.splitlines():
        line = _MD_HEADING_RE.sub("", raw_line).strip()
        if not line:
            continue
        line = _MD_EMPHASIS_RE.sub("", line).strip()
        if not line:
            continue

        # 剥离行首题号（如 "41.A. relieve" 或 "36. Which of..."）；
        # 若后接选项标签（无空格的 "41.A."），同样顺次暴露 "A. relieve"。
        qno_match = _LEADING_QNO_RE.match(line)
        if qno_match is not None:
            candidate_after_qno = line[qno_match.end() :]
            if candidate_after_qno:
                line = candidate_after_qno

        if _LEADING_OPT_LABEL_RE.match(line):
            if _SINGLE_SPACE_ABCD_CHECK_RE.match(line):
                parts = _SINGLE_SPACE_OPT_SPLIT_RE.split(line)
            else:
                parts = _WIDE_INLINE_OPT_SPLIT_RE.split(line)
            for part in parts:
                cleaned_opt = _LEADING_OPT_LABEL_RE.sub("", part).strip()
                cleaned_opt = re.sub(r"\s+", " ", cleaned_opt)
                if cleaned_opt:
                    segments.append(cleaned_opt)
            continue

        # 非选项起首行中也可能跟有双空格分隔的行内选项，按宽间隔拆分。
        wide_parts = _WIDE_INLINE_OPT_SPLIT_RE.split(line)
        for idx, part in enumerate(wide_parts):
            cleaned_part = (
                _LEADING_OPT_LABEL_RE.sub("", part).strip() if idx > 0 else part.strip()
            )
            cleaned_part = re.sub(r"\s+", " ", cleaned_part)
            if cleaned_part:
                segments.append(cleaned_part)
    return segments


def extract_english_vocabulary_segments(
    stem_text: str | None,
    options_json: object = None,
) -> tuple[str, ...]:
    """提取参与词汇统计的全部规范化文本片段（仅题干与选项正文）。"""
    segments: list[str] = []
    if isinstance(stem_text, str) and stem_text.strip():
        segments.extend(_clean_block_to_segments(stem_text, strip_directions=True))
    for opt_text in extract_option_texts(options_json):
        segments.extend(_clean_block_to_segments(opt_text, strip_directions=False))
    return tuple(segments)


def prepare_english_vocabulary_text(
    stem_text: str | None,
    options_json: object = None,
) -> str:
    """拼接参与统计的规范化文本，供哈希对比与变更判定。"""
    return "\n".join(extract_english_vocabulary_segments(stem_text, options_json))


def compute_vocabulary_text_hash(
    stem_text: str | None,
    options_json: object = None,
) -> str:
    """计算参与统计规范化文本的 SHA-256 十六进制摘要。"""
    canonical = prepare_english_vocabulary_text(stem_text, options_json)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _resolve_token_lemma(pos: str, tag: str, surface: str, raw_lemma: str) -> str:
    override = LEMMA_OVERRIDES.get((pos, surface))
    if override is not None:
        return override
    # 被标为原级形容词（JJ）的分词形容词（如 interested / surprising）保持原词形，不回退到动词。
    if pos == "ADJ" and tag not in {"JJR", "JJS"}:
        return surface
    lemma = raw_lemma.lower().strip()
    return lemma or surface


def analyze_english_text(
    stem_text: str | None,
    options_json: object = None,
) -> list[WordOccurrenceTuple]:
    """对输入英语题干（及可选 options_json）执行分词、过滤与词形还原。

    返回按 ``(lemma, pos)`` 字典序排列的 ``[(lemma, pos, surface_forms, count)]``，
    所有词元与表面形式统一小写。
    """
    segments = extract_english_vocabulary_segments(stem_text, options_json)
    if not segments:
        return []

    nlp = _get_nlp()
    counts: dict[tuple[str, str], int] = defaultdict(int)
    surfaces: dict[tuple[str, str], set[str]] = defaultdict(set)

    for doc in nlp.pipe(segments):
        for token in doc:
            if token.is_space or token.is_punct or token.like_num:
                continue
            pos = token.pos_
            if pos not in CONTENT_POS_TAGS:
                continue
            if token.ent_type_ in EXCLUDED_ENTITY_TYPES:
                continue
            surface = token.text.lower().strip()
            if not _VALID_WORD_RE.fullmatch(surface):
                continue
            lemma = _resolve_token_lemma(pos, token.tag_, surface, token.lemma_)
            if not _VALID_WORD_RE.fullmatch(lemma):
                continue
            key = (lemma, pos)
            counts[key] += 1
            surfaces[key].add(surface)

    return [
        (lemma, pos, sorted(surfaces[(lemma, pos)]), count)
        for (lemma, pos), count in sorted(counts.items())
    ]
