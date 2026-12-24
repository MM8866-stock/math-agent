"""从课标 PDF 和 Open English WordNet 2026 LMF 离线编译最低词汇等级表。"""

import argparse
from collections import Counter
from dataclasses import dataclass
import gzip
import json
import random
import xml.etree.ElementTree as ET
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
LEVELS = ("primary", "junior", "senior_required", "senior_elective")
WORD = re.compile(r"[a-zé][a-zé.'-]*(?: [a-zé][a-zé.'-]*)*")


@dataclass(frozen=True)
class Entry:
    word: str
    aliases: tuple[str, ...] = ()
    stars: int = 0


def parse_entry(cell: str) -> Entry:
    """斜线两侧同列为一个课标条目，保留所有独立写法，不拆多词条目。"""
    raw = " ".join(cell.lower().replace("’", "'").split())
    stars = len(raw) - len(raw.rstrip("*"))
    raw = raw.rstrip("*").strip()
    head, left, note = raw.partition("(")
    forms = re.split(r"\s*/\s*", head.strip())
    if left:
        if not note.endswith(")"):
            raise ValueError(cell)
        note = note[:-1].strip()
        if not head.endswith(" "):  # toward(s)
            forms.append(head + note)
        elif note == "to":  # according (to)
            forms.append(head.strip() + " " + note)
        else:
            note = re.sub(r"^(?:pl\.|=)\s*", "", note)
            forms.extend(re.split(r"\s*(?:[,/]\s*(?:ame )?|\bame )", note))
    forms = list(dict.fromkeys(x.strip() for x in forms if x.strip()))
    if stars > 2 or not forms or any(not WORD.fullmatch(x) for x in forms):
        raise ValueError(cell)
    return Entry(forms[0], tuple(forms[1:]), stars)


def parse_columns(text: str, errors: list[str]) -> list[Entry]:
    entries = []
    headings = set()
    pending = {}
    for line in text.splitlines():
        if not line.strip() or re.fullmatch(
            r"\s*(?:- \d+ -|\d+|│.*│|普通高中英语课程标准.*)\s*", line
        ):
            continue
        cells = re.split(r" {2,}", line.strip())
        if len(cells) > 2:
            errors.append(line)
            continue
        for column, cell in enumerate(cells):
            # 每个大写字母标题只出现一次，第二个 I 是代词。
            if re.fullmatch("[A-Z]", cell) and cell not in headings:
                headings.add(cell)
                continue
            if column in pending:
                cell = pending.pop(column) + " " + cell
            if cell.count("(") > cell.count(")"):
                pending[column] = cell
                continue
            try:
                entries.append(parse_entry(cell))
            except ValueError:
                errors.append(cell)
    errors.extend(pending.values())
    return entries


def _between(text: str, start: str, end: str) -> str:
    _, found_start, rest = text.partition(start)
    content, found_end, _ = rest.partition(end)
    if not found_start or not found_end:
        raise ValueError(f"未找到课标章节边界 {start!r} 至 {end!r}")
    return content


def parse_geography(text: str, errors: list[str]) -> list[Entry]:
    """读取义教地名附表；词性列不作为词条，跨页末行保留完整国名。"""
    entries = []
    pending = ""
    for line in text.splitlines():
        if not line.strip() or re.fullmatch(r"\s*- \d+ -\s*", line):
            continue
        for cell in re.split(r" {2,}", line.strip()):
            if cell in {"n.", "n., adj."}:
                continue
            if cell.endswith(" of"):
                pending = cell + " "
                continue
            try:
                entries.append(parse_entry(pending + cell))
            except ValueError:
                errors.append(pending + cell)
            pending = ""
    if pending:
        errors.append(pending)
    return entries


def parse_verbs(text: str, errors: list[str]) -> list[Entry]:
    verbs = []
    for line in text.splitlines():
        if not line.strip() or re.fullmatch(r"\s*- \d+ -\s*", line):
            continue
        columns = re.split(r" {2,}", line.strip())
        if len(columns) != 3:
            errors.append(line)
            continue
        # 去除原表消歧注释、音标，保留 be 的现在式及并列变体。
        raw = re.sub(r"/[^/ ]+/|\((?:fix at top|position)\)|—", "", line).lower()
        forms = list(dict.fromkeys(re.findall("[a-z]+", raw)))
        if not forms or re.search(r"[^a-z\s,()/]", raw):
            errors.append(line)
        else:
            verbs.append(Entry(forms[0], tuple(forms[1:])))
    return verbs


