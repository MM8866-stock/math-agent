"""P1 只抽取可追溯的候选，不将缺证的证明义务判为通过。"""

from __future__ import annotations
from collections import defaultdict
import re
from . import schemas as s
from .corpus import digest

ATOMS = {
    "设直线": r"设.{0,28}(?:直线|[xy]\s*=.{0,16}[xy])|直线方程为",
    "坐标化": r"设.{0,10}[A-Z]\s*[(（]|建立.{0,6}坐标系|设点",
    "代入": "代入|代回|带入|代得",
    "合并方程": "联立|方程组",
    "移项": "移项|移到",
    "消元": "消去|消元|消掉",
    "判别式检查": r"判别式|\\Delta|两异根|两个不同实根",
    "韦达取和": r"韦达|根与系数|[xy]_?\{?1\}?\s*\+\s*[xy]_?\{?2|两根之和",
    "韦达取积": r"根积|两根之积|[xy]_\{?1\}?\s*[xy]_\{?2",
    "求根": "求根|解得|解出|两根为",
    "目标量代换": "目标|原式|所求|代换",
    "展开": "展开|去括号",
    "因式分解": "因式分解|分解为|提取公因",
    "配方": "配方|配成|完全平方",
    "通分": "通分",
    "约分": "约去|约分|消去公因",
    "合并化简": "化简|整理|合并同类|化为",
    "两边平方": "平方得|两边平方|平方后|模平方",
    "开方": r"开方|\\sqrt",
    "取对数": "取对数|取自然对数",
    "换元": r"换元|令\s*\$?[a-z]\s*=|设\s*\$?[ut]\s*=",
    "求导": r"求导|导数|[fg]'\(",
    "定符号": "同号|异号|大于零|小于零|为正|为负|非负",
    "分支讨论": "分情况|分类讨论|若.{1,60}则|否则",
    "端点比较": "端点|边界|比较两端",
    "回代验根": "验根|检验|代回|舍去|增根",
    "取等条件": "取等|等号|当且仅当|下界可达",
    "构造见证": "构造|例如取|可取|取.{1,28}满足",
    "基本不等式": r"基本不等式|均值不等式|算术平均|\\geq?\s*2\\sqrt",
    "定积配凑": "乘入|同乘|凑成|构造定积|倒数和",
    "数量积展开": r"数量积|点积|\\cdot",
    "模长计算": "模长|模平方|的模|向量的长度",
    "求投影": "投影|垂足",
    "共线判别": "共线|平行条件|平行等价|平行的坐标|行列式",
    "垂直判别": r"垂直|正交|\\perp",
    "中点坐标": "中点|中垂线",
    "距离公式": "距离公式|点到直线|两点间距离|两点距离",
    "弦长代换": "弦长|弦的长度",
    "焦距换算": "焦距|焦点坐标|焦点为|半焦距",
    "定义转化": "椭圆定义|双曲线定义|抛物线定义|由.{0,5}的定义",
    "斜率计算": "斜率|斜截式",
    "斜率特判": "斜率不存在|竖直|垂直于.{0,5}轴",
    "对称反射": "对称点|反射|关于.{1,12}对称",
    "提取定点": "过定点|恒过|与.{1,6}无关",
    "参数消去": r"消去参数|消参|消去\s*\$?[kt]",
    "正余弦互化": "诱导公式|同角|二倍角|两角和|辅助角|降幂",
    "取商": "相除|除以|两边除|作商",
    "余弦定理": "余弦定理",
    "正弦定理": "正弦定理",
    "范围求交": "取交|交集|同时满足|综合得",
    "单调比较": "递增|递减|单调",
    "判定可行域": "定义域|可行域|取值范围|范围为",
    "求导零点": "驻点|极值点|导数为零",
    "构造辅助函数": "构造函数|引入函数|设函数",
    "反证": "反设|矛盾|反证",
    "作差比较": "作差|两式相减|相减得",
    "反向验证": "反之|充分性|逆向|反过来",
    "错位相减": "错位相减|乘以公比",
    "裂项相消": "裂项|相消",
    "累加累乘": r"累加|累乘|S_n\s*-\s*S_\{?n-1",
    "建系求法向量": "法向量|空间直角坐标系",
    "线面判定性质": "线面垂直|线面平行|面面垂直|面面平行|判定定理|性质定理",
    "辅助角合一": r"辅助角|\d*\s*\\sqrt\{?\d+\}?\s*\\(?:sin|cos)\s*\(",
    "换底化简": "换底|同底|对数恒等",
    "奇偶对称判别": r"奇函数|偶函数|f\(-x\)|对称轴|对称中心",
    "圆心距比较": "圆心.{0,14}距离|点到直线.{0,14}半径",
    "二项式通项": r"二项式|展开式.{0,12}通项|\\binom",
    "分类加法计数": "分类相加|按.{1,16}分类",
    "分步乘法计数": "分步相乘|分步计数",
    "分布列期望": r"分布列|数学期望|E\s*\(",
    "条件概率独立": r"条件概率|相互独立|互斥事件|P\([^)]*\\mid",
    "共轭实部虚部": "共轭|实部|虚部|纯虚数|分母实数化",
    "子集充要转化": r"充分|必要|真子集|子集|\\subseteq",
    "参变分离": "分离参数|参变分离",
}
_ATOMS = {k: re.compile(v) for k, v in ATOMS.items()}
RISKS = {
    s.Risk.POWER: (
        r"平方|开方|\\sqrt|取对数|\\log",
        "平方两侧非负才可逆，根号内非负，对数真数正且底合法",
    ),
    s.Risk.DIVIDE: (r"除以|相除|约去|\\[dt]?frac|/|分母", "先排除分母为零或另列零支"),
    s.Risk.SIGN: (
        "同乘|乘以|除以|两边乘|相除|交叉相乘",
        "不等号方向随因子符号，零值另查",
    ),
    s.Risk.DOMAIN: ("令|换元|代换|设|定义域|取值范围", "像集与原定义域对应，反代可行"),
    s.Risk.QUANTIFIER: (
        "任意|所有|存在|恒|至少|若|当|分情况|分别|或|反之",
        "量词顺序不变，分支穷尽且不遗漏端点",
    ),
    s.Risk.EXTREMUM: (
        "最[大小]|取等|等号|下界|上界|构造|可达|极值",
        "界与见证分别成立，回代原约束",
    ),
    s.Risk.GEOMETRY: (
        "图|斜率|直线|垂直|相交|焦点|共线|平行|交点|三角形|弦|投影",
        "排除退化，检查竖直线、重根、零向量与图示假设",
    ),
    s.Risk.REUSE: (
        r"由上|前问|第.问|[（(][123][）)]|利用|选取|改用|另解|可设|不妨",
        "前问前提在当前分支仍成立，路线未遗漏特例",
    ),
}


