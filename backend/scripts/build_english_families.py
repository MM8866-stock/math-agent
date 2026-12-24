"""从完整 OEWN 与 Wiktionary 构建逐边核验的透明词族。"""

import argparse
import csv
from collections import Counter, defaultdict
import gzip
from graphlib import TopologicalSorter
import json
from pathlib import Path
import random
import re
import sys
import xml.etree.ElementTree as ET

from scripts.build_english_curriculum import (
    NEGATIVE,
    PREFIXES,
    RELATIONS,
    ROOT,
    affix,
)
from app.services.questions.english_curriculum import LEVEL_LABELS, curriculum_level

# 教学常用义优先于字典中的罕用同形义。排除同时检查直接根和最终词头。
BLOCKED = {
    ("better", "bet"): "更好的常用比较级不同于下注者。",
    ("health", "heal"): "健康状况不等于治愈。",
    ("business", "busy"): "商业不是忙碌的程度。",
    ("emergency", "emerge"): "紧急事件不是浮现。",
    ("signify", "sign"): "表示不等于作标记。",
    ("significant", "signify"): "重要的不能从表示直接推出。",
    ("realize", "real"): "意识到不等于使真实。",
    ("understate", "state"): "轻描淡写的语用义已固化。",
    ("responsible", "response"): "负责与回答的主要义不同。",
    ("responsible", "respond"): "负责与回应的主要义不同。",
    ("important", "import"): "重要并非进口的性质。",
    ("skipper", "skip"): "船长与跳跃者同形。",
    ("letter", "let"): "信件不是出租者。",
    ("flower", "flow"): "花与流动者同形。",
    ("offer", "off"): "提供不是关闭者。",
    ("tender", "tend"): "温柔与照管者同形。",
    ("likely", "like"): "可能不能从喜欢推出。",
    ("hardly", "hard"): "几乎不与努力地义不同。",
    ("barely", "bare"): "几乎不与裸露义不同。",
    ("actual", "act"): "实际的与动作义不同。",
    ("research", "search"): "研究不是再次搜索。",
}
TRANSPARENT_PREFIXES = set(NEGATIVE) | {
    "re",
    "mis",
    "over",
    "under",
    "pre",
    "anti",
    "inter",
    "multi",
    "self",
    "co",
    "out",
}
# -ate、-duct、-faction 对应准则示例中的词尾交替，分词与比较级另验词形证据。
SUFFIX = tuple(
    "able ible al ally ation tion ion sion ance ence ancy ency ant ent er or ee ist ism ity ty ive ize ise less ful ly ment ness ous ship hood ic ical ify ification y en ward wards ery ry ary ory age th ish ate duct faction ed ing est".split()
)
WORD = re.compile(r"[a-z]{2,}(?:-[a-z]+)*")
TEMPLATES = {
    "af": "affix",
    "affix": "affix",
    "suf": "suffix",
    "suffix": "suffix",
    "pre": "prefix",
    "prefix": "prefix",
    "con": "confix",
    "confix": "confix",
    "surf": "surf",
}


def wiki_links(entry):
    """保留模板原名与外层类型。仅消费英语词头，空参数不能由词缀补猜。"""
    word = entry["word"]
    for template in entry.get("etymology_templates", []):
        args = template.get("args", {})
        outer = template["name"]
        name = outer
        start = 2
        if outer == "surf" and args.get("1", "").startswith("+"):
            if args.get("2") != "en":
                continue
            name = args["1"][1:]
            start = 3
        elif args.get("1") != "en":
            continue
        elif outer == "ety":
            name = args.get("2", "").removeprefix(":")
            start = 3
        parts = [
            args.get(str(i), "").split("<", 1)[0].strip()
            for i in range(start, start + 4)
        ]
        if name in TEMPLATES:
            kind = TEMPLATES[name]
            if not parts[0] or not parts[1]:
                continue
            roots = {"prefix": [1], "suffix": [0], "confix": [1]}.get(
                kind, range(len(parts))
            )
            for i in roots:
                root = parts[i]
                if args.get(f"lang{i + 1}", "en") != "en":
                    continue
                if re.fullmatch("[a-z]+(?:-[a-z]+)*", root):
                    yield word, root, outer if outer == name else f"{outer}:{name}"
        elif name in {"der", "derived"} and parts[0] == "en" and parts[1]:
            yield word, parts[1], name
    for section in [entry, *entry.get("senses", [])]:
        for ref in section.get("form_of", []):
            yield word, ref["word"], "form-of"
        for field in ("derived", "related"):
            for ref in section.get(field, []):
                yield ref["word"], word, field


