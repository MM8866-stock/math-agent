"""从题库原形快照、OEWN 与 Wiktionary 构建最多两层的词族。"""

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

from scripts.build_english_curriculum import (
    ALTERNATIONS,
    NEGATIVE,
    PREFIXES,
    EXCLUSIONS,
    ROOT,
    affix,
    lexical_links,
)
from app.services.questions.english_curriculum import LEVEL_LABELS, curriculum_level

BLOCKED = {
    **EXCLUSIONS,
    ("tender", "tend"): "温柔、柔软的常见形容词不同于照管者。",
    ("emergency", "emerge"): "紧急事件不能按出现、浮现理解。",
    ("copious", "copy"): "大量的与复制的常用义不同。",
    ("apartment", "apart"): "住宅与分开的构词关系不透明。",
    ("flagship", "flag"): "旗舰中的 ship 是独立名词，属于复合词。",
    ("appliance", "apply"): "电器与申请、应用的常用义不同。",
    ("affection", "affect"): "喜爱与影响的常用义不同。",
    ("infamous", "famous"): "臭名昭著不表示不出名。",
    ("feed", "fee"): "喂养与支付费用的罕见过去式同形。",
    ("seed", "see"): "种子与see的非标准过去式同形。",
    ("bitter", "bit"): "苦味与咬或小块的词义不同。",
    ("offer", "off"): "提供不是关闭或离开的人。",
    ("apply", "apple"): "申请或应用不是苹果味的形容词。",
    ("flower", "flow"): "花朵不是流动者。",
    ("number", "numb"): "数字不同于更麻木。",
    ("steady", "stead"): "稳定与位置、代替义不透明。",
    ("army", "arm"): "军队不是手臂的性质。",
    ("archer", "arch"): "弓箭手不按拱门义归类。",
    ("banner", "ban"): "横幅不是禁止者。",
    ("beer", "be"): "啤酒与存在者同形。",
    ("corner", "corn"): "角落不是种植玉米者。",
    ("factory", "factor"): "工厂与因素的构词关系不透明。",
    ("important", "import"): "重要与进口的常用义不同。",
    ("irony", "iron"): "讽刺不同于铁质的。",
    ("letter", "let"): "字母或信件不是出租者。",
    ("better", "bet"): "比较级不同于投注者。",
    ("manner", "man"): "方式不同于人的派生义。",
    ("litter", "lit"): "垃圾不同于点燃者。",
    ("summer", "sum"): "夏天不同于求和者。",
    ("shower", "show"): "淋浴或阵雨不同于展示者。",
    ("tally", "tall"): "计数不同于高的性质。",
    ("tidy", "tide"): "整洁与潮汐无直接关系。",
    ("wary", "ware"): "谨慎不是商品的性质。",
    ("witness", "wit"): "见证者不能从机智推断。",
    ("rubber", "rub"): "橡胶与摩擦者常见义不同。",
    ("rugged", "rug"): "崎岖与地毯义不同。",
    ("dying", "dye"): "死亡与染色的非标准写法同形。",
    ("evening", "even"): "晚间不同于使平整的动作。",
    ("likely", "like"): "可能与喜欢的常见义不同。",
    ("hardly", "hard"): "几乎不与努力地意思相反。",
    ("barely", "bare"): "几乎不与裸露的常用义不同。",
    ("income", "come"): "收入不同于进来。",
    ("indeed", "deed"): "确实与行为或契据不同。",
    ("indoor", "door"): "室内是空间复合义而非否定门。",
    ("inbox", "box"): "收件箱为复合词。",
    ("input", "put"): "输入为复合义而非否定放置。",
    ("infield", "field"): "内场的in是方位成分。",
    ("inflow", "flow"): "流入的in是方向成分。",
    ("inland", "land"): "内陆的in是方位成分。",
    ("inside", "side"): "内部为方位复合义。",
    ("insight", "sight"): "洞察力不同于视力或景象。",
    ("instead", "stead"): "代替是凝固表达。",
    ("intake", "take"): "摄入为方向复合义。",
    ("inward", "ward"): "向内与病房义无关。",
    ("inform", "form"): "告知不是否定形式。",
    ("impress", "press"): "留下印象与按压义不同。",
    ("discard", "card"): "丢弃不局限于弃牌。",
    ("discover", "cover"): "发现不同于去掉遮盖物。",
    ("disclose", "close"): "披露不同于打开或不关闭。",
    ("refuse", "fuse"): "拒绝与再次熔合不同。",
    ("repair", "pair"): "修理不同于重新配对。",
    ("remember", "member"): "记住不同于重新成为会员。",
    ("retire", "tire"): "退休不同于再次疲惫。",
    ("refine", "fine"): "提炼不同于再次罚款。",
    ("remove", "move"): "移除与再次移动不同。",
    ("recover", "cover"): "恢复不是重新遮盖。",
    ("relay", "lay"): "接力不同于重新铺设。",
    ("repetition", "petition"): "重复不是再次请愿。",
    ("resort", "sort"): "度假地或求助不同于重新排序。",
    ("resign", "sign"): "辞职与再次签约不同。",
    ("restore", "store"): "修复不同于再次存储。",
    ("resource", "source"): "资源不是再次采购的动作。",
    ("retreat", "treat"): "撤退不同于再次治疗。",
    ("remark", "mark"): "评论不同于重新标记。",
    ("reproof", "proof"): "责备不同于再次校对。",
    ("repose", "pose"): "休息不同于重新摆姿势。",
    ("represent", "present"): "代表不同于再次呈现。",
    ("recite", "cite"): "背诵不同于再次引用。",
    ("recall", "call"): "回忆不同于再次打电话。",
    ("recognition", "cognition"): "认可与认知的重复动作不同。",
    ("recollection", "collection"): "回忆不同于再次收集。",
    ("recount", "count"): "叙述不能统一按重新计数处理。",
    ("awful", "awe"): "糟糕与敬畏的常用义不同。",
    ("mummy", "mum"): "木乃伊与妈妈同形。",
    ("sneaker", "sneak"): "运动鞋不是潜行者。",
    ("slipper", "slip"): "拖鞋不是滑倒者。",
    ("kitty", "kit"): "小猫不能按套件推断。",
}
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