def risks(action, context="", cross=False):
    result = []
    for kind, (pattern, pre) in RISKS.items():
        match = re.search(pattern, action)
        if not match and not (kind == s.Risk.REUSE and cross):
            continue
        legal = s.UNKNOWN
        evidence = ""
        if kind == s.Risk.DIVIDE:
            term = re.search(r"除以\s*\$?([a-z])(?=\$|[，。 ])", action)
            if term and re.search(rf"{term[1]}\s*(?:\\ne[q]?|≠|>|<)\s*0", context):
                legal = s.YES
                evidence = term[1] + " 在本路线已排零"
            elif re.search(r"除以\s*\$?0(?:\$|[，。 ]|$)", action):
                legal = s.NO
                evidence = "除数为零"
        if kind == s.Risk.EXTREMUM and re.search(
            "取等不可达|等号不能成立|不能取到|无法取到", action
        ):
            legal = s.NO
            evidence = "原步骤明确否定可达性"
        result.append(
            s.RiskCheck(
                risk=kind,
                trigger=match[0] if match else "跨问依赖",
                prerequisite=pre,
                legal=legal,
                evidence=evidence,
            )
        )
    return tuple(result)


def direction(t):
    for pattern, value in [
        ("检验|验证|回代|代回|反之|取等|可达", s.Direction.VERIFY),
        ("分情况|若.+则|分类|分别", s.Direction.CASE),
        ("构造|作垂线|设|令", s.Direction.CONSTRUCT),
        (r"等价|当且仅当|充要|\\Leftrightarrow", s.Direction.EQUIVALENT),
    ]:
        if re.search(pattern, t):
            return value
    return s.Direction.IMPLIES


GOALS = {
    "定点定值": "定点|定值|恒过|与.+无关",
    "参数范围": "参数|实数.{0,12}范围",
    "恒成立或存在": "恒成立|任意|存在|是否|总有",
    "最值或范围": "最[大小]|极值|范围|值域|上界|下界",
    "夹角或模长": r"夹角|模长|的模|投影|\\angle",
    "轨迹或方程": "轨迹|方程|曲线",
    "证明": "求证|证明",
    "数量积": r"数量积|\\cdot",
    "长度或面积": "距离|面积|长为|周长",
    "坐标": "坐标",
}
_MARK = re.compile(r"(?<![a-zA-Z0-9_^])[\(（]\s*([1-9])\s*[\)）]")
_PRIOR_REF = re.compile(
    r"上(?:一)?(?:小)?问|前(?:一|[一二三123])?(?:小)?问"
    r"|(?<!（)(?<!\()上述(?:结论|条件|性质|方程|不等式|函数|数列)|上一个"
    r"|第\s*[一二三四1-9]\s*(?:小)?问"
    r"|(?:在|由|同|据|按|依|沿用|承接|保持|延续|结合|借助|利用|根据|满足|基于)\s*(?:[（(]\s*[1-9]\s*[)）]|[①②③④])"
    r"|(?<![a-zA-Z0-9_\\])[（(]\s*[1-9]\s*[)）]\s*(?:中|的|条件|结论|结果|所得|所求|求出|确定|已证|知|得)"
    r"|[①②③④]\s*(?:中|的|条件|结论|结果|所得|所求|已证)"
    r"|在此基础上|由此(?:求|证|判断|讨论|得出|可)|在.*?条件下继续"
)
_LOCAL_HYP = re.compile(r"(?:^|[，。；\s])(?:若|当|如果|已知)|(?<![<>!])=(?!=)")
_STEP_CARRY = re.compile(
    r"沿用|(?:由|据|按|利用|借助)\s*(?:第\s*[一二三1-9]\s*(?:小)?问|第?\s*[（(]\s*[1-9]\s*[)）]\s*问?)"
    r"|在\s*[（(]\s*[1-9]\s*[)）]\s*的条件下"
)


def split_parts(stem, scopes=(), figure=False):
    seq = []
    for m in _MARK.finditer(stem):
        if m[1] == str(len(seq) + 1):
            seq.append(m)
    if len(seq) < 2:
        seq = []
    shared = stem[: seq[0].start()] if seq else ""
    chunks = [
        (m[1], stem[m.end() : seq[i + 1].start() if i + 1 < len(seq) else None])
        for i, m in enumerate(seq)
    ]
    if not chunks:
        named = sorted({str(x).split(".")[0] for x in scopes if str(x)[0:1].isdigit()})
        if (
            len(named) > 1
            and "下列判断" not in stem
            and re.search(r"[①②]|第[一二]问", stem)
        ):
            values = re.split(r"[①②③④]|第[一二三四]问", stem)
            if len(values) == len(named) + 1:
                shared = values[0]
                chunks = list(zip(named, values[1:], strict=True))
    result = []
    previous = ""
    for pid, body in chunks or [("whole", stem)]:
        text = shared + body
        ref = bool(previous and _PRIOR_REF.search(body))
        objects = set(
            re.findall(r"(?:设|记|交于|记为|定义为|点为)\s*\$?([A-Z])", previous)
        )
        missing = any(
            x in body
            and x not in shared
            and not re.search(r"(?:设|记|交于)\s*\$?" + x, body)
            for x in objects
        )
        result.append(
            s.PartFact(
                part_id=pid,
                shared=shared,
                condition=body,
                variables=tuple(
                    sorted(
                        set(
                            re.findall(
                                r"(?<![A-Za-z\\])[a-z](?![A-Za-z])|\\(?:theta|alpha|beta|lambda)",
                                text,
                            )
                        )
                    )
                ),
                domains=tuple(
                    dict.fromkeys(
                        re.findall(
                            r"正实数|非零|正数|整数|实数|[a-z](?:\\in|\\ne[q]?|[<>≥≤])[^$，。；]{1,30}",
                            text,
                        )
                    )
                ),
                quantifiers=tuple(
                    dict.fromkeys(
                        re.findall(r"任意|所有|存在|至少|至多|唯一|恒成立|恰有", text)
                    )
                ),
                targets=tuple(k for k, v in GOALS.items() if re.search(v, body))
                or ("求值或判断",),
                prior_hint=s.YES if ref else s.NO,
                reusable_conclusion=s.UNKNOWN if previous else s.NO,
                depends_on_prior=s.YES if missing or ref else s.NO,
                figure_dependency=s.YES
                if re.search("如图|图中|图示", text)
                else s.UNKNOWN
                if figure
                else s.NO,
                independent=s.NO if missing or ref else s.YES,
            )
        )
        previous += body
    return tuple(result)


def _part_marks(text):
    m = re.match(
        r"^\s*(?:解[:：]?\s*)?(?:[（(]\s*([1-9])\s*[)）](?!\s*(?:中|的|得|知|已证|所得|所求|结论|条件|可知))"
        r"|第\s*([一二三四1234])\s*问(?=\s*[:：、，。\s]|$)(?!\s*(?:中|的|得|知|已证|所得|所求|结论|条件|可知)))",
        text,
    )
    return (m[1] or m[2].translate(str.maketrans("一二三四", "1234"))) if m else None