def compile_levels(
    primary: list[Entry],
    junior: list[Entry],
    senior: list[Entry],
    calendar: list[Entry],
    verbs: list[Entry],
    geography: tuple[Entry, ...] = (),
):
    # 先确定各表本词的级别。过去式可能也是独立词头（如 found），不把两个词族串联。
    entries = {}
    lookup = {}

    def add(entry: Entry, level: str):
        word = entry.word
        forms = (word, *entry.aliases)
        for form in forms:
            if form not in lookup or LEVELS.index(level) < LEVELS.index(lookup[form]):
                lookup[form] = level
        entries.setdefault(word, set()).update(entry.aliases)

    for item in primary:
        add(item, "primary")
    for item in junior:
        add(item, "primary" if item.stars else "junior")
    # 五月 May 与情态动词 may 同形，月份不能决定 might 的等级。
    base_levels = lookup.copy()
    for item in verbs:
        add(item, base_levels.get(item.word, "junior"))
    for item in calendar:
        add(item, "primary")
    for item in geography:
        add(item, "junior")
    compulsory = set(lookup)
    differences = []
    for item in sorted(senior, key=lambda e: e.stars):
        # 高中词头可能正是义教别名（television），反向排列的别名也要补全。
        forms = (item.word, *item.aliases)
        known = [lookup[f] for f in forms if f in lookup]
        if not item.stars and not compulsory.intersection(forms):
            differences.append(item.word)
        level = min([LEVELS[1 + item.stars], *known], key=LEVELS.index)
        add(item, level)
    return lookup, entries, sorted(differences)


def build(compulsory: str, high: str):
    errors = []
    # 先切到附录正文，避开目录中的同名页码。
    compulsory = compulsory.split("Level 2 Vocabulary List", 1)[-1]
    primary = parse_columns(_between(compulsory, "- 110 -", "- 117 -"), errors)
    junior = parse_columns(_between(compulsory, "- 118 -", "- 137 -"), errors)
    senior = parse_columns(_between(high, "供教学参考。", "主要国家名称"), errors)
    numbers = _between(compulsory, "Ordinal numbers", "- 138 -")
    dates = _between(
        compulsory,
        "Days of the week",
        "Selected Geographical Terms and Related Information",
    )
    supplements = parse_columns(numbers + "\n" + dates, errors)
    verbs = parse_verbs(_between(compulsory, "Past participle", "- 143 -"), errors)
    geography = parse_geography(
        _between(
            compulsory,
            "Selected Geographical Terms and Related Information",
            "Abbreviations of Selected Key Organisations",
        ),
        errors,
    )
    lookup, entries, differences = compile_levels(
        primary, junior, senior, supplements, verbs, tuple(geography)
    )
    primary_set = {e.word for e in primary}
    starred = {e.word for e in junior if e.stars}
    report = {
        "main_lists": {
            name: {"actual": len(rows), "declared": target, "delta": len(rows) - target}
            for name, rows, target in (
                ("primary", primary, 505),
                ("junior_inclusive", junior, 1600),
                ("senior_inclusive", senior, 3000),
            )
        },
        "junior_starred": len(starred),
        "primary_missing_star": sorted(primary_set - starred),
        "starred_only": sorted(starred - primary_set),
        "senior_star_delta": {
            n: sum(e.stars == n for e in senior) - expected
            for n, expected in enumerate((1500, 500, 1000))
        },
        "senior_star_counts": dict(Counter(e.stars for e in senior)),
        "numbers_and_calendar": len(supplements),
        "irregular_verbs": len(verbs),
        "geographical_entries": len(geography),
        "senior_unstarred_only_count": len(differences),
        "senior_unstarred_only": differences,
        "notes": [
            "按主表条目计数，标题与附表不计入，括号、斜线变体及同栏续行不另算一条。",
            "二级主表优先于三级星号；高中按实际星号保留，不按声明比例调整。",
            "共用数字、月份和星期按最低适用等级计入小学，不规则形式随原形，地名附表补入初中。",
            "高中无星差集按义教主表、附表及别名匹配后计算；词头及别名分开统计。",
        ],
        "headwords": dict(Counter(lookup[k] for k in entries)),
        "including_aliases": dict(Counter(lookup.values())),
        "unparsed": errors,
    }
    return {
        "geographical": sorted({f for e in geography for f in (e.word, *e.aliases)}),
        "levels": dict(sorted(lookup.items())),
        "aliases": {k: sorted(v) for k, v in sorted(entries.items()) if v},
    }, report