def wiki_entries(directory):
    for pos in ("adv", "verb", "adj", "noun"):
        with (directory / f"{pos}.jsonl").open("rb") as stream:
            for line in stream:
                entry = json.loads(line)
                word = entry["word"]
                if not WORD.fullmatch(word):
                    continue
                senses = entry.get("senses", [])
                gloss = next(
                    (
                        " ".join(x.get("glosses", []))
                        for x in senses
                        if not set(x.get("tags", []))
                        & {
                            "obsolete",
                            "archaic",
                            "rare",
                            "nonstandard",
                            "dialectal",
                            "misspelling",
                        }
                    ),
                    "",
                )
                forms = [
                    (r["form"], r["tags"])
                    for r in entry.get("forms", [])
                    if "tags" in r
                    and set(r["tags"]) & {"comparative", "superlative"}
                    and WORD.fullmatch(r["form"])
                ]
                yield (
                    pos,
                    word,
                    gloss,
                    wiki_links(entry),
                    forms,
                    any("form-of" not in x.get("tags", []) for x in senses),
                )


def spelling(root, word, relation):
    if len(root) < 2 or word == root:
        return None
    if relation == "derivation":
        if root.endswith("y") and word == root[:-1] + "ier":
            return "-ier"
        if root.endswith("y") and word == root[:-1] + "etical":
            return "-etical"
        if root.endswith("ism") and word == root[:-3] + "ist":
            return "-ist"
        for prefix in ("anti", "multi", "self", "out"):
            if word in (prefix + root, prefix + "-" + root):
                return prefix + "-"
        if word == root + "wards":
            return "-wards"
        if root.endswith("fy") and word == root[:-1] + "action":
            return "-faction"
        if root.endswith("y") and word == root[:-1] + "iest":
            return "-est"
    marker = affix(root, word, relation, family=True)
    if not marker:
        return None
    if marker.endswith("-"):
        return marker if marker[:-1] in TRANSPARENT_PREFIXES else None
    if marker in {"-ling", "-acy", "-dom", "-ern", "-let", "-ure"}:
        return None
    if marker[1:].endswith(SUFFIX) or marker in {
        "-etic",
        "-tific",
        "-tist",
        "-osity",
        "-ically",
        "-ician",
        "-ier",
        "-ying",
    }:
        return marker
    return None


def wordnet(stream, roots, synonyms, glosses, positions):
    """保留词条内的义项次序。义项 ID 只作引用，不解读其中的数字。"""
    senses = {}
    edges = []
    by_synset = defaultdict(set)
    for _, node in ET.iterparse(stream, events=("end",)):
        if node.tag == "Synset":
            definition = node.findtext("Definition") or ""
            for w in by_synset.get(node.attrib["id"], ()):
                glosses[w] = glosses.get(w, "") + " " + definition
            node.clear()
            continue
        if node.tag != "LexicalEntry":
            continue
        word = node.find("Lemma").attrib["writtenForm"]
        if WORD.fullmatch(word):
            roots.add(word)
            positions[word].add(
                {"a": "adj", "s": "adj", "n": "noun", "v": "verb", "r": "adv"}[
                    node.find("Lemma").attrib["partOfSpeech"]
                ]
            )
            for rank, sense in enumerate(node.findall("Sense"), 1):
                source = sense.attrib["id"]
                senses[source] = (word, rank)
                if rank <= 3:
                    by_synset[sense.attrib["synset"]].add(word)
                for link in sense.findall("SenseRelation"):
                    rel = link.attrib["relType"]
                    if rel in RELATIONS:
                        edges.append((source, link.attrib["target"], rel))
        node.clear()
    for group in by_synset.values():
        if len(group) > 1:
            for word in group:
                synonyms[word].update(group - {word})
    for source, target, rel in edges:
        if target in senses:
            a, i = senses[source]
            b, j = senses[target]
            yield a, b, rel, source, target, i, j


