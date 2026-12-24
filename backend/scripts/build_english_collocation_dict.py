"""从 Wiktionary 与 ECDICT 原始导出文件构建紧凑编译版英语固定搭配词典。

用法示例：
    cd backend && .venv/bin/python scripts/build_english_collocation_dict.py \
        --wiktionary-dir /tmp/colloc \
        --ecdict-csv /tmp/colloc/ecdict.csv \
        --output app/data/english/collocations_v1.json.gz
"""

from __future__ import annotations

import argparse
from collections import Counter
import csv
import gzip
import json
from pathlib import Path
import re
import sys
import time
from typing import Any

import spacy
from spacy.language import Language

BAD_SENSE_TAGS: frozenset[str] = frozenset(
    {
        "obsolete",
        "archaic",
        "slang",
        "vulgar",
        "dated",
        "rare",
        "dialectal",
        "offensive",
        "derogatory",
        "Internet",
        "nonstandard",
        "misspelling",
        "uncommon",
        "euphemistic",
        "humorous",
        "sarcastic",
        "abbreviation",
        "Australia",
        "New-Zealand",
        "Ireland",
        "Scotland",
    }
)

# 注意："one" 作为普通字面词保留（确保 one by one / one after another 精确匹配），不映射为 $SB。
PLACEHOLDERS: dict[str, str] = {
    "someone": "$SB",
    "somebody": "$SB",
    "sb": "$SB",
    "sb.": "$SB",
    "sth": "$STH",
    "sth.": "$STH",
    "something": "$STH",
    "one's": "$POSS",
    "someone's": "$POSS",
    "somebody's": "$POSS",
    "sb's": "$POSS",
    "something's": "$POSS",
    "oneself": "$SELF",
    "himself": "$SELF",
    "herself": "$SELF",
    "themselves": "$SELF",
    "yourself": "$SELF",
    "doing": "$DOING",
}

SLOT_DISPLAY: dict[str, str] = {
    "$SB": "sb",
    "$STH": "sth",
    "$POSS": "one's",
    "$SELF": "oneself",
    "$DOING": "doing",
}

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

TRAILING_FUNCTION_ENDINGS: frozenset[str] = frozenset(
    {
        "a",
        "an",
        "the",
        "my",
        "your",
        "his",
        "her",
        "its",
        "our",
        "their",
        "this",
        "that",
        "these",
        "those",
        "i",
        "you",
        "he",
        "she",
        "it",
        "we",
        "they",
        "me",
        "him",
        "us",
        "them",
        "other",
        "others",
    }
)

# 与运行时匹配模块共享的显式停用表（构建期同步剔除，避免进入编译产物）。
COLLOCATION_STOPLIST_KEYS: frozenset[str] = frozenset(
    {
        "be well",
        "make it",
        "the more",
        "and other",
        "and then",
        "the same",
        "be as",
        "be there",
    }
)

# 语篇逻辑连接短语确定性集合（句际/分句因果、转折、对比、举例、递进、条件、总结连接标记）。
LINKING_KEYS: frozenset[str] = frozenset(
    {
        "as a result",
        "as a result of",
        "as a consequence",
        "as a consequence of",
        "in contrast",
        "in contrast to",
        "in contrast with",
        "by contrast",
        "on the contrary",
        "contrary to",
        "on the other hand",
        "for example",
        "for instance",
        "such as",
        "in addition",
        "in addition to",
        "besides that",
        "apart from",
        "aside from",
        "as well as",
        "rather than",
        "other than",
        "instead of",
        "in spite of",
        "regardless of",
        "as oppose to",
        "as opposed to",
        "compare with",
        "compare to",
        "because of",
        "due to",
        "owing to",
        "owe to",
        "thanks to",
        "thank to",
        "in order to",
        "in order that",
        "so as to",
        "so that",
        "even if",
        "even though",
        "even when",
        "as if",
        "as though",
        "as long as",
        "so long as",
        "as soon as",
        "as far as",
        "not only",
        "but also",
        "whether or not",
        "in fact",
        "as a matter of fact",
        "in other word",
        "in other words",
        "that is to say",
        "on the whole",
        "in general",
        "in short",
        "in brief",
        "in conclusion",
        "to sum up",
        "above all",
        "after all",
        "first of all",
        "at the same time",
    }
)