# 只核验 WordNet 明示关系两端的拼写。长后缀在前，避免把 -ation 记为 -ion。
SUFFIXES = (
    "isation",
    "ization",
    "ically",
    "ation",
    "ative",
    "atory",
    "istic",
    "ition",
    "able",
    "ance",
    "atic",
    "ence",
    "etic",
    "hood",
    "ible",
    "ical",
    "less",
    "ling",
    "ment",
    "ness",
    "ship",
    "sion",
    "tion",
    "tive",
    "ward",
    "age",
    "ary",
    "ate",
    "dom",
    "ern",
    "ery",
    "ful",
    "ial",
    "ify",
    "ion",
    "ise",
    "ish",
    "ism",
    "ist",
    "ity",
    "ive",
    "ize",
    "let",
    "ory",
    "ous",
    "ual",
    "ure",
    "al",
    "ee",
    "en",
    "er",
    "ic",
    "ly",
    "or",
    "ry",
    "th",
    "ty",
)
PREFIXES = ("re", "en", "em", "mis", "over", "under", "inter", "pre", "co")
NEGATIVE = ("un", "dis", "in", "im", "ir", "il", "non")
RELATIONS = {"derivation", "pertainym", "antonym"}
EXCLUSIONS = {
    ("warder", "ward"): "看守来自看守、防卫义，不宜按病房等名词义一并排除。",
    ("momentous", "moment"): "意义重大的不能由片刻这一基础义推出。",
    ("declination", "decline"): "常见的赤纬、磁偏角不同于一般的下降或拒绝。",
    ("stretcher", "stretch"): "常用义担架不同于拉伸装置。",
    ("catchment", "catch"): "集水区、招生片区的含义不能据捕捉动作推断。",
    ("ringer", "ring"): "常见的替身、冒名者不同于敲钟人。",
    ("drawer", "draw"): "常用义抽屉不同于 WordNet 所连的绘图者。",
    ("layer", "lay"): "词典连到产蛋的母禽，不能据此过滤层次、图层。",
    ("skipper", "skip"): "船长或队长不同于跳跃的人。",
    ("tier", "tie"): "常用义层级不同于绑扎者。",
    ("sewer", "sew"): "下水道与缝纫者是同形异义词。",
    ("founder", "found"): "创办者来自创立，不能承接 find 过去式 found 的小学等级。",
    ("foundation", "found"): "基础、基金会不能承接 find 过去式 found 的小学等级。",
    ("lionize", "lion"): "奉为名人与狮子的基础义相距过远。",
    ("womanise", "woman"): "拈花惹草不是基础词 woman 的透明派生。",
    ("womanize", "woman"): "同 womanise，美式拼写同样排除。",
    ("archly", "arch"): "调皮地来自 arch 的戏谑义，与常用的拱门义不同。",
    ("necker", "neck"): "指拥吻者，不能承接脖子的基础义。",
    ("impaction", "impact"): "医学上的嵌塞、阻生不同于一般的影响或撞击。",
    ("multiply", "multiple"): "常见动词乘、繁殖不能按副词多重地处理。",
    ("quality", "qualify"): "质量或特性不等于获得资格。",
    ("optimist", "optimize"): "乐观者与最优化不构成直接派生。",
    ("final", "fine"): "最终的与罚款或优良义不同。",
    ("virtual", "virtue"): "虚拟的与美德不是可直接推导的关系。",
    ("expedition", "expedite"): "远征、考察不同于加速办理。",
    ("gutter", "gut"): "排水沟不是取出内脏的人。",
    ("recession", "recess"): "经济衰退与课间休息的常用义不同。",
    ("suit", "sue"): "诉讼只是 suit 的一个义项，不按起诉归并西装、合适等用法。",
    ("physical", "physics"): "身体、实体的常用义不能统一按物理学归并。",
    ("critical", "crisis"): "批判性、关键的常用义不能统一并入危机。",
    ("gradual", "grade"): "逐渐的与成绩、年级的常见义不同。",
    ("eventual", "event"): "最终的不是一般事件的属性。",
    ("passage", "pass"): "阅读题中指文章、段落，不能按经过或通行归并。",
    ("actual", "act"): "实际的与动作义不能直接互推。",
    ("bee", "be"): "蜜蜂不是 be 的古拼写。",
    ("haven", "have"): "避风港不是拥有的变形。",
    ("sorry", "sore"): "抱歉不同于疼痛的性质。",
    ("ridden", "rid"): "常见的骑乘分词不按摆脱义并入。",
    ("critic", "crisis"): "评论家与危机是词源相关而非直接派生。",
    ("mistake", "take"): "错误不能整体按拿错处理。",
    ("internet", "net"): "互联网是专门概念，不按普通网具判定。",
    ("dictionary", "diction"): "词典与措辞、发音的常用义不同。",
    ("property", "proper"): "财产、性质与恰当义不同。",
    ("undergo", "go"): "经历不同于在下方行走。",
    ("undertake", "take"): "承担不能由拿取的方位推断。",
    ("underdog", "dog"): "处于劣势的一方为比喻义，不是狗。",
    ("underlie", "lie"): "作为基础与躺或撒谎义不能混用。",
    ("underpin", "pin"): "支撑与普通别针义不同。",
    ("undermine", "mine"): "削弱不能按在下面采矿理解。",
    ("oversight", "sight"): "疏漏或监督与视力不同。",
    ("oversee", "see"): "监督不同于过度观看。",
    ("overhear", "hear"): "无意中听到不同于过度听取。",
    ("overlap", "lap"): "重叠与膝部或圈数义不同。",
    ("embrace", "brace"): "拥抱或接受与支架的常用义不同。",
    ("prefix", "fix"): "前缀与修理的常见义不同。",
    ("instance", "instant"): "实例与瞬间不是同一个义项。",
    ("research", "search"): "研究不同于再搜一次，保留研究词族。",
    ("university", "universe"): "大学不能按宇宙的性质理解。",
    ("party", "part"): "派对或政党不是部分的形容词。",
    ("organize", "organ"): "组织安排与器官的常用义不同。",
    ("organise", "organ"): "同 organize，英式拼写同样排除。",
    ("return", "turn"): "返回不等于再次转动。",
    ("disease", "ease"): "疾病与轻松的否定义不透明。",
    ("only", "one"): "仅仅不能按数字一的方式副词处理。",
    ("music", "muse"): "音乐不按沉思或缪斯义合并。",
    ("former", "form"): "以前的不是塑造者。",
    ("classic", "class"): "经典不是班级的形容词。",
    ("interview", "view"): "面试不能按相互观看理解。",
    ("understand", "stand"): "理解不是站在下方。",
    ("present", "sent"): "现在、展示与提前发送不同。",
    ("prepare", "pare"): "准备不同于提前削皮。",
    ("prevent", "vent"): "防止不同于提前通风。",
    ("overcome", "come"): "克服不同于过度到来。",
    ("overlook", "look"): "忽视不同于过度观看。",
    ("customer", "custom"): "顾客与习俗义不同。",
    ("discount", "count"): "折扣不能按否定计数理解。",
    ("dissolve", "solve"): "溶解不是解决的反义。",
    ("disappoint", "appoint"): "使失望不是取消任命。",
    ("portable", "port"): "便携的不同于港口、端口。",
    ("terrific", "terrify"): "极好的不同于恐吓。",
    ("indifferent", "different"): "不关心并非没有差异。",
    ("respective", "respect"): "各自的不能直接由尊重推断。",
    ("fleeting", "fleet"): "短暂的与船队义不同。",
    ("habitable", "habit"): "宜居的与习惯义不同。",
    ("encompass", "compass"): "包含不是使变为指南针。",
    ("relax", "lax"): "放松不同于再次松懈。",
    ("currency", "current"): "货币不能统一按当前的派生义处理。",
    ("business", "busy"): "business 通常表示商业或事务，不能按忙碌状态处理。",
}