def assign(steps, parts, entries=(), final=()):
    ids = [p.part_id for p in parts]
    if len(ids) == 1:
        return dict.fromkeys((a["id"] for a in steps), ids[0])
    order = {pid: idx for idx, pid in enumerate(ids)}
    pos = {a["id"]: idx for idx, a in enumerate(steps)}
    parents = {a["id"]: [x for x in a.get("depends_on", ()) if x in pos] for a in steps}
    ancestors = {}
    for a in steps:
        sid = a["id"]
        seen = set()
        stack = list(parents[sid])
        while stack:
            cur = stack.pop()
            if cur not in seen:
                seen.add(cur)
                stack.extend(parents.get(cur, ()))
        ancestors[sid] = seen
    tagged = defaultdict(set)
    for entry in entries:
        part = str(entry.get("sub_question") or "").split(".")[0]
        for r in entry.get("evidence") or []:
            if part in order:
                tagged[r.get("ref")].add(part)
    valid_final = (
        len(final) == len(ids)
        and len(set(final)) == len(final)
        and all(k in pos for k in final)
        and all(pos[final[i]] < pos[final[i + 1]] for i in range(len(final) - 1))
        and not any(
            final[j] in ancestors[final[i]]
            for i in range(len(final))
            for j in range(i + 1, len(final))
        )
    )
    end = dict(zip(final, ids, strict=True)) if valid_final else {}
    active = None
    marks = {}
    conflicts = set()
    for a in steps:
        sid = a["id"]
        if re.match(r"^(?:方法|解法|法)([一二三123])[:：、]", a["action"]):
            active = None
        m = _part_marks(a["action"])
        if m in order:
            if active in order and order[m] < order[active]:
                conflicts.add(sid)
                active = "unassigned"
            else:
                active = m
        if active in order:
            marks[sid] = active
    target = None
    for a in reversed(steps):
        key = a["id"]
        if key in end:
            if key in marks and marks[key] != end[key]:
                conflicts.add(key)
                target = None
            else:
                target = end[key]
        if key in conflicts:
            marks[key] = "unassigned"
            continue
        if len(tagged[key]) == 1:
            t_part = min(tagged[key])
            if key in marks and marks[key] != t_part:
                marks[key] = "unassigned"
            else:
                marks[key] = t_part
        elif key not in marks:
            marks[key] = target if target in order else "unassigned"
    bad = {
        sid
        for sid, anc in ancestors.items()
        if marks.get(sid) in order
        for u in anc
        if marks.get(u) in order and order[marks[u]] > order[marks[sid]]
    }
    if bad:
        for sid in bad | {
            u
            for sid in bad
            for u in ancestors[sid]
            if marks.get(u) in order and order[marks[u]] > order[marks[sid]]
        }:
            marks[sid] = "unassigned"
    return marks


def graph(q, raw, parts, kind, record, source_hash, entries=(), final=()):
    owners = assign(raw, parts, entries, final)
    refs = {}
    group = {
        "processing_run": "card",
        "metadata_assessment": "metadata",
        "research_derivation": "projection",
    }[kind]
    for a in raw:
        marker = re.match(r"^(?:方法|解法|法)([一二三123])[:：、]", a["action"])
        if marker:
            group = "method-" + marker[1]
        refs[a["id"]] = s.StepRef(
            question_id=q["id"],
            question_input_hash=q["hash"],
            source_kind=kind,
            source_record_id=record,
            part_id=owners[a["id"]],
            route_id=group,
            step_id=a["id"],
        )
    result = []
    for a in raw:
        ref = refs[a["id"]]
        deps = tuple(refs[x] for x in a.get("depends_on", ()))
        action = a["action"]
        context = q["stem_text"] + " ".join(x.action for x in result if x.ref in deps)
        result.append(
            s.StepFact(
                ref=ref,
                source_input_hash=source_hash,
                action=action,
                depends_on=deps,
                prerequisites=tuple(a.get("prerequisites") or ()),
                provenance=a.get("evidence_type", "source"),
                direction=direction(action),
                operations=tuple(k for k, r in _ATOMS.items() if r.search(action)),
                checks=risks(
                    action, context, any(d.part_id != ref.part_id for d in deps)
                ),
            )
        )
    return tuple(result)


def _tokens(t):
    text = re.sub(r"[\s{}$]", "", t)
    return set(
        re.findall(
            r"[\u4e00-\u9fff]{2}|\\[a-z]+|[a-zA-Z0-9_]+[=+^<>-][a-zA-Z0-9_^+-]+", text
        )
    ) | {text[i : i + 3] for i in range(len(text) - 2)}


def align(card, assessment):
    """使用问别、结论片段和动作。两边都不唯一时拒绝强配。"""
    groups = defaultdict(list)
    for step in card + assessment:
        groups[step.ref.part_id].append(step)
    pairs = []

    def link(left, right, basis):
        rel = (
            "unaligned"
            if not left or not right
            else "N:1"
            if len(left) > 1
            else "1:N"
            if len(right) > 1
            else "1:1"
        )
        pairs.append(
            s.StepAlignmentMap(
                card=tuple(x.ref for x in left),
                assessment=tuple(x.ref for x in right),
                relation=rel,
                basis=basis,
            )
        )

    for pid, items in groups.items():
        a = [x for x in items if x.ref.source_kind == "processing_run"]
        b = [x for x in items if x.ref.source_kind == "metadata_assessment"]
        tokens = {x.ref: _tokens(x.action) for x in items}

        def score(x, y):
            common = tokens[x.ref] & tokens[y.ref]
            return len(common) / max(
                1, len(tokens[x.ref] | tokens[y.ref])
            ) + 0.06 * len(set(x.operations) & set(y.operations))

        if (
            a
            and b
            and min(len(a), len(b)) == 1
            and pid not in ("whole", "unassigned")
            and (
                max(score(x, y) for x in a for y in b) >= 0.04
                or len(groups) > 1
                and len(a) == len(b) == 1
                and any(z.depends_on for z in a)
                and any(z.depends_on for z in b)
            )
        ):
            link(
                a,
                b,
                "解答分问与知识证据共同指向第" + pid + "问，按本问结论及依赖块对齐",
            )
            continue
        big, small = (a, b) if len(a) >= len(b) else (b, a)
        matches = defaultdict(list)
        for x in big:
            ranked = sorted(
                ((score(x, y), i) for i, y in enumerate(small)), reverse=True
            )
            if (
                ranked
                and ranked[0][0] >= 0.10
                and (len(ranked) == 1 or ranked[0][0] > ranked[1][0])
            ):
                matches[ranked[0][1]].append(x)
            else:
                link(
                    [x] if big is a else [],
                    [x] if big is b else [],
                    "无唯一同问动作或结论匹配",
                )
        for i, y in enumerate(small):
            xs = matches[i]
            link(
                xs if big is a else [y],
                [y] if big is a else xs,
                "同问公式片段与操作相似度 " + ",".join(f"{score(x, y):.3f}" for x in xs)
                if xs
                else "无对应解答块",
            )
    return tuple(pairs)