PURE_PARTICLES: frozenset[str] = frozenset(
    {
        "up",
        "down",
        "out",
        "off",
        "away",
        "back",
        "aside",
        "forward",
        "together",
        "apart",
        "ahead",
        "forth",
    }
)
DUAL_PARTICLES: frozenset[str] = frozenset(
    {
        "in",
        "on",
        "over",
        "about",
        "around",
        "through",
        "along",
        "across",
        "by",
        "behind",
    }
)
PURE_PREPOSITIONS: frozenset[str] = frozenset(
    {
        "at",
        "of",
        "from",
        "for",
        "with",
        "into",
        "onto",
        "upon",
        "to",
        "like",
        "against",
        "toward",
        "towards",
        "between",
        "among",
        "without",
        "under",
        "during",
        "despite",
        "beyond",
        "within",
    }
)

WORD_RE = re.compile(r"^[a-z]+(?:[-'][a-z]+)*\.?$")
WIKTIONARY_FILES: tuple[tuple[str, str], ...] = (
    ("wk-verb.jsonl", "verb"),
    ("wk-prep.jsonl", "prep"),
    ("wk-prep_phrase.jsonl", "prep_phrase"),
    ("wk-phrase.jsonl", "phrase"),
    ("wk-adv.jsonl", "adv"),
)


def _normalize_raw_phrase(raw: str) -> list[str] | None:
    cleaned = (
        raw.strip()
        .replace("\u2019", "'")
        .replace("\u2026", " ")
        .replace("...", " ")
    )
    cleaned = re.sub(r"\s+", " ", cleaned)
    if cleaned != cleaned.lower():
        return None
    raw_toks = cleaned.split(" ")
    if not (2 <= len(raw_toks) <= 6):
        return None
    toks: list[str] = []
    for tok in raw_toks:
        if not WORD_RE.match(tok):
            return None
        if tok.endswith(".") and tok not in ("sb.", "sth."):
            return None
        toks.append(tok)
    if all(tok in PLACEHOLDERS for tok in toks):
        return None
    return toks


def _normalize_display_surface(toks: list[str], target_len: int) -> str:
    rendered: list[str] = []
    for tok in toks[:target_len]:
        slot = PLACEHOLDERS.get(tok)
        rendered.append(SLOT_DISPLAY[slot] if slot is not None else tok)
    return " ".join(rendered)


def _is_wordnet_pos(nlp: Language, word: str, wn_pos: str) -> bool:
    lemmatizer = nlp.get_pipe("lemmatizer")
    lemma_index = lemmatizer.lookups.get_table("lemma_index")
    lemma_exc = lemmatizer.lookups.get_table("lemma_exc")
    key = nlp.vocab.strings[wn_pos]
    return word in lemma_index.get(key, {}) or word in lemma_exc.get(key, {})