# 有方向的词尾替换。词典给出关联，拼写只校验两端，不单独认定派生。
ALTERNATIONS = {
    "ceive": ("ception", "ceptive"),
    "icine": ("ical",),
    "able": ("ability",),
    "edy": ("ic", "ical"),
    "duce": ("duct",),
    "ible": ("ibility",),
    "ieve": ("ief",),
    "ique": ("ical", "ician"),
    "olve": ("olution",),
    "tend": ("tensive",),
    "ain": ("anation",),
    "ant": ("ance", "ancy"),
    "ate": ("ation", "ator", "ative", "acy", "atory"),
    "end": ("ension", "ention"),
    "ent": ("ence", "ency"),
    "ete": ("etitor", "etitive"),
    "ibe": ("iption", "iptive"),
    "ics": ("ical", "ician"),
    "ide": ("ision", "isive"),
    "ify": ("ification", "ity"),
    "ine": ("inal",),
    "ion": ("ious",),
    "ise": ("ision", "isation"),
    "ish": ("ication",),
    "ism": ("istic",),
    "ite": ("ition",),
    "ize": ("ization", "ition"),
    "mit": ("mission",),
    "orb": ("orption", "orptive"),
    "ous": ("osity", "ity"),
    "sis": ("tic", "tical", "ticism"),
    "uce": ("uction",),
    "ume": ("umption",),
    "ute": ("ution", "utive"),
    "al": ("ally",),
    "ce": ("tist", "tific", "tial"),
    "de": ("sion", "sive"),
    "er": ("ral", "ry", "rance", "rant", "rative", "ration"),
    "ia": ("ial", "ic"),
    "ic": ("ically", "ician"),
    "ie": ("ying",),
    "is": ("ize", "ise", "ic"),
    "it": ("icial",),
    "le": ("ly", "ility", "licity"),
    "nd": ("nsion", "nsible"),
    "hend": ("hensive",),
    "fend": ("fensive",),
    "se": ("sive", "sure"),
    "ss": ("sion",),
    "te": ("tion", "tition"),
    "ue": ("uit",),
    "um": ("ular", "ial"),
    "ve": ("tion",),
    "ze": ("sis", "st"),
    "e": (
        "ition",
        "ial",
        "atic",
        "etic",
        "al",
        "ious",
        "ary",
        "ory",
        "ative",
        "ison",
        "ible",
    ),
    "y": (
        "ic",
        "ical",
        "ist",
        "etic",
        "etical",
        "ication",
        "ent",
        "ial",
        "ity",
        "ize",
        "icist",
        "iable",
        "ier",
        "ify",
        "icant",
        "icable",
        "ous",
        "atic",
        "atize",
    ),
}
FAMILY_SUFFIXES = ("ing", "ed", "ent", "ant", "ency", "ancy", "y", "ian")