# 题面触发和参考解答证据分列，检索时不得查看步骤。
# key -> 题面模式、步骤模式、教材、目标、前提、关系、失效条件、替代路线、提示
RULES = {
    "定积求和": (
        r"(?:xy|ab|[xyab]\+\\[dt]?frac|[xyab]\+[\d]+/).*(?:最小|下界)",
        r"基本不等式|取等|等号|\\geq?2\\sqrt|下界",
        "必修一2.3",
        "求和的下界",
        "两项正、积为正常数，等号点在原域",
        "u+v≥2√(uv)，等号要求u=v",
        "整数域、开区间或符号改变会排除等号",
        "把一项表示为另一项的倒数，检查端点与可行解",
        "先圈出真正相乘的两项，它们的积会变吗？",
    ),
    "定和凑积": (
        r"(?:正数|正实数|>0).*\+.*=.*(?:frac|/).*(?:最小|最值)",
        r"乘入|同乘|乘以|基本不等式|倒数和|均值不等式",
        "必修一2.3",
        "倒数和最小",
        "正变量满足正的线性定和，分母非零",
        "用已知和乘入，拆出常数与互为倒数的两项",
        "定和为零或权重异号时不可照搬",
        "消元后在原可行域求最值",
        "把分子里的 1 写成题目已经给出的和。",
    ),
    "定和求积": (
        r"(?:正数|正实数|>0|椭圆).*(?:\+|焦点).*(?:最大|之积)",
        r"均值不等式|基本不等式|取等|等号|\\leq?.{0,12}\^2",
        "必修一2.3",
        "求积上界",
        "两项非负且和固定，等距或等值可达",
        "4uv=(u+v)²−(u−v)²≤(u+v)²",
        "和不定或等值点不可行",
        "先求差的可行范围再最小化差的平方",
        "先固定和，再问两项能不能相等。",
    ),
    "向量恒成立投影": (
        r"(?=.*(?:向量|\\vec))(?=.*(?:任意实数|任意.{0,16}mathbbR|所有实数))(?=.*(?:\\ge|≥))(?=.*\|[^|]+-[^|]+\|)",
        r"配方|垂足|最小|投影|平方项|遍历|一次系数|横轴|\\cos.{0,12}\^2",
        "必修二8.2",
        "模的全称下界",
        "非零方向，参数遍历实轴，下界非负",
        "垂足参数为(a·b)/|a|²，最小模平方是|b|²−(a·b)²/|a|²",
        "限制在射线或区间时垂足可能不在轨迹内",
        "配方并将顶点与允许端点比较",
        "参数跑遍实轴时，向量的终点画出什么？",
    ),
    "方向投影": (
        r"投影(?:向量|数量)?|数量投影",
        r"投影|单位向量|\\cdot",
        "必修二8.2",
        "求有向长度或向量",
        "投影方向非零且方向明确",
        "数量投影为a·b/|b|，再乘方向单位向量得投影向量",
        "投影数量可为负，不能直接当距离",
        "在有向正交坐标系取分量",
        "题目要的是数还是向量？",
    ),
    "共线消参": (
        r"(?=.*(?:向量|\\vec|overrightarrow))(?=.*(?:不能组成|共线|平行|parallel))",
        r"共线|行列式|比例|平行条件|平行等价|平行的坐标|成比例",
        "必修二8.3",
        "确定比例或未知系数",
        "平面坐标或独立基下同方向或反方向，求比例时基向量非零",
        "x₁y₂−x₂y₁=0，非零分量可确定比例",
        "不共线条件不能倒用，坐标为零不可直接相除",
        "用行列式代替分量相除",
        "哪一个分量可以安全地拿来相除？",
    ),
    "垂直转零积": (
        r"(?=.*(?:向量|\\vec|overrightarrow))(?=.*(?:垂直|perp|正交))",
        r"垂直|正交|\\cdot.{0,40}=0",
        "必修二8.2",
        "求参数或证明垂直",
        "两个方向向量均非零",
        "a⊥b 等价于 a·b=0",
        "零向量的夹角未定义",
        "先验证非退化，再在坐标中展开数量积",
        "把垂直写成哪个数等于零？",
    ),
    "数量积求角": (
        r"(?=.*(?:向量|\\vec|overrightarrow))(?=.*(?:夹角|所成角|余弦值))",
        r"夹角|\\cos|余弦",
        "必修二8.2",
        "从点积求角",
        "两向量非零，夹角在[0,π]",
        "cosθ=(a·b)/(|a||b|)",
        "零向量或把直线锐夹角与向量夹角混淆",
        "先求模再检查余弦范围，按方向复核符号",
        "先定夹角范围，再从余弦反求。",
    ),
    "模方展开": (
        r"(?=.*(?:\\vec|向量|overrightarrow))(?=.*\|[^|]+[+-][^|]+\|)",
        r"模平方|平方|数量积|\\cdot",
        "必修二8.2",
        "把模长转成标量",
        "实平面向量，开方时取非负根",
        "|a±b|²=|a|²+|b|²±2a·b",
        "模长之和不能先合并为和的模",
        "逐项平方，保留交叉项",
        "展开后还缺哪一个数量积？",
    ),
    "椭圆焦点定和": (
        r"(?=.*椭圆)(?=.*(?:焦点|焦半径))",
        r"椭圆.{0,3}定义|焦半径|距离之和|两焦距之和|=2a|定和",
        "选必一2.2",
        "求焦半径或积的界",
        "点在椭圆上，两点是该椭圆的焦点",
        "两焦距之和为2a",
        "双曲线只有差的绝对值固定，离开椭圆也失效",
        "双曲线分支定差，结合坐标或余弦定理",
        "先辨曲线，再写焦距之间不变的量。",
    ),
    "双曲线焦点定差": (
        r"(?=.*双曲线)(?=.*(?:焦点|焦半径))",
        r"双曲线.{0,3}定义|右支|左支|焦半径|距离之差|=2a|定差",
        "选必一2.3",
        "由焦距差确定位置",
        "点在双曲线上，分支与焦点次序明确",
        "两焦距差的绝对值为2a",
        "左右支互换会使有向差反号",
        "保留绝对值，再由点所在支定号",
        "先说出哪一个焦点离它更远。",
    ),
    "抛物线焦准": (
        r"(?=.*抛物线)(?=.*(?:焦点|准线))",
        r"准线|抛物线.{0,3}定义|焦半径",
        "选必一2.4",
        "把焦距改为点线距离",
        "抛物线上一点，对应焦点与准线配对",
        "到焦点距离等于到准线距离",
        "横纵轴互换或开口反向会改变有向距离",
        "写准线一般式后用点线距离公式",
        "把斜着的焦半径换成水平或竖直距离。",
    ),
    "直线截弦": (
        r"(?=.*(?:椭圆|双曲线|抛物线|曲线|圆))(?=.*(?:交于|两交点|弦|两个不同|相交))",
        r"韦达|根与系数|判别式|两根|两异根|\\Delta|[xy]_1[xy]_2",
        "选必一2.5",
        "将弦端点关系转成系数",
        "联立后仍为二次，判别式正，斜率遗漏方向已补",
        "根和−B/A、根积C/A，弦长另乘方向尺度",
        "相切时重根，渐近方向可能降次，竖直线可能漏掉",
        "改用参数直线，单列一次方程与重根",
        "先不解两个交点，目标只需要根的和与积吗？",
    ),
    "定点消参": (
        r"直线.{0,30}定点|恒过|过定点",
        r"过定点|恒过|恒成立|与.{0,6}无关|截距",
        "选必一2.5",
        "证明共点",
        "直线族可整理成参数恒等式且参数取值充分",
        "分离参数，令各独立系数同时为零并回代",
        "两条样本线相交不足以证明全族共点",
        "先由特例猜点，再代回通式验证",
        "把直线写成关于参变量的恒等式。",
    ),
    "离心率齐次化": (
        r"(?:椭圆|双曲线).*离心率",
        r"离心率|c/a|\\frac\{?c\}?\{?a|e=",
        "选必一2.2–2.3",
        "求离心率",
        "a>0，区分椭圆与双曲线的基本量关系",
        "用e=c/a齐次化并按曲线类型筛根",
        "椭圆要求0<e<1，双曲线要求e>1",
        "回代a、b、c的平方关系与原几何条件",
        "能否同除以a的同次幂？",
    ),
    "恒成立取极值": (
        r"恒成立|任意实数|所有实数",
        r"最小值|最大值|判别式|配方|值域|下界|上界",
        "必修一5.2",
        "消去全称量词",
        "明确全称变量、参数与可行域",
        "对全域取上确界或下确界，严格不等式另验可达性",
        "存在量词、开区间或二次项为零时不能直接套判别式",
        "按定义域和首项符号分类比较端点",
        "把谁看成变量，谁保持不动？",
    ),
    "导数单调极值": (
        r"(?=.*(?:切线|极[大小]?值|单调|导函数|[fg]'\())(?=.*(?:函数|曲线|y=|f\(x\)))",
        r"求导|导数|[fgy]'\s*[\(=]|驻点|递增|递减|切线",
        "选必二5.2–5.3",
        "求切线、单调区间或极值",
        "函数在研究区间可导，先定定义域再判导数变号零点",
        "切点处斜率为f'(x₀)，极值点需导数变号",
        "把过某点的切线当成在该点处的切线，或驻点不变号误判极值",
        "设切点坐标列方程回代，列表检验驻点两侧导数符号",
        "给定的点一定是切点吗？导数在零点两侧变号了吗？",
    ),
    "参变分离恒成立": (
        r"(?=.*(?:恒成立|任意|总有))(?=.*(?:不等式|\\ge|\\le|≥|≤|[<>]))(?=.*(?:实数|参数|\\lambda|a|m))",
        r"分离|等价于.{0,24}(?:\\le|\\ge|[<>])|令\s*\$?(?:[gh]|\\psi|\\varphi)\(|构造函数",
        "必修一5.2–选必二5.3",
        "求含参不等式参数范围",
        "分离时同除式在可行域恒正或恒负，零点单独讨论",
        "参数与主元分离后转化为单变量函数上确界或下确界",
        "同除因子可能为零或变号，或开区间极值不可达时弄混严格不等号",
        "先判定同除式符号并单列零点，再求主元函数极值与端点极限",
        "除过去的那一项在定义域里会不会等于零或变号？",
    ),
    "指对单调换底": (
        r"(?:\\ln|\\lg|\\log|e\^|2\^|3\^|10\^|指数函数|对数函数)",
        r"换底|同底|对数|指数|真数|底数|单调|\\ln|\\lg|\\log",
        "必修一3.2–4.3",
        "指对式化简、比较大小或解不等式",
        "对数底数大于零且不为1、真数恒正，区分底数与1的大小",
        "利用换底公式或同底指对单调性把超越关系化为代数关系",
        "底数介于0与1时未反向不等号，或合并对数扩大真数定义域",
        "先写真数大于零的原始约束，再按底数大于1或介于0与1分情况",
        "真数大于零写了吗？底数比1大还是比1小？",
    ),
    "函数奇偶周期": (
        r"奇函数|偶函数|周期|对称轴|对称中心|f\(-x\)|f\(x\+[0-9a-z]+\)",
        r"奇函数|偶函数|周期|对称|f\(-x\)|f\(0\)",
        "必修一5.2",
        "利用对称或周期折叠区间求值与解析式",
        "定义域关于原点或对称中心对称，周期为非零常数",
        "由f(-x)=±f(x)或f(x+T)=f(x)将未知区间映射到已知区间",
        "定义域不对称即判奇偶，或原点不在定义域内却直接令f(0)=0",
        "先核验定义域对称性与原点归属，再按周期模长折叠自变量",
        "定义域对称吗？零点真的在定义域里面吗？",
    ),
    "三角恒等辅助角": (
        r"(?=.*(?:\\sin|\\cos|\\tan))(?=.*(?:最小正周期|单调|对称|值域|最[大小]值|\+))",
        r"辅助角|二倍角|降幂|两角和|和差角|最小正周期|\\sin\s*\(2|\\cos\s*\(2",
        "必修二6.2–7.2",
        "化一角一函数求周期、对称性或区间值域",
        "角频率相同方可辅助角合一，整体相位随自变量区间同步缩放",
        "a sinωx+b cosωx=√(a²+b²)sin(ωx+φ)，周期由非零合成角频率决定",
        "平方项未先降幂就套周期，或在受限区间直接取[-1,1]作为正弦值域",
        "先用二倍角降幂统一角频率，再画出整体相位区间核对端点与极值",
        "角频率统一了吗？整体相位在给定区间里走过了最高点吗？",
    ),
    "正余弦定理解三角形": (
        r"(?=.*(?:\\triangle|三角形|内角|对边))(?=.*(?:\\sin|\\cos|面积|角|边))",
        r"正弦定理|余弦定理|边化角|角化边|\\frac12[abc]{2}\\sin",
        "必修二6.3",
        "三角形边角互化求角、边长或面积范围",
        "A+B+C=π且各角在(0,π)，两边之和大于第三边",
        "齐次边式与正弦互换，含平方和与乘积项优先配余弦定理",
        "由正弦值反求内角时漏掉钝角解或未排除大角对小边的增解",
        "结合大边对大角与内角和小于π筛除增根，或改用余弦定理唯一求角",
        "由正弦定角时，钝角那一支能不能排掉？",
    ),
    "等差等比通项求和": (
        r"(?:等差数列|等比数列)",
        r"公差|公比|等差|等比|求和公式|对称|a_1q\^|d=",
        "选必一4.2–4.3",
        "求等差等比通项、特定项或前n项和",
        "等差公差恒定，等比首项与公比均非零，求和时区分q=1与q≠1",
        "化成基本量(a₁,d)或(a₁,q)，或用下标和相等的配对性质",
        "含参等比数列求和直接套(1−qⁿ)/(1−q)而漏掉q=1分支，或偶数次幂开方漏负公比",
        "先单列q=1检验，并由隔项同号约束核定公比正负",
        "公比会不会等于1？隔两项相等时公比能不能是负数？",
    ),
    "递推累加累乘裂项": (
        r"(?=.*(?:数列|\{[ab]_n\}|S_n))(?=.*(?:a_\{?n\+1\}?|a_\{?n-1\}?|S_n|前\s*\$?n\$?\s*项和))",
        r"相减|裂项|错位相减|累加|累乘|S_n\s*-\s*S_\{?n-1\}?",
        "选必一4.1–4.4",
        "由递推或和项关系求通项与非基本数列前n项和",
        "作差Sₙ−Sₙ₋₁仅对n≥2成立，累乘与作商须保证各项非零",
        "消去递推中间项或通过乘公比错位对齐同次幂项",
        "n=1未单独回代合并就写成统一通项，或裂项相消遗漏首尾剩余两项及系数因子",
        "先算a₁=S₁检验是否符合n≥2通式，不符则分段表示，裂项写出前三项与末两项核消",
        "n=1代进去还符合通式吗？消完以后前头和末尾剩哪几项？",
    ),
    "空间建系法向量": (
        r"(?=.*(?:棱锥|棱柱|正方体|长方体|二面角|异面直线|平面))(?=.*(?:角|距离|正弦|余弦))",
        r"法向量|空间直角坐标|建立.{0,8}坐标系",
        "选必一3.2–3.3",
        "用空间向量求线面角、二面角或点面距离",
        "基向量两两正交且右手系一致，平面内两不共线向量点积求非零法向量",
        "线面角正弦等于方向向量与法向量夹角余弦绝对值，二面角结合法向量朝向定号",
        "把法向量夹角余弦误作线面角余弦，或未判二面角锐钝直接取正值",
        "先证三条坐标轴两两垂直，明确所求角三角函数种类与半平面法向朝向",
        "求的是线面角的正弦还是二面角的余弦？法向量朝内还是朝外？",
    ),
    "线面平行垂直判定": (
        r"(?=.*(?:棱锥|棱柱|四面体|正方体|平面))(?=.*(?:平行|垂直|\\perp|\\parallel|证明|求证))",
        r"平面|判定定理|性质定理|相交|中位线|平行四边形|\\perp",
        "必修三10.2–10.4",
        "几何法证明空间线面、面面平行与垂直",
        "线面垂直需垂直于平面内两条相交直线，线面平行需标明直线在平面外",
        "线线、线面、面面关系按判定定理升维、按性质定理降维",
        "仅证垂直于平面内两条平行线就推线面垂直，或漏写平面外条件",
        "显式写出两直线相交于某点及直线不在平面内的完备定理前提",
        "平面里那两条直线相交了吗？直线在平面外的条件写了吗？",
    ),
    "圆的切线弦长圆心距": (
        r"(?=.*圆)(?=.*(?:切线|相切|弦长|弦|公共点|交于|距离))",
        r"圆心|半径|点到直线|勾股|r\^2-d\^2|圆的标准",
        "选必一1.3–1.4",
        "由圆心距与半径关系判位置、求切线或弦长",
        "一般方程配方后D²+E²−4F>0保证真圆，直线写成一般式算圆心距",
        "相切等价于d=r，相交弦长为2√(r²−d²)",
        "过圆外一点设点斜式求切线只解出一个k时漏掉斜率不存在的竖直切线",
        "先检验x=x₀是否与圆相切，再设斜率列d=r求解",
        "过圆外一点应该有两条切线，只算出一个斜率时漏了哪一条？",
    ),
    "排列组合分步分类": (
        r"(?:排法|选法|分配|不同.{0,8}方案|种数|二项式|展开式.{0,12}系数|常数项)",
        r"分类|分步|\\binom|[CA]_\{?[0-9n]|通项|排列|组合",
        "选必二6.1–6.3",
        "计数方案数或二项式特定项系数",
        "分类互斥且穷尽，分步独立且完备，区分有序排列与无序组合",
        "特殊元素或特殊位置优先分类，二项式通项按幂指数列方程定项",
        "前后步骤可选数受前步元素影响却直接相乘，或平均分组未除以组数阶乘消序",
        "受限分支拆成互斥子类分别分步，同规模无编号分组除以重复排列数",
        "后一步的可选个数会不会随前一步选了谁而变化？系数与二项式系数分清了吗？",
    ),
    "分布列期望条件概率": (
        r"(?:随机变量|分布列|数学期望|方差|条件概率|独立事件|分层抽样|互斥)",
        r"分布列|期望|E\(|P\(|独立|互斥|分层",
        "必修三12.2–选必二7.2",
        "求事件概率、随机变量分布列与期望方差",
        "样本空间与条件事件分母明确且概率大于零，分布列各概率非负且总和为1",
        "P(A|B)=P(AB)/P(B)，用概率和为1做完备性自检后求∑xᵢpᵢ",
        "混淆互斥与独立，或有放回与无放回抽样混用导致分母错误",
        "先核验∑pᵢ=1，明确抽样是否放回及条件概率缩减后的样本空间",
        "各取值的概率加起来等于1吗？抽样是有放回还是不放回？",
    ),
    "复数共轭模运算": (
        r"(?:复数|虚数单位|纯虚数|共轭复数|\\overline\{z\}|虚部|实部)",
        r"实部|虚部|共轭|纯虚数|\|z\||i\^2=-1|分母",
        "必修二9.2–9.3",
        "复数四则化简、实虚部判定与模长几何意义",
        "实参数与虚数单位分离，写成a+bi（a,b∈R）标准代数形式",
        "分母同乘共轭化实，复数相等当且仅当实部与虚部分别相等",
        "纯虚数只令实部为零漏掉虚部非零，或把虚部误带虚数单位i，或对非实复数比大小",
        "统一化为a+bi（a,b∈R），纯虚数联立a=0且b≠0逐一筛根",
        "纯虚数的虚部能不能等于零？虚部本身带不带i？",
    ),
    "集合充要条件": (
        r"(?=.*(?:集合|充分|必要|充要|子集|真子集|\\cap|\\cup|\\subseteq))",
        r"子集|真子集|交集|并集|充分|必要|\\subseteq|\\Rightarrow|空集",
        "必修一1.1–1.2",
        "集合运算与充要条件参数范围转化",
        "明确代表元素属性与全集，充分条件α⇒β对应解集M⊆N",
        "把逻辑推出关系转成集合包含关系，在数轴上比较区间端点及开闭",
        "含参子集M⊆N漏掉M=∅分支，或区间端点等号可否取到判断反号",
        "先单列M=∅条件，非空时画数轴逐一单独代入端点检验真包含或包含是否仍成立",
        "子集会不会是空集？端点取等号时包含关系还成立吗？",
    ),
}
P2_RULE_KEYS = frozenset(list(RULES)[:16])


