"""从题库原形快照、OEWN 与 Wiktionary 构建最多两层的词族。"""

import argparse
from collections import Counter, defaultdict
import gzip
import json
from pathlib import Path
import random
import re
import sys

from scripts.build_english_curriculum import EXCLUSIONS, ROOT, affix, lexical_links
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
}


def wiki_links(entry):
    word = entry["word"]
    for template in entry.get("etymology_templates", []):
        args = template.get("args", {})
        if args.get("1") != "en":
            continue
        name = template["name"]
        start = 2
        if name == "ety":
            name = args.get("2", "").removeprefix(":")
            start = 3
        parts = [
            args[str(i)].split("<")[0]
            for i in range(start, start + 4)
            if str(i) in args
        ]
        if name in TEMPLATES and len(parts) >= 2:
            kind = TEMPLATES[name]
            roots = {
                "prefix": parts[1:2],
                "suffix": parts[:1],
                "confix": parts[1:2],
            }.get(kind, parts)
            for root in roots:
                if re.fullmatch("[a-z]+(?:-[a-z]+)*", root):
                    yield word, root, TEMPLATES[name]
        elif name in {"der", "derived"} and len(parts) == 2 and parts[0] == "en":
            yield word, parts[1], "derived"
    for sense in entry.get("senses", []):
        for ref in sense.get("form_of", []):
            yield word, ref["word"], "form-of"
    for ref in entry.get("derived", []):
        yield ref["word"], word, "derived"


def wiki_stream(directory, words):
    for pos in ("adv", "adj", "verb", "noun"):
        with (directory / f"{pos}.jsonl").open("rb") as stream:
            for line in stream:
                if (
                    b'"etymology_templates"' not in line
                    and b'"form_of"' not in line
                    and b'"derived"' not in line
                ):
                    continue
                entry = json.loads(line)
                if entry["word"] in words:
                    yield from wiki_links(entry)


def spelling(root, word, relation):
    marker = affix(root, word, relation)
    if marker or relation == "antonym":
        return marker
    for ending in ("ing", "ed", "ent", "ant", "ency", "ancy", "y", "ic", "ian", "ish"):
        if not word.endswith(ending):
            continue
        stem = word[: -len(ending)]
        if (
            stem == root
            or (root.endswith("e") and stem == root[:-1])
            or (root.endswith("y") and stem == root[:-1] + "i")
            or (
                re.search(r"[^aeiou][aeiou][b-df-hj-np-tv-z]$", root)
                and stem == root + root[-1]
            )
        ):
            return "-" + ending
    return None


def candidates(words, wn, wiki):
    edges = defaultdict(lambda: defaultdict(dict))
    for left, right, rel, source, target in wn:
        if left not in words or right not in words or left == right:
            continue
        for word, root in ((left, right), (right, left)):
            if rel == "pertainym" and word != left:
                continue
            marker = spelling(root, word, rel)
            if marker:
                evidence = (rel, marker, source, target)
                pair = edges[word][root]
                pair["wordnet"] = min(evidence, pair.get("wordnet", evidence))
    for word, root, rel in wiki:
        if root not in words or word not in words or word == root:
            continue
        marker = spelling(root, word, "derivation")
        if marker:
            evidence = (rel, marker)
            pair = edges[word][root]
            pair["wiktionary"] = min(evidence, pair.get("wiktionary", evidence))
    return edges


def compile_families(words, edges):
    links = {}
    excluded = {}
    ambiguous = {}
    conflicts = {}
    capped = {}
    # 等长变化只可能为 -le → -ly。先处理父节点，再确定子节点的深度。
    for word in sorted(edges, key=lambda w: (len(w), w.endswith("ly"), w)):
        options = edges[word]
        valid = []
        for root in sorted(options):
            if (word, root) in BLOCKED:
                excluded[word + " ← " + root] = BLOCKED[word, root]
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lemmas", type=Path, required=True)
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
    words = set(args.lemmas.read_text().splitlines())
    with gzip.open(args.wordnet, "rb") as stream:
        edges = candidates(words, lexical_links(stream), wiki_stream(args.wiki, words))
    data, report = compile_families(words, edges)
    if not data or not report["wiki_sample"]:
        raise ValueError("缺少可用词族证据")
    args.output.write_text(
        json.dumps(data, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
    )
    json.dump(report, sys.stdout, ensure_ascii=False, sort_keys=True, indent=2)


if __name__ == "__main__":
    main()
