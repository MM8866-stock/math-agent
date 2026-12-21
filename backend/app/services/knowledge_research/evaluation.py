"""同源分组、保护优先级与组级确定性切分。弱边不进入并查集。"""

from collections import Counter, defaultdict
from hashlib import sha256
from itertools import combinations
import re

SEED = "sh-g12-p0-20261218-v1"
CASES = (
    3735,
    5540,
    10103,
    10104,
    16670,
    22976,
    8077,
    22727,
    16400,
    4550,
    8408,
    7448,
    17786,
    21421,
    3660,
    4411,
)
SETS = ("开发回归", "整年封存", "发现", "验证", "常规封存", "高疑待核")


def roots(lineage):
    resolved = {}
    for q in lineage:
        seen = {}
        while q not in resolved:
            if q in seen or q not in lineage:
                raise ValueError("归并链循环或缺失")
            seen[q] = None
            parent = lineage[q]["merged_into_id"]
            if not parent:
                break
            q = parent
        resolved.update(dict.fromkeys(seen, resolved.get(q, q)))
    return resolved


def historical(data, lineage, root, cohort):
    from app.services.metadata.matrix import matrix_label

    numbers = {r["question_number"]: q for q, r in lineage.items()}
    protection = defaultdict(set)
    audit = []
    for n in CASES:
        q = numbers[n]
        protection[root[q]].add("设计案例")
        audit.append(
            dict(
                source="设计案例",
                key=str(n),
                members=[q],
                roots=[root[q]],
                inside=root[q] in cohort,
                dimension_diff=None,
                label_diff=None,
                detail=n,
            )
        )
    for kind in ("merge", "d2"):
        for k, group in data[kind].items():
            dims = diff = None
            if kind == "d2":
                members = [x["id"] for x in group]
                for x in group:
                    if matrix_label(*x["levels"]) != x["label"]:
                        raise ValueError("D2 分项查表与入库回执不符")
                dims = len({tuple(x["levels"]) for x in group}) > 1
                diff = len({x["label"] for x in group}) > 1
            else:
                members = list(group)
            keys = sorted({root[x] for x in members})
            for q in keys:
                protection[q].add(kind)
            audit.append(
                dict(
                    source=kind,
                    key=k,
                    members=members,
                    roots=keys,
                    inside=bool(cohort.intersection(keys)),
                    dimension_diff=dims,
                    label_diff=diff,
                    detail=group,
                )
            )
    return protection, audit


def strong_groups(facts, edges):
    parent = {q: q for q in facts}

    def find(q):
        while q != parent[q]:
            parent[q] = parent[parent[q]]
            q = parent[q]
        return q

    def union(a, b):
        a, b = find(a), find(b)
        parent[max(a, b)] = min(a, b)

    by_identity = {}
    for q, d in facts.items():
        if d["identity"]:
            union(q, by_identity.setdefault(d["identity"], q))
    for a, b, _ in edges:
        union(a, b)
    return {q: find(q) for q in facts}


# 只处理排版。命令按完整控制词匹配，保留正负号、上下标、选项次序和图的归属。
_PUNCT = str.maketrans("。．，、；：！？（）【】“”‘’", "..,,;:!?()[]\"\"''")
_SPACE = r"(?:\s|\\(?:q?quad(?![a-zA-Z])|[,;! ]|hspace\*?\s*\{[^{}]*\}))"
_BLANK = re.compile(
    r"\\underline\s*\{" + _SPACE + r"+\}|(?<![\\_])_{3,}|\(" + _SPACE + r"*\)"
)
_LAYOUT = re.compile(
    r"\\(?:left|right|displaystyle|textstyle|q?quad)(?![a-zA-Z])|\\[,;! ]"
)
_SCRIPT = re.compile(r"(?<!\\)([_^])\s*\{\s*([a-zA-Z0-9])\s*\}")
_MATH_DELIMITER = re.compile(r"(?<!\\)\$|\\[()[\]]")


def layout_key(text):
    # 先保护矩阵和分段函数的 TeX 换行，避免把第二个反斜线误读成反斜线空格。
    text = text.replace(r"\\", "\u2064")
    text = _MATH_DELIMITER.sub("", text.translate(_PUNCT))
    text = _BLANK.sub("□", text)
    text = _LAYOUT.sub(" ", text)
    text = re.sub(r"\\[dt]frac(?![a-zA-Z])", r"\\frac", text)
    text = _SCRIPT.sub(r"\1\2", text)
    text = re.sub(r"\\sqrt\s*\{\s*([0-9])\s*\}", r"\\sqrt\1", text)
    # \sin x 和 \sinx 是不同的控制词，去空白前标出词界。
    text = re.sub(r"(\\[a-zA-Z]+)\s+(?=[a-zA-Z])", lambda m: m[1] + "\u2063", text)
    return re.sub(r"\s+", "", text).replace("\u2064", r"\\").removesuffix(".")