def compact(text):
    return re.sub(r"[\s{}$]", "", text)


def candidates(text):
    t = compact(text)
    return tuple(
        k
        for k, v in RULES.items()
        if re.search("^(?:" + v[0] + ")" if v[0].startswith("(?=") else v[0], t)
        and not (
            k == "共线消参"
            and re.search("不共线|不平行", t)
            and not re.search(r"parallel|不能组成|(?<!不)平行|(?<!不)共线", t)
        )
    )


def evidence(key, steps):
    return next(
        (
            x
            for x in steps
            if re.search(RULES[key][1], compact(x.action + "".join(x.prerequisites)))
        ),
        None,
    )


def rejection(text, action):
    t = compact(text)
    out = {}
    if (
        "双曲线" in t
        and "椭圆" not in t
        and "焦点" in t
        and re.search("右支|左支|双曲线.{0,3}定义|定差|焦半径", action)
    ):
        out["椭圆焦点定和"] = "只有差的绝对值固定，须按分支定号"
    if (
        "椭圆" in t
        and "双曲线" not in t
        and "焦点" in t
        and re.search("椭圆.{0,3}定义|定和|焦半径", action)
    ):
        out["双曲线焦点定差"] = "焦距和固定，不能套定差"
    if (
        re.search("相切|切线", t)
        and re.search(r"重根|判别式|\\Delta|相切", action)
        and not re.search("两点|两交点", t)
    ):
        out["直线截弦"] = "切点重合，不是两个不同交点"
    if (
        re.search("向量|vec", t)
        and re.search("垂直|perp", t)
        and not re.search("平行|共线|parallel", t)
        and re.search("垂直|数量积|cdot", action)
    ):
        out["共线消参"] = "非零垂直向量应取数量积为零，不能令行列式为零"
    if (
        re.search("向量|vec", t)
        and re.search("共线|平行|parallel", t)
        and not re.search("不共线|不平行|垂直|perp", t)
        and re.search("共线|平行", action)
    ):
        out["垂直转零积"] = "非零共线向量夹角为零或π，数量积不为零"
    if (
        re.search("正整数|自然数|整数解|不能取|取不到", t)
        and re.search("基本不等式|取等|等号", action)
        and re.search("最小|最大", t)
        and re.search("整数|不能取|取不到|舍去", action)
    ):
        out["定积求和"] = "连续域取等点需检验整性，须回代离散候选"
    if (
        re.search("存在", t)
        and not re.search("任意|恒成立|所有", t)
        and re.search("存在|至少一个|有解", action)
    ):
        out["恒成立取极值"] = "存在只需给出一个见证，不能要求全域成立"
    if "取值范围" in t and "最小" in t and "x=y" in t and "不是最小点" in action:
        out["定积求和"] = "可行域约束积的范围，等值点未必给最小值"
    if (
        re.search("过.{0,12}切线", t)
        and not re.search("在.{0,12}处的切线", t)
        and re.search("切点|特指|或", action)
    ):
        out["导数单调极值"] = "过点切线未必以该点为切点，须先设切点反解参数"
    if (
        re.search("纯虚数", t)
        and re.search(r"不为零|\\ne[q]?\s*0|≠\s*0|排除", action)
        and re.search("实部", action)
    ):
        out["复数共轭模运算"] = "纯虚数在实部为零外还须排除虚部为零的退化根"
    if re.search(r"子集|\\subseteq|包含", t) and re.search(
        r"空集|\\varnothing|\\emptyset", action
    ):
        out["集合充要条件"] = "含参子集须单独核查空集分支，不能只列非空端点不等式"
    if (
        re.search("等比数列", t)
        and re.search("q=1|公比为1", action)
        and re.search("分情况|若|当", action)
    ):
        out["等差等比通项求和"] = "含参等比求和须先单列公比为1，不能直接除以1−q"
    if (
        re.search("S_n", t)
        and re.search("n=1|a_1=S_1", action)
        and re.search("分段|不满足|不符合", action)
    ):
        out["递推累加累乘裂项"] = "前n项和作差仅适用于n≥2，首项不符通式时须分段表示"
    if (
        re.search("圆", t)
        and re.search("切线", t)
        and re.search("斜率不存在|竖直", action)
    ):
        out["圆的切线弦长圆心距"] = (
            "过圆外点设点斜式会遗漏斜率不存在的竖直切线，须单独补验"
        )
    return out