def gloss_evidence(word, root, glosses, synonyms, marker):

    definition = glosses.get(word, "").lower()
    tokens = set(re.findall(r"[a-z]+(?:-[a-z]+)*", definition))
    # 释义可使用动词、名词或形容词的规则屈折形式。
    tokens.discard(word)
    variants = {
        root,
        root + "s",
        root + "es",
        root + "ed",
        root + "ing",
        root + "er",
        root + "est",
    }
    if root.endswith("e"):
        variants.update([root + "d", root[:-1] + "ing"])
    if root.endswith("fy"):
        variants.add(root[:-1] + "action")
    if root.endswith("y"):
        variants.update(root[:-1] + x for x in ("ies", "ied", "ier", "iest"))
    if marker in {"in-", "il-", "im-", "ir-"} and not tokens & {
        "not",
        "without",
        "lacking",
        "unable",
        "lack",
        "opposite",
        "free",
        "no",
    }:
        return None
    if marker == "re-" and not tokens & {
        "again",
        "anew",
        "afresh",
        "back",
        "repeat",
        "second",
        "repeatedly",
    }:
        return None
    if tokens & variants:
        return "gloss"
    if tokens & (synonyms.get(root, set()) - {word}):
        return "synonym"
    if marker in ("-ed", "-ing") and (
        root + "ment" in tokens or root.rstrip("e") + "ing" in tokens
    ):
        return "gloss-stem"
    if marker in ("-er", "-ier", "-ed", "-ing"):
        return None
    if marker.startswith("-") and len(root) >= 4:
        # 同一词干的其他规则屈折或派生（如 product 的定义关联 producing）。
        stem = root.rstrip("e")
        if root.endswith(("tion", "sion")):
            stem = root[:-4]
        elif root.endswith("duct"):
            stem = root[:-1]
        elif root.endswith("al"):
            stem = root[:-2]
        elif root.endswith(("ant", "ent")):
            stem = root[:-3]
        if len(stem) >= 3 and any(
            t != word
            and t.startswith(stem)
            and t[len(stem) :]
            in {
                "",
                "e",
                "s",
                "ed",
                "ing",
                "tion",
                "ion",
                "ive",
                "ize",
                "ise",
                "ised",
                "ized",
                "ly",
                "ful",
                "al",
                "ity",
                "er",
                "ate",
                "ating",
                "ation",
                "ic",
                "ism",
            }
            for t in tokens
        ):
            return "gloss-stem"
        # 首义有共同实义词，限制词长并忽略释义格式词。
        overlap = tokens & set(re.findall(r"[a-z]{4,}", glosses.get(root, "").lower()))
        overlap -= {
            word,
            root,
            "with",
            "that",
            "from",
            "have",
            "form",
            "other",
            "this",
            "especially",
            "something",
            "which",
            "someone",
            "person",
            "thing",
            "state",
            "quality",
            "being",
            "used",
            "having",
            "more",
            "than",
            "into",
            "such",
            "when",
            "relating",
            "usually",
            "like",
            "action",
            "make",
            "act",
            "often",
            "making",
            "through",
            "about",
            "without",
            "some",
            "part",
            "their",
            "between",
            "also",
            "what",
            "doing",
            "made",
            "particular",
            "pertaining",
            "relating",
            "using",
            "generally",
            "called",
            "each",
            "given",
            "become",
            "very",
            "time",
            "means",
            "another",
            "kind",
            "over",
            "people",
        }
        if overlap:
            return "shared-gloss"
    return None


def candidates(
    words,
    wn,
    wiki,
    observed=None,
    *,
    roots=None,
    glosses=None,
    synonyms=None,
    rejected=None,
):
    edges = defaultdict(lambda: defaultdict(dict))
    roots = words if roots is None else roots
    rejected = {} if rejected is None else rejected

    def consider(word, root, source, rel, ids=(), common=False):
        if word not in words or word == root:
            return
        if observed is not None and root in words:
            observed[tuple(sorted((word, root)))].add(source + ":" + rel)
        if rel == "related":
            return
        marker = spelling(root, word, rel if source == "wordnet" else "derivation")
        if not marker:
            if (
                source == "wiktionary"
                and rel not in ("form-of", "derived")
                or source == "wordnet"
                and len(word) >= len(root)
            ):
                rejected.setdefault((word, root), "无透明直接词缀")
            return
        if root not in roots:
            rejected[word, root] = "缺少独立英语词根"
            return
        if source == "wordnet" and not common and glosses is not None:
            if not gloss_evidence(word, root, glosses, synonyms, marker):
                rejected[word, root] = "非前三义项且无释义支持"
                return
        pair = edges[word][root]
        proof = (rel, marker, *ids)

        def priority(p):
            return (p[0] in ("derived", "form-of"), p)

        if source not in pair or priority(proof) < priority(pair[source]):
            pair[source] = proof

    for left, right, rel, source, target, *ranks in wn:
        consider(
            left, right, "wordnet", rel, (source, target), not ranks or ranks[0] <= 3
        )
        if rel != "pertainym":
            consider(
                right,
                left,
                "wordnet",
                rel,
                (target, source),
                not ranks or ranks[1] <= 3,
            )
    for word, root, rel in wiki:
        consider(word, root, "wiktionary", rel)
    for word, options in list(edges.items()):
        for root, proofs in list(options.items()):
            if glosses is not None and "wordnet" not in proofs:
                reason = gloss_evidence(
                    word, root, glosses, synonyms, proofs["wiktionary"][1]
                )
                if not reason:
                    rejected[word, root] = "首义未解释直接根"
                    del options[root]
                    continue
                proofs["wiktionary"] += (reason,)
            rejected.pop((word, root), None)
        if not options:
            del edges[word]
    return edges


