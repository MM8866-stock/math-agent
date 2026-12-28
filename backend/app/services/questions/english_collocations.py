"""英语正式题固定搭配与句法句型层识别、确定性归类与词典懒加载模块。"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
import gzip
import json
from pathlib import Path
import sys
import threading
from typing import TYPE_CHECKING, Literal, get_args

if TYPE_CHECKING:
    from spacy.tokens import Span

CollocationCategory = Literal[
    "phrasal_verb",
    "verb_prep",
    "verb_nonfinite",
    "adj_prep",
    "verb_noun",
    "linking",
    "prep_phrase",
    "noun_prep",
    "verb_adj",
    "quantity_time",
    "comparison",
    "other",
]
COLLOCATION_CATEGORIES: tuple[CollocationCategory, ...] = get_args(CollocationCategory)

# 显式停用表：每条写明语言学误报原因，构建期与运行期双重拦截，并配回归单测。
COLLOCATION_STOPLIST: dict[str, str] = {
    "be well": "系动词 be + 表语形容词/副词 well（如 was well enough）在试卷中多为普通自由组合，非习语“保重”。",
    "make it": "使役动词 make + 形式宾语/指代代词 it（如 make it possible / make it go）高频自由共现，无法仅凭双词表层确认为习语“成功做到”。",
    "the more": "定冠词 the + 比较级修饰语（如 the more information）为自由比较结构，非独立固定词条。",
    "and other": "并列连词 and + 限定词/代词 other(s) 的普通并列片段（ECDICT 词条残片）。",
    "and then": "并列连词 and + 时间副词 then 的普通顺承组合（ECDICT 词条残片）。",
    "the same": "定冠词 the + same 的普通名词短语前缀（完整短语 the same as 正常保留）。",
    "be as": "系动词 be + 比较介词/副词 as（如 has been as ...）的自由句法共现。",
    "be there": "系动词 be + 地点/存在副词 there 的普通句法共现。",
    "not suppose to": "否定词 not + 被动结构 supposed to 的词典碎片，完整句型由被动句型层 be supposed to do 承载。",
    "use to be": "ECDICT 收录的 used to be 残片，会遮蔽句型层统一的 used to do。",
}

# 接不带 to 不定式（V sb do）的使役与感官动词封闭集合。
BARE_INF_VERBS: frozenset[str] = frozenset(
    {
        "let",
        "make",
        "help",
        "have",
        "see",
        "hear",
        "watch",
        "feel",
        "notice",
        "observe",
    }
)

# 句法上真正支配“宾语 + 带 to 不定式补足语”（V sb to do）的宾语控制与例外格赋予动词封闭集合，
# 排除 spend / use / take / have / make / find / buy / choose 等后接目的状语或名词修饰不定式的动词。
OBJECT_TO_INF_VERBS: frozenset[str] = frozenset(
    {
        "allow",
        "permit",
        "forbid",
        "ask",
        "tell",
        "order",
        "command",
        "instruct",
        "direct",
        "advise",
        "urge",
        "persuade",
        "convince",
        "encourage",
        "discourage",
        "inspire",
        "motivate",
        "stimulate",
        "challenge",
        "enable",
        "empower",
        "force",
        "compel",
        "drive",
        "push",
        "press",
        "require",
        "expect",
        "want",
        "wish",
        "prefer",
        "like",
        "love",
        "hate",
        "need",
        "help",
        "assist",
        "teach",
        "train",
        "educate",
        "remind",
        "warn",
        "invite",
        "cause",
        "lead",
        "get",
        "tempt",
        "beg",
        "implore",
        "entitle",
        "authorize",
        "appoint",
        "elect",
        "assign",
        "hire",
        "employ",
    }
)

# 支配“宾语 + 现在分词补足语”（V sb doing）的感官、发现与持续使役动词集合。
OBJECT_ING_VERBS: frozenset[str] = frozenset(
    {
        "keep",
        "leave",
        "find",
        "catch",
        "see",
        "hear",
        "watch",
        "feel",
        "notice",
        "observe",
        "spot",
        "smell",
        "have",
        "get",
        "set",
        "start",
        "send",
    }
)

# 支配“宾语 + from + 动名词”（V sth from doing）的阻止与保护类动词封闭集合。
FROM_DOING_VERBS: frozenset[str] = frozenset(
    {
        "prevent",
        "stop",
        "keep",
        "prohibit",
        "forbid",
        "discourage",
        "distract",
        "ban",
        "bar",
        "block",
        "deter",
        "hinder",
        "restrain",
        "save",
        "protect",
        "rescue",
        "dissuade",
        "inhibit",
    }
)

# 高频被动不定式控制句型封闭映射表（动词原形 -> 规范过去分词）。
PASSIVE_TO_INF_VERBS: dict[str, str] = {
    "allow": "allowed",
    "permit": "permitted",
    "forbid": "forbidden",
    "ask": "asked",
    "tell": "told",
    "order": "ordered",
    "instruct": "instructed",
    "advise": "advised",
    "urge": "urged",
    "persuade": "persuaded",
    "encourage": "encouraged",
    "inspire": "inspired",
    "motivate": "motivated",
    "enable": "enabled",
    "force": "forced",
    "compel": "compelled",
    "require": "required",
    "expect": "expected",
    "remind": "reminded",
    "warn": "warned",
    "invite": "invited",
    "teach": "taught",
    "suppose": "supposed",
    "mean": "meant",
}

# 被动疑问词不定式句型封闭映射表（如 be told what to do / be taught how to do）。
PASSIVE_WH_TO_INF_VERBS: dict[str, str] = {
    "tell": "told",
    "teach": "taught",
    "show": "shown",
    "ask": "asked",
    "advise": "advised",
    "remind": "reminded",
    "instruct": "instructed",
    "inform": "informed",
}

# 被动阻止与保护类动名词句型封闭映射表（覆盖 FROM_DOING_VERBS 全部 18 个动词）。
PASSIVE_FROM_DOING_VERBS: dict[str, str] = {
    "prevent": "prevented",
    "stop": "stopped",
    "keep": "kept",
    "prohibit": "prohibited",
    "forbid": "forbidden",
    "discourage": "discouraged",
    "distract": "distracted",
    "ban": "banned",
    "bar": "barred",
    "block": "blocked",
    "deter": "deterred",
    "hinder": "hindered",
    "restrain": "restrained",
    "save": "saved",
    "protect": "protected",
    "rescue": "rescued",
    "dissuade": "dissuaded",
    "inhibit": "inhibited",
}

PARTICLES: frozenset[str] = frozenset(
    {
        "up",
        "down",
        "out",
        "off",
        "in",
        "on",
        "over",
        "away",
        "back",
        "around",
        "about",
        "through",
        "along",
        "aside",
        "by",
        "forward",
        "together",
        "apart",
        "behind",
        "into",
        "onto",
        "upon",
        "across",
    }
)
POSS_TAGS: frozenset[str] = frozenset({"PRP$", "POS"})
LIGHT_LEMMAS: frozenset[str] = frozenset(
    {
        "be",
        "have",
        "do",
        "can",
        "will",
        "would",
        "could",
        "should",
        "may",
        "might",
        "must",
        "not",
        "to",
    }
)

_DEFAULT_DICT_PATH = (
    Path(__file__).resolve().parents[2]
    / "data"
    / "english"
    / "collocations_v1.json.gz"
)
_CURATED_NOUN_PATH = (
    Path(__file__).resolve().parents[2]
    / "data"
    / "english"
    / "curated_noun_phrases.json"
)


@dataclass(frozen=True, slots=True)
class _CuratedNounEntry:
    key: str
    display: str
    surface_first: frozenset[str] | None
    surface_second: frozenset[str] | None


_CURATED_NOUN_LOCK = threading.Lock()
_CURATED_NOUN_INDEX: dict[tuple[str, str], tuple[_CuratedNounEntry, ...]] | None = None


def _get_curated_noun_index() -> dict[tuple[str, str], tuple[_CuratedNounEntry, ...]]:
    """懒加载受控高频双词名词词组白名单。"""
    global _CURATED_NOUN_INDEX
    if _CURATED_NOUN_INDEX is None:
        with _CURATED_NOUN_LOCK:
            if _CURATED_NOUN_INDEX is None:
                buckets: dict[tuple[str, str], list[_CuratedNounEntry]] = defaultdict(list)
                if _CURATED_NOUN_PATH.is_file():
                    for raw in json.loads(_CURATED_NOUN_PATH.read_text(encoding="utf-8")):
                        key = sys.intern(str(raw["key"]))
                        display = str(raw["display"])
                        sf = frozenset(raw["surface_first"]) if raw.get("surface_first") else None
                        ss = frozenset(raw["surface_second"]) if raw.get("surface_second") else None
                        entry = _CuratedNounEntry(
                            key=key,
                            display=key if display == key else display,
                            surface_first=sf,
                            surface_second=ss,
                        )
                        for pair in raw["match"]:
                            buckets[(str(pair[0]), str(pair[1]))].append(entry)
                _CURATED_NOUN_INDEX = {k: tuple(v) for k, v in buckets.items()}
    return _CURATED_NOUN_INDEX


def _extract_curated_noun_phrases(toks: list[_SentToken]) -> list[_CandidateMatch]:
    """仅识别白名单内且满足相邻空格与 amod/compound 依存挂接的双词名词概念。"""
    index = _get_curated_noun_index()
    if not index:
        return []
    matches: list[_CandidateMatch] = []
    for i in range(len(toks) - 1):
        t1, t2 = toks[i], toks[i + 1]
        if t2.char_start != t1.char_end + 1:
            continue
        if t1.pos not in {"ADJ", "NOUN", "PROPN"} or t2.pos not in {"NOUN", "PROPN"}:
            continue
        if t1.head_doc_i != t2.doc_i or t1.dep not in {"amod", "compound"}:
            continue
        cands = index.get((t1.lemma, t2.lemma)) or index.get((t1.lower, t2.lower))
        if not cands:
            continue
        for entry in cands:
            if entry.surface_first and t1.lower not in entry.surface_first:
                continue
            if entry.surface_second and t2.lower not in entry.surface_second:
                continue
            matches.append(
                _CandidateMatch(
                    key=entry.key,
                    display=entry.display,
                    category="other",
                    sources=("curated",),
                    used=(i, i + 1),
                )
            )
            break
    return matches


@dataclass(frozen=True)
class CollocationOccurrence:
    """单条固定搭配或非谓语句型出现明细（偏移相对所属句子 text）。"""

    sentence_index: int
    char_start: int
    char_end: int
    collocation_key: str
    display: str
    category: CollocationCategory
    sources: tuple[str, ...]
    matched_text: str
    segment_role: str


@dataclass(frozen=True, slots=True)
class _CompiledEntry:
    key: str
    display: str
    pattern: tuple[str, ...]
    gloss: str
    category: CollocationCategory
    sources: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class _SentToken:
    text: str
    lower: str
    lemma: str
    pos: str
    tag: str
    dep: str
    head_doc_i: int
    doc_i: int
    char_start: int
    char_end: int


@dataclass(frozen=True, slots=True)
class _CandidateMatch:
    key: str
    display: str
    category: CollocationCategory
    sources: tuple[str, ...]
    used: tuple[int, ...]
    via_optional_be: bool = False


_DICT_LOCK = threading.Lock()
_DICT_INDEX: dict[str, tuple[tuple[_CompiledEntry, tuple[str, ...], bool], ...]] | None = None


def _get_collocation_index() -> dict[str, tuple[tuple[_CompiledEntry, tuple[str, ...], bool], ...]]:
    """进程内懒加载一次编译版固定搭配词典并建立首词根倒排索引。"""
    global _DICT_INDEX
    if _DICT_INDEX is None:
        with _DICT_LOCK:
            if _DICT_INDEX is None:
                with gzip.open(_DEFAULT_DICT_PATH, "rt", encoding="utf-8") as fh:
                    raw_entries: list[dict[str, object]] = json.load(fh).get(
                        "entries", []
                    )
                sources_pool: dict[tuple[str, ...], tuple[str, ...]] = {}
                buckets: dict[
                    str, list[tuple[_CompiledEntry, tuple[str, ...], bool]]
                ] = defaultdict(list)
                while raw_entries:
                    raw = raw_entries.pop()
                    key = str(raw["k"])
                    display = str(raw["d"])
                    if key in COLLOCATION_STOPLIST or display in COLLOCATION_STOPLIST:
                        continue
                    pat = tuple(sys.intern(str(tok)) for tok in raw["p"])  # type: ignore[union-attr]
                    if len(pat) < 2 or pat[0].startswith("$"):
                        continue
                    src_raw = tuple(sys.intern(str(s)) for s in raw["s"])  # type: ignore[union-attr]
                    src_tuple = sources_pool.setdefault(src_raw, src_raw)
                    interned_key = sys.intern(key)
                    entry = _CompiledEntry(
                        key=interned_key,
                        display=interned_key if display == key else display,
                        pattern=pat,
                        gloss=str(raw.get("z") or ""),
                        category=sys.intern(str(raw["c"])),  # type: ignore[arg-type]
                        sources=src_tuple,
                    )
                    buckets[pat[0]].append((entry, pat, False))
                    # 系动词 be 起首的三词及以上条目允许在缩略分词从句中省略 be（如 tissue associated with ...）。
                    if (
                        pat[0] == "be"
                        and len(pat) > 2
                        and not pat[1].startswith("$")
                    ):
                        buckets[pat[1]].append((entry, pat[1:], True))
                _DICT_INDEX = {k: tuple(v) for k, v in buckets.items()}
    return _DICT_INDEX


def is_preposition_phrase(lemma: str, surface: str) -> bool:
    """仅核对词典明确收录的介词短语原写法，不将同原形的动词用法混入。"""
    return any(
        entry.category == "prep_phrase" and entry.display == surface
        for entry, _, _ in _get_collocation_index().get(lemma, ())
    )


def dictionary_gloss(key: str) -> str:
    """仅返回词典自带释义。纯句法模式与部分 Wiktionary 词条没有中文释义。"""
    return next((e.gloss for e, _, _ in _get_collocation_index().get(key.split()[0], ())
                 if e.key == key), "")


def _shared_conj_head(head: _SentToken, child: _SentToken, toks: list[_SentToken]) -> bool:
    return (
        head.dep == "conj" and child.dep == "prep" and child.head_doc_i == head.head_doc_i
        and any(t.doc_i == head.head_doc_i and t.pos == head.pos for t in toks)
    )


def _match_at(
    toks: list[_SentToken],
    start: int,
    pat: tuple[str, ...],
    entry: _CompiledEntry,
    *,
    via_optional_be: bool,
) -> tuple[int, ...] | None:
    """在句子 token 序列的 start 下标尝试匹配单个模式，成功返回锚点与槽位 token 下标序列。"""
    pos = start
    used: list[int] = []
    verb_i: int | None = None
    object_head: _SentToken | None = None

    for k, pat_tok in enumerate(pat):
        if pos >= len(toks):
            return None
        if not pat_tok.startswith("$"):
            val = pat_tok
            # be 后允许插入至多 2 个副词或否定小品词（如 are even able to / was closely associated with）
            if k > 0 and pat[k - 1] == "be":
                skip = 0
                while (
                    pos < len(toks)
                    and toks[pos].pos in ("ADV", "PART")
                    and toks[pos].lemma != val
                    and skip < 2
                ):
                    pos += 1
                    skip += 1

            # 语法填空括号提示词（如 "(pick) up"）可能紧跟右括号 ")"，跳过该右括号再检查小品词或介词
            if (
                verb_i is not None
                and k == 1
                and pos < len(toks)
                and toks[pos].text == ")"
            ):
                pos += 1
                if pos >= len(toks):
                    return None

            # 动词 + 小品词：允许中间插入至多 3 个词（如 picked it up），但小品词须依存于该动词（dep=prt）
            if (
                k == 1
                and val in PARTICLES
                and verb_i is not None
            ):
                matched_prt: int | None = None
                for gap in range(4):
                    p = pos + gap
                    if p < len(toks) and toks[p].lemma == val:
                        if gap == 0 or (
                            toks[p].dep == "prt"
                            and toks[p].head_doc_i == toks[verb_i].doc_i
                        ):
                            matched_prt = p
                            break
                if matched_prt is None:
                    return None
                pos = matched_prt

            # 动词与后续介词之间允许至多 2 个副词（如 listened carefully to / looks more like）
            if (
                verb_i is not None
                and k == 1
                and pos < len(toks)
                and toks[pos].lemma != val
            ):
                skip = 0
                while (
                    pos < len(toks)
                    and toks[pos].pos == "ADV"
                    and toks[pos].lemma != val
                    and skip < 2
                ):
                    pos += 1
                    skip += 1

            if pos >= len(toks) or toks[pos].lemma != val:
                return None

            # 省略系动词 be 的缩略匹配仅允许形容词或过去分词（如 associated with），禁止命中主动谓语 associates with。
            if k == 0 and via_optional_be:
                if toks[pos].pos != "ADJ" and toks[pos].tag != "VBN":
                    return None

            # 分词介词词头（according to / based on）必须以分词原词出现，排除主动动词变形。
            if k == 0 and entry.display == "according to" and toks[pos].lower != "according":
                return None
            if k == 0 and entry.display == "based on" and toks[pos].lower != "based":
                return None

            if k == 0 and not via_optional_be and toks[pos].pos == "VERB" and val != "be":
                verb_i = pos

            # 宾语内部的 of 等修饰语不能充当动词配价。并列共享仅允许同词性的直接并列中心。
            if object_head is not None and verb_i is not None and toks[pos].lower == "to" and toks[pos].dep == "aux":
                # 不定式由完整句型层处理，不能把目的状语当作介词宾语。
                return None
            if (
                verb_i is not None
                and k >= 1
                and toks[pos].pos in ("ADP", "ADV")
                and (pat[k - 1].startswith("$") or k == 1)
            ):
                head_doc_i = toks[pos].head_doc_i
                # 介词可挂在显式宾语上。普通名词内部的 of 短语不能据此充当动词配价。
                attached_to_object = object_head is not None and head_doc_i == object_head.doc_i
                if attached_to_object and val == "of" and object_head.pos == "NOUN":
                    if pat[k - 1] == "$STH":
                        return None
                if toks[pos].dep == "agent" or (
                    head_doc_i != toks[verb_i].doc_i
                    and not _shared_conj_head(toks[verb_i], toks[pos], toks)
                    and not attached_to_object
                ):
                    return None

            used.append(pos)
            pos += 1
        elif pat_tok in ("$SB", "$STH"):
            nxt = pat[k + 1] if k + 1 < len(pat) else None
            if nxt is None:
                if toks[pos].pos in ("NOUN", "PRON", "PROPN", "DET", "ADJ", "NUM"):
                    used.append(pos)
                    pos += 1
                    continue
                return None
            if nxt.startswith("$"):
                return None
            matched_next: int | None = None
            for span in range(1, 5):
                p = pos + span
                if p < len(toks) and toks[p].lemma == nxt:
                    # 介词起首模式的槽位是介词宾语，如 with these facts in mind。
                    anchor = toks[verb_i] if verb_i is not None else toks[used[-1]]
                    roles = {"pobj"} if anchor.pos == "ADP" else {"dobj", "dative"}
                    object_head = next((
                        t for t in toks[pos:p] if t.pos in {"NOUN", "PRON", "PROPN"}
                        and t.dep in roles and t.head_doc_i == anchor.doc_i
                    ), None)
                    if object_head is not None:
                        matched_next = p
                        break
            if matched_next is None:
                return None
            pos = matched_next
        elif pat_tok == "$POSS":
            if toks[pos].tag in POSS_TAGS:
                used.append(pos)
                pos += 1
            elif pos + 1 < len(toks) and toks[pos + 1].tag == "POS":
                used.extend((pos, pos + 1))
                pos += 2
            else:
                return None
        elif pat_tok == "$SELF":
            if toks[pos].lemma.endswith(("self", "selves")):
                used.append(pos)
                pos += 1
            else:
                return None
        elif pat_tok == "$DOING":
            if toks[pos].tag == "VBG":
                used.append(pos)
                pos += 1
            else:
                return None
    return tuple(used)


def _extract_structural_matches(toks: list[_SentToken]) -> list[_CandidateMatch]:
    """提取非谓语句法结构搭配（V to do / V sb to do / V doing / V oneself doing / V sb do / V sth from doing）。"""
    matches: list[_CandidateMatch] = []
    for v_idx, v in enumerate(toks):
        if v.pos != "VERB":
            continue
        has_passive = any(
            t.head_doc_i == v.doc_i and t.dep in ("auxpass", "nsubjpass")
            for t in toks
        )
        kids = [
            (t_idx, t)
            for t_idx, t in enumerate(toks)
            if t.head_doc_i == v.doc_i and t_idx != v_idx
        ]
        obj_pair = next(
            (
                (t_idx, t)
                for t_idx, t in kids
                if t.dep in ("dobj", "dative")
            ),
            None,
        )
        be_auxpass_idx = next(
            (t_idx for t_idx, t in kids if t.dep == "auxpass" and t.lemma == "be"),
            None,
        )
        be_part = (be_auxpass_idx,) if be_auxpass_idx is not None else ()
        # spaCy 偶将 Having 还原为 having 而非 have，按小写词形判断完成时助动词。
        has_have_aux = any(
            t.dep == "aux" and (t.lemma == "have" or t.lower in {"have", "has", "had", "having", "'ve", "'d"})
            for _, t in kids
        )
        has_active_subj = any(t.dep in ("nsubj", "csubj") for _, t in kids)
        is_reduced_passive = (
            v.tag == "VBN"
            and v.dep in {"advcl", "acl"}
            and not has_have_aux
            and not has_active_subj
            and obj_pair is None
        )
        is_passive_vbn = v.tag == "VBN" and (has_passive or is_reduced_passive)

        # 1. V sth from doing（如 prevents the virus from fluorescing -> prevent sth from doing）
        if not has_passive and v.lemma in FROM_DOING_VERBS and obj_pair is not None:
            obj_idx, obj_tok = obj_pair
            for prep_idx, prep_tok in enumerate(toks):
                if (
                    prep_idx > v_idx
                    and prep_tok.lemma == "from"
                    and prep_tok.dep == "prep"
                    and prep_tok.head_doc_i in (v.doc_i, obj_tok.doc_i)
                ):
                    vbg_idx = next(
                        (
                            x_idx
                            for x_idx, x_tok in enumerate(toks)
                            if x_tok.head_doc_i == prep_tok.doc_i
                            and x_tok.dep in ("pcomp", "pobj")
                            and x_tok.tag == "VBG"
                        ),
                        None,
                    )
                    if vbg_idx is not None:
                        canon = f"{v.lemma} sth from doing"
                        used = tuple(sorted({v_idx, obj_idx, prep_idx, vbg_idx}))
                        matches.append(
                            _CandidateMatch(
                                key=canon,
                                display=canon,
                                category="verb_nonfinite",
                                sources=("structure",),
                                used=used,
                            )
                        )
                        break

        # 1b. 被动 be V-en from doing（含缩略被动，如 prevented from participating / forbidden from using）
        if is_passive_vbn and v.lemma in PASSIVE_FROM_DOING_VERBS and obj_pair is None:
            for prep_idx, prep_tok in enumerate(toks):
                if (
                    prep_idx > v_idx
                    and prep_tok.lemma == "from"
                    and prep_tok.dep == "prep"
                    and prep_tok.head_doc_i == v.doc_i
                ):
                    vbg_idx = next(
                        (
                            x_idx
                            for x_idx, x_tok in enumerate(toks)
                            if x_tok.head_doc_i == prep_tok.doc_i
                            and x_tok.dep in ("pcomp", "pobj")
                            and x_tok.tag == "VBG"
                        ),
                        None,
                    )
                    if vbg_idx is not None:
                        canon = f"be {PASSIVE_FROM_DOING_VERBS[v.lemma]} from doing"
                        used = tuple(sorted({*be_part, v_idx, prep_idx, vbg_idx}))
                        matches.append(
                            _CandidateMatch(
                                key=canon,
                                display=canon,
                                category="verb_nonfinite",
                                sources=("structure",),
                                used=used,
                            )
                        )
                        break

        # 2. V to do / V sb to do / V doing / V oneself doing / V sb do / V sth doing / 被动控制不定式
        for c_idx, c in kids:
            if c.dep not in ("xcomp", "ccomp", "advcl"):
                continue
            if c.dep == "advcl" and not (
                is_passive_vbn and v.lemma in PASSIVE_WH_TO_INF_VERBS
            ):
                continue
            is_copula_inf = c.pos == "AUX" and c.lemma == "be" and c.tag == "VB"
            if c.pos != "VERB" and not (
                is_copula_inf
                and c.dep == "xcomp"
                and (
                    (
                        is_passive_vbn
                        and (
                            v.lemma in PASSIVE_TO_INF_VERBS
                            or v.lemma in PASSIVE_WH_TO_INF_VERBS
                        )
                    )
                    or v.lemma in {"use", "go"}
                )
            ):
                continue
            to_idx = next(
                (
                    t_idx
                    for t_idx, t in enumerate(toks)
                    if t.head_doc_i == c.doc_i
                    and t.dep in ("aux", "mark")
                    and t.lemma == "to"
                ),
                None,
            )
            subj_pair = next(
                (
                    (t_idx, t)
                    for t_idx, t in enumerate(toks)
                    if t.head_doc_i == c.doc_i
                    and t.dep == "nsubj"
                    and v_idx < t_idx < c_idx
                ),
                None,
            )
            o_pair = (
                obj_pair
                if (obj_pair is not None and obj_pair[0] < c_idx)
                else subj_pair
            )

            if c.dep == "ccomp":
                is_reflexive_ing = (
                    to_idx is None
                    and c.tag == "VBG"
                    and o_pair is not None
                    and o_pair[1].lemma.endswith(("self", "selves"))
                )
                is_bare_inf = (
                    to_idx is None
                    and c.tag == "VB"
                    and o_pair is not None
                    and v.lemma in BARE_INF_VERBS
                )
                if not is_reflexive_ing and not is_bare_inf:
                    continue

            if to_idx is None and c.dep == "advcl":
                continue

            if to_idx is not None:
                # 排除显式目的连词短语 in order to / so as to
                if to_idx >= 2 and (
                    (
                        toks[to_idx - 2].lemma == "in"
                        and toks[to_idx - 1].lemma == "order"
                    )
                    or (
                        toks[to_idx - 2].lemma == "so"
                        and toks[to_idx - 1].lemma == "as"
                    )
                ):
                    continue
                # 识别独立成义的疑问词不定式结构（主动 know what/how to do 与被动 be told what to do）。
                wh_pair = next(
                    (
                        (t_idx, t)
                        for t_idx, t in enumerate(toks)
                        if v_idx < t_idx < to_idx
                        and t.head_doc_i == c.doc_i
                        and t.lower in {"how", "what", "where", "when", "who", "whom", "which", "whether"}
                    ),
                    None,
                )
                if is_passive_vbn and v.lemma != "be":
                    if obj_pair is not None:
                        continue
                    if wh_pair is not None and c.dep in ("xcomp", "advcl"):
                        wh_idx, wh_tok = wh_pair
                        if v.lemma not in PASSIVE_WH_TO_INF_VERBS:
                            continue
                        canon = f"be {PASSIVE_WH_TO_INF_VERBS[v.lemma]} {wh_tok.lower} to do"
                        used = tuple(sorted({*be_part, v_idx, wh_idx, to_idx, c_idx}))
                    elif c.dep == "xcomp" and v.lemma in PASSIVE_TO_INF_VERBS:
                        canon = f"be {PASSIVE_TO_INF_VERBS[v.lemma]} to do"
                        used = tuple(sorted({*be_part, v_idx, to_idx, c_idx}))
                    else:
                        continue
                elif has_passive or v.lemma == "be":
                    continue
                # 排除非封闭集内的缩略被动分词（如 "techniques used by theme parks to make..."）。
                elif v.tag == "VBN" and v.dep in {"acl", "amod", "advcl"}:
                    continue
                elif wh_pair is not None:
                    wh_idx, wh_tok = wh_pair
                    if o_pair is None:
                        canon = f"{v.lemma} {wh_tok.lower} to do"
                        used = tuple(sorted({v_idx, wh_idx, to_idx, c_idx}))
                    elif (
                        v.lemma in {"tell", "teach", "show", "ask", "advise", "remind", "instruct", "inform", "explain"}
                        and o_pair[0] < wh_idx
                    ):
                        canon = f"{v.lemma} sb {wh_tok.lower} to do"
                        used = tuple(sorted({v_idx, o_pair[0], wh_idx, to_idx, c_idx}))
                    else:
                        continue
                elif o_pair is not None:
                    # 仅限宾语控制/例外格赋予动词封闭集合，杜绝 spend money to revive / use images to illustrate 等目的状语误判。
                    if v.lemma not in OBJECT_TO_INF_VERBS:
                        continue
                    canon = f"{v.lemma} sb to do"
                    used = tuple(sorted({v_idx, o_pair[0], to_idx, c_idx}))
                elif v.lemma == "use":
                    # 仅在过去式 used to do 或 did (not) use to do 且中间仅允许否定词时识别为固定句型；
                    # 排除定语从句前置宾语（如 "fur that birds use to build..."）。
                    gap_tokens = toks[v_idx + 1 : to_idx]
                    only_negation = all(t.lower in {"not", "n't", "never"} for t in gap_tokens)
                    has_did_aux = any(
                        t.dep == "aux" and t.lemma == "do" and t.tag == "VBD"
                        for _, t in kids
                    )
                    if only_negation and ((v.lower == "used" and v.tag == "VBD") or (v.lower == "use" and has_did_aux)):
                        canon = "used to do"
                        used = tuple(sorted({v_idx, to_idx, c_idx}))
                    else:
                        continue
                elif v.lemma == "go" and v.lower == "going" and v.tag == "VBG":
                    be_pair = next(
                        ((t_idx, t) for t_idx, t in kids if t.dep == "aux" and t.lemma == "be"),
                        None,
                    )
                    if be_pair is not None:
                        canon = "be going to do"
                        used = tuple(sorted({be_pair[0], v_idx, to_idx, c_idx}))
                    else:
                        continue
                else:
                    if is_copula_inf:
                        continue
                    canon = f"{v.lemma} to do"
                    used = tuple(sorted({v_idx, to_idx, c_idx}))
            elif c.tag == "VBG" and not has_passive and v.lemma != "be":
                if o_pair is not None:
                    if o_pair[1].lemma.endswith(("self", "selves")):
                        canon = f"{v.lemma} oneself doing"
                    elif v.lemma in ("spend", "waste"):
                        canon = f"{v.lemma} sth doing"
                    elif v.lemma in OBJECT_ING_VERBS:
                        canon = f"{v.lemma} sb doing"
                    else:
                        continue
                    used = tuple(sorted({v_idx, o_pair[0], c_idx}))
                else:
                    canon = f"{v.lemma} doing"
                    used = tuple(sorted({v_idx, c_idx}))
            elif (
                c.tag == "VB"
                and o_pair is not None
                and v.lemma in BARE_INF_VERBS
                and not has_passive
            ):
                # 固定习语 let it go 交由词典层 let go 承载，避免被泛化句式 let sb do 覆盖。
                if v.lemma == "let" and c.lemma == "go" and o_pair[1].lemma == "it":
                    continue
                canon = f"{v.lemma} sb do"
                used = tuple(sorted({v_idx, o_pair[0], c_idx}))
            else:
                continue

            if canon in COLLOCATION_STOPLIST:
                continue
            matches.append(
                _CandidateMatch(
                    key=canon,
                    display=canon,
                    category="verb_nonfinite",
                    sources=("structure",),
                    used=used,
                )
            )
    return matches


_QUANTITIES = {
    "a lot of", "lot of", "a number of", "the number of", "a little", "a few",
    "a bit of", "a great deal of", "a couple of", "plenty of", "a large number of",
    "a great number of", "a variety of", "a range of", "a pair of", "a group of",
    "a series of", "a piece of", "a small number of", "a large amount of",
    "a handful of", "a little bit", "a bit", "a few of", "a great deal",
}
_PARTITIVES = {
    "most", "much", "many", "part", "half", "all", "some", "none", "one", "each",
    "both", "either", "neither", "few", "several", "dozen", "hundred", "thousand",
    "million", "billion", "tens", "percent", "majority", "rest", "any",
}

_MEASURES = {
    "number", "amount", "quantity", "total", "lot", "bit", "portion", "fraction",
    "percentage", "proportion", "minority", "majority", "rest", "part", "half",
    "dozen", "hundred", "thousand", "million", "billion", "couple", "pair", "handful",
}
_TIME_UNITS = {
    "second", "minute", "hour", "day", "week", "month", "year", "decade", "century",
    "night", "time", "morning", "afternoon", "evening", "weekend", "season",
}


def _quantity_or_time(mt: list[_SentToken]) -> bool:
    first, second = mt[:2]
    last = mt[-1]
    if last.lower == "of" and mt[-2].lemma in _MEASURES and mt[-2].pos in {"NOUN", "NUM"}:
        return last.head_doc_i == mt[-2].doc_i and all(
            t.pos in {"DET", "ADJ", "NUM", "ADV"} for t in mt[:-2]
        )
    if last.lemma in _TIME_UNITS and last.pos == "NOUN":
        return all(t.pos == "NUM" or t.lower in {
            "the", "a", "an", "this", "that", "these", "those", "each", "every",
            "last", "next", "first", "second", "third", "all", "many", "several", "few",
        } for t in mt[:-1])
    if last.lower == "ago" and mt[-2].lemma in _TIME_UNITS:
        return all(t.pos in {"DET", "NUM", "ADJ"} for t in mt[:-2])
    if len(mt) != 2:
        return False
    if first.lower == "per" and second.lemma in _TIME_UNITS | {"cent"}:
        return True
    if first.lower in {"a", "an"} and second.lemma in {"lot", "bit", "couple", "dozen", "handful"}:
        return first.head_doc_i == second.doc_i and second.dep != "compound"
    return (
        first.lower in {"too", "so", "as", "how", "very", "quite"}
        and second.lower in {"much", "many", "little", "few"}
        and first.dep == "advmod" and first.head_doc_i == second.doc_i
    )


def _classify_hit(
    entry: _CompiledEntry, mt: list[_SentToken], toks: list[_SentToken],
) -> CollocationCategory | None:
    first, second = mt[:2]
    key = entry.key
    pair = (first.lower, second.lower)
    if pair in {("according", "to"), ("based", "on"), ("depending", "on")} and (
        first.dep not in {"ROOT", "conj"} or first.pos == "ADP"
    ):
        return "prep_phrase"
    if key in _QUANTITIES or _quantity_or_time(mt) or (
        len(mt) == 2 and first.lemma in _PARTITIVES and second.lower == "of" and first.pos != "VERB"
    ):
        return "quantity_time"
    if key in {"more than", "less than", "fewer than", "better than", "worse than",
               "as much as", "as many as", "no more than", "no less than"} or (
        first.lower in {"more", "less"} and second.pos in {"ADJ", "ADV"}
        and second.head_doc_i != first.doc_i and first.head_doc_i == second.doc_i
    ):
        return "comparison"

    if entry.category == "linking":
        return "linking"
    if len(mt) == 2:
        # 排除并列残片及从句内部的疑问代词，不能把下一个分句截断成搭配。
        if second.dep == "cc" or (first.pos == "VERB" and second.tag in {"WP", "WRB"}
                                 and second.head_doc_i != first.doc_i):
            return None
        # 不定式标记、否定词、时态助动词及名词内部修饰语不构成独立搭配。
        if first.pos == "NOUN" and second.lemma == "be" and first.dep in {"nsubj", "nsubjpass"}:
            return None
        if first.pos == "DET" and second.dep == "compound" and first.head_doc_i != second.doc_i:
            return None
        if first.pos == "PART" and second.pos in {"VERB", "AUX"}:
            return None
        if first.pos == "AUX" and second.pos == "VERB" and (
            first.lemma == "be" or (first.dep == "aux" and second.tag == "VBN")
        ):
            return None
        if (first.pos in {"NOUN", "PROPN", "ADJ", "VERB"} and second.pos in {"NOUN", "PROPN"}
                and first.dep in {"amod", "compound"} and first.head_doc_i == second.doc_i):
            return None
        if second.dep == "poss" or (first.pos == "DET" and second.pos in {"ADJ", "ADV"} and second.dep == "amod"):
            return None
        if first.pos == "VERB" and second.pos == "ADJ" and second.head_doc_i == first.doc_i and second.dep in {
            "acomp", "oprd", "ccomp", "xcomp", "advmod",
        }:
            return "verb_adj"
        if first.pos == "ADV" and second.pos == "ADP" and second.dep == "prep" and second.head_doc_i == first.doc_i:
            return "prep_phrase"
    if first.pos == "VERB" and second.lower == "to" and second.dep == "aux":
        if entry.pattern[0] == "be" and first.tag == "VBN":
            # 缩略的 be + 分词不能借不定式 to 冒充介词搭配。
            return None
        # to 是补语动词的子节点。允许 be 等被标为 AUX 的不定式中心。
        complement = next((t for t in toks if t.doc_i == second.head_doc_i), None)
        if complement and complement.dep == "xcomp" and complement.head_doc_i == first.doc_i:
            return "verb_nonfinite"
    if first.lower == "to" and first.dep == "aux" and second.pos == "VERB" and first.head_doc_i == second.doc_i:
        # 让内部完整句型参与最长匹配，避免 to avoid doing 覆盖 avoid doing。
        return None
    noun, tail = mt[-2:]
    if (noun.pos == "NOUN" and tail.pos == "ADP" and tail.dep == "prep"
            and all(t.pos in {"DET", "ADJ", "NUM"} for t in mt[:-2])):
        if tail.head_doc_i == noun.doc_i or _shared_conj_head(noun, tail, toks):
            return "noun_prep"
        # 介词属于外层谓语，不能因为紧跟宾语就组成名词搭配。
        return None
    copula = first.lemma == "be"
    head = second if copula else first
    prep = next((t for t in mt[2 if copula else 1:] if t.pos == "ADP" or t.lower == "to"), None)
    if copula and second.tag == "VBN":
        if prep is None or prep.doc_i != second.doc_i + 1 or prep.head_doc_i != second.doc_i:
            return None
        return "adj_prep"
    if entry.category == "prep_phrase" and first.pos != "VERB":
        return "prep_phrase"
    if first.tag == "VBN" and first.dep in {"acl", "advcl"} and entry.pattern[0] != "be" and prep:
        return None
    if (copula and head.pos == "ADJ" and head.dep == "acomp" and head.head_doc_i == first.doc_i
            and prep and prep.dep == "prep" and prep.head_doc_i == first.doc_i):
        return "adj_prep"
    if head.pos == "ADJ" and prep and prep.lower == "to" and prep.dep == "aux":
        return "adj_prep"
    if prep and (head.pos == "ADJ" or (
        head.tag == "VBN" and head.dep in {"amod", "acl", "acomp", "attr", "oprd"}
    )) and prep.head_doc_i == head.doc_i:
        return "adj_prep"
    if first.pos == "VERB" and not copula:
        if any(t.pos in {"NOUN", "PROPN"} and t.dep == "dobj" and t.head_doc_i == first.doc_i for t in mt[1:]):
            return "verb_noun"
        if (len(entry.pattern) == 3 and entry.pattern[1] in {"$SB", "$STH"}
                and second.dep == "prep" and second.lower == "with"):
            # _match_at 已核实宾语归属和介词挂接，可识别 share sth with、provide sb with。
            return "verb_prep"
        if second.head_doc_i == first.doc_i or _shared_conj_head(first, second, toks):
            if second.dep == "prt" or (second.pos == "ADV" and second.lower in PARTICLES):
                return "phrasal_verb"
            if second.pos == "ADP" and second.dep != "agent":
                return "verb_prep"
        if second.tag == "VBG" and second.dep == "xcomp" and second.head_doc_i == first.doc_i:
            return "verb_nonfinite"
        if entry.category == "verb_nonfinite" and any(
            t.pos == "VERB" and t.head_doc_i == first.doc_i for t in mt[1:]
        ):
            return "verb_nonfinite"
    return "other"


def extract_sentence_collocations(
    *,
    raw_sent: Span,
    sentence_index: int,
    sent_doc_start: int,
    sent_doc_end: int,
    sent_text: str,
    segment_role: str,
    token_overrides: dict[int, tuple[str, str]] | None = None,
) -> list[CollocationOccurrence]:
    """在已由 spaCy 解析的单句 Span 上识别固定搭配与非谓语句型。"""
    toks: list[_SentToken] = []
    for tok in raw_sent:
        if tok.is_space:
            continue
        tok_start = tok.idx
        tok_end = tok_start + len(tok.text)
        if tok_start < sent_doc_start or tok_end > sent_doc_end:
            continue
        override = token_overrides.get(tok.i) if token_overrides else None
        pos = override[0] if override is not None else tok.pos_
        if tok.tag_ in ("JJR", "JJS", "RBR", "RBS"):
            lemma = tok.text.lower()
        else:
            lemma = override[1] if override is not None else tok.lemma_.lower()
        toks.append(
            _SentToken(
                text=tok.text,
                lower=tok.text.lower(),
                lemma=lemma,
                pos=pos,
                tag=tok.tag_,
                dep=tok.dep_,
                head_doc_i=tok.head.i,
                doc_i=tok.i,
                char_start=tok_start - sent_doc_start,
                char_end=tok_end - sent_doc_start,
            )
        )

    if len(toks) < 2:
        return []

    index = _get_collocation_index()
    candidates: list[_CandidateMatch] = []

    for i, tok in enumerate(toks):
        for entry, pat, via_opt_be in index.get(tok.lemma, ()):
            used = _match_at(
                toks,
                i,
                pat,
                entry,
                via_optional_be=via_opt_be,
            )
            if used is None:
                continue
            mt = [toks[idx] for idx in used]
            category = _classify_hit(entry, mt, toks)
            if category is None:
                continue
            if mt[0].tag == "VBN" and entry.pattern[0] != "be" and any(
                t.dep == "auxpass" and t.head_doc_i == mt[0].doc_i for t in toks
            ):
                continue
            special = category in {"quantity_time", "comparison"}
            if not special and not any(
                t.pos in ("NOUN", "VERB", "ADJ", "ADV")
                and t.lemma not in LIGHT_LEMMAS
                for t in mt
            ):
                continue
            if mt[-1].pos in ("DET", "PRON") and "wiktionary" not in entry.sources:
                continue
            if not special and entry.sources == ("ecdict",) and all(
                t.pos in ("NOUN", "ADJ", "PROPN", "NUM", "DET") for t in mt
            ):
                continue
            candidates.append(
                _CandidateMatch(
                    key=entry.key,
                    display=entry.display,
                    category=category,
                    sources=entry.sources,
                    used=used,
                    via_optional_be=via_opt_be,
                )
            )

    candidates.extend(_extract_structural_matches(toks))
    candidates.extend(_extract_curated_noun_phrases(toks))
    if not candidates:
        return []

    # 统一在合并集合（词典层 + 句法句型层）上做真子集消除与同 token 集去重：
    # - 词典二元条目 "want to" {want, to} 真包含于句型层 "want to do" {want, to, V}，自动去重为单一 "want to do"；
    # - 同 token 集冲突（如缩略分词 associated with 同时命中 associate with 与省略 be 的 be associated with）按确定性优先级择优保留一条。
    used_sets = [frozenset(cand.used) for cand in candidates]
    surviving: list[tuple[frozenset[int], _CandidateMatch]] = []
    for cand, u_set in zip(candidates, used_sets, strict=True):
        if any(u_set < other_set for other_set in used_sets):
            continue
        surviving.append((u_set, cand))

    best_by_set: dict[frozenset[int], _CandidateMatch] = {}
    for u_set, cand in surviving:
        prev = best_by_set.get(u_set)
        if prev is None:
            best_by_set[u_set] = cand
            continue
        # 优先级：
        # 1. 含 wiktionary 来源优先；
        # 2. 词典条目优先于泛化句型；
        # 3. 当被修饰首词为过去分词/形容词（如 associated with）且主动动词条目（verb_prep）与省略 be 的形容词条目（adj_prep）同跨度竞争时，优先 adj_prep；
        #    其余同类别情形（如显式词条 based on 与省略 be 的 be based on）优先不省略 be 的精确词条；
        # 4. 稳定字典序。
        first_tok = toks[min(u_set)]
        is_participle_head = first_tok.tag == "VBN" or first_tok.pos == "ADJ"

        def _rank(item: _CandidateMatch) -> tuple[int, int, int, int, int, str]:
            has_wk = 0 if "wiktionary" in item.sources else 1
            is_curated = 0 if "curated" in item.sources else 1
            is_struct = 1 if item.sources == ("structure",) else 0
            adj_on_participle = (
                0 if (is_participle_head and item.category == "adj_prep") else 1
            )
            exact_non_opt_be = 1 if item.via_optional_be else 0
            return (
                has_wk,
                is_curated,
                is_struct,
                adj_on_participle,
                exact_non_opt_be,
                item.key,
            )

        if _rank(cand) < _rank(prev):
            best_by_set[u_set] = cand

    ordered = sorted(
        best_by_set.values(),
        key=lambda item: (
            toks[min(item.used)].char_start,
            toks[max(item.used)].char_end,
            item.key,
        ),
    )

    occurrences: list[CollocationOccurrence] = []
    for item in ordered:
        lo_tok = toks[min(item.used)]
        hi_tok = toks[max(item.used)]
        c_start = lo_tok.char_start
        c_end = hi_tok.char_end
        occurrences.append(
            CollocationOccurrence(
                sentence_index=sentence_index,
                char_start=c_start,
                char_end=c_end,
                collocation_key=item.key,
                display=item.display,
                category=item.category,
                sources=item.sources,
                matched_text=sent_text[c_start:c_end],
                segment_role=segment_role,
            )
        )
    return occurrences