def domain_names(text):
    return tuple(
        key
        for key, pattern in {
            "向量": r"向量|数量积|\\vec|overrightarrow|投影",
            "圆锥曲线": "抛物线|双曲线|椭圆|焦点|准线|离心率|焦半径",
            "解析几何": "斜率|直线|中点|截距|圆心|点到直线",
            "不等式": r"不等式|取等|等号|下界|上界|\\geq?2\\sqrt",
            "三角": r"\\(?:sin|cos|tan)|正弦|余弦",
            "函数": "函数|配方|单调|值域|顶点式|导数|递增|递减",
            "方程": "判别式|根与系数|韦达|两异根",
            "数列": "数列|公差|公比",
            "概率统计": "概率|分布列|方差|样本",
            "立体几何": "二面角|空间|法向量|平面垂直",
            "复数": "复数|虚部|实部",
            "集合": "集合|交集|并集",
            "计数": r"排列|组合|二项式|\\binom",
        }.items()
        if re.search(pattern, text)
    )


def _route(part, steps, final, verify, complete):
    text = part.shared + part.condition
    own = [x for x in steps if x.ref.part_id == part.part_id]
    action = " ".join(x.action + " " + " ".join(x.prerequisites) for x in own)
    transforms = tuple(k for k in candidates(text) if evidence(k, own))
    domains = domain_names(action)
    approach = (
        "代数"
        if re.search("配方|判别式|平方项|模平方", action)
        else "坐标"
        if re.search("坐标|斜率|横轴|纵轴", action)
        else "几何定义"
        if re.search("定义|垂足|投影", action)
        else "代数"
    )
    variables = set(
        re.findall(r"(?<![a-zA-Z\\])([akmnpqt])(?=[^a-zA-Z]|$)", text + " " + action)
    )
    branches = len(
        re.findall(
            r"(?:^|[。；， ])若.{1,55}?则|情形[一二三四]|第[一二三四]种情况", action
        )
    )
    unresolved = branches == 1 or bool(
        re.search("分类讨论|分情况", action) and not branches
    )
    return s.RouteFact(
        route_id=own[0].ref.route_id,
        part_id=part.part_id,
        approach=approach,
        minimum_scope="hs_required_plus_selective"
        if re.search(
            "椭圆|双曲线|抛物线|导数|空间向量|分布列|离心率|韦达|直线方程",
            text + action,
        )
        else "hs_required",
        steps=steps,
        branches=None if unresolved else max(1, branches),
        parameters=len(variables),
        unknown_reason="存在分支但无法穷尽计数" if unresolved else None,
        expression_size=max(
            (len(compact(x)) for x in re.findall(r"\$([^$]+)\$", action)), default=0
        ),
        domains=domains,
        transforms=transforms,
        answer=final,
        answer_verified=s.UNKNOWN,
        verification=verify or "未独立验算",
        complete=s.YES if complete and final else s.UNKNOWN,
        ordinary=not bool(re.search("巧解|特殊值法|猜想|秒杀", action)),
    )