def affix(root: str, word: str, relation: str, *, family: bool = False) -> str | None:
    if relation not in RELATIONS or len(root) < 2 or root == word:
        return None
    for prefix in (*NEGATIVE, *PREFIXES):
        if word in (prefix + root, prefix + "-" + root):
            if relation == "derivation" or (
                prefix in NEGATIVE and relation == "antonym"
            ):
                return prefix + "-"
    if relation == "antonym":
        return None
    for old, endings in ALTERNATIONS.items():
        if not root.endswith(old):
            continue
        base = root[: -len(old)]
        if not base:
            continue
        for ending in endings:
            if word == base + ending:
                return {
                    "ly": "-ly",
                    "ility": "-ity",
                    "ability": "-ity",
                    "ibility": "-ity",
                    "ision": "-sion",
                }.get(ending, "-" + ending)
    if len(word) < len(root):
        return None
    for suffix in SUFFIXES + (FAMILY_SUFFIXES if family else ()):
        if not word.endswith(suffix):
            continue
        stem = word[: -len(suffix)]
        if (
            stem == root
            or (root.endswith("y") and stem == root[:-1] + "i")
            or (root.endswith("e") and stem == root[:-1])
            or (
                stem == root + root[-1]
                and re.search(r"[^aeiou][aeiou][b-df-hj-np-tv-z]$", root)
            )
        ):
            return "-" + suffix
    return None