# 只替换完整控制词，避免把 \infty、\subseteq 等截成前缀。
_ALIASES = {
    "≥": "ge geq geqslant",
    "≤": "le leq leqslant",
    "≠": "ne neq",
    "≈": "approx",
    "≡": "equiv",
    "∥": "parallel",
    "⊥": "perp",
    "×": "times",
    "·": "cdot",
    "±": "pm",
    "∞": "infty",
    "∅": "emptyset varnothing",
    "∈": "in",
    "∉": "notin",
    "⊂": "subset",
    "⊆": "subseteq",
    "⊃": "supset",
    "⊇": "supseteq",
    "∪": "cup",
    "∩": "cap",
    "∀": "forall",
    "∃": "exists",
    "→": "to rightarrow",
    "⇒": "Rightarrow",
    "⇔": "iff Leftrightarrow",
    "…": "cdots ldots dots",
    "|": "mid vert lvert rvert",
    "‖": "Vert lVert rVert",
    r"\{": "lbrace",
    r"\}": "rbrace",
    "<": "lt",
    ">": "gt",
    ":": "colon",
    "÷": "div",
    "←": "leftarrow gets",
    "↔": "leftrightarrow",
    "⇐": "Leftarrow",
    "∧": "land wedge",
    "∨": "lor vee",
    "π": "pi",
    "α": "alpha",
    "β": "beta",
    "θ": "theta",
    "λ": "lambda",
    "ω": "omega",
    "μ": "mu",
    "σ": "sigma",
    "γ": "gamma",
    "δ": "delta",
    "ρ": "rho",
    "τ": "tau",
    "∠": "angle",
    "△": "triangle",
    "∑": "sum",
    "∏": "prod",
    "⊙": "odot",
    "Γ": "Gamma",
    "Δ": "Delta",
    "Ω": "Omega",
    "Φ": "Phi",
    "Ψ": "Psi",
    "Σ": "Sigma",
    "χ": "chi",
    "ξ": "xi",
    "η": "eta",
    "ν": "nu",
    "ψ": "psi",
    "ϕ": "phi",
    "φ": "varphi",
    "∇": "nabla",
    "∫": "int",
    "⊗": "otimes",
    "⊕": "oplus",
    "∼": "sim",
    "⟨": "langle",
    "⟩": "rangle",
    r"\binom": "dbinom tbinom",
    r"\frac": "dfrac tfrac",
}
_COMMAND_MAP = {
    name: symbol for symbol, names in _ALIASES.items() for name in names.split()
}
_COMMAND = re.compile(r"\\([a-zA-Z]+)")
_SIZING = re.compile(r"\\(?:[bB]igg?[lr]?|middle|limits|nolimits)(?![a-zA-Z])")
_FONT = re.compile(
    r"\\(mathrm|text|textrm|mathit|operatorname|mathbf|mathbb|boldsymbol|mathsf|mathcal)\s*\{([^{}]*)\}"
)
_OPERATORS = frozenset(
    "sin cos tan cot sec csc arcsin arccos arctan sinh cosh tanh exp log ln lg min max lim".split()
)
_SYMBOLS = str.maketrans({"｜": "|", "⋯": "…", "⩽": "≤", "⩾": "≥", "−": "-", "⋅": "·"})


def _font(match, loose):
    name, body = match.groups()
    value = body.strip()
    if value == "min" and name in {"text", "textrm", "mathrm", "mathit"}:
        # min 也可能是时间单位。不同正体写法可对齐，与最小值算子只建弱边。
        return r"\min " if loose else r"\textrm{min}"
    if name in {"mathrm", "text", "textrm", "mathit", "operatorname"}:
        if value in _OPERATORS:
            return " \\" + value + " "
        # 数集、粗体、混合表达式、未知算子等仅作弱匹配，不证明等价。
        if name != "operatorname" and re.fullmatch(r"[a-z0-9]|[\u3400-\u9fff]+", value):
            return " " + value + " "
    return " " + value + " " if loose else match[0]


def normalize(text, *, loose=False):
    text = text.translate(_SYMBOLS).replace(r"\\", "\u2064")
    text = _SIZING.sub(" ", text)
    text = re.sub(r"\\not\s*\\in(?![a-zA-Z])", "∉", text)
    text = _FONT.sub(lambda m: _font(m, loose), text)
    if loose:
        # 向量、弧及上划线在不同上下文中可能有不同含义，只扩充待核边。
        text = re.sub(
            r"\\(overrightarrow|overline|widehat|wideparen)(?![a-zA-Z])",
            lambda m: (
                "\\"
                + {
                    "overrightarrow": "vec",
                    "overline": "bar",
                    "widehat": "hat",
                    "wideparen": "overparen",
                }[m[1]]
            ),
            text,
        )
    text = text.replace(r"\|", "‖")
    text = _COMMAND.sub(lambda m: _COMMAND_MAP.get(m[1], m[0]), text)
    return layout_key(text)