def _projection(route, part):
    """解析推导另建命名空间，绝不冒充原卡有第二解。"""
    t = compact(part.shared + part.condition)
    if (
        "向量恒成立投影" not in route.transforms
        or not re.search(r"单位向量|\|\\veca\|=1", t)
        or not re.search(r"\|(?:\\vecb-t\\veca|x\\veca-\\vecb)\|\\ge", t)
    ):
        return None
    dot = re.search(r"\\veca\\cdot\\vecb=\\sqrt(\d+)(?!\d)", t)
    bound = re.search(r"\\geq?(\d+)(?=成立|恒成立|[，。．,])", t)
    sine = re.search(
        r"\\geq?\\[dt]?frac\\sqrt([1-9])([1-9])(?=恒成立|成立|[，。．,])", t
    )
    if dot and bound and "最小值" in t and r"|\vecb|" in t and int(bound[1]) > 0:
        m, d = int(dot[1]), int(bound[1])
        last = f"由投影长√{m}与垂距至少{d}得模至少√{m + d * d}，取 a=(1,0), b=(√{m},{d}) 满足原条件。"
    elif (
        "夹角" in t
        and "最小值" in t
        and sine
        and "单位向量" in t
        and int(sine[1]) <= int(sine[2]) ** 2
    ):
        z = f"√{sine[1]}/{sine[2]}"
        angle = "π/3" if 4 * int(sine[1]) == 3 * int(sine[2]) ** 2 else f"arcsin({z})"
        last = f"两向量模均为1，sinθ≥{z}，θ在[0,π]，最小{angle}。取 a=(1,0)，b=(cosθ,sinθ) 可达。"
    else:
        return None
    raw = [
        {
            "id": "projection",
            "action": "沿单位向量 a 作直线，实参数使动点走遍整条直线，作垂线取垂足。",
        },
        {
            "id": "distance",
            "action": "任意参数下的模长下界等价于垂直距离下界，勾股得距离平方为 |b|²−(a·b)²。",
            "depends_on": ["projection"],
        },
        {"id": "witness", "action": last, "depends_on": ["distance"]},
    ]
    origin = route.steps[0].ref
    data = {
        "id": origin.question_id,
        "hash": origin.question_input_hash,
        "stem_text": t,
    }
    steps = graph(
        data, raw, [part], "research_derivation", "projection.v1", digest([t, raw])
    )
    return s.RouteFact(
        **{
            **route.model_dump(),
            "route_id": "projection",
            "approach": "几何投影",
            "steps": steps,
            "chain": (),
            "basis": tuple(x.ref for x in route.steps),
            "domains": domain_names("投影 " + last),
            "answer": last,
            "verification": "勾股及可达见证，独立推导",
            "answer_verified": s.YES,
            "ordinary": False,
            "parameters": 1,
            "branches": 1,
            "expression_size": len("|b|²−(a·b)²"),
        }
    )