def lexical_links(stream):
    """读取 OEWN LMF 的词义级关系；目标 ID 只通过 Sense 表解析。"""
    lemmas = {}
    edges = []
    for _, node in ET.iterparse(stream, events=("end",)):
        if node.tag == "LexicalEntry":
            lemma = node.find("Lemma").attrib["writtenForm"]
            if re.fullmatch("[a-z]+(?:-[a-z]+)?", lemma):
                for sense in node.findall("Sense"):
                    source = sense.attrib["id"]
                    lemmas[source] = lemma
                    for link in sense.findall("SenseRelation"):
                        relation = link.attrib["relType"]
                        if relation in RELATIONS:
                            edges.append((source, link.attrib["target"], relation))
            node.clear()
        elif node.tag == "Synset":
            # OEWN 的所有词条均在概念表之前；概念之间的关系不作派生证据。
            break
    for source, target, relation in edges:
        if target in lemmas:
            yield lemmas[source], lemmas[target], relation, source, target


def derive(levels: dict[str, str], links, *, exclusions=EXCLUSIONS):
    """只读原表；派生结果不加入可用词根集合，防止链式降低等级。"""
    matches = {}
    for left, right, relation, source, target in links:
        # 同长变化如 simple → simply、produce → product 也要用有向规则判别。
        root, word = right, left
        marker = affix(root, word, relation)
        if relation != "pertainym" and not marker:
            root, word = left, right
            marker = affix(root, word, relation)
        if root not in levels:
            continue
        if not marker or (word, root) in exclusions:
            continue
        level = levels[root]
        if word in levels and LEVELS.index(levels[word]) <= LEVELS.index(level):
            continue
        priority = (LEVELS.index(level), -len(root), root, relation, source, target)
        if word not in matches or priority < matches[word][0]:
            matches[word] = (
                priority,
                {
                    "root": root,
                    "level": level,
                    "affix": marker,
                    "relation": relation,
                    "source": source,
                    "target": target,
                },
            )
    return {word: matches[word][1] for word in sorted(matches)}


def build_derivations(path: Path, data: dict, report: dict) -> None:
    with gzip.open(path, "rb") as stream:
        candidates = derive(data["levels"], lexical_links(stream), exclusions=())
    # 抽样先于人工排除，保留误连证据；不能用排除后的样本反推原始精度。
    derived = {w: e for w, e in candidates.items() if (w, e["root"]) not in EXCLUSIONS}
    if not derived:
        raise ValueError("未读取到可用的 Open English WordNet 派生关系")
    data["derivations"] = derived
    report["derivations"] = {
        "candidate_count": len(candidates),
        "count": len(derived),
        "affixes": dict(sorted(Counter(e["affix"] for e in derived.values()).items())),
        "levels": dict(Counter(e["level"] for e in derived.values())),
        "relations": dict(Counter(e["relation"] for e in derived.values())),
        "excluded": {f"{w} <- {r}": reason for (w, r), reason in EXCLUSIONS.items()},
        "sample_seed": 20261224,
        "sample": [
            {"word": w, "root": candidates[w]["root"], "retained": w in derived}
            for w in random.Random(20261224).sample(
                list(candidates), min(50, len(candidates))
            )
        ],
    }


def extract(path: Path) -> str:
    return subprocess.run(
        ["pdftotext", "-layout", str(path), "-"],
        check=True,
        capture_output=True,
        encoding="utf-8",
    ).stdout


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--source-dir", type=Path, default=ROOT / ".runtime/sources/english-curriculum"
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=ROOT / "backend/app/data/english/curriculum_levels.json",
    )
    parser.add_argument(
        "--wordnet", type=Path, help="Open English WordNet 2026 LMF (.xml.gz)"
    )
    args = parser.parse_args()
    data, report = build(
        extract(args.source_dir / "compulsory_2022_cnec_en.pdf"),
        extract(args.source_dir / "senior_high_2020_vocab.pdf"),
    )
    build_derivations(
        args.wordnet or args.source_dir / "english-wordnet-2026.xml.gz", data, report
    )
    sys.stdout.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    if report["unparsed"] or not all(report["headwords"].get(k) for k in LEVELS):
        raise SystemExit("课标解析不完整，未写入词表")
    args.output.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