def relaxed_key(text):
    """单字符参数的花括号可省略。仅作弱匹配，保留控制词边界。"""
    text = normalize(text, loose=True)
    text = re.sub(r"(\\[a-zA-Z]+)\{([a-zA-Z])\}", r"\1" + "\u2063" + r"\2", text)
    return re.sub(r"(?<!\\)\{([0-9a-zA-Z])\}", r"\1", text)


def raw_skeleton(text):
    """另查原串去命令后的骨架，保留环境名和命令参数。"""
    return re.sub(r"[^0-9a-zA-Z\u3400-\u9fff]", "", _COMMAND.sub("", text))


def skeleton(text):
    """高召回筛查专用。丢失命令及分组的骨架不能作为强归并依据。"""
    text = normalize(text, loose=True)
    text = re.sub(r"\\(?:begin|end)\{[^{}]*\}|\\[a-zA-Z]+", "", text)
    return re.sub(r"[^0-9a-zA-Z\u3400-\u9fff]", "", text)


def skeleton_pairs(texts, anchors):
    """逐锚点扫描全体。位集计算最长公共子序列，2L/(m+n) ≥ 0.70。"""
    if not anchors:
        return []
    pairs = {}
    for channel in (skeleton, raw_skeleton):
        values = {q: channel(text) for q, text in texts.items()}
        for a, b, score in _lcs_hits(values, anchors):
            pairs[a, b] = max(score, pairs.get((a, b), 0))
    return [(a, b, score) for (a, b), score in sorted(pairs.items())]


def _lcs_hits(values, anchors):
    for q in sorted(anchors):
        anchor = values[q]
        if not anchor:
            raise ValueError("候选卷存在空骨架，须人工核对")
        masks = defaultdict(int)
        for i, ch in enumerate(anchor):
            masks[ch] |= 1 << i
        for other, target in values.items():
            total = len(anchor) + len(target)
            if 20 * min(len(anchor), len(target)) < 7 * total:
                continue
            state = 0
            for ch in target:
                x = state | masks.get(ch, 0)
                state = x & ~(x - ((state << 1) | 1))
            length = state.bit_count()
            if 20 * length >= 7 * total:
                yield q, other, round(2 * length / total, 6)


def visible_key(row, images):
    """复用正式归并的完整性检查，另行规范化研究题干及新旧两种选项格式。"""
    from app.services.questions.merge_identity import identity

    if identity(row, images) is None:
        return None
    stem = normalize(row["stem_text"])
    if not stem:
        return None
    raw = row["options_json"]
    if isinstance(raw, dict):
        raw = raw.get("options") if set(raw) == {"options"} else None
        if not raw:
            return None
    if raw is not None and not isinstance(raw, list):
        return None
    options = []
    for index, item in enumerate(raw or []):
        if isinstance(item, str):
            label, body = chr(65 + index), item
        elif isinstance(item, dict) and set(item) == {"label", "text"}:
            label, body = item["label"], item["text"]
        else:
            return None
        if not isinstance(body, str) or not isinstance(label, str):
            return None
        if not label.strip() or (
            not body.strip()
            and not any(attachment == label for attachment, _ in images)
        ):
            return None
        options.append((label, normalize(body)))
    return row["subject"], row["question_type"], stem, tuple(options), tuple(images)


def grams(text):
    if len(text) < 15:
        return {text} if text else set()
    return {text[i : i + 5] for i in range(len(text) - 4)}


def exact_pairs(texts, group):
    """AllPairs。Dice ≥ 9/10 要求交集至少为 ceil(9m/11)，双方稀有前缀必相交。"""
    bags = {q: grams(text) for q, text in texts.items() if text}
    freq = Counter(t for bag in bags.values() for t in bag)
    index = defaultdict(list)
    for q in sorted(bags):
        bag = bags[q]
        m = len(bag)
        length = m - (9 * m + 10) // 11 + 1
        prefix = sorted(bag, key=lambda t: (freq[t], t))[:length]
        candidates = {other for token in prefix for other in index[token]}
        for other in candidates:
            if group[other] == group[q]:
                continue
            right = bags[other]
            n = len(right)
            if 11 * min(m, n) < 9 * max(m, n):
                continue
            overlap = len(bag & right)
            if 20 * overlap >= 9 * (m + n):
                yield other, q, round(2 * overlap / (m + n), 6)
        for token in prefix:
            index[token].append(q)