def _classify_entry(
    *,
    nlp: Language,
    key: str,
    display: str,
    pattern: list[str],
    kind: str,
    pos_seq: list[str],
    tag_seq: list[str],
) -> str:
    """依据词条自身的词性序列与模式槽位执行八分类确定性归类。"""
    if key in LINKING_KEYS or display in LINKING_KEYS:
        return "linking"

    # 并列/从属连词引导且不含实义事件动词的多词连接结构归入 linking
    if pos_seq and pos_seq[0] in ("CCONJ", "SCONJ") and "VERB" not in pos_seq:
        return "linking"

    # 1. verb_nonfinite：带 $DOING 槽位，或半助动词/动词 + 不定式小品词 to (TO)
    if "$DOING" in pattern:
        if pos_seq and pos_seq[0] in ("VERB", "AUX") and pattern[0] != "be":
            return "verb_nonfinite"
    if (
        len(pattern) >= 2
        and pattern[-1] == "to"
        and tag_seq
        and tag_seq[-1] == "TO"
        and pattern[0] in ("used", "use", "have", "ought")
    ):
        return "verb_nonfinite"
    if key in ("be go to", "be going to"):
        return "verb_nonfinite"

    # 2. adj_prep：[be] + ADJ/过去分词形容词 + 介词/不定式 to（含 based on、be aware of、be associated with、be able to）
    has_leading_be = pattern[0] == "be" and len(pattern) >= 3
    head_idx = 1 if has_leading_be else 0
    if head_idx < len(pos_seq) and len(pattern) > head_idx + 1:
        head_pos = pos_seq[head_idx]
        head_tag = tag_seq[head_idx]
        disp_toks = display.split(" ")
        head_disp = disp_toks[head_idx] if head_idx < len(disp_toks) else ""
        tail_has_prep_or_to = any(
            p in PURE_PREPOSITIONS or p in DUAL_PARTICLES
            for p in pattern[head_idx + 1 :]
        )
        is_adj_or_participle = (
            head_pos == "ADJ"
            or head_tag == "VBN"
            or (
                has_leading_be
                and head_disp.endswith(("ed", "en", "wn", "nt"))
                and head_pos in ("VERB", "ADJ")
            )
            or (kind == "prep" and head_disp.endswith("ed"))
        )
        if is_adj_or_participle and tail_has_prep_or_to:
            return "adj_prep"

    # 3. 介词短语（含分词介词 according to / depending on）：以介词 ADP 起首且非动词短语
    if kind in ("prep", "prep_phrase") or (
        pos_seq and pos_seq[0] == "ADP" and kind != "verb"
    ):
        return "prep_phrase"

    # 4. 以实义动词（非系动词 be）起首的三类动词搭配：verb_noun / phrasal_verb / verb_prep
    is_verb_head_with_prep_or_prt = (
        len(pattern) == 2
        and pos_seq
        and pos_seq[0] == "NOUN"
        and (
            pattern[1] in PURE_PREPOSITIONS
            or pattern[1] in PURE_PARTICLES
            or pattern[1] in DUAL_PARTICLES
        )
        and _is_wordnet_pos(nlp, pattern[0], "verb")
    )
    starts_with_verb = (
        pattern[0] != "be"
        and not pattern[0].startswith("$")
        and (
            kind == "verb"
            or (pos_seq and pos_seq[0] == "VERB")
            or is_verb_head_with_prep_or_prt
        )
    )
    if starts_with_verb:
        # 含固定名词核心（非 $SB/$STH 槽位） -> verb_noun
        has_fixed_noun = any(
            not pat_tok.startswith("$") and pos_seq[idx] == "NOUN"
            for idx, pat_tok in enumerate(pattern[1:], start=1)
        )
        if has_fixed_noun:
            return "verb_noun"

        if display in ("let go", "make do"):
            return "phrasal_verb"

        non_slot_tail = [
            (idx, pat_tok)
            for idx, pat_tok in enumerate(pattern[1:], start=1)
            if not pat_tok.startswith("$")
        ]
        if len(non_slot_tail) == 1:
            tail_idx, tail_word = non_slot_tail[0]
            tail_tag = tag_seq[tail_idx]
            if tail_word in PURE_PARTICLES:
                return "phrasal_verb"
            if tail_word in PURE_PREPOSITIONS:
                return "verb_prep"
            if tail_word in DUAL_PARTICLES:
                # Penn Treebank 标签 RP/RB 代表副词小品词（phrasal_verb），IN 代表支配宾语的介词（verb_prep）。
                if tail_tag in ("RP", "RB") or (
                    kind == "verb" and tail_word == "by"
                ):
                    return "phrasal_verb"
                return "verb_prep"

        # 含多个小品词/介词（如 look forward to、come up with、put up with）且末尾为介词 -> verb_prep
        if any(
            tok in PURE_PREPOSITIONS or tok in DUAL_PARTICLES
            for _idx, tok in non_slot_tail
        ):
            return "verb_prep"

    return "other"