def extract(q, card=None, assessment=None):
    result = (card or {}).get("result") or {}
    final = result.get("final_answer") or {}
    entries = ((assessment or {}).get("knowledge_result") or {}).get("entries") or []
    parts = split_parts(
        q["stem_text"],
        [*q.get("scopes", ()), *(e.get("sub_question") for e in entries)],
        q.get("image", False),
    )
    a = (
        graph(
            q,
            result["steps"],
            parts,
            "processing_run",
            card["run_id"],
            card["input_hash"],
            final=final.get("step_ids", []),
        )
        if card
        else ()
    )
    b = (
        graph(
            q,
            assessment.get("steps") or [],
            parts,
            "metadata_assessment",
            assessment["id"],
            assessment["input_hash"],
            entries,
        )
        if assessment
        else ()
    )
    mapping = align(a, b)
    routes = []
    updated = []
    gaps = []
    if not a:
        gaps.append("无结构化解答待补")
    index = {x.ref: x for x in a}
    order = {p.part_id: idx for idx, p in enumerate(parts)}
    part_map = {p.part_id: p for p in parts}
    for part in parts:
        used = set()
        for rid in sorted({x.ref.route_id for x in a if x.ref.part_id == part.part_id}):
            refs = {
                x.ref
                for x in a
                if x.ref.part_id == part.part_id and x.ref.route_id == rid
            }
            while True:
                more = {d for ref in refs for d in index[ref].depends_on} - refs
                if not more:
                    break
                refs.update(more)
            if any(
                x.route_id != rid
                or x.part_id not in order
                or order[x.part_id] > order[part.part_id]
                for x in refs
            ):
                gaps.append(part.part_id + "跨路线或问别未定")
                continue
            used.update(x.part_id for x in refs if x.part_id != part.part_id)
            steps = tuple(x for x in a if x.ref in refs)
            route = _route(
                part,
                steps,
                final.get("text", ""),
                result.get("verification"),
                result["completeness"]["status"] == "analyzable",
            )
            routes.append(route)
            extra = _projection(route, part)
            if extra:
                routes.append(extra)
        if used:
            ordered_used = tuple(sorted(used, key=lambda pid: order[pid]))
            local_hyp = any(
                _LOCAL_HYP.search(part_map[pid].condition) for pid in ordered_used
            )
            own_text = " ".join(x.action for x in a if x.ref.part_id == part.part_id)
            carry = local_hyp and bool(_STEP_CARRY.search(own_text))
            ind = part.independent
            dep = part.depends_on_prior
            if ind.value == "yes" and carry:
                ind = s.NO
                dep = s.YES
            elif ind.value == "yes" and local_hyp:
                ind = s.TriBool(
                    value="unknown",
                    unknown_reason="路线复用含局部假设的前问步骤，需拆离前问特设条件",
                )
                dep = s.TriBool(
                    value="unknown",
                    unknown_reason="需核实是否依赖前问局部假设",
                )
            part = part.model_copy(
                update={
                    "prior_parts": ordered_used,
                    "reusable_conclusion": s.YES,
                    "prior_hint": s.YES,
                    "depends_on_prior": dep,
                    "independent": ind,
                }
            )
        if not any(x.part_id == part.part_id for x in routes):
            gaps.append(part.part_id + "缺明确路线")
        updated.append(part)
    return s.QuestionFact(
        question_id=q["id"],
        question_input_hash=q["hash"],
        material_version=q["version"],
        occurrences=q["occurrences"],
        parts=tuple(updated),
        card=a,
        assessment=b,
        alignment=mapping,
        routes=tuple(routes),
        gaps=tuple(gaps),
    )