def near_pairs(texts, group):
    # 保留旧题干度量下的风险边。三路检索都用完整前缀，任一路命中即隔离。
    canonical = {q: normalize(text) for q, text in texts.items()}
    legacy = {
        q: re.sub(r"[\s$]|\\(?:left|right|displaystyle)\b", "", text).replace(
            r"\dfrac", r"\frac"
        )
        for q, text in texts.items()
    }
    pairs = {}
    # 保留已冻结的两种历史度量，避免替换命令后已有弱边掉出阈值。
    previous = {q: layout_key(text) for q, text in texts.items()}
    for channel in (canonical, previous, legacy):
        for a, b, score in exact_pairs(channel, group):
            pairs[a, b] = max(score, pairs.get((a, b), 0))
    # 字体语义未定时只隔离，不在并查集内连接。
    variants = defaultdict(list)
    for q, text in sorted(texts.items()):
        relaxed = relaxed_key(text)
        if relaxed:
            for other in variants[relaxed]:
                if group[q] != group[other]:
                    pairs[other, q] = 1.0
            variants[relaxed].append(q)
    return [(a, b, score) for (a, b), score in sorted(pairs.items())]


def edition_matches(a, b, facts):
    """按主记录或完整题面跨序找对应。孤立题和多义配对留待核对。"""
    pairs = []
    unresolved = set()
    for left, right in ((a, b), (b, a)):
        for i, q in sorted(left.items()):
            key = facts[q]["identity"]
            matches = [
                (j, r)
                for j, r in right.items()
                if q == r or (key and key == facts[r]["identity"])
            ]
            if len(matches) != 1:
                unresolved.add(q)
            elif left is a:
                j, r = matches[0]
                pairs.append((i, j, q, r))
    return [x for x in pairs if not unresolved.intersection(x[2:])], unresolved


CURRENT_YEARS = range(2023, 2027)


def select_year(records, blocked):
    candidates = []
    for y in CURRENT_YEARS:
        pair = [r for r in records if r["year"] == y and r["eligible"]]
        if {r["season"] for r in pair} == {"春", "秋"} and not any(
            r["dev"] or r["id"] in blocked or "待核" in r.get("status", "")
            for r in pair
        ):
            candidates.append(y)
    return max(candidates, default=None)


def stratify(strata):
    """跨层延续 7/2/1 周期，防止大量小层逐层取整吞掉测试集。"""
    out = {}
    start = 0
    for key, groups in sorted(strata.items()):
        ordered = sorted(
            groups, key=lambda g: sha256(f"{SEED}|{key}|{g}".encode()).digest()
        )
        stop = start + len(groups)
        # 10 个位置一个周期，每个完整周期 7/2/1。
        for i, g in enumerate(ordered, start):
            out[g] = (
                "常规封存" if i % 10 == 5 else "验证" if i % 10 in (2, 8) else "发现"
            )
        start = stop
    return out


def validate(group, assignment, weak, protected, year, excluded):
    if set(group) != set(assignment) or set(assignment.values()) - set(SETS):
        raise ValueError("划分不完整")
    by = {s: {group[q] for q, v in assignment.items() if v == s} for s in SETS}
    overlaps = {a + "/" + b: len(by[a] & by[b]) for a, b in combinations(SETS, 2)}
    if (
        any(overlaps.values())
        or not protected <= by["开发回归"]
        or year != by["整年封存"]
    ):
        raise ValueError("同源或保护泄漏")
    if not excluded <= by["高疑待核"] | by["开发回归"]:
        raise ValueError("隔离池泄漏")
    if any(
        assignment[q] not in ("开发回归", "高疑待核")
        for a, b, _ in weak
        for q in (a, b)
    ):
        raise ValueError("未决近重复进入研究集")
    return overlaps


def partition(facts, papers, group, weak, protected, year, excluded):
    if year & (protected | excluded):
        raise ValueError("整年封存受污染")
    assignment = {}
    strata = defaultdict(list)
    members = defaultdict(list)
    for q, g in group.items():
        members[g].append(q)
    for g, qs in members.items():
        if g in protected:
            assignment[g] = "开发回归"
        elif g in year:
            assignment[g] = "整年封存"
        elif g in excluded:
            assignment[g] = "高疑待核"
        else:
            types = Counter(
                papers[p]["exam_type"] or "空缺" for q in qs for p in facts[q]["papers"]
            )
            category = min(types, key=lambda t: (-types[t], t))
            key = (
                category,
                tuple(sorted({facts[q]["material"] for q in qs})),
                any(facts[q]["image"] for q in qs),
                any(facts[q]["parts"] for q in qs),
            )
            strata[key].append(g)
    assignment.update(stratify(strata))
    result = {q: assignment[g] for q, g in group.items()}
    overlaps = validate(group, result, weak, protected, year, excluded)
    return (
        result,
        overlaps,
        [
            dict(
                stratum=k,
                groups=len(gs),
                counts=dict(Counter(assignment[g] for g in gs)),
            )
            for k, gs in sorted(strata.items())
        ],
    )