def write_glosses(output_path: Path, entries: list[dict[str, Any]]) -> None:
    """单独输出 API 展示所需的释义，避免加载分析器和匹配索引。"""
    glosses = {item["k"]: item["z"] for item in entries if item.get("z")}
    data = json.dumps(glosses, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    output_path.with_suffix(".glosses.gz").write_bytes(gzip.compress(data, mtime=0))


def build_collocation_dictionary(
    *,
    wiktionary_dir: Path,
    ecdict_csv: Path,
    output_path: Path,
    freq_limit: int = 20000,
) -> dict[str, Any]:
    t0 = time.monotonic()
    nlp = spacy.load("en_core_web_sm", disable=["ner"])

    freq: dict[str, int] = {}
    ecdict_multiword: list[tuple[list[str], str]] = []
    with ecdict_csv.open(encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            word = (row.get("word") or "").strip()
            if not word:
                continue
            if " " in word:
                toks = _normalize_raw_phrase(word)
                if toks is not None:
                    raw_zh = (row.get("translation") or "").split("\\n")[0].split("\n")[0].strip()
                    ecdict_multiword.append((toks, raw_zh[:60]))
            else:
                frq_val = int(row.get("frq") or 0) or int(row.get("bnc") or 0)
                if frq_val > 0:
                    lw = word.lower()
                    freq[lw] = min(frq_val, freq.get(lw, 10**9))

    # surface -> aggregated raw lexical metadata
    raw_surfaces: dict[str, dict[str, Any]] = {}

    def _register_surface(
        toks: list[str],
        *,
        source: str,
        wk_pos: str | None,
        is_form_of: bool,
        is_ditransitive_only: bool,
        zh: str = "",
    ) -> None:
        surface = " ".join(toks)
        rec = raw_surfaces.get(surface)
        if rec is None:
            rec = {
                "toks": toks,
                "sources": set(),
                "wk_kinds": set(),
                "wk_canonical_kinds": set(),
                "ditransitive_only": False,
                "zh": "",
            }
            raw_surfaces[surface] = rec
        rec["sources"].add(source)
        if wk_pos is not None:
            rec["wk_kinds"].add(wk_pos)
            if not is_form_of:
                rec["wk_canonical_kinds"].add(wk_pos)
            if wk_pos == "verb" and is_ditransitive_only:
                rec["ditransitive_only"] = True
        if zh and not rec["zh"]:
            rec["zh"] = zh

    for filename, wk_pos in WIKTIONARY_FILES:
        file_path = wiktionary_dir / filename
        if not file_path.exists():
            raise FileNotFoundError(f"缺少 Wiktionary 原始文件: {file_path}")
        with file_path.open(encoding="utf-8") as fh:
            for line in fh:
                data = json.loads(line)
                if data.get("lang_code") != "en":
                    continue
                word = data.get("word") or ""
                if " " not in word:
                    continue
                senses = data.get("senses") or []
                if senses and all(
                    bool(set(sense.get("tags") or ()) & BAD_SENSE_TAGS)
                    for sense in senses
                ):
                    continue
                toks = _normalize_raw_phrase(word)
                if toks is None:
                    continue
                all_form_of = bool(senses) and all(
                    "form-of" in (sense.get("tags") or ()) for sense in senses
                )
                # 纯屈折变形页（如 making up / broke it down / coming to terms）由原形词条覆盖，不再单独建条。
                if all_form_of:
                    continue
                is_ditrans_only = bool(senses) and all(
                    "ditransitive" in (sense.get("tags") or ())
                    for sense in senses
                )
                _register_surface(
                    toks,
                    source="wiktionary",
                    wk_pos=wk_pos,
                    is_form_of=False,
                    is_ditransitive_only=is_ditrans_only,
                )

    for toks, zh in ecdict_multiword:
        _register_surface(
            toks,
            source="ecdict",
            wk_pos=None,
            is_form_of=False,
            is_ditransitive_only=False,
            zh=zh,
        )

    # 批量构造用于 spaCy 还原与词性标注的短语文本（首词若是动词词条且非 be，加 "to " 锚定动词原形；
    # 末尾若是双功能小品词/介词，直接以 "They <短语>." 判定 RP/RB vs IN）。
    surface_items = list(raw_surfaces.items())
    parse_texts: list[str] = []
    has_prefix_list: list[bool] = []
    for _surface, rec in surface_items:
        toks = rec["toks"]
        is_verb_entry = "verb" in rec["wk_kinds"] and toks[0] != "be"
        sub_words = [
            "something"
            if PLACEHOLDERS.get(t) in ("$SB", "$STH")
            else "his"
            if PLACEHOLDERS.get(t) == "$POSS"
            else "himself"
            if PLACEHOLDERS.get(t) == "$SELF"
            else "doing"
            if PLACEHOLDERS.get(t) == "$DOING"
            else t
            for t in toks
        ]
        if is_verb_entry:
            parse_texts.append("to " + " ".join(sub_words))
            has_prefix_list.append(True)
        else:
            parse_texts.append(" ".join(sub_words))
            has_prefix_list.append(False)

    # 按归一化 pattern 聚合合并词条
    grouped: dict[tuple[str, ...], dict[str, Any]] = {}
    dropped_rare = 0
    dropped_tokenize_mismatch = 0

    for (_surface, rec), has_prefix, doc in zip(
        surface_items,
        has_prefix_list,
        nlp.pipe(parse_texts, batch_size=1024),
        strict=True,
    ):
        toks = rec["toks"]
        dtoks = list(doc)[1:] if has_prefix else list(doc)
        if len(dtoks) != len(toks):
            dropped_tokenize_mismatch += 1
            continue

        # 常用词过滤：表面词或还原词根任一在 ECDICT 前 freq_limit 内即视为常用词（解决 based / meant 词频挂在词根上的问题）。
        is_common = True
        raw_pat: list[str] = []
        pos_seq: list[str] = []
        tag_seq: list[str] = []
        for raw_tok, dtok in zip(toks, dtoks, strict=True):
            slot = PLACEHOLDERS.get(raw_tok)
            if slot is not None:
                raw_pat.append(slot)
                pos_seq.append("SLOT")
                tag_seq.append("SLOT")
                continue
            # 比较级与最高级固定短语（如 no longer / had better / at best / greater than）保留原级次词形，
            # 避免还原为原级（no long / have good）后误匹配普通原级词组。
            lem = (
                raw_tok
                if dtok.tag_ in ("JJR", "JJS", "RBR", "RBS")
                else dtok.lemma_.lower()
            )
            best_rank = min(
                freq.get(raw_tok, 10**9),
                freq.get(dtok.lemma_.lower(), 10**9),
            )
            if best_rank > freq_limit:
                is_common = False
                break
            raw_pat.append(lem)
            pos_seq.append(dtok.pos_)
            tag_seq.append(dtok.tag_)

        if not is_common:
            dropped_rare += 1
            continue

        # 去掉无区分度的尾部 $SB / $STH 占位符；若剥离后仅剩单词（如 "know sb." / "for sb." / "or sth."），不构成多词搭配，直接丢弃。
        trimmed_len = len(raw_pat)
        while trimmed_len > 0 and raw_pat[trimmed_len - 1] in ("$SB", "$STH"):
            trimmed_len -= 1
        pat_tuple = tuple(raw_pat[:trimmed_len])
        if len(pat_tuple) < 2 or pat_tuple[0].startswith("$"):
            continue

        display_cand = _normalize_display_surface(toks, trimmed_len)
        wk_can = rec["wk_canonical_kinds"]
        wk_all = rec["wk_kinds"]

        # 决定词条匹配语法 kind（verb / prep / phrase / unknown）
        if "prep" in wk_can or "prep_phrase" in wk_can:
            cand_kind = "prep" if "verb" not in wk_can or rec["ditransitive_only"] else "verb"
        elif "verb" in wk_all:
            cand_kind = "verb"
        elif wk_all:
            cand_kind = "phrase"
        else:
            cand_kind = "unknown"

        # 计算 display 候选优先级（值越小越优先）：
        # 1. Wiktionary 非 form-of 介词/短语词头（如 according to、based on、meant to）优先于仅双及物 base on 或 form-of 变形；
        # 2. Wiktionary 非 form-of 动词原形词头（如 make up、come to terms、be born yesterday）优先于 -ing form-of；
        # 3. 含 Wiktionary 来源优先于仅 ECDICT；非 -ing 开头优先于 -ing 屈折词头。
        has_wk_non_form_prep = bool(wk_can & {"prep", "prep_phrase", "phrase", "adv"})
        has_wk_non_form_verb = "verb" in wk_can and not (
            rec["ditransitive_only"] and trimmed_len == 2
        )
        starts_with_ing = toks[0].endswith("ing") and pat_tuple[0] != toks[0]
        if has_wk_non_form_prep and (
            not has_wk_non_form_verb or toks[0].endswith(("ing", "ed"))
        ):
            disp_prio = (0, 0 if not starts_with_ing else 1, len(display_cand), display_cand)
        elif has_wk_non_form_verb:
            disp_prio = (1, 1 if starts_with_ing else 0, len(display_cand), display_cand)
        elif "wiktionary" in rec["sources"]:
            disp_prio = (2, 1 if starts_with_ing else 0, len(display_cand), display_cand)
        else:
            disp_prio = (3, 1 if starts_with_ing else 0, len(display_cand), display_cand)

        grp = grouped.get(pat_tuple)
        if grp is None:
            grouped[pat_tuple] = {
                "pattern": list(pat_tuple),
                "sources": set(rec["sources"]),
                "kind": cand_kind,
                "zh": rec["zh"],
                "best_display": display_cand,
                "best_prio": disp_prio,
                "best_pos_seq": pos_seq[:trimmed_len],
                "best_tag_seq": tag_seq[:trimmed_len],
            }
        else:
            grp["sources"].update(rec["sources"])
            if cand_kind == "verb" and grp["kind"] == "unknown":
                grp["kind"] = "verb"
            elif cand_kind == "prep" and grp["kind"] in ("unknown", "verb") and disp_prio < grp["best_prio"]:
                grp["kind"] = "prep"
            elif cand_kind == "phrase" and grp["kind"] == "unknown":
                grp["kind"] = "phrase"
            if rec["zh"] and not grp["zh"]:
                grp["zh"] = rec["zh"]
            if disp_prio < grp["best_prio"]:
                grp["best_prio"] = disp_prio
                grp["best_display"] = display_cand
                grp["best_pos_seq"] = pos_seq[:trimmed_len]
                grp["best_tag_seq"] = tag_seq[:trimmed_len]

    # 对动词 + 双功能小品词/介词词条，用标准句架 "They <verb> <particle>." 校准 Penn 标签（RP/RB vs IN），确保 phrasal_verb 与 verb_prep 精确分离。
    dual_probe_keys: list[tuple[str, ...]] = []
    dual_probe_sents: list[str] = []
    for pat_tuple, grp in grouped.items():
        pat = grp["pattern"]
        if (
            len(pat) == 2
            and not pat[0].startswith("$")
            and pat[0] != "be"
            and pat[1] in DUAL_PARTICLES
            and (grp["kind"] == "verb" or grp["best_pos_seq"][0] == "VERB")
        ):
            dual_probe_keys.append(pat_tuple)
            dual_probe_sents.append(f"They {pat[0]} {pat[1]}.")

    for pat_tuple, doc in zip(
        dual_probe_keys,
        nlp.pipe(dual_probe_sents, batch_size=1024),
        strict=True,
    ):
        if len(doc) >= 3:
            grouped[pat_tuple]["best_pos_seq"][0] = "VERB"
            grouped[pat_tuple]["best_tag_seq"][1] = doc[2].tag_

    # 预先登记标准双词可分离短语动词 (V, P)，剔除仅把代词宾语 it 写死的冗余三词变形（如 pick it up / give it up），
    # 保留无对应双词小品词结构的习语（如 let it go / call it quits / take it easy / battle it out）。
    separable_phrasal_pairs: set[tuple[str, str]] = {
        (pat_t[0], pat_t[1])
        for pat_t in grouped
        if len(pat_t) == 2
        and not pat_t[0].startswith("$")
        and pat_t[0] != "be"
        and (pat_t[1] in PURE_PARTICLES or pat_t[1] in DUAL_PARTICLES)
    }

    # 构建期剪枝不可匹配的噪声条目并生成最终紧凑词表
    compiled_entries: list[dict[str, Any]] = []
    pruned_counts: Counter[str] = Counter()

    for pat_tuple in sorted(grouped):
        grp = grouped[pat_tuple]
        pat: list[str] = grp["pattern"]
        sources = sorted(grp["sources"])
        key = " ".join(SLOT_DISPLAY.get(tok, tok) for tok in pat)
        display: str = grp["best_display"]
        pos_seq = grp["best_pos_seq"]
        tag_seq = grp["best_tag_seq"]

        if key in COLLOCATION_STOPLIST_KEYS or display in COLLOCATION_STOPLIST_KEYS:
            pruned_counts["stoplist"] += 1
            continue

        if (
            len(pat) == 3
            and pat[1] == "it"
            and (pat[0], pat[2]) in separable_phrasal_pairs
        ):
            pruned_counts["redundant_pronoun_phrasal"] += 1
            continue

        non_slot_lemmas = [tok for tok in pat if not tok.startswith("$")]
        if all(lem in LIGHT_LEMMAS for lem in non_slot_lemmas):
            pruned_counts["pure_light"] += 1
            continue

        if sources == ["ecdict"]:
            if pat[-1] in TRAILING_FUNCTION_ENDINGS:
                pruned_counts["ecdict_trailing_det_pron"] += 1
                continue
            # 仅见于 ECDICT 的纯名词/形容词复合词（无介词/小品词/连词/槽位/副词，且首词无动词词表依据）在匹配层恒被拒绝，构建期直接剔除。
            if (
                all(p in ("NOUN", "ADJ", "PROPN", "NUM", "DET") for p in pos_seq)
                and not _is_wordnet_pos(nlp, pat[0], "verb")
                and not any(
                    tok in PURE_PARTICLES
                    or tok in DUAL_PARTICLES
                    or tok in PURE_PREPOSITIONS
                    or _is_wordnet_pos(nlp, tok, "adv")
                    for tok in non_slot_lemmas
                )
            ):
                pruned_counts["ecdict_nominal_compound"] += 1
                continue

        category = _classify_entry(
            nlp=nlp,
            key=key,
            display=display,
            pattern=pat,
            kind=grp["kind"],
            pos_seq=pos_seq,
            tag_seq=tag_seq,
        )

        entry_obj: dict[str, Any] = {
            "k": key,
            "d": display,
            "p": pat,
            "t": grp["kind"],
            "c": category,
            "s": sources,
        }
        if grp["zh"]:
            entry_obj["z"] = grp["zh"]
        compiled_entries.append(entry_obj)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "version": 1,
        "freq_limit": freq_limit,
        "spacy_model": "en_core_web_sm-3.8.0",
        "entry_count": len(compiled_entries),
        "entries": compiled_entries,
    }
    raw_bytes = json.dumps(
        payload, ensure_ascii=False, separators=(",", ":")
    ).encode("utf-8")
    with gzip.open(output_path, "wb", compresslevel=9) as gz_fh:
        gz_fh.write(raw_bytes)
    write_glosses(output_path, compiled_entries)

    elapsed = round(time.monotonic() - t0, 2)
    cat_counts = Counter(item["c"] for item in compiled_entries)
    src_counts = Counter(tuple(item["s"]) for item in compiled_entries)
    return {
        "elapsed_seconds": elapsed,
        "raw_surfaces": len(raw_surfaces),
        "grouped_patterns": len(grouped),
        "dropped_rare": dropped_rare,
        "dropped_tokenize_mismatch": dropped_tokenize_mismatch,
        "pruned": dict(pruned_counts),
        "compiled_entries": len(compiled_entries),
        "gzip_bytes": output_path.stat().st_size,
        "categories": dict(sorted(cat_counts.items())),
        "sources": {"+".join(k): v for k, v in sorted(src_counts.items())},
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="从 Wiktionary 与 ECDICT 原始导出文件构建紧凑编译版英语固定搭配词典。"
    )
    parser.add_argument(
        "--wiktionary-dir",
        type=Path,
        required=True,
        help="包含 wk-verb/prep/prep_phrase/phrase/adv.jsonl 的目录路径。",
    )
    parser.add_argument(
        "--ecdict-csv",
        type=Path,
        required=True,
        help="ECDICT ecdict.csv 文件路径。",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("app/data/english/collocations_v1.json.gz"),
        help="输出的 gzip 编译词典文件路径。",
    )
    parser.add_argument(
        "--freq-limit",
        type=int,
        default=20000,
        help="ECDICT 常用词频排名阈值（默认 20000）。",
    )
    args = parser.parse_args(argv)

    summary = build_collocation_dictionary(
        wiktionary_dir=args.wiktionary_dir,
        ecdict_csv=args.ecdict_csv,
        output_path=args.output,
        freq_limit=args.freq_limit,
    )
    sys.stdout.write(
        json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