def compile_families(words, edges):
    links = {}
    excluded = {}
    ambiguous = {}
    conflicts = {}

    # 等长词尾变化不能按长度或字母序推断亲缘；每个候选父节点均先定族。
    dependencies = {
        w: sorted(r for r in edges[w] if (w, r) not in BLOCKED) for w in sorted(edges)
    }
    for word in TopologicalSorter(dependencies).static_order():
        if word not in edges:
            continue
        options = edges[word]
        valid = []
        for root in sorted(options):
            head = links.get(root, {}).get("head", root)
            if (word, root) in BLOCKED:
                excluded[word + " ← " + root] = BLOCKED[word, root]
            elif (word, head) in BLOCKED:
                excluded[word + " ← " + root] = (
                    f"经 {root} 将归到 {head}，" + BLOCKED[word, head]
                )
            else:
                valid.append(root)
        if not valid:
            continue

        def priority(r):
            return (-len(options[r]), "wordnet" not in options[r], -len(r), r)

        root = min(valid, key=priority)
        if len(valid) > 1:
            ambiguous[word] = {r: sorted(options[r]) for r in sorted(valid)}
            if (
                len({s for r in valid for s in options[r]}) > 1
                and len({tuple(sorted(options[r])) for r in valid}) > 1
            ):
                conflicts[word] = ambiguous[word]
        parent = links.get(root, {})
        links[word] = dict(
            root=root,
            head=parent.get("head", root),
            depth=parent.get("depth", 0) + 1,
            evidence=options[root],
        )
    groups = defaultdict(list)
    for w in sorted(words):
        groups[links.get(w, {}).get("head", w)].append(w)
    fallback = {}
    for head, members in groups.items():
        if curriculum_level(head) == "unlisted":
            level = min(map(curriculum_level, members), key=list(LEVEL_LABELS).index)
            if level != "unlisted":
                fallback[head] = level
    sources = Counter("+".join(sorted(e["evidence"])) for e in links.values())
    chains = [w for w, e in links.items() if e["depth"] == 2]
    only = [w for w, e in links.items() if "wordnet" not in e["evidence"]]

    def sample(pool, n):
        return random.Random(20261224).sample(sorted(pool), min(n, len(pool)))

    report = dict(
        lemmas=len(words),
        families=len(groups),
        derived=len(links),
        sources=sources,
        chains=chains,
        ambiguities=ambiguous,
        conflicts=conflicts,
        excluded=excluded,
        depths=Counter(e["depth"] for e in links.values()),
        fallback=fallback,
        wiki_sample=sample(only, 50),
        chain_sample=sample(chains, 20),
    )
    return links, report


GOLD = ROOT / "backend/tests/fixtures/english_family_gold.csv"


def evaluate(words, links, path=GOLD):
    """只在最终词族上评分，不把未收录端点计为反例命中成功。"""
    report = {}
    with path.open(encoding="utf-8") as f:
        pairs = list(csv.DictReader(f))
    for expected in ("positive", "negative"):
        cases = [(p["word"], p["root"]) for p in pairs if p["expected"] == expected]
        missing = [(w, r) for w, r in cases if not {w, r} <= words]
        valid = [(w, r) for w, r in cases if {w, r} <= words]
        matched = [
            (w, r)
            for w, r in valid
            if links.get(w, {}).get("head", w) == links.get(r, {}).get("head", r)
        ]
        report[expected] = dict(
            total=len(valid),
            matched=len(matched),
            missing=missing,
            errors=[p for p in valid if (p in matched) != (expected == "positive")],
        )
    for key, group in (("recall", "positive"), ("false_link_rate", "negative")):
        counts = report[group]
        report[key] = counts["matched"] / counts["total"] if counts["total"] else None
    return report