def wiki_stream(directory, words):
    for pos in ("adv", "adj", "verb", "noun"):
        with (directory / f"{pos}.jsonl").open("rb") as stream:
            for line in stream:
                entry = json.loads(line)
                if entry["word"] in words:
                    yield from wiki_links(entry)


def spelling(root, word, relation):
    return affix(root, word, relation, family=True)


def related_alternation(root, word):
    # 排除普通追加、任意去 e 等弱证据（例如 police / policy）。
    for old in ("ant", "ent", "y", "ce"):
        stem = root[: -len(old)]
        if len(stem) >= 4 and root.endswith(old) and not root.endswith("ify"):
            return any(word == stem + suffix for suffix in ALTERNATIONS[old])
    return False


def candidates(words, wn, wiki, observed=None):
    edges = defaultdict(lambda: defaultdict(dict))

    def priority(proof):
        # 同源保留最具体的模板类型，词义 ID 作稳定决胜。
        return (
            proof[0] in ("related", "derived", "form-of"),
            proof[0] == "related",
            proof,
        )

    def consider(word, root, source, rel, ids=()):
        if root not in words or word not in words or word == root:
            return
        if observed is not None:
            observed[tuple(sorted((word, root)))].add(source + ":" + rel)
        marker = spelling(root, word, rel if source == "wordnet" else "derivation")
        # related 本身不指定方向。仅接受具有专门词尾交替且保留长词干的关系。
        if rel == "related" and not related_alternation(root, word):
            return
        if marker:
            proof = (rel, marker, *ids)
            pair = edges[word][root]
            if source not in pair or priority(proof) < priority(pair[source]):
                pair[source] = proof

    for left, right, rel, source, target in wn:
        consider(left, right, "wordnet", rel, (source, target))
        if rel != "pertainym":
            consider(right, left, "wordnet", rel, (source, target))
    for word, root, rel in wiki:
        consider(word, root, "wiktionary", rel)
    return edges


def compile_families(words, edges):
    links = {}
    excluded = {}
    ambiguous = {}
    conflicts = {}
    capped = {}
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
            elif links.get(root, {}).get("depth") == 2:
                capped.setdefault(word, []).append(root)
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
        capped=capped,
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
            elif r in report["capped"].get(w, []):
                reason = "超过两层"
                conclusion = "保留词典关系，第三层不归并"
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--lemmas",
        type=Path,
        required=True,
        help="每行 lemma 和总次数，省略次数时不输出高频无证据候选",
    )
    parser.add_argument("--wordnet", type=Path, required=True)
    parser.add_argument(
        "--wiki", type=Path, default=ROOT / ".runtime/sources/english-families"
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=ROOT / "backend/app/data/english/word_families.json",
    )
    args = parser.parse_args()
    words = set()
    frequencies = {}
    for line in args.lemmas.read_text(encoding="utf-8").splitlines():
        word, *counts = line.split()
        words.add(word)
        if counts:
            frequencies[word] = int(counts[0])
    if frequencies and set(frequencies) != words:
        raise ValueError("有频次时每个原形都必须提供频次")
    observed = defaultdict(set)
    with gzip.open(args.wordnet, "rb") as stream:
        edges = candidates(
            words, lexical_links(stream), wiki_stream(args.wiki, words), observed
        )
    data, report = compile_families(words, edges)
    report["evaluation"] = evaluate(words, data)
    report["observed_pairs"] = len(observed)
    report.update(residuals(words, frequencies, observed, edges, data, report))
    if not data or not report["wiki_sample"]:
        raise ValueError("缺少可用词族证据")
    args.output.write_text(
        json.dumps(data, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
    )
    json.dump(report, sys.stdout, ensure_ascii=False, sort_keys=True, indent=2)


if __name__ == "__main__":
    main()