def residuals(words, frequencies, observed, edges, links, report):
    """审计不反向参与择根。双向词义证据按无序词对去重。"""
    rejected = defaultdict(list)
    for (a, b), proofs in sorted(observed.items()):
        pair = None
        for w, r in ((a, b), (b, a)):
            if r in edges.get(w, {}):
                pair = w, r
                break
        if pair:
            w, r = pair
            if links.get(w, {}).get("root") == r:
                continue
            if (key := f"{w} ← {r}") in report["excluded"]:
                reason = "显式剔除"
                conclusion = report["excluded"][key]
            else:
                reason = "多根择优"
                conclusion = "直接根已选 " + links[w]["root"]
        else:
            w, r = sorted((a, b), key=lambda x: (-len(x), x))
            if proofs == {"wiktionary:related"}:
                reason = "仅相关词"
                conclusion = "缺少合格的定向交替，不以宽泛相关词直接归并"
            elif proofs - {"wiktionary:related"} == {"wordnet:antonym"}:
                reason = "反义非否定派生"
                conclusion = "不符合否定前缀，不建立派生边"
            elif links.get(a, {}).get("head", a) == links.get(b, {}).get("head", b):
                reason = "已间接同族"
                conclusion = "已有路径，不另建直接边"
            elif any(
                w == r + other or w == other + r
                for other in (w[len(r) :], w[: -len(r)])
                if other in words and len(other) >= 2
            ):
                reason = "疑似复合词"
                conclusion = "剩余部分也是独立词，无合格词缀，不拆复合词"
            else:
                reason = "无合格形态或方向"
                conclusion = "词典关联未通过有向交替规则，不据此推断直接派生"
        rejected[reason].append([w, r, ", ".join(sorted(proofs)), conclusion])
    # 形态枚举与实际校验共用同一函数。枚举同首字母及去前缀后的根。
    roots = defaultdict(list)
    for root in words:
        roots[root[0]].append(root)
    no_evidence = []
    if frequencies:
        for word in sorted(words, key=lambda w: (-frequencies[w], w)):
            possible = set(roots[word[0]])
            for prefix in (*NEGATIVE, *PREFIXES):
                if word.startswith(prefix):
                    possible.add(word[len(prefix) :].lstrip("-"))
            for root in sorted(possible, key=lambda r: (-frequencies.get(r, 0), r)):
                if (
                    root not in words
                    or root == word
                    or tuple(sorted((word, root))) in observed
                ):
                    continue
                marker = spelling(root, word, "derivation")
                if marker:
                    no_evidence.append([word, root, frequencies[word], marker])
                    if len(no_evidence) == 100:
                        break
            if len(no_evidence) == 100:
                break
    return dict(
        rejected=rejected,
        no_evidence=no_evidence,
        rejection_counts={k: len(v) for k, v in rejected.items()},
    )


def build(entries, stream, output):
    words = set()
    roots = set()
    first = {}
    wiki = set()
    comparisons = defaultdict(set)
    for pos, w, definition, relations, forms, independent in entries:
        words.add(w)
        if independent:
            roots.add(w)
        if definition and independent:
            first.setdefault((w, pos), definition)
        if not independent and pos == "adj":
            for a, b, kind in list(relations):
                if kind == "form-of" and definition.startswith(
                    ("comparative form", "superlative form")
                ):
                    comparisons[w].add(b)
            continue
        for a, b, rel in relations:
            if (
                rel != "related"
                and WORD.fullmatch(a)
                and WORD.fullmatch(b)
                and (rel != "derived" or a.startswith(b[:2]) or a.endswith(b))
            ):
                wiki.add((a, b, rel))
        if pos == "adj":
            for form, tags in forms:
                if form != w:
                    comparisons[form].add(w)
    glosses = {}
    positions = defaultdict(set)
    synonyms = defaultdict(set)
    wn = list(wordnet(stream, roots, synonyms, glosses, positions))
    primary = dict(glosses)
    wiki_first = {}
    for (w, pos), definition in first.items():
        wiki_first[w] = wiki_first.get(w, "") + " " + definition
        if w not in positions or pos in positions[w]:
            glosses[w] = definition + " " + glosses.get(w, "")
    competing = {w for w, pos in first if pos != "adj"}
    # 不让无现代释义的历史拼写（如 satisfie）阻断 -y 屈折。
    nominal_verbal = {w for w, pos in first if pos in {"noun", "verb"}}
    nominal_verbal.update(
        w for w, kinds in positions.items() if kinds & {"noun", "verb"}
    )
    del first
    words.update(roots)
    rejected = {}
    for w, opts in comparisons.items():
        if len(opts) == 1 and (w not in positions or "adj" in positions[w]):
            root = next(iter(opts))
            if w in words:
                glosses[w] = glosses.get(w, "") + " " + root
                wiki.add((w, root, "form-of"))
    edges = candidates(
        words,
        wn,
        sorted((w, r, k) for w, r, k in wiki if w in roots or w in comparisons),
        roots=roots,
        glosses=glosses,
        synonyms=synonyms,
        rejected=rejected,
    )
    # 同形异义风险高的后缀及 re- 不采纳与 OEWN 常用义冲突的罕见解释。
    for w, options in list(edges.items()):
        for r, proofs in list(options.items()):
            if "wordnet" in proofs:
                continue
            marker = proofs["wiktionary"][1]
            if comparisons.get(w) == {r} and (
                w not in positions or "adj" in positions[w]
            ):
                continue
            if (
                marker == "-ed"
                and w.endswith("ied")
                and r.endswith("y")
                and "verb" in positions.get(r, ())
                and proofs["wiktionary"][0] == "form-of"
            ):
                # 已通过释义检查的规则 y → ied 分词有明确动词词条，无需再按同形名词义复核。
                continue
            if marker == "-ed" and r.endswith("ee") and w == r + "d":
                rejected[w, r] = "不符合规则分词"
                del options[r]
            elif (
                marker in ("-er", "-ier", "-ed", "-ing", "re-")
                and w in primary
                and not gloss_evidence(w, r, wiki_first, {}, marker)
            ):
                rejected[w, r] = "高歧义词形缺少常用义解释"
                del options[r]
    links, report = compile_families(words, edges)
    report["independent"] = len(roots)
    report["rejections"] = Counter(rejected.values())
    report["rejected"] = [(w, r, reason) for (w, r), reason in sorted(rejected.items())]
    report["evaluation"] = evaluate(words, links)
    fixes = {
        w: next(iter(options))
        for w, options in comparisons.items()
        if len(options) == 1 and w.endswith(("er", "est"))
    }
    ie = {
        w[:-1] + "ie": w
        for w in roots
        if w.endswith("y")
        and w[:-1] + "ie" not in nominal_verbal
        and w in nominal_verbal
    }
    with (
        output.open("wb") as raw,
        gzip.GzipFile(fileobj=raw, filename="", mode="wb", mtime=0) as f,
    ):
        for word, e in sorted(links.items()):
            f.write(
                (
                    json.dumps(
                        [word, e["root"], e["head"], e["depth"], e["evidence"]],
                        separators=(",", ":"),
                        sort_keys=True,
                    )
                    + "\n"
                ).encode()
            )
    data = {
        "ie": ie,
        "comparatives": fixes,
        "unambiguous": sorted(
            w
            for w in fixes
            if w not in competing and not (positions.get(w, set()) - {"adj", "adv"})
        ),
    }
    output.with_name("english_inflections.json.gz").write_bytes(
        gzip.compress(
            json.dumps(data, sort_keys=True, separators=(",", ":")).encode(), mtime=0
        )
    )
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--wordnet",
        type=Path,
        default=ROOT
        / ".runtime/sources/english-curriculum/english-wordnet-2026.xml.gz",
    )
    parser.add_argument(
        "--wiki", type=Path, default=ROOT / ".runtime/sources/english-families"
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=ROOT / "backend/app/data/english/word_families.jsonl.gz",
    )
    args = parser.parse_args()
    with gzip.open(args.wordnet, "rb") as stream:
        report = build(wiki_entries(args.wiki), stream, args.output)
    json.dump(report, sys.stdout, ensure_ascii=False, sort_keys=True)


if __name__ == "__main__":
    main()
