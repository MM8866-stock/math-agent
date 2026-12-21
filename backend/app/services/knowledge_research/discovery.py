"""离线入口：从 backend 运行 python -B -m app.services.knowledge_research.discovery。"""

from __future__ import annotations
from collections import Counter, defaultdict
import csv
import gzip
import json
import os
from pathlib import Path
import random
import re
import subprocess
import sys
from . import corpus as c, extraction as e, schemas as s, difficulty_policy as policy

DEST = c.REPORTS / "上海高三知识体系P1P2_三专题_20261218"
BASE = c.OUT / "冻结"
P0 = c.OUT / "重放1"
P0_MANIFEST = "b8121e5e1ad2e685ed56596833c630d3256bd4e34e9680a642df2cfcff462cfc"
COUNTS = {
    "发现": 20001,
    "开发回归": 935,
    "验证": 5677,
    "常规封存": 2868,
    "高疑待核": 5659,
}
TITLE = "P1P2_上海高三三专题知识体系与离线难度沙盒报告.md"
FILES = (
    "同源分组与切分",
    "发现集题单",
    "题次与分组",
    "来源卷",
    "历史保护组",
    "题目与来源核验",
)


def verify():
    c.verify_seal(BASE)
    manifest = c.OUT / "重放一致性.json"
    if c.sha(manifest) != P0_MANIFEST:
        raise ValueError("P0 验收版本变化")
    doc = json.loads(manifest.read_text())
    if not doc["identical"] or doc["seal_sha256"] != c.sha(BASE / "seal.json"):
        raise ValueError("不是验收封存")
    for name in FILES:
        file = P0 / (name + ".csv")
        if file.is_symlink() or c.sha(file) != doc["runs"][0]["outputs"][file.name]:
            raise ValueError("P0 基线变化 " + name)


def table(name, ids=None):
    with (P0 / (name + ".csv")).open("rb") as f:
        header = next(f).decode("utf-8-sig")

        def lines():
            yield header
            for line in f:
                if ids is None or line[:36].decode("ascii") in ids:
                    yield line.decode()

        yield from csv.DictReader(lines())


def roster():
    rows = list(table("同源分组与切分"))
    if (
        len({r["id"] for r in rows}) != len(rows)
        or Counter(r["dataset"] for r in rows) != COUNTS
    ):
        raise ValueError("分区数量异常")
    assignment = {}
    for r in rows:
        if assignment.setdefault(r["cluster"], r["dataset"]) != r["dataset"]:
            raise ValueError("同源泄漏")
    return {r["id"]: r for r in rows}


def selected(name, ids):
    """P0 按键排序的 JSONL 混合流。反序列化之前只取顶层定位键。"""
    field = "id" if name == "questions" else "question_id"
    marker = b'"' + field.encode() + b'":"'
    allowed = {x.encode() for x in ids}
    with gzip.open(BASE / (name + ".jsonl.gz")) as stream:
        for raw in stream:
            offset = raw.rfind(marker)
            if offset < 0:
                raise ValueError("无法定位顶层键")
            start = offset + len(marker)
            key = raw[start : start + 36]
            if key not in allowed:
                continue
            row = json.loads(raw)
            if row[field].encode() != key:
                raise ValueError("拒绝嵌套键")
            yield row


def load(split, groups, lock=None):
    if split not in ("发现", "验证", "开发回归"):
        raise ValueError("禁止读取")
    if split == "验证":
        check_lock(lock)
    ids = {k for k, v in groups.items() if v["dataset"] == split}
    if len(ids) != COUNTS[split]:
        raise ValueError("分母变化")
    switches = {r["id"]: r for r in table("发现集题单")} if split == "发现" else {}
    if split == "发现" and set(switches) != ids:
        raise ValueError("发现白名单变化")
    meta = {}
    if split != "发现":
        for r in table("题目与来源核验", ids):
            meta[r["id"]] = r
            switches[r["id"]] = {
                "question_input_hash": r["question_input_hash"],
                "card_reference": r["card_valid"],
                **{
                    key + "_reference": str(
                        json.loads(r[key]).get("state") == "一致"
                        and json.loads(r[key]).get("original") != "待核"
                    )
                    for key in ("knowledge", "difficulty")
                },
            }
    occurrences = defaultdict(list)
    for r in table("题次与分组"):
        if r["question_id"] in ids:
            occurrences[r["question_id"]].append(r["id"])
    data = {}
    for q in selected("questions", ids):
        i = q["id"]
        sw = switches[i]
        g = groups[i]
        data[i] = {
            k: q[k]
            for k in (
                "id",
                "stem_text",
                "version",
                "question_number",
                "content_fingerprint",
                "question_type",
            )
        }
        data[i].update(
            hash=sw["question_input_hash"],
            cluster=g["cluster"],
            papers=json.loads(g["papers"]),
            occurrences=tuple(occurrences[i]),
            split=split,
            image=bool(q.get("figures")),
            search=q["stem_text"]
            + " "
            + c.encode(q["options_json"])
            + " "
            + c.encode(q["formulas"]),
            links=[],
            knowledge_id=q["current_knowledge_assessment_id"]
            if sw["knowledge_reference"] == "True"
            else None,
            difficulty_id=q["current_difficulty_assessment_id"]
            if sw["difficulty_reference"] == "True"
            else None,
            blocked=bool(
                q["current_knowledge_assessment_id"]
                and sw["knowledge_reference"] == "False"
                and sw["difficulty_reference"] == "False"
            ),
            review=q["knowledge_review_status"],
            trace=not meta or meta[i]["eligible_source"] == "True",
            baseline=bool(meta and json.loads(meta[i]["topics"])),
        )
    if set(data) != ids:
        raise ValueError("缺题面")
    card_ids = {i for i in ids if switches[i]["card_reference"] == "True"}
    for card in selected("cards", card_ids):
        q = data[card["question_id"]]
        if (
            card["owner"] != q["id"]
            or card["status"] != "ready"
            or card["input_hash"] != c.digest(card["input_snapshot"])
            or card["projection_hash"] != card["input_hash"]
        ):
            raise ValueError("无效解答")
        q["card"] = {k: card[k] for k in ("run_id", "input_hash", "result")}
    if sum("card" in q for q in data.values()) != len(card_ids):
        raise ValueError("解答卡缺失")
    for a in selected(
        "assessments",
        {i for i, q in data.items() if q["knowledge_id"] or q["difficulty_id"]},
    ):
        q = data[a["question_id"]]
        if a["id"] == q["knowledge_id"]:
            if (
                a["owner"] != q["id"]
                or a["input_hash"] != a["run_hash"]
                or a["input_hash"] != c.digest(a["input_snapshot"])
            ):
                raise ValueError("无效评估")
            q["assessment"] = {
                k: a[k] for k in ("id", "input_hash", "knowledge_result", "steps")
            }
        if a["id"] == q["difficulty_id"]:
            q["old"] = a["difficulty_label"]
    for b in selected("books", ids):
        q = data[b["question_id"]]
        if (
            b["state"] == "linked"
            and b["catalog_version"] == "sh-hs-math-v1"
            and b["node_id"]
            and b["content_fingerprint"] == q["content_fingerprint"]
        ):
            q["links"].append((b["role"], b["node_id"], b["scope_key"]))
    for q in data.values():
        q["scopes"] = [x[2] for x in q["links"]]
        q["tags"] = sorted(
            {
                x["stable_id"]
                for x in (
                    (q.get("assessment") or {}).get("knowledge_result") or {}
                ).get("entries", [])
            }
        )
        q["topics"] = [
            k
            for k, v in c.TOPICS.items()
            if any(t == v or t.startswith(v + ".") for t in q["tags"])
        ]
        if split == "发现" and q["blocked"] and ("assessment" in q or "old" in q):
            raise ValueError("旧引用泄漏")
    if split == "发现" and sum(q["blocked"] for q in data.values()) != 20:
        raise ValueError("引用关闭数量变化")
    return data


BOOKS = {
    "基本不等式": "required-1:2.3",
    "平面向量": "required-2:8",
    "圆锥曲线": "selective-1:2",
}
OPEN = {
    "基本不等式": r"基本不等式|均值不等式|算术平均|几何平均|^(?=.*(?:正数|正实数|>0|xy=|ab=))(?=.*(?:最[大小]|范围|恒成立|不小于))|[a-z]\+\\[dt]?frac\d+[a-z]",
    "平面向量": r"向量|\\vec|overrightarrow|数量积|投影向量|平面基底",
    "圆锥曲线": r"椭圆|双曲线|抛物线|圆锥曲线|焦点|准线|离心率|渐近线|轨迹方程|[xy]\^2=[-+0-9a-z]*[xy]|fracx\^2.{1,16}fracy\^2",
}


def recall(q):
    levels = [[], [], [], []]
    for role, node, part in q["links"]:
        for topic, base in BOOKS.items():
            if node == base or node.startswith(base + "."):
                levels[0 if role == "primary" else 1].append(
                    f"{topic}/{part}/{node}/{role}"
                )
        if ":case." in node or re.search(r":[ab]\.", node):
            if any(re.search(v, e.compact(q["stem_text"])) for v in OPEN.values()):
                levels[0 if role == "primary" else 1].append("相关活动/" + node)
    parts = e.split_parts(q["stem_text"], q["scopes"])
    for topic, pattern in OPEN.items():
        if parts[0].shared and re.search(pattern, e.compact(parts[0].shared)):
            levels[1].append(topic + "/共享条件")
    levels[2].extend(q["topics"])
    for key in e.candidates(q["stem_text"]):
        if key not in e.P2_RULE_KEYS:
            continue
        if key != "恒成立取极值" or re.search(
            r"向量|椭圆|双曲线|抛物线|不等式|\\vec", q["stem_text"]
        ):
            levels[2].append(key)
    if any(
        goal in e.GOALS and any(goal in p.targets for p in parts)
        for goal in list(e.GOALS)[:4]
    ):
        actions = " ".join(
            x["action"] for x in q.get("card", {}).get("result", {}).get("steps", [])
        )
        for match in re.findall(
            "基本不等式|均值不等式|向量|数量积|椭圆|双曲线|抛物线|根与系数|韦达|焦半径",
            actions,
        ):
            levels[2].append("目标反查/" + match)
    for topic, pattern in OPEN.items():
        if re.search(pattern, e.compact(q["search"])):
            levels[3].append(topic + "/题干公式")
    domains = sorted({t.split(".")[1] for t in q["tags"] if t.startswith("hs.")})
    if len(domains) > 1 and q["topics"]:
        levels[3].append("共标/" + "×".join(domains))
    if q.get("baseline") and not q["topics"]:
        levels[3].append("P0三专题基线，旧评估禁引")
    return [sorted(set(x)) for x in levels]


# 经题面和原卡逐步复算的发现集教学样本。每个编号必须经发现白名单解析。
LESSONS = {
    "定积求和": (
        ((4146, 1), (3832, 1), (5456, 2), (7918, 4)),
        (
            "正数与倒数的积为4，取x=2。",
            "撤去正数提示。由xy=1知平方项为正，令x²=4y²后还须回代。",
            "三角式两次取界，在π/4同时取等。",
            "令z=xy，0<z≤a²。若a³>2，取2/a<z<a²，等值点反而不是最小点。",
        ),
    ),
    "定和凑积": (
        ((7171, 1), (8255, 1), (8549, 2), (7918, 2)),
        (
            "把a+2b乘入，拆出3和两项积为2的比值。",
            "只在1/a的分子换入a+4b，推出a=2b，再还原正数对。",
            "先把对数约束化成x+3y=1，再改用u=x、v=3y。",
            "多了xy这一项，不能分别凑等号。比较F(z)与F(a²)并检查临界参数。",
        ),
    ),
    "共线消参": (
        ((9555, 1), (9065, 2), (7993, 1), (9489, 2)),
        (
            "用非零纵坐标得到倍数3/2，再求m。",
            "不提示方向向量，自行从位置向量作差得到AB和AC。",
            "平行条件给出6sinθcosθ=1，取商前说明两因子均非零。",
            "垂直要求点积为零。对p a+q b检查p−q/2，不能用共线行列式。",
        ),
    ),
    "方向投影": (
        ((4444, 1), (4130, 1), (4089, 2), (3857, 1)),
        (
            "沿单位横轴读取有向分量3。",
            "撤掉单位方向，先由余量垂直解出比例1/5。",
            "数量投影变为6+4cosθ，用反向向量实现最小值2。",
            "负向分量为−2，投影向量是(−2,0)，长度却为2。",
        ),
    ),
    "椭圆焦点定和": (
        ((6354, 1), (6425, 1), (21700, 2), (27794, 1)),
        (
            "长轴长6，已知一段为2，另一段为4。",
            "把两段记成t与2t，用3t=2a和勾股消去尺度。",
            "正方形中同一组边长，椭圆用和、双曲线用差，得到离心率之积1。",
            "在双曲线左支上远焦距比近焦距多4。改用三角不等式并验证共线点可达。",
        ),
    ),
}
# 结构实例与数学复核分开记录，只有这里核对过的正负样本参加准入。
CHECKED = {
    "定和凑积": ("倒数和乘定和", "分子局部配凑", "对数约束化线性和"),
    "共线消参": ("和向量比例", "三点差向量", "三角坐标行列式"),
    "椭圆焦点定和": ("已知单焦距", "直角焦点三角形", "共焦正方形"),
    "方向投影": ("单位坐标轴", "非单位投影向量", "含夹角的数量投影"),
}
PROOFS = {
    "定和凑积": "展开得3+a/b+2b/a，取a=√2b时下界3+2√2。第二例得1+a/b+4b/a，取a=2b时为5。第三例对数化简得x+3y=1，取x=3y=1/2时为4。额外的积项会改变最优点。",
    "共线消参": "平面两列秩小于二等价于行列式为零。三例分别给 m=−1/2、k=0、sinθcosθ=1/6，代回均满足原平行关系。垂直反例采用点积。",
    "椭圆焦点定和": "焦点定义给出 r₁+r₂=2a。三例依次得4、e=√3/3、e₁e₂=1。双曲线左支满足 r₂−r₁=4，沿支远离顶点时和增加。",
    "方向投影": "按 b·(a−tb)=0 解得 t=(a·b)/|b|²。三例给 3、(−1/5,2/5)、2。反向分量证明取绝对值会丢失方向。",
}


def record(file, obj):
    file.write(
        (obj.model_dump_json() if isinstance(obj, s.Record) else c.encode(obj)) + "\n"
    )


def inventory(dst, data):
    if any(q["split"] != "发现" for q in data.values()) or set(data) != {
        r["id"] for r in table("发现集题单")
    }:
        raise ValueError("归纳仅接受完整发现集")
    papers = {}
    paper_ids = {p for q in data.values() for p in q["papers"]}
    for row in table("来源卷"):
        if row["id"] in paper_ids:
            papers[row["id"]] = row
    atoms = defaultdict(list)
    supports = defaultdict(list)
    negatives = defaultdict(list)
    examples = {}
    cross = Counter()
    counts = Counter()
    mapped = Counter()
    layers = Counter()
    risk = Counter()
    grades = Counter()
    by_cluster = defaultdict(list)
    lesson_ids = {n for seq, _ in LESSONS.values() for n, _ in seq}
    multipart_cases = {12978, 14109, 19647, 23494, 24104, 60724}
    multipart_audit = {}
    with (
        (dst / "发现集事实.jsonl").open("x") as facts,
        (dst / "发现集四级召回.jsonl").open("x") as recall_log,
        (dst / "发现集场景评价.jsonl").open("x") as scenarios,
        (dst / "发现集双图差异.jsonl").open("x") as diff,
    ):
        for i, q in data.items():
            levels = recall(q)
            first = next((i + 1 for i, z in enumerate(levels) if z), 0)
            layers[str(first)] += 1
            fact = e.extract(q, q.get("card"), q.get("assessment"))
            record(facts, fact)
            if q["question_number"] in multipart_cases:
                ev = policy.evaluate(fact)
                multipart_audit[str(q["question_number"])] = dict(
                    card_parts=[(st.ref.step_id, st.ref.part_id) for st in fact.card],
                    prior_parts=[p.prior_parts for p in fact.parts],
                    independent=[p.independent for p in ev.parts],
                    total=ev.total.label if ev.total else None,
                    gaps=fact.gaps,
                )
            if q["topics"]:
                counts["可引用知识三专题"] += 1
            if q["blocked"]:
                counts["关闭旧双评估"] += 1
            if fact.card and fact.assessment:
                counts["双图"] += 1
                mapped.update(x.relation for x in fact.alignment)
                if len(fact.card) != len(fact.assessment):
                    counts["双图步数差异"] += 1
                    record(
                        diff,
                        dict(
                            id=i,
                            card=len(fact.card),
                            assessment=len(fact.assessment),
                            alignment=[x.model_dump() for x in fact.alignment],
                        ),
                    )
            for x in fact.card:
                risk.update(k.risk.value for k in x.checks)
            counts["有卡"] += int(bool(fact.card))
            counts["多问"] += int(len(fact.parts) > 1)
            counts["有图"] += int(q["image"])
            counts["无转折卡"] += int(
                bool(fact.card) and not q["card"]["result"].get("turning_points")
            )
            hits = {}
            rejected = {}
            if first:
                counts["候选"] += 1
                counts["无结构化解答待补"] += int(not fact.card)
                counts["多卷候选"] += int(len(q["papers"]) > 1)
                counts["候选有图"] += int(q["image"])
                value = policy.evaluate(fact)
                record(scenarios, value)
                grades[value.total.label if value.total else "未判"] += 1
                if q["question_number"] in lesson_ids:
                    examples[q["question_number"]] = fact
                if fact.card:
                    by_cluster[q["cluster"]].append(
                        dict(
                            id=i,
                            identity=q["hash"],
                            routes=[
                                dict(
                                    part=r.part_id,
                                    approach=r.approach,
                                    source=r.steps[-1].ref.model_dump(),
                                )
                                for r in fact.routes
                            ],
                        )
                    )
                for route in fact.routes:
                    if route.complete.value != "yes":
                        continue
                    own = [x for x in route.steps if x.ref.part_id == route.part_id]
                    for step in own:
                        for op in step.operations:
                            atoms[op].append(step.ref)
                    for key in route.transforms:
                        anchor = e.evidence(key, own)
                        if anchor and key not in hits:
                            supports[key].append(anchor.ref)
                            hits[key] = anchor.ref.model_dump()
                            for domain in route.domains:
                                cross[(key, domain)] += 1
                for part in fact.parts:
                    steps = [x for x in fact.card if x.ref.part_id == part.part_id]
                    for step in steps:
                        for key, reason in e.rejection(
                            part.shared + part.condition, step.action
                        ).items():
                            if key not in rejected:
                                rejected[key] = dict(
                                    reason=reason, ref=step.ref.model_dump()
                                )
                                negatives[key].append(step.ref)
            record(
                recall_log,
                dict(
                    id=i,
                    number=q["question_number"],
                    cluster=q["cluster"],
                    first=first,
                    levels=levels,
                    card=bool(fact.card),
                    tags=q["topics"],
                    blocked=q["blocked"],
                    gaps=fact.gaps,
                    hits=hits,
                    rejected=rejected,
                    missing="无结构化解答待补"
                    if first and not fact.card
                    else "无转化证据"
                    if first and not hits
                    else "",
                ),
            )
    if set(examples) != lesson_ids:
        raise ValueError("教学题例失去发现集来源")
    if len(data) == COUNTS["发现"] and set(multipart_audit) != {
        str(x) for x in multipart_cases
    }:
        raise ValueError("发现集多问回归样本缺失")
    if set(multipart_audit) == {str(x) for x in multipart_cases}:
        for num in ("19647", "23494", "24104", "60724"):
            if multipart_audit[num]["independent"][2] != "不可独立评价":
                raise ValueError("前问必要条件缺失仍生成独立档位: " + num)
        if [p for _, p in multipart_audit["12978"]["card_parts"]] != [
            "1",
            "1",
            "2",
            "2",
            "2",
            "2",
        ]:
            raise ValueError("回溯引用误抢后问步骤: 12978")
        if multipart_audit["14109"]["total"] is not None or any(
            ref.question_id
            == next(k for k, v in data.items() if v["question_number"] == 14109)
            for refs in atoms.values()
            for ref in refs
        ):
            raise ValueError("逆序终步异常题泄漏入定级或原子操作字典: 14109")
    c.save(
        dst / "同簇多路线索引.json", {k: v for k, v in by_cluster.items() if len(v) > 1}
    )
    lessons = []
    curated = {}
    for key, (seq, activities) in LESSONS.items():
        refs = tuple(
            next(x.ref for x in examples[n].card if x.ref.step_id == f"step:{index}")
            for n, index in seq
        )
        lesson = s.TeachingPathEntry(
            key=key,
            evidence=refs,
            hint=e.RULES[key][-1],
            basic=refs[0],
            withdraw=refs[1],
            transfer=refs[2],
            boundary=refs[3],
            activities=activities,
        )
        lessons.append(lesson.model_dump())
        curated[key] = refs
    c.save(dst / "教学路径.json", lessons)
    operations = []
    for key, refs in sorted(atoms.items()):
        restriction = next(
            (pre for pat, pre in e.RISKS.values() if re.search(pat, key)),
            "保持原题定义域和必要等价条件",
        )
        operations.append(
            s.OperationEntry(
                key=key,
                evidence=tuple(dict.fromkeys(refs)),
                input_form="原步骤中与「" + key + "」相关的式子",
                action=key,
                output_form=operation_result(key),
                restriction=restriction,
                branch="检查零值、符号与特殊位置"
                if key in {"取商", "求根", "换元", "斜率特判", "判别式检查"}
                else "沿当前可行分支",
            ).model_dump()
        )
    c.save(dst / "原子操作.json", operations)
    concepts = []
    transforms = []
    families = []
    overview = {}
    for key, refs in sorted(supports.items()):
        pattern, _, book, goal, pre, relation, fail, alternative, hint = e.RULES[key]
        refs = tuple(refs)
        concept = s.ConceptEntry(
            key=key,
            evidence=refs,
            objects=goal,
            quantifier="对所有满足前提的对象",
            premise=pre,
            conclusion=relation,
            converse=s.UNKNOWN,
            scope="hs_required_plus_selective"
            if book.startswith("选必")
            else "hs_required",
            textbook=book,
            prerequisites=(pre,),
        )
        concepts.append(concept.model_dump())
        trans = s.TransformEntry(
            key=key,
            evidence=refs,
            clue=hint,
            target=goal,
            premise=pre,
            direction=s.Direction.EQUIVALENT
            if key in {"共线消参", "垂直转零积", "向量恒成立投影"}
            else s.Direction.IMPLIES,
            relation=relation,
            failure=fail,
            alternative=alternative,
            concept=key,
        )
        transforms.append(trans.model_dump())
        verified = key in CHECKED
        positive = curated[key][:3] if verified else refs
        counter = (
            curated[key][3:]
            if key in curated
            else tuple(
                x
                for x in negatives[key]
                if x.question_id not in {y.question_id for y in positive}
            )
        )
        source_groups = tuple(
            sorted({data[x.question_id]["cluster"] for x in positive})
        )
        sources = {paper for x in positive for paper in data[x.question_id]["papers"]}
        independent = (
            len(sources) >= 2
            and len(source_groups) >= 2
            and any(
                set(data[x.question_id]["papers"]).isdisjoint(
                    data[y.question_id]["papers"]
                )
                for x in positive
                for y in positive[:3]
            )
        )
        status = (
            "reusable"
            if verified and independent and counter
            else "observation"
            if len(positive) > 1
            else "case"
        )
        families.append(
            s.FamilyEntry(
                key=key,
                evidence=positive,
                transform=key,
                necessary=pre,
                variable="保留前提、目标和量词时改变数值或坐标表示",
                reversible=(
                    "在约束、定义域与目标中同步重命名变量，逆映射为反向重命名",
                ),
                non_equivalent=("常数、取值域或提示改变须重新验证，不能直接合并",),
                boundary=fail,
                counterexamples=counter,
                structures=CHECKED.get(key, ()),
                source_groups=source_groups,
                independently_checked=s.YES if verified else s.UNKNOWN,
                status=status,
            ).model_dump()
        )
        volumes = {paper for x in refs for paper in data[x.question_id]["papers"]}
        overview[key] = dict(
            questions=len(refs),
            clusters=len({data[x.question_id]["cluster"] for x in refs}),
            papers=len(volumes),
            years=Counter(str(papers[p]["exam_year"] or "空缺") for p in volumes),
            types=Counter(papers[p]["exam_type"] or "空缺" for p in volumes),
            sample=refs[0].model_dump(),
            negative=len(negatives[key]),
            status=status,
            proof=PROOFS.get(key, "未独立验证"),
            cross={d: n for (k, d), n in cross.items() if k == key},
        )
    for name, items in (
        ("概念命题", concepts),
        ("条件转化", transforms),
        ("题族", families),
    ):
        c.save(dst / (name + ".json"), items)
    stats = dict(
        counts=counts,
        layers=layers,
        alignment=mapped,
        risks=risk,
        grades=grades,
        operations=len(operations),
        methods=overview,
    )
    c.save(dst / "发现集统计.json", stats)
    return stats


def operation_result(key):
    return {
        "设直线": "显式直线方程及遗漏方向",
        "代入": "消去一个表达式后的方程",
        "判别式检查": "实根个数及参数限制",
        "韦达取和": "两根和 −B/A",
        "韦达取积": "两根积 C/A",
        "求根": "候选根集",
        "目标量代换": "用已知关系改写的目标",
        "配方": "平方项与常数项",
        "定积配凑": "两个正项及其常积",
        "取等条件": "等号方程和待验见证",
        "回代验根": "符合原条件的根集",
        "求投影": "有向分量或对应向量",
        "斜率特判": "竖直分支的可行性",
    }.get(key, key + "后的中间关系，见对应 action")


def histogram(pairs):
    pairs = list(pairs)
    labels = (*policy.LABELS, "未判")
    matrix = {row: dict.fromkeys(labels, 0) for row in labels}
    for old, new in pairs:
        matrix[old or "未判"][new or "未判"] += 1
    return dict(
        n=len(pairs),
        old={k: sum(v.values()) for k, v in matrix.items()},
        new={k: sum(v[k] for v in matrix.values()) for k in labels},
        matrix=matrix,
    )


def regression(dst, groups):
    data = load("开发回归", groups)
    current = {}
    cases = {}
    case_numbers = {
        3735,
        5540,
        10103,
        10104,
        16670,
        22976,
        22727,
        16400,
        4550,
        8408,
        3660,
        4411,
    }
    with (dst / "开发回归逐题.jsonl").open("x") as file:
        for i, q in data.items():
            fact = e.extract(q, q.get("card"), q.get("assessment"))
            result = policy.evaluate(fact)
            current[i] = result.total.label if result.total else None
            n = q["question_number"]
            record(
                file,
                dict(
                    id=i,
                    number=n,
                    baseline=q["baseline"],
                    trace=q["trace"],
                    old=q.get("old"),
                    grade=result.model_dump(),
                    gaps=fact.gaps,
                ),
            )
            if n in case_numbers:
                cases[n] = (fact, result)
    if set(cases) != case_numbers:
        raise ValueError("设计回归题缺失")

    def methods(n):
        return {k for r in cases[n][0].routes for k in r.transforms}

    def level(n):
        return cases[n][1].total

    fact, value = cases[3660]
    symmetry = level(22976) == level(22727) and level(22976) is not None
    checks = {
        "交换变量保持实数域、积约束和平方目标": symmetry,
        "正系数同族": all(
            level(n) == level(10103) and "定积求和" in methods(n)
            for n in (10103, 10104, 16670)
        ),
        "主动配凑": "定和凑积" in methods(16400)
        and level(16400).thinking > level(10103).thinking,
        "恒成立双路线": all(
            "向量恒成立投影" in methods(n)
            and {"代数", "几何投影"} <= {r.approach for r in cases[n][0].routes}
            for n in (3735, 5540)
        ),
        "共线取商": "共线消参" in methods(8408)
        and any("取商" in x.operations for x in cases[8408][0].card),
        "分问依赖": [p.prior_parts for p in fact.parts] == [(), ("1",), ("1",)]
        and all(p.independent.value == "yes" for p in fact.parts),
        "五对三": len(fact.card) == 5
        and len(fact.assessment) == 3
        and [(len(x.card), len(x.assessment)) for x in fact.alignment]
        == [(2, 1), (2, 1), (1, 1)],
        "共享前驱去重": value.raw_cost > value.distinct_cost > 0,
        "焦点定和拒用": "椭圆焦点定和" in methods(4550)
        and "椭圆焦点定和"
        in e.rejection(
            cases[4411][0].parts[0].condition,
            " ".join(x.action for x in cases[4411][0].card),
        ),
    }
    aliases = {}
    details = defaultdict(list)
    numbers = {i: q["question_number"] for i, q in data.items()}
    for group in table("历史保护组"):
        roots = json.loads(group["roots"])
        if group["source"] == "设计案例":
            aliases[group["key"]] = numbers[roots[0]]
            continue
        if group["inside"] != "True":
            continue
        if len(roots) != 1 or roots[0] not in data:
            raise ValueError("历史组无法解析到开发回归单一主记录")
        i = roots[0]
        q = data[i]
        old = json.loads(group["detail"])
        if group["source"] == "d2":
            old = {row["id"]: row["label"] for row in old}
        if set(old) != set(json.loads(group["members"])):
            raise ValueError("缺历史成员")
        repeated = []
        for _ in old:
            result = policy.evaluate(e.extract(q, q.get("card"), q.get("assessment")))
            repeated.append(result.total.label if result.total else None)
        details[group["source"]].append(
            dict(
                key=group["key"],
                root=i,
                number=numbers[i],
                topics=q["baseline"],
                trace=q["trace"],
                old=old,
                labels=repeated,
                consistent=current[i] is not None and set(repeated) == {current[i]},
                historical_conflict=len(set(old.values()) - {None}) > 1,
            )
        )
    checks["别名归并"] = all(
        aliases[str(k)] == v
        for k, v in ((8077, 22976), (7448, 8408), (17786, 8408), (21421, 8408))
    )
    pools = {}
    for name, rows in details.items():
        for title, subset in (
            ("全部", rows),
            ("三专题", [r for r in rows if r["topics"]]),
            ("原档分歧", [r for r in rows if r["historical_conflict"]]),
        ):
            pools[name + title] = dict(
                groups=len(subset),
                consistent=sum(r["consistent"] for r in subset),
                trace_pending=sum(not r["trace"] for r in subset),
                historical_conflicts=sum(r["historical_conflict"] for r in subset),
                comparison=histogram(
                    (v, current[r["root"]]) for r in subset for v in r["old"].values()
                ),
            )
    c.save(dst / "历史同题归并对照.json", details)
    c.save(
        dst / "设计案例回归.json",
        dict(
            aliases=aliases,
            checks=checks,
            examples={
                str(n): dict(fact=f.model_dump(), scenario=v.model_dump())
                for n, (f, v) in cases.items()
            },
        ),
    )
    summary = dict(
        checks=checks,
        pools=pools,
        baseline=sum(q["baseline"] for q in data.values()),
        comparison=histogram((q.get("old"), current[i]) for i, q in data.items()),
        dimensions={
            str(n): v.total.model_dump() if v.total else None
            for n, (_, v) in cases.items()
        },
    )
    c.save(dst / "开发回归统计.json", summary)
    if not all(checks.values()) or any(
        v["groups"] != v["consistent"] for v in pools.values()
    ):
        raise ValueError(str(checks))
    return summary


def fingerprints():
    return {
        p.name: c.sha(p)
        for p in [
            *sorted(Path(__file__).parent.glob("*.py")),
            Path(policy.__file__).parents[1] / "metadata/matrix.py",
        ]
    }


def freeze(dst):
    payload = dict(
        p0=P0_MANIFEST,
        code=fingerprints(),
        files={p.name: c.sha(p) for p in sorted(dst.iterdir())},
        criteria={
            "常规代理": "题面有文字、无图、来源有效、非待审、无缺条件标记，独立于方法输出",
            "对照": "单一曲线焦点、切线重根、非零向量正交与平行、存在量词",
            "区间": "先求簇内平均，再对簇等权有放回抽样1000次",
            "阈值": [0.85, 0.95, 0.95],
        },
    )
    c.save(dst / "归纳冻结.json", payload)
    return dst, c.digest(payload)


def check_lock(lock):
    if not lock:
        raise ValueError("验证前必须冻结")
    dst, expected = lock
    payload = json.loads((dst / "归纳冻结.json").read_text())
    if (
        c.digest(payload) != expected
        or payload["code"] != fingerprints()
        or payload["p0"] != P0_MANIFEST
    ):
        raise ValueError("政策或归纳版本变化")
    for name, h in payload["files"].items():
        if c.sha(dst / name) != h:
            raise ValueError("冻结后修改 " + name)


def interval(rows):
    """每个簇先在本指标的适用分母上求均值，再重抽独立簇。"""
    samples = defaultdict(list)
    for group, value in rows:
        samples[group].append(int(value))
    values = [sum(v) / len(v) for _, v in sorted(samples.items())]
    n = len(values)
    result = dict(
        groups=n,
        success=sum(map(sum, samples.values())),
        n=sum(map(len, samples.values())),
        rate=None,
        ci=None,
        note="证据不足" if n < 30 else "簇重抽样",
    )
    if n:
        rng = random.Random(20261218)
        boots = sorted(sum(rng.choices(values, k=n)) / n for _ in range(1000))
        result.update(rate=sum(values) / n, ci=[boots[24], boots[974]])
    return result


def controls(text, *, full=False):
    """只读题面预标反例，独立于作答步骤与是否发出推荐。"""
    t = e.compact(text)
    targets = []
    if "焦点" in t and "双曲线" in t and "椭圆" not in t:
        targets.append("椭圆焦点定和")
    if "焦点" in t and "椭圆" in t and "双曲线" not in t:
        targets.append("双曲线焦点定差")
    if (
        re.search("相切|切线", t)
        and re.search("圆|抛物线|双曲线", t)
        and not re.search("两点|两交点|弦", t)
    ):
        targets.append("直线截弦")
    if re.search(r"向量|\\vec", t) and re.search("非零|单位向量", t):
        if re.search("垂直|perp", t) and not re.search("平行|共线|parallel", t):
            targets.append("共线消参")
        if re.search("平行|共线|parallel", t) and not re.search(
            "不平行|不共线|垂直|perp", t
        ):
            targets.append("垂直转零积")
    if (
        "存在" in t
        and not re.search("不存在|是否|所有|恒成立|任意", t)
        and re.search("不等式|实数", t)
    ):
        targets.append("恒成立取极值")
    if full:
        if re.search("过.{0,12}切线", t) and not re.search("在.{0,12}处的切线", t):
            targets.append("导数单调极值")
        if "纯虚数" in t:
            targets.append("复数共轭模运算")
        if re.search(r"子集|\\subseteq", t) and re.search("实数|参数|[amk]", t):
            targets.append("集合充要条件")
    return targets


def premise(key, text, action):
    """独立于召回词的必要条件筛查。返回已观察到的证据，不作完整证明。"""
    t = e.compact(text)
    a = e.compact(action)
    positive = bool(re.search(r"正数|正实数|>0|均为正|都为正|两项正|均正|两正", t + a))
    nonzero = bool(
        re.search(
            r"非零|单位向量|不为零|均非零|模长为|\\ne[q]?0|\|\\vec.\|=[1-9]|=\(-?[1-9]",
            t + a,
        )
    )
    equality = bool(re.search("等号|取等|当且仅当|可达|达到|同时成立", a))
    checks = {
        "定积求和": positive
        and equality
        and bool(re.search(r"乘积|积为|xy=|ab=|\\sqrt", a)),
        "定和求积": positive
        and equality
        and bool(re.search(r"\+.{1,10}=|和为|定和", a)),
        "定和凑积": positive
        and equality
        and bool(re.search(r"\+.{1,8}=", t))
        and bool(re.search("展开|乘|代入|利用条件|令|设", a)),
        "向量恒成立投影": nonzero
        and bool(re.search("任意实数|所有实数|mathbbR", t))
        and bool(re.search("垂|平方|最小|取到|投影", a)),
        "方向投影": nonzero and bool(re.search("单位|方向|投影|垂直", a)),
        "共线消参": nonzero
        and not re.search("平行四边形|空间向量", t)
        and bool(re.search("比例|坐标|倍数|行列式|共线", a)),
        "垂直转零积": nonzero and bool(re.search(r"=0|为零|等于零", a)),
        "数量积求角": nonzero and bool(re.search("cos|余弦", a)),
        "模方展开": bool(re.search(r"\^2|平方", a))
        and bool(re.search("cdot|数量积|内积|cos", a)),
        "椭圆焦点定和": bool(
            re.search(r"椭圆.{0,3}定义|距离和|焦距之和|两焦点的距离之和", a)
        ),
        "双曲线焦点定差": bool(re.search("左支|右支|绝对值|距离之差", a)),
        "抛物线焦准": "准线" in a and "焦点" in t + a,
        "直线截弦": bool(re.search("判别式|两异根|Delta|两实根|两个不同|两交点", a))
        and bool(re.search("韦达|根与系数|两根|[xy]_1", a)),
        "定点消参": bool(re.search("系数|恒成立|无关|代回|恒过", a)),
        "离心率齐次化": bool(re.search(r"c/a|fracca|e=|离心率", a))
        and bool(re.search(r"a\^2|b\^2|c\^2|半焦距", a)),
        "恒成立取极值": bool(
            re.search("定义域|范围|最小|最大|任意|所有|端点|判别式", a)
        ),
        "导数单调极值": bool(re.search(r"求导|导数|[fgy]'\s*[\(=]", a))
        and bool(re.search("切线|斜率|单调|递增|递减|极[大小]?值|零点", a)),
        "参变分离恒成立": bool(re.search("分离|等价于|令|设", a))
        and bool(re.search("最小|最大|单调|递增|递减|上界|下界", a)),
        "指对单调换底": bool(
            re.search(r"\\ln|\\lg|\\log|e\^|2\^|3\^|10\^|对数|指数", t + a)
        )
        and bool(re.search("单调|递增|递减|换底|>0|正|化简|得", a)),
        "函数奇偶周期": bool(re.search(r"奇函数|偶函数|f\(-x\)|周期|对称", a)),
        "三角恒等辅助角": bool(re.search(r"\\sin|\\cos", a))
        and bool(
            re.search("周期|2\\\\pi|\\\\pi|值域|单调|对称|两角和|二倍角|辅助角", a)
        ),
        "正余弦定理解三角形": bool(re.search("正弦定理|余弦定理", a))
        and bool(re.search(r"\\sin|\\cos|三角形|[abc]\^2", t + a)),
        "等差等比通项求和": bool(re.search("公差|公比|等差|等比|d=|q=", a))
        and bool(re.search("S_|a_|通项|前|和", t + a)),
        "递推累加累乘裂项": bool(re.search("相减|裂项|错位|累加|累乘|S_", a)),
        "空间建系法向量": bool(re.search("坐标系|坐标", a))
        and bool(re.search("法向量|cdot|数量积|=0", a)),
        "线面平行垂直判定": bool(re.search("平面", a))
        and bool(re.search(r"垂直|平行|\\perp|\\parallel|相交", a)),
        "圆的切线弦长圆心距": bool(re.search("圆心|半径", a))
        and bool(re.search("距离|相切|弦|勾股|=", a)),
        "排列组合分步分类": bool(
            re.search(r"\\binom|[CA]_\{?[0-9n]|分类|分步|通项|种", a)
        ),
        "分布列期望条件概率": bool(re.search(r"P\(|E\(|分布列|期望|概率|抽样", a)),
        "复数共轭模运算": bool(re.search("实部|虚部|共轭|i|纯虚数", a)),
        "集合充要条件": bool(
            re.search(
                r"子集|真子集|交集|并集|充分|必要|\\subseteq|\\Rightarrow|元素", a
            )
        ),
    }
    return bool(checks[key])


def assess_part(q, part, fact, active, families, *, full_controls=False):
    text = part.shared + part.condition
    recommended = [k for k in e.candidates(text) if k in active]
    first = recommended[0] if recommended else None
    own = [x for x in fact.card if x.ref.part_id == part.part_id]
    rejects = e.rejection(text, " ".join(x.action for x in own))
    supported = {}
    for route in fact.routes:
        if route.part_id != part.part_id or route.complete.value != "yes":
            continue
        if any(
            k.legal.value == "no" and k.risk == s.Risk.DIVIDE
            for x in route.steps
            for k in x.checks
        ):
            continue
        for key in route.transforms:
            if key not in active or key in rejects:
                continue
            step = e.evidence(key, own)
            if (
                step
                and q["trace"]
                and premise(key, text, " ".join(x.action for x in own))
            ):
                supported[key] = step.ref.model_dump()
    ordinary = bool(
        part.condition.strip()
        and q["trace"]
        and not q["image"]
        and q["review"] != "needs_review"
        and not re.search("缺失|如图|图中|略去", text)
    )
    return dict(
        part=part.part_id,
        regular=ordinary,
        first=first,
        precision=first in supported,
        covered=bool(supported),
        family=sorted(set(supported) & families),
        supported=supported,
        controls=controls(text, full=full_controls),
        rejected=rejects,
    )


def metrics(rows):
    result = {}
    for name, attr in (
        ("全体", "covered"),
        ("题族", "family"),
        ("常规", "covered"),
        ("常规题族", "family"),
        ("首推", "precision"),
        ("未推荐", "first"),
    ):
        result[name] = interval(
            (r["cluster"], not p[attr] if name == "未推荐" else bool(p[attr]))
            for r in rows
            for p in r["parts"]
            if (not name.startswith("常规") or p["regular"])
            and (name != "首推" or p["first"])
        )
    result["常规整题"] = interval(
        (r["cluster"], all(p["covered"] for p in r["parts"]))
        for r in rows
        if all(p["regular"] for p in r["parts"])
    )
    result["反例"] = interval(
        (r["cluster"], k in p["rejected"])
        for r in rows
        for p in r["parts"]
        for k in p["controls"]
    )
    result["反例分项"] = {
        key: interval(
            (r["cluster"], key in p["rejected"])
            for r in rows
            for p in r["parts"]
            if key in p["controls"]
        )
        for key in sorted({k for r in rows for p in r["parts"] for k in p["controls"]})
    }
    result["沙盒分布"] = {
        k: interval((r["cluster"], (r["label"] or "未判") == k) for r in rows)
        for k in (*policy.LABELS, "未判")
    }
    result["原档对照"] = histogram((r["old"], r["label"]) for r in rows)
    result["簇等权矩阵"] = {}
    grouped = defaultdict(list)
    for r in rows:
        grouped[r["cluster"]].append(r)
    for old in (*policy.LABELS, "未判"):
        result["簇等权矩阵"][old] = {
            new: sum(
                sum(
                    (x["old"] or "未判") == old and (x["label"] or "未判") == new
                    for x in group
                )
                / len(group)
                for group in grouped.values()
            )
            for new in (*policy.LABELS, "未判")
        }
    result.update(
        questions=len(rows),
        clusters=len(grouped),
        missing=sum(not x["card"] for x in rows),
    )
    return result


def validate(lock, groups):
    dst, _ = lock
    data = load("验证", groups, lock)
    active = {x["key"] for x in json.loads((dst / "条件转化.json").read_text())}
    families = {
        x["key"]
        for x in json.loads((dst / "题族.json").read_text())
        if x["status"] == "reusable"
    }
    items = []
    with (
        (dst / "验证集只读评测.jsonl").open("x") as log,
        (dst / "验证集场景评价.jsonl").open("x") as scenarios,
    ):
        for q in data.values():
            levels = recall(q)
            if not any(levels) and not q["baseline"]:
                record(
                    log,
                    dict(
                        id=q["id"], cluster=q["cluster"], levels=levels, selected=False
                    ),
                )
                continue
            fact = e.extract(q, q.get("card"), q.get("assessment"))
            scenario = policy.evaluate(fact)
            record(scenarios, scenario)
            row = dict(
                id=q["id"],
                number=q["question_number"],
                cluster=q["cluster"],
                levels=levels,
                selected=True,
                baseline=q["baseline"],
                topics=q["topics"],
                card=bool(fact.card),
                old=q.get("old"),
                label=scenario.total.label if scenario.total else None,
                parts=[assess_part(q, p, fact, active, families) for p in fact.parts],
            )
            items.append(row)
            record(log, row)
    base = [r for r in items if r["baseline"]]
    if len(base) != 707:
        raise ValueError("验证基线变化")
    result = {"知识基线": metrics(base), "渐进召回并集": metrics(items)}
    for topic in c.TOPICS:
        result[topic] = metrics([r for r in base if topic in r["topics"]])
    c.save(dst / "验证集统计.json", result)
    check_lock(lock)
    return result


def show_rate(item):
    if not item["n"]:
        return "无样本，证据不足"
    lo, hi = item["ci"]
    note = "，证据不足" if item["groups"] < 30 else ""
    return f"{item['success']}/{item['n']}，{item['groups']}簇，{item['rate']:.1%} [{lo:.1%}, {hi:.1%}]{note}"


def matrix_table(matrix):
    labels = (*policy.LABELS, "未判")
    return [
        "|历史档位＼离线档位|" + "|".join(labels) + "|",
        "|---|---:|---:|---:|---:|---:|",
        *[
            "|"
            + k
            + "|"
            + "|".join(
                f"{matrix[k][z]:.2f}"
                if isinstance(matrix[k][z], float)
                else str(matrix[k][z])
                for z in labels
            )
            + "|"
            for k in labels
        ],
    ]


def report(dst, stats, dev, validation, groups):
    counts = stats["counts"]
    n = counts["候选"]
    missing = counts["无结构化解答待补"]
    lines = [
        "# 上海高三数学三专题知识体系与离线难度沙盒",
        "",
        "面向完成必修与选择性必修的高三学生。仅使用 P0 冻结结构化证据，未访问正式库、调用外部模型或改写正式评价。课堂建议尚无学生作答数据支持。",
        "",
        f"发现集 20,001 题，四级召回并集 **{n:,} 题**。其中 {n - missing:,} 题有结构化解答，**{missing:,} 题待补**。后者保留在分母。现有结果可作备课索引，尚不能据此宣布未见题教学效果达标。",
        "",
        "## 取样与证据",
        "",
        "P0 知识基线 2,595 题。依题单开关停用 20 条原始摘要待核记录的两类评估，实际引用 2,593 题的三专题知识。另两题由教材主考节点召回。发现集有卡 11,584 题。共享 gzip 按行扫描定位键，在反序列化之前隔离其余集合。未解码常规封存 2,868 题或高疑待核 5,659 题的答解与评估对象。原始文件共用压缩流，无法按磁盘块跳读。",
        "",
        "|首次命中层级|独立题数|",
        "|---|---:|",
    ]
    for i, name in enumerate(
        (
            "未召回",
            "小问主考教材",
            "辅助先修与共享题设",
            "知识、目标与中间关系",
            "共标与题面公式",
        )
    ):
        lines.append(f"|{name}|{stats['layers'].get(str(i), 0)}|")
    lines += [
        "",
        f"候选中多卷复现 {counts['多卷候选']} 题，含图标记 {counts['候选有图']} 题。共标只作检索线索。图形引用不等于已验图。",
        "",
        f"逐题事实保留原始输入摘要、题面摘要和题次。发现集可用双图 {counts['双图']} 对，步数不同 {counts['双图步数差异']} 对，均写入差异清单。映射块计数为 {c.encode(stats['alignment'])}。无转折点的 {counts['无转折卡']} 张卡同样经过八类风险扫描。",
        "",
        "风险命中按卡步骤计数，一步可有多种风险。未能核实的条件保留未知。"
        + c.encode(stats["risks"]),
        "",
        "## 条件怎样通向目标",
        "",
        f"原子操作字典收录 {stats['operations']} 项。截弦题先选直线表示并补查竖直方向，再代入、消元、核查二次项与判别式。由根和与根积改写目标，最后检查重根、端点和回代。这些动作分开计数。下表按题去重，出现转化线索只说明原卡有对应步骤。题号与步骤为阅读简写，完整七元引用见同目录的条件转化、教学路径与发现集事实。",
        "",
        "|方法与课本定位|题 / 簇 / 卷|从前提到目标|失效边界与修正|代表题|",
        "|---|---:|---|---|---|",
    ]
    for key, m in sorted(stats["methods"].items(), key=lambda kv: -kv[1]["questions"]):
        _, _, book, goal, pre, relation, fail, alt, _ = e.RULES[key]
        ref = m["sample"]
        number = groups[ref["question_id"]]["number"]
        relation = relation.replace("|", "∣")
        lines.append(
            f"|{key} · {book}|{m['questions']} / {m['clusters']} / {m['papers']}|{pre}。{relation}，用于{goal}|{fail}。{alt}|#{number} {ref['part_id']} {ref['step_id']}|"
        )
    lines += [
        "",
        "## 跨章共法与反例",
        "",
        "同一路线动作或前提中出现相应知识域才计为跨章线索，各行不可相加。卷类与年份分布见发现集统计。",
        "",
        "|动作|步骤中出现的知识域|独立题数|",
        "|---|---|---:|",
    ]
    for key, domain in (
        ("直线截弦", "向量"),
        ("椭圆焦点定和", "不等式"),
        ("数量积求角", "三角"),
        ("模方展开", "函数"),
        ("定积求和", "三角"),
        ("定和凑积", "函数"),
        ("向量恒成立投影", "函数"),
    ):
        if key in stats["methods"]:
            lines.append(
                f"|{key}|{domain}|{stats['methods'][key]['cross'].get(domain, 0)}|"
            )
    lines += [
        "",
        "先求可行域，再追取等。定积给下界，参数区间决定等号点是否属于原题。把点积转成垂足或二次式顶点时，要先检查参数能否走遍整条直线。把两个交点换成对称式能省去求根，却不能省去两交点存在性检验。",
        "",
        "以下题族有正负对照和数学复算。其他方法仅列观察，不将系数改变、提示改变或限制定义域视为可逆等价。",
    ]
    for k, proof in PROOFS.items():
        lines += ["", f"**{k}**　{proof}"]
    lines += [
        "",
        "## 五组可直接试教的题序",
        "",
        "从发现集选题，每组先给一句提示。第二题撤提示，第三题换章或换表示，最后要求学生指出第一处不能照搬的步骤。",
    ]
    for k, (seq, jobs) in LESSONS.items():
        lines += ["", f"### {k}", "", e.RULES[k][-1], ""]
        for stage, (num, step), job in zip(
            ("基础", "撤提示", "迁移", "边界"), seq, jobs, strict=True
        ):
            lines.append(f"- {stage} · #{num} 第 {step} 步　{job}")
    lines += [
        "",
        "## 开发回归单列",
        "",
        "935 题中知识基线 166 题。三专题案例全部只作断言。#8077 归入 #22976，#7448、#17786、#21421 归入 #8408。",
        "",
        "|题号|知识|运算|思维|离线档位|",
        "|---|---|---|---|---|",
    ]
    for number, d in sorted(dev["dimensions"].items(), key=lambda x: int(x[0])):
        lines.append(
            f"|#{number}|{d['knowledge']}|{d['computation']}|{d['thinking']}|{d['label']}|"
        )
    example = json.loads((dst / "设计案例回归.json").read_text())["examples"]["3660"][
        "scenario"
    ]
    lines += [
        "",
        "交换 x、y 是自己的逆映射，实数域、积约束和目标同时对应。正系数缩放组保留定积法，答案随系数变化。#16400 需要把分子里的 1 换成给定的和。#3735 与 #5540 都能由配方和投影进入，另推的几何路线单列来源。#4411 的右支只能提供焦距差，不能沿用 #4550 的椭圆定和。",
        "",
        f"#3660 的解答步骤 1–2、3–4、5 分别对应知识图步骤 1、2、3。后两问复用第一问交点关系，第 3 问不依赖第 2 问的范围结论。保留共享题设仍可独立作答。原路线累计操作成本 {example['raw_cost']}，去除重复前驱后为 {example['distinct_cost']}。",
        "",
        "|历史组|同一主记录重放同档 / 可用组|原档分歧组|来源待核|",
        "|---|---:|---:|---:|",
    ]
    for k, p in dev["pools"].items():
        lines.append(
            f"|{k}|{p['consistent']}/{p['groups']}|{p['historical_conflicts']}|{p['trace_pending']}|"
        )
    lines += [
        "",
        "历史 D2 共 290 组，7 组不在开发池。归并分歧共 529 组，6 组不在池内。每组只有一份现行主记录，逐成员重复执行同一冻结证据，可检验确定性，不能证明多个历史版本独立抽取后仍然同档。来源待核只计工程回归。原档位缺失不补值。下表按开发池现行题计。",
        "",
        *matrix_table(dev["comparison"]["matrix"]),
    ]
    for k in ("d2全部", "merge全部"):
        lines += [
            "",
            f"### {k}的历史成员对照",
            "",
            *matrix_table(dev["pools"][k]["comparison"]["matrix"]),
        ]
    lines += [
        "",
        "## 冻结后单向验证",
        "",
        "验证集 5,677 题仅在字典、题族和政策冻结后评测。首推按题面触发。依据原卡同问步骤、前提线索及路线完整性作自动核对。常规代理按可读、有合格来源、非待审、无图且未标缺失划分，不以有卡或有推荐为条件。题族覆盖只计已复核可复用方法的匹配。反例按题面预筛，只有明确拒用或修正才算命中。沉默和无卡均计失败。",
        "",
        "**评测边界**　P0 没有独立专家标定的常规题、方法适用性或负例金标准。下表是结构化证据代理指标，不能替代人工验算。分数先在簇内平均再等权汇总，方括号为固定种子按簇重抽 1,000 次的双侧 95% 区间。分子和分母保留原始小问或题数，因此比例可能与直接相除不同。少于 30 簇证据不足。",
    ]
    for name, v in validation.items():
        lines += [
            "",
            f"### {name}",
            "",
            f"{v['questions']} 题，{v['clusters']} 簇，{v['missing']} 题无可用卡。",
            "",
            "|指标|成功数 / 适用分母，簇数，等权比例与区间|",
            "|---|---|",
        ]
        for k in (
            "全体",
            "常规",
            "常规整题",
            "题族",
            "常规题族",
            "首推",
            "未推荐",
            "反例",
        ):
            lines.append(f"|{k}|{show_rate(v[k])}|")
        for k, value in v["沙盒分布"].items():
            lines.append(f"|{k}|{show_rate(value)}|")
        if name in ("知识基线", "渐进召回并集"):
            lines += [
                "",
                "按簇计权的历史对照，单元格为折算簇数。原始题数矩阵见验证集统计。",
                "",
                *matrix_table(v["簇等权矩阵"]),
                "",
                "|拒用的方法|反例识别|",
                "|---|---|",
            ]
            for k, value in v["反例分项"].items():
                lines.append(f"|{k}|{show_rate(value)}|")
    lines += [
        "",
        "## 结论与未测项",
        "",
        "方法精度 95%、常规覆盖 85%、反例识别 95% 为首轮目标。缺少独立金标准，不能宣称达标。优先补齐无卡题、跨问归属不明的步骤及参数域变式。验证失败不回写本轮字典或政策。",
        "",
        "三维沙盒先在单路线内计算，通法优先，同档依次比较思维、运算、知识和操作成本，保留并列。整题取共同前驱并集、独立域并集和最高思维要求，再调用现有 matrix_label。等级是离线教学负担估计，不预测得分率。程序只能从文字和公式识别部分动作、参数和风险，未独立核实每份原卡。",
        "",
        "重放一致性只检验相同输入与代码的确定性，最终摘要见重放一致性.json。关闭缓存三次全新模型抽取、仅 AI 正文真题的纯题面盲解及有效首步增益实验均未执行，须按实施计划第 1.3 节另行确认范围、并发与预算。",
    ]
    (dst / TITLE).write_text("\n".join(lines) + "\n")


def replay(dst):
    verify_p2_code_match()
    groups = roster()
    dst.mkdir(mode=0o700)
    stats = inventory(dst, load("发现", groups))
    lock = freeze(dst)
    dev = regression(dst, groups)
    validation = validate(lock, groups)
    report(dst, stats, dev, validation, groups)
    verify()
    check_lock(lock)


def twice():
    verify_p2_code_match()
    DEST.mkdir(exist_ok=True, mode=0o700)
    if DEST.is_symlink():
        raise ValueError("拒绝链接目录")
    runs = []
    for seed in ("1", "2"):
        dst = DEST / ("重放" + seed)
        subprocess.run(
            [
                sys.executable,
                "-B",
                "-m",
                "app.services.knowledge_research.discovery",
                "child",
            ],
            env={**os.environ, "PYTHONHASHSEED": seed},
            cwd=c.ROOT / "backend",
            check=True,
        )
        runs.append({p.name: c.sha(p) for p in sorted(dst.iterdir())})
    verify()
    if not runs[0] or runs[0] != runs[1]:
        raise ValueError("重放不一致")
    c.save(
        DEST / "重放一致性.json",
        dict(
            identical=True,
            seeds=[1, 2],
            files=len(runs[0]),
            runs=runs,
            seal=c.sha(BASE / "seal.json"),
            code=fingerprints(),
        ),
    )
    with (DEST / TITLE).open("xb") as f:
        f.write((DEST / "重放1" / TITLE).read_bytes())


DEST_P3 = c.REPORTS / "上海高三知识体系P3_全模块_20261218"
P2_MANIFEST = "8e68f7846e266d3bb3147fa919c2d9f109daddc6799aa10ef4190236f66e37ce"
TITLE_P3 = "P3_上海高三全模块知识体系与跨章迁移报告.md"
OPEN_P3 = {
    **OPEN,
    "集合与常用逻辑": r"集合|子集|真子集|交集|并集|补集|充分|必要|充要|\\cap|\\cup|\\subseteq",
    "函数及其性质": r"函数|定义域|值域|单调|奇函数|偶函数|周期|零点|对称轴|f\(x\)",
    "指数与对数": r"\\ln|\\lg|\\log|e\^|2\^|3\^|10\^|指数|对数|幂函数",
    "三角函数与解三角形": r"\\sin|\\cos|\\tan|正弦|余弦|最小正周期|辅助角|三角形",
    "复数": r"复数|虚数单位|纯虚数|共轭|\\overline\{z\}|实部|虚部",
    "数列": r"数列|等差|等比|公差|公比|通项|前\s*\$?n\$?\s*项和|S_n|a_n",
    "不等式": r"不等式|恒成立|最[大小]值|取值范围|\\ge|\\le|≥|≤",
    "立体几何与空间向量": r"棱锥|棱柱|四面体|正方体|长方体|球|二面角|异面直线|法向量|线面",
    "直线与圆": r"直线|斜率|截距|圆心|半径|切线|弦长|x\^2\+y\^2",
    "导数及应用": r"导数|导函数|切线|极[大小]值|驻点|[fg]'\(",
    "计数原理": r"排列|组合|排法|选法|分配|二项式|展开式|\\binom",
    "概率与统计": r"概率|随机变量|分布列|期望|方差|独立|互斥|抽样|回归|样本",
}
LESSONS_P3 = {
    **LESSONS,
    "导数单调极值": (
        ((5011, 2), (5432, 2), (5626, 1), (5454, 2)),
        (
            "曲线在给定横坐标处的切线斜率直接取该点导数值−1/2。",
            "先由奇函数消参确定解析式，再求原点处导数写切线。",
            "商式求导分离指数正因子，化为三次多项式变号零点求极小值参数范围。",
            "过曲线上一点作切线不等于在该点处相切，设切点t解出t=2或t=−1两支。",
        ),
    ),
    "三角恒等辅助角": (
        ((3956, 1), (3633, 1), (3965, 1), (4125, 1)),
        (
            "已知标准正弦型函数，由角频率2直接求最小正周期π。",
            "同频正余弦用辅助角合成2sin(2x+φ+π/6)，再结合偶对称定初相。",
            "含平方与交叉项先二倍角降幂再辅助角合一，按受限相位区间求值域[1,4]。",
            "乘积sin x cos x不能直接按单因子周期相乘，须化为(1/2)sin 2x得周期π。",
        ),
    ),
    "等差等比通项求和": (
        ((3855, 1), (3627, 2), (3709, 1), (3697, 2)),
        (
            "相邻和作差求公差d=2与首项，代入求和公式得S₁₀=110。",
            "撤去首项提示，用下标对称a₂+a₈=2a₅与平方差分解直接定公差。",
            "正项等比由a₅=a₁q⁴及正性筛出q=1，按常数列求和避免除零。",
            "绝对值和函数恒非负，公差为零或正负对称时均不能套奇函数结论。",
        ),
    ),
    "复数共轭模运算": (
        ((3704, 1), (3538, 1), (3844, 2), (3727, 1)),
        (
            "利用i²=−1展开右侧，按实部与虚部分别相等解出实参数。",
            "乘积展开后由纯虚数实部为零求m=−2，并复核虚部5非零。",
            "非零复数齐次方程作商化二次方程，由判别式为负推共轭根积求模长5。",
            "实部m²−4=0给出±2，但m=−2使虚部同时为零退化为实数0，必须舍去。",
        ),
    ),
    "集合充要条件": (
        ((4862, 1), (4829, 1), (3815, 1), (3761, 2)),
        (
            "充分条件转写为区间包含[1,4]⊆(−∞,m]，检验端点等号成立得m≥4。",
            "充分非必要对应真子集M⊊N，区分单向推出与反例存在。",
            "由真子集个数2ᵏ−1=1反推交集单元素，分元素解绝对值不等式求并。",
            "子集计数中须同步剔除空集与越界子集，漏剔空集会多算不可行分支。",
        ),
    ),
}
CHECKED_P3 = {
    **CHECKED,
    "导数单调极值": ("定点处切线斜率", "奇偶消参后求切线", "含参分式导数变号极值"),
    "三角恒等辅助角": ("标准正弦周期", "同频辅助角配对称轴", "二倍角降幂配区间值域"),
    "等差等比通项求和": ("基本量作差求和", "对称下标平方差消元", "正项等比q=1常数列"),
    "复数共轭模运算": ("实虚部分离相等", "乘积纯虚数判别", "复数齐次比值共轭求模"),
    "集合充要条件": ("区间包含端点检验", "充分非必要真子集", "真子集个数反推交集基数"),
}
PROOFS_P3 = {
    **PROOFS,
    "导数单调极值": "可导点切线斜率为导数值，极值点要求导数零点两侧异号。三例依次得斜率−1/2、切线y=x、参数0<a<4。过点切线反例在t=−1另有切线，区分『在点处』与『过点』。",
    "三角恒等辅助角": "降幂与两角和公式将同频线性组合化为A sin(ωx+φ)+B。三例依次得T=π、f(x)=2cos2x、值域[1,4]。乘积式须先化二倍角。",
    "等差等比通项求和": "线性下标对称与等比幂次关系确定(a₁,d)或(a₁,q)。三例依次得S₁₀=110、S₁₀=30、q=1时S₁₀=10。非负绝对值和反例排除奇函数误判。",
    "复数共轭模运算": "实数域上{1,i}线性无关，共轭满足|w|²=ww̄。三例依次得−1−2i、m=−2、|OQ|=5。纯虚数反例排除使虚部为零的m=−2。",
    "集合充要条件": "命题推出关系与解集包含同构。三例依次得m≥4、真子集关系、a∈(0,1)∪(1,3)。非空子集反例证明空集分支须单独核查。",
}


def verify_p2_history():
    """独立校验 P0 封存与 P2 已验收历史产物摘要，不要求 P3 当前源码指纹等于 P2 历史指纹。"""
    verify()
    manifest_path = DEST / "重放一致性.json"
    if manifest_path.is_symlink() or not manifest_path.is_file():
        raise ValueError("缺少 P2 验收重放清单")
    if c.sha(manifest_path) != P2_MANIFEST:
        raise ValueError("P2 历史验收清单摘要变化")
    doc = json.loads(manifest_path.read_text())
    if not doc.get("identical") or doc.get("seal") != c.sha(BASE / "seal.json"):
        raise ValueError("P2 历史封存签名不一致")
    p2_dir = DEST / "重放1"
    for name, expected_sha in doc["runs"][0].items():
        target = p2_dir / name
        if target.is_symlink() or not target.is_file() or c.sha(target) != expected_sha:
            raise ValueError("P2 历史基线文件变化: " + name)
    return p2_dir


def verify_p2_code_match():
    """仅允许与历史封存一致的源码进入 P1+P2 重放流程。"""
    verify_p2_history()
    manifest = json.loads((DEST / "重放一致性.json").read_text())
    if fingerprints() != manifest["code"]:
        raise ValueError(
            "P1+P2 源码指纹不一致，当前工作区已演进至 P3+ 全模块词表与权重。"
            "P1+P2 仅以已封存历史产物为准，拒绝在新目录重放混合版本，请使用 p3 入口。"
        )


def catalog_meta():
    cat = json.loads((BASE / "high_school_math_v1.json").read_text())
    books = json.loads((BASE / "sh_hs_math_v1.json").read_text())
    roots = {r["stable_id"]: r["name"] for r in cat["coverage_roots"]}
    entries = {
        x["stable_id"] for x in cat["entries"] if x.get("category") == "knowledge"
    }
    chapters = {n["id"]: n["title"] for n in books["nodes"] if n["type"] == "chapter"}
    volumes = {v["id"]: v["title"] for v in books["volumes"]}
    sections = {n["id"]: n["title"] for n in books["nodes"] if n["type"] == "section"}
    return dict(
        roots=roots,
        entries=entries,
        chapters=chapters,
        volumes=volumes,
        sections=sections,
    )


def question_roots(q, roots):
    return [
        rid
        for rid in roots
        if any(t == rid or t.startswith(rid + ".") for t in q["tags"])
    ]


def recall_p3(q, meta):
    levels = [[], [], [], []]
    chapters = meta["chapters"]
    roots = meta["roots"]
    for role, node, part in q["links"]:
        ch = node.split(".")[0]
        if ch in chapters:
            levels[0 if role == "primary" else 1].append(
                f"{chapters[ch]}/{part}/{node}/{role}"
            )
        elif ":case." in node or re.search(r":[ab]\.", node):
            levels[0 if role == "primary" else 1].append("相关活动/" + node)
    parts = e.split_parts(q["stem_text"], q["scopes"])
    for topic, pattern in OPEN_P3.items():
        if parts[0].shared and re.search(pattern, e.compact(parts[0].shared)):
            levels[1].append(topic + "/共享条件")
    q_roots = [roots[r] for r in question_roots(q, roots)]
    levels[2].extend(q_roots)
    for key in e.candidates(q["stem_text"]):
        levels[2].append(key)
    if any(
        goal in e.GOALS and any(goal in p.targets for p in parts)
        for goal in list(e.GOALS)[:6]
    ):
        actions = " ".join(
            x["action"] for x in q.get("card", {}).get("result", {}).get("steps", [])
        )
        for match in re.findall(
            "基本不等式|均值不等式|向量|数量积|椭圆|双曲线|抛物线|根与系数|韦达|焦半径|求导|导数|法向量|正弦定理|余弦定理|裂项|错位相减|公差|公比|分布列|二项式|共轭|子集",
            actions,
        ):
            levels[2].append("目标反查/" + match)
    for topic, pattern in OPEN_P3.items():
        if re.search(pattern, e.compact(q["search"])):
            levels[3].append(topic + "/题干公式")
    domains = sorted({t.split(".")[1] for t in q["tags"] if t.startswith("hs.")})
    if len(domains) > 1:
        levels[3].append("共标/" + "×".join(domains))
    if q.get("baseline") and not q["topics"]:
        levels[3].append("P0三专题基线，旧评估禁引")
    return [sorted(set(x)) for x in levels]


def _raw_step_signature(steps):
    return [
        (
            st["ref"]["step_id"],
            st["ref"]["part_id"],
            st["ref"]["route_id"],
            st["source_input_hash"],
            st["action"],
            [d["step_id"] for d in st["depends_on"]],
        )
        for st in steps
    ]


def incremental_extract_p3(q, p2_raw=None):
    """区分原始步骤证据复用与新增原子操作/转化规则触发的派生重算。"""
    fresh = e.extract(q, q.get("card"), q.get("assessment"))
    if p2_raw is None:
        return fresh, "fresh_no_prior"
    same_raw = (
        p2_raw["question_id"] == fresh.question_id
        and p2_raw["question_input_hash"] == fresh.question_input_hash
        and p2_raw["material_version"] == fresh.material_version
        and tuple(p2_raw["occurrences"]) == fresh.occurrences
        and _raw_step_signature(p2_raw["card"])
        == _raw_step_signature([x.model_dump() for x in fresh.card])
        and _raw_step_signature(p2_raw["assessment"])
        == _raw_step_signature([x.model_dump() for x in fresh.assessment])
    )
    if not same_raw:
        return fresh, "raw_changed_reextracted"
    old_ops = [tuple(st["operations"]) for st in p2_raw["card"] + p2_raw["assessment"]]
    new_ops = [st.operations for st in fresh.card + fresh.assessment]
    old_trans = [tuple(r["transforms"]) for r in p2_raw["routes"]]
    new_trans = [r.transforms for r in fresh.routes]
    if old_ops == new_ops and old_trans == new_trans:
        reused = s.QuestionFact.model_validate(p2_raw)
        if reused != fresh:
            return fresh, "derived_recomputed"
        return reused, "direct_fact_reused"
    return fresh, "derived_recomputed"


def classify_cluster_gaps(members):
    """为未覆盖独立同源簇识别主缺口与次要缺口，供 P4 排定研究优先级。"""
    reasons = []
    if all(not m["card"] for m in members):
        reasons.append("无结构化解答待补")
    elif any(not m["card"] for m in members):
        reasons.append("簇内部分题缺结构化解答")
    if any(
        m["card"]
        and (
            m.get("unassigned_steps")
            or not m.get("has_routes", True)
            or m.get("missing_part_route")
            or any("跨路线或问别未定" in g for g in m["gaps"])
        )
        for m in members
    ):
        reasons.append("步骤问别或跨路线未定")
    if any(m["image"] for m in members):
        reasons.append("含图几何或图示条件待验")
    if any(m["review"] == "needs_review" for m in members):
        reasons.append("现有知识评估处于待审状态")
    if any(m["blocked"] for m in members):
        reasons.append("原始输入摘要待核关闭旧评估引用")
    if any(m["card"] and m.get("has_routes", True) and not m["hits"] for m in members):
        reasons.append("已有解答步骤但缺转化规则命中")
    if not reasons:
        reasons.append("其他未归类结构缺口")
    return reasons[0], reasons[1:]


def inventory_p3(dst, data, p2_dir):
    if any(q["split"] != "发现" for q in data.values()) or set(data) != {
        r["id"] for r in table("发现集题单")
    }:
        raise ValueError("归纳仅接受完整发现集")
    meta = catalog_meta()
    p2_facts = {}
    with (p2_dir / "发现集事实.jsonl").open() as pf:
        for line in pf:
            obj = json.loads(line)
            p2_facts[obj["question_id"]] = obj
    if set(p2_facts) != set(data):
        raise ValueError("P2 发现集事实基线题量不符")
    papers = {}
    paper_ids = {p for q in data.values() for p in q["papers"]}
    for row in table("来源卷"):
        if row["id"] in paper_ids:
            papers[row["id"]] = row
    atoms = defaultdict(list)
    supports = defaultdict(list)
    negatives = defaultdict(list)
    examples = {}
    cross = Counter()
    counts = Counter()
    mapped = Counter()
    layers = Counter()
    risk = Counter()
    grades = Counter()
    replay_modes = Counter()
    by_cluster = defaultdict(list)
    cluster_gap_rows = defaultdict(list)
    hit_volumes = set()
    hit_chapters = set()
    hit_sections = set()
    hit_entries = set()
    hit_roots_catalog = set()
    hit_roots_evidence = set()
    domain_stats = {rid: Counter() for rid in meta["roots"]}
    lesson_ids = {n for seq, _ in LESSONS_P3.values() for n, _ in seq}
    multipart_cases = {12978, 14109, 19647, 23494, 24104, 60724}
    multipart_audit = {}
    with (
        (dst / "发现集事实.jsonl").open("x") as facts,
        (dst / "发现集四级召回.jsonl").open("x") as recall_log,
        (dst / "发现集场景评价.jsonl").open("x") as scenarios,
        (dst / "发现集双图差异.jsonl").open("x") as diff,
    ):
        for i, q in data.items():
            for _, node, _ in q["links"]:
                vol = node.split(":")[0]
                ch = node.split(".")[0]
                if vol in meta["volumes"]:
                    hit_volumes.add(vol)
                if ch in meta["chapters"]:
                    hit_chapters.add(ch)
                if node in meta["sections"]:
                    hit_sections.add(node)
            for t in q["tags"]:
                if t in meta["entries"]:
                    hit_entries.add(t)
            q_root_ids = question_roots(q, meta["roots"])
            hit_roots_catalog.update(q_root_ids)
            for rid in q_root_ids:
                domain_stats[rid]["questions"] += 1
                domain_stats[rid]["with_card"] += int("card" in q)
            levels = recall_p3(q, meta)
            first = next((idx + 1 for idx, z in enumerate(levels) if z), 0)
            layers[str(first)] += 1
            fact, mode = incremental_extract_p3(q, p2_facts.get(i))
            replay_modes[mode] += 1
            record(facts, fact)
            if q["question_number"] in multipart_cases:
                ev_check = policy.evaluate(fact)
                multipart_audit[str(q["question_number"])] = dict(
                    card_parts=[(st.ref.step_id, st.ref.part_id) for st in fact.card],
                    prior_parts=[p.prior_parts for p in fact.parts],
                    independent=[p.independent for p in ev_check.parts],
                    total=ev_check.total.label if ev_check.total else None,
                    gaps=fact.gaps,
                )
            if q["topics"]:
                counts["可引用知识三专题"] += 1
            if q_root_ids:
                counts["可引用知识十四域"] += 1
            if q["blocked"]:
                counts["关闭旧双评估"] += 1
            if fact.card and fact.assessment:
                counts["双图"] += 1
                mapped.update(x.relation for x in fact.alignment)
                if len(fact.card) != len(fact.assessment):
                    counts["双图步数差异"] += 1
                    record(
                        diff,
                        dict(
                            id=i,
                            card=len(fact.card),
                            assessment=len(fact.assessment),
                            alignment=[x.model_dump() for x in fact.alignment],
                        ),
                    )
            for x in fact.card:
                risk.update(k.risk.value for k in x.checks)
            counts["有卡"] += int(bool(fact.card))
            counts["多问"] += int(len(fact.parts) > 1)
            counts["有图"] += int(q["image"])
            counts["无转折卡"] += int(
                bool(fact.card) and not q["card"]["result"].get("turning_points")
            )
            hits = {}
            rejected = {}
            if first:
                counts["候选"] += 1
                counts["无结构化解答待补"] += int(not fact.card)
                counts["多卷候选"] += int(len(q["papers"]) > 1)
                counts["候选有图"] += int(q["image"])
                value = policy.evaluate(fact)
                record(scenarios, value)
                grades[value.total.label if value.total else "未判"] += 1
                if q["question_number"] in lesson_ids:
                    examples[q["question_number"]] = fact
                if fact.card:
                    by_cluster[q["cluster"]].append(
                        dict(
                            id=i,
                            identity=q["hash"],
                            routes=[
                                dict(
                                    part=r.part_id,
                                    approach=r.approach,
                                    source=r.steps[-1].ref.model_dump(),
                                )
                                for r in fact.routes
                            ],
                        )
                    )
                for route in fact.routes:
                    if route.complete.value != "yes":
                        continue
                    own = [x for x in route.steps if x.ref.part_id == route.part_id]
                    for step in own:
                        for op in step.operations:
                            atoms[op].append(step.ref)
                    for key in route.transforms:
                        anchor = e.evidence(key, own)
                        if anchor and key not in hits:
                            supports[key].append(anchor.ref)
                            hits[key] = anchor.ref.model_dump()
                            for domain in route.domains:
                                cross[(key, domain)] += 1
                if hits:
                    hit_roots_evidence.update(q_root_ids)
                    for rid in q_root_ids:
                        domain_stats[rid]["evidence_hit"] += 1
                for part in fact.parts:
                    steps = [x for x in fact.card if x.ref.part_id == part.part_id]
                    for step in steps:
                        for key, reason in e.rejection(
                            part.shared + part.condition, step.action
                        ).items():
                            if key not in rejected:
                                rejected[key] = dict(
                                    reason=reason, ref=step.ref.model_dump()
                                )
                                negatives[key].append(step.ref)
            cluster_gap_rows[q["cluster"]].append(
                dict(
                    id=i,
                    number=q["question_number"],
                    first=first,
                    card=bool(fact.card),
                    unassigned_steps=any(
                        x.ref.part_id == "unassigned" for x in fact.card
                    ),
                    has_routes=bool(fact.routes),
                    missing_part_route=bool(fact.card)
                    and any("缺明确路线" in g for g in fact.gaps),
                    hits=bool(hits),
                    gaps=fact.gaps,
                    image=q["image"],
                    review=q["review"],
                    blocked=q["blocked"],
                    roots=q_root_ids,
                )
            )
            record(
                recall_log,
                dict(
                    id=i,
                    number=q["question_number"],
                    cluster=q["cluster"],
                    first=first,
                    levels=levels,
                    card=bool(fact.card),
                    tags=q["topics"],
                    roots=q_root_ids,
                    blocked=q["blocked"],
                    replay_mode=mode,
                    gaps=fact.gaps,
                    hits=hits,
                    rejected=rejected,
                    missing="无结构化解答待补"
                    if first and not fact.card
                    else "无转化证据"
                    if first and not hits
                    else "",
                ),
            )
    if set(examples) != lesson_ids:
        raise ValueError("教学题例失去发现集来源")
    if set(multipart_audit) != {str(x) for x in multipart_cases}:
        raise ValueError("发现集多问回归样本缺失")
    for num in ("19647", "23494", "24104", "60724"):
        if multipart_audit[num]["independent"][2] != "不可独立评价":
            raise ValueError("前问必要条件缺失仍生成独立档位: " + num)
    if [p for _, p in multipart_audit["12978"]["card_parts"]] != [
        "1",
        "1",
        "2",
        "2",
        "2",
        "2",
    ]:
        raise ValueError("回溯引用误抢后问步骤: 12978")
    q14109 = next(q for q in data.values() if q["question_number"] == 14109)
    if multipart_audit["14109"]["total"] is not None or any(
        ref.question_id == q14109["id"] for refs in atoms.values() for ref in refs
    ):
        raise ValueError("逆序终步异常题泄漏入定级或原子操作字典: 14109")
    c.save(
        dst / "同簇多路线索引.json", {k: v for k, v in by_cluster.items() if len(v) > 1}
    )
    lessons = []
    curated = {}
    for key, (seq, activities) in LESSONS_P3.items():
        refs = tuple(
            next(x.ref for x in examples[n].card if x.ref.step_id == f"step:{index}")
            for n, index in seq
        )
        lesson = s.TeachingPathEntry(
            key=key,
            evidence=refs,
            hint=e.RULES[key][-1],
            basic=refs[0],
            withdraw=refs[1],
            transfer=refs[2],
            boundary=refs[3],
            activities=activities,
        )
        lessons.append(lesson.model_dump())
        curated[key] = refs
    c.save(dst / "教学路径.json", lessons)
    operations = []
    for key, refs in sorted(atoms.items()):
        restriction = next(
            (pre for pat, pre in e.RISKS.values() if re.search(pat, key)),
            "保持原题定义域和必要等价条件",
        )
        operations.append(
            s.OperationEntry(
                key=key,
                evidence=tuple(dict.fromkeys(refs)),
                input_form="原步骤中与「" + key + "」相关的式子",
                action=key,
                output_form=operation_result(key),
                restriction=restriction,
                branch="检查零值、符号与特殊位置"
                if key in {"取商", "求根", "换元", "斜率特判", "判别式检查", "参变分离"}
                else "沿当前可行分支",
            ).model_dump()
        )
    c.save(dst / "原子操作.json", operations)
    concepts = []
    transforms = []
    families = []
    overview = {}
    reusable_family_questions = set()
    for key, refs in sorted(supports.items()):
        _, _, book, goal, pre, relation, fail, alternative, hint = e.RULES[key]
        refs = tuple(refs)
        concept = s.ConceptEntry(
            key=key,
            evidence=refs,
            objects=goal,
            quantifier="对所有满足前提的对象",
            premise=pre,
            conclusion=relation,
            converse=s.UNKNOWN,
            scope="hs_required_plus_selective" if "选必" in book else "hs_required",
            textbook=book,
            prerequisites=(pre,),
        )
        concepts.append(concept.model_dump())
        trans = s.TransformEntry(
            key=key,
            evidence=refs,
            clue=hint,
            target=goal,
            premise=pre,
            direction=s.Direction.EQUIVALENT
            if key in {"共线消参", "垂直转零积", "向量恒成立投影", "集合充要条件"}
            else s.Direction.IMPLIES,
            relation=relation,
            failure=fail,
            alternative=alternative,
            concept=key,
        )
        transforms.append(trans.model_dump())
        verified = key in CHECKED_P3
        positive = curated[key][:3] if verified else refs
        counter = (
            curated[key][3:]
            if key in curated
            else tuple(
                x
                for x in negatives[key]
                if x.question_id not in {y.question_id for y in positive}
            )
        )
        source_groups = tuple(
            sorted({data[x.question_id]["cluster"] for x in positive})
        )
        sources = {paper for x in positive for paper in data[x.question_id]["papers"]}
        independent = (
            len(sources) >= 2
            and len(source_groups) >= 2
            and any(
                set(data[x.question_id]["papers"]).isdisjoint(
                    data[y.question_id]["papers"]
                )
                for x in positive
                for y in positive[:3]
            )
        )
        status = (
            "reusable"
            if verified and independent and counter
            else "observation"
            if len(positive) > 1
            else "case"
        )
        if status == "reusable":
            reusable_family_questions.update(x.question_id for x in refs)
        families.append(
            s.FamilyEntry(
                key=key,
                evidence=positive,
                transform=key,
                necessary=pre,
                variable="保留前提、目标和量词时改变数值或坐标表示",
                reversible=(
                    "在约束、定义域与目标中同步重命名变量，逆映射为反向重命名",
                ),
                non_equivalent=("常数、取值域或提示改变须重新验证，不能直接合并",),
                boundary=fail,
                counterexamples=counter,
                structures=CHECKED_P3.get(key, ()),
                source_groups=source_groups,
                independently_checked=s.YES if verified else s.UNKNOWN,
                status=status,
            ).model_dump()
        )
        volumes = {paper for x in refs for paper in data[x.question_id]["papers"]}
        overview[key] = dict(
            questions=len(refs),
            clusters=len({data[x.question_id]["cluster"] for x in refs}),
            papers=len(volumes),
            p2_pilot=key in e.P2_RULE_KEYS,
            years=Counter(str(papers[p]["exam_year"] or "空缺") for p in volumes),
            types=Counter(papers[p]["exam_type"] or "空缺" for p in volumes),
            sample=refs[0].model_dump(),
            negative=len(negatives[key]),
            status=status,
            proof=PROOFS_P3.get(key, "未独立验证"),
            cross={d: n for (k, d), n in cross.items() if k == key},
        )
    for name, items in (
        ("概念命题", concepts),
        ("条件转化", transforms),
        ("题族", families),
    ):
        c.save(dst / (name + ".json"), items)
    uncovered_clusters = []
    primary_gap_counts = Counter()
    secondary_gap_counts = Counter()
    for cid, members in sorted(cluster_gap_rows.items()):
        if any(m["hits"] for m in members):
            continue
        primary, secondary = classify_cluster_gaps(members)
        primary_gap_counts[primary] += 1
        secondary_gap_counts.update(secondary)
        uncovered_clusters.append(
            dict(
                cluster=cid,
                questions=len(members),
                sample_number=min(m["number"] for m in members),
                recalled=any(m["first"] > 0 for m in members),
                roots=sorted({r for m in members for r in m["roots"]}),
                primary_gap=primary,
                secondary_gaps=secondary,
            )
        )
    if not any(
        row["cluster"] == q14109["cluster"]
        and row["primary_gap"] == "步骤问别或跨路线未定"
        and "已有解答步骤但缺转化规则命中" not in row["secondary_gaps"]
        for row in uncovered_clusters
    ):
        raise ValueError("全未分配步骤的无路线题簇缺口归类异常: 14109")
    gap_ledger = dict(
        total_discovery_clusters=len(cluster_gap_rows),
        covered_clusters=len(cluster_gap_rows) - len(uncovered_clusters),
        uncovered_clusters_count=len(uncovered_clusters),
        primary_gap_summary=dict(sorted(primary_gap_counts.items())),
        secondary_gap_summary=dict(sorted(secondary_gap_counts.items())),
        clusters=uncovered_clusters,
    )
    c.save(dst / "未覆盖簇与缺口台账.json", gap_ledger)
    incremental_ledger = dict(
        p2_manifest_sha256=P2_MANIFEST,
        total_discovery_questions=len(data),
        raw_provenance_reused_questions=replay_modes["direct_fact_reused"]
        + replay_modes["derived_recomputed"],
        direct_fact_reused_questions=replay_modes["direct_fact_reused"],
        derived_recomputed_questions=replay_modes["derived_recomputed"],
        raw_changed_reextracted_questions=replay_modes["raw_changed_reextracted"],
        fresh_no_prior_questions=replay_modes["fresh_no_prior"],
        model_api_calls=0,
        embedding_api_calls=0,
        paid_cost_usd=0.0,
    )
    c.save(dst / "增量重放与成本追溯.json", incremental_ledger)
    three_layer_coverage = dict(
        catalog_coverage=dict(
            domains_hit=len(hit_roots_catalog),
            domains_total=len(meta["roots"]),
            volumes_hit=len(hit_volumes),
            volumes_total=len(meta["volumes"]),
            chapters_hit=len(hit_chapters),
            chapters_total=len(meta["chapters"]),
            sections_hit=len(hit_sections),
            sections_total=len(meta["sections"]),
            knowledge_entries_hit=len(hit_entries),
            knowledge_entries_total=len(meta["entries"]),
        ),
        evidence_coverage=dict(
            transforms_total=len(transforms),
            p2_transforms=sum(1 for k in supports if k in e.P2_RULE_KEYS),
            p3_new_transforms=sum(1 for k in supports if k not in e.P2_RULE_KEYS),
            domains_with_step_evidence=len(hit_roots_evidence),
            questions_with_transform_evidence=sum(
                1 for members in cluster_gap_rows.values() for m in members if m["hits"]
            ),
            clusters_with_transform_evidence=len(cluster_gap_rows)
            - len(uncovered_clusters),
        ),
        reusable_family_coverage=dict(
            reusable_families=sum(1 for f in families if f["status"] == "reusable"),
            observation_families=sum(
                1 for f in families if f["status"] == "observation"
            ),
            questions_matching_reusable_family_transforms=len(
                reusable_family_questions
            ),
        ),
        by_domain={
            rid: dict(
                name=meta["roots"][rid],
                questions=domain_stats[rid]["questions"],
                with_card=domain_stats[rid]["with_card"],
                evidence_hit=domain_stats[rid]["evidence_hit"],
            )
            for rid in meta["roots"]
        },
    )
    c.save(dst / "目录与证据三层覆盖.json", three_layer_coverage)
    stats = dict(
        counts=counts,
        layers=layers,
        alignment=mapped,
        risks=risk,
        grades=grades,
        operations=len(operations),
        methods=overview,
        incremental=incremental_ledger,
        three_layer_coverage=three_layer_coverage,
        gaps_summary={
            k: gap_ledger[k]
            for k in (
                "total_discovery_clusters",
                "covered_clusters",
                "uncovered_clusters_count",
                "primary_gap_summary",
                "secondary_gap_summary",
            )
        },
    )
    c.save(dst / "发现集统计.json", stats)
    return stats


def freeze_p3(dst):
    payload = dict(
        p0=P0_MANIFEST,
        p2=P2_MANIFEST,
        code=fingerprints(),
        files={p.name: c.sha(p) for p in sorted(dst.iterdir())},
        criteria={
            "分母铁律": "验证集全量 5,677 题 / 5,049 簇全部纳入总分母，未召回、无卡、无输出均保留",
            "常规代理": "题面有文字、无图、来源有效、非待审、无缺条件标记，独立于方法输出",
            "配对变化": "P2 可比 707 题 / 655 簇按同一独立簇配对计算 P3 − P2 差值并重抽样 1,000 次",
            "成熟目标": [0.95, 0.95, 0.95],
        },
    )
    c.save(dst / "归纳冻结.json", payload)
    return dst, c.digest(payload)


def check_lock_p3(lock):
    if not lock:
        raise ValueError("验证前必须冻结 P3")
    dst, expected = lock
    payload = json.loads((dst / "归纳冻结.json").read_text())
    if (
        c.digest(payload) != expected
        or payload["code"] != fingerprints()
        or payload["p0"] != P0_MANIFEST
        or payload["p2"] != P2_MANIFEST
    ):
        raise ValueError("P3 政策或归纳版本变化")
    for name, h in payload["files"].items():
        if c.sha(dst / name) != h:
            raise ValueError("P3 冻结后修改 " + name)


def paired_interval(cluster_pairs):
    """按独立同源簇配对比较 (p2_val, p3_val)，计算簇等权配对差值 P3 - P2 及 95% 区间。"""
    p2_by_cluster = defaultdict(list)
    p3_by_cluster = defaultdict(list)
    for cid, v2, v3 in cluster_pairs:
        p2_by_cluster[cid].append(int(v2))
        p3_by_cluster[cid].append(int(v3))
    keys = sorted(set(p2_by_cluster) & set(p3_by_cluster))
    n = len(keys)
    if not n:
        return dict(
            groups=0,
            p2_rate=None,
            p3_rate=None,
            delta=None,
            ci=None,
            note="证据不足",
        )
    diffs = [
        sum(p3_by_cluster[k]) / len(p3_by_cluster[k])
        - sum(p2_by_cluster[k]) / len(p2_by_cluster[k])
        for k in keys
    ]
    p2_mean = sum(sum(p2_by_cluster[k]) / len(p2_by_cluster[k]) for k in keys) / n
    p3_mean = sum(sum(p3_by_cluster[k]) / len(p3_by_cluster[k]) for k in keys) / n
    rng = random.Random(20261218)
    boots = sorted(sum(rng.choices(diffs, k=n)) / n for _ in range(1000))
    return dict(
        groups=n,
        p2_rate=p2_mean,
        p3_rate=p3_mean,
        delta=sum(diffs) / n,
        ci=[boots[24], boots[974]],
        note="证据不足" if n < 30 else "簇配对重抽样",
    )


def validate_p3(lock, groups, p2_dir):
    dst, _ = lock
    check_lock_p3(lock)
    meta = catalog_meta()
    # load("验证") checks check_lock, which checks P0_MANIFEST + code + files
    data = load("验证", groups, lock)
    active = {x["key"] for x in json.loads((dst / "条件转化.json").read_text())}
    families = {
        x["key"]
        for x in json.loads((dst / "题族.json").read_text())
        if x["status"] == "reusable"
    }
    p2_baseline_rows = {}
    with (p2_dir / "验证集只读评测.jsonl").open() as pf:
        for line in pf:
            obj = json.loads(line)
            if obj.get("baseline"):
                p2_baseline_rows[obj["id"]] = obj
    if len(p2_baseline_rows) != 707:
        raise ValueError("P2 验证基线题量异常")
    all_rows = []
    recalled_rows = []
    with (
        (dst / "验证集只读评测.jsonl").open("x") as log,
        (dst / "验证集场景评价.jsonl").open("x") as scenarios,
    ):
        for q in data.values():
            levels = recall_p3(q, meta)
            selected = bool(any(levels) or q["baseline"])
            fact = e.extract(q, q.get("card"), q.get("assessment"))
            scenario = policy.evaluate(fact)
            record(scenarios, scenario)
            q_roots = question_roots(q, meta["roots"])
            parts_eval = [
                assess_part(
                    q,
                    p,
                    fact,
                    active if selected else set(),
                    families if selected else set(),
                    full_controls=True,
                )
                for p in fact.parts
            ]
            row = dict(
                id=q["id"],
                number=q["question_number"],
                cluster=q["cluster"],
                levels=levels,
                selected=selected,
                baseline=q["baseline"],
                topics=q["topics"],
                roots=q_roots,
                card=bool(fact.card),
                old=q.get("old"),
                label=scenario.total.label if scenario.total else None,
                parts=parts_eval,
            )
            all_rows.append(row)
            if selected:
                recalled_rows.append(row)
            record(log, row)
    if len(all_rows) != COUNTS["验证"]:
        raise ValueError("验证集全量分母丢失")
    base = [r for r in all_rows if r["baseline"]]
    if len(base) != 707 or set(r["id"] for r in base) != set(p2_baseline_rows):
        raise ValueError("P2 可比三专题基线集合变化")
    paired_delta = {}
    for metric_name, attr, regular_only in (
        ("全体覆盖", "covered", False),
        ("常规覆盖", "covered", True),
        ("常规题族覆盖", "family", True),
        ("未推荐率", "first", False),
    ):
        pairs = []
        for r in base:
            old_r = p2_baseline_rows[r["id"]]
            for p_old, p_new in zip(old_r["parts"], r["parts"], strict=True):
                if regular_only and not p_new["regular"]:
                    continue
                v2 = (
                    (not p_old[attr])
                    if metric_name == "未推荐率"
                    else bool(p_old[attr])
                )
                v3 = (
                    (not p_new[attr])
                    if metric_name == "未推荐率"
                    else bool(p_new[attr])
                )
                pairs.append((r["cluster"], v2, v3))
        paired_delta[metric_name] = paired_interval(pairs)
    # 首推精度与反例识别在各自共同适用簇上做配对比较，同时保留各自全分母独立值
    prec_pairs = []
    ctrl_pairs = []
    for r in base:
        old_r = p2_baseline_rows[r["id"]]
        for p_old, p_new in zip(old_r["parts"], r["parts"], strict=True):
            if p_old["first"] and p_new["first"]:
                prec_pairs.append(
                    (r["cluster"], p_old["precision"], p_new["precision"])
                )
            for k in p_old["controls"]:
                if k in p_new["controls"]:
                    ctrl_pairs.append(
                        (r["cluster"], k in p_old["rejected"], k in p_new["rejected"])
                    )
    paired_delta["共同首推精度"] = paired_interval(prec_pairs)
    paired_delta["原六类反例识别"] = paired_interval(ctrl_pairs)
    full_metrics = metrics(all_rows)
    recalled_metrics = metrics(recalled_rows)
    p2_comparable_metrics = metrics(base)
    by_domain = {
        rid: dict(
            name=meta["roots"][rid],
            metrics=metrics([r for r in all_rows if rid in r["roots"]]),
        )
        for rid in meta["roots"]
    }
    by_p2_topic = {
        topic: metrics([r for r in base if topic in r["topics"]]) for topic in c.TOPICS
    }
    maturity_gap = {
        "全高三常规覆盖距成熟目标(95%)": round(
            (full_metrics["常规"]["rate"] or 0.0) - 0.95, 6
        ),
        "全高三首推精度距成熟目标(95%)": round(
            (full_metrics["首推"]["rate"] or 0.0) - 0.95, 6
        ),
        "全高三反例识别距成熟目标(95%)": round(
            (full_metrics["反例"]["rate"] or 0.0) - 0.95, 6
        ),
        "三专题可比常规覆盖距首轮门槛(85%)": round(
            (p2_comparable_metrics["常规"]["rate"] or 0.0) - 0.85, 6
        ),
        "三专题可比常规覆盖距成熟目标(95%)": round(
            (p2_comparable_metrics["常规"]["rate"] or 0.0) - 0.95, 6
        ),
    }
    result = {
        "全高三全量基线": full_metrics,
        "全高三渐进召回并集": recalled_metrics,
        "P2可比三专题基线": p2_comparable_metrics,
        "P2可比配对变化": paired_delta,
        "距成熟目标差距": maturity_gap,
        "十四主题域分层": by_domain,
        "原三专题分项": by_p2_topic,
    }
    c.save(dst / "验证集统计.json", result)
    check_lock_p3(lock)
    return result


def show_paired(item):
    if not item["groups"]:
        return "无配对样本，证据不足"
    lo, hi = item["ci"]
    note = "，证据不足" if item["groups"] < 30 else ""
    return (
        f"P2 {item['p2_rate']:.1%} → P3 {item['p3_rate']:.1%}，"
        f"Δ {item['delta']:+.1%} [{lo:+.1%}, {hi:+.1%}]（{item['groups']}簇{note}）"
    )


def report_p3(dst, stats, dev, validation, groups):
    counts = stats["counts"]
    inc = stats["incremental"]
    discovery_missing = 1 - counts["有卡"] / inc["total_discovery_questions"]
    cov = stats["three_layer_coverage"]
    gaps = stats["gaps_summary"]
    full_v = validation["全高三全量基线"]
    rec_v = validation["全高三渐进召回并集"]
    comp_v = validation["P2可比三专题基线"]
    lines = [
        "# 上海高三数学全模块知识体系扩展与跨章迁移报告（阶段 P3）",
        "",
        "面向完成必修与选择性必修全部课程的上海高三综合复习场景。全程只读消费 P0 封存快照并增量校验复用 P1+P2 已核验事实，零正式库连接、零外部模型付费调用、零封存测试集触碰。",
        "",
        f"发现集 20,001 题（17,670 簇），全课程四级渐进召回并集 **{counts['候选']:,} 题**（其中结构化解答卡 {counts['候选'] - counts['无结构化解答待补']:,} 题，**{counts['无结构化解答待补']:,} 题待补**，完整保留在总分母中）。",
        "",
        "## 一、增量幂等重放与三层覆盖分离",
        "",
        f"- **原始证据复用与派生重算分离**：对 P2 已核验的 20,001 条发现集事实逐题比对原始输入摘要与步骤依赖签名，原始证据校验复用 **{inc['raw_provenance_reused_questions']:,} 题**（其中整题事实零变化直接重放 **{inc['direct_fact_reused_questions']:,} 题**，因新增全课程原子操作或条件转化触发派生重算 **{inc['derived_recomputed_questions']:,} 题**，原始证据变动重抽 {inc['raw_changed_reextracted_questions']} 题），外部模型与向量调用 0 次，新增计费 0 元。",
        f"- **目录覆盖（第一层）**：发现集命中主题域 **{cov['catalog_coverage']['domains_hit']}/{cov['catalog_coverage']['domains_total']}**、沪教版教材册次 **{cov['catalog_coverage']['volumes_hit']}/{cov['catalog_coverage']['volumes_total']}**、章 **{cov['catalog_coverage']['chapters_hit']}/{cov['catalog_coverage']['chapters_total']}**、节 **{cov['catalog_coverage']['sections_hit']}/{cov['catalog_coverage']['sections_total']}**、知识条目 **{cov['catalog_coverage']['knowledge_entries_hit']}/{cov['catalog_coverage']['knowledge_entries_total']}**。",
        f"- **真实步骤证据覆盖（第二层）**：原子操作扩充至 **{stats['operations']} 项**，条件转化扩充至 **{cov['evidence_coverage']['transforms_total']} 项**（原三专题 {cov['evidence_coverage']['p2_transforms']} 项 + 新增板块 {cov['evidence_coverage']['p3_new_transforms']} 项），覆盖全部 **{cov['evidence_coverage']['domains_with_step_evidence']}/14** 个主题域，在发现集 **{cov['evidence_coverage']['questions_with_transform_evidence']:,} 题（{cov['evidence_coverage']['clusters_with_transform_evidence']:,} 簇）** 中定位到可回溯步骤证据。",
        f"- **已复核可复用题族覆盖（第三层）**：通过至少 3 种结构实例、2 个独立来源卷组与近似反例准入的可复用题族由 4 个增至 **{cov['reusable_family_coverage']['reusable_families']} 个**（另保留观察级题族 {cov['reusable_family_coverage']['observation_families']} 个，备课教学路径增至 **{len(LESSONS_P3)} 组**）。",
        "",
        "### 发现集未覆盖独立簇主缺口台账",
        "",
        f"发现集共 {gaps['total_discovery_clusters']:,} 个独立同源簇：已有步骤转化证据覆盖 **{gaps['covered_clusters']:,} 簇**，未覆盖 **{gaps['uncovered_clusters_count']:,} 簇**（逐簇主次缺口已落盘供 P4 自主选任务调度）。",
        "",
        "|主缺口类别|未覆盖独立簇数|",
        "|---|---:|",
    ]
    for reason, cnt in sorted(
        gaps["primary_gap_summary"].items(), key=lambda kv: -kv[1]
    ):
        lines.append(f"|{reason}|{cnt}|")
    lines += [
        "",
        "## 二、全课程条件转化与跨章迁移字典",
        "",
        "|方法与课本定位|阶段|题 / 簇 / 卷|准入状态|代表题|",
        "|---|---|---:|---|---|",
    ]
    for key, m in sorted(stats["methods"].items(), key=lambda kv: -kv[1]["questions"]):
        _, _, book, *_ = e.RULES[key]
        ref = m["sample"]
        number = groups[ref["question_id"]]["number"]
        stage = "P2三专题" if m["p2_pilot"] else "P3扩面"
        lines.append(
            f"|{key} · {book}|{stage}|{m['questions']} / {m['clusters']} / {m['papers']}|{m['status']}|#{number} {ref['part_id']} {ref['step_id']}|"
        )
    lines += [
        "",
        "## 三、新增板块可复用题族数学验算与备课题序",
    ]
    for k in (
        "导数单调极值",
        "三角恒等辅助角",
        "等差等比通项求和",
        "复数共轭模运算",
        "集合充要条件",
    ):
        lines += ["", f"**{k}**　{PROOFS_P3[k]}"]
        seq, jobs = LESSONS_P3[k]
        for stage, (num, step), job in zip(
            ("基础", "撤提示", "迁移", "边界"), seq, jobs, strict=True
        ):
            lines.append(f"- {stage} · #{num} 第 {step} 步　{job}")
    lines += [
        "",
        "## 四、验证集全分母评测、14 主题域分层与相对 P2 配对比较",
        "",
        "验证集 **5,677 题（5,049 簇）** 在 P3 字典、题族与难度政策哈希写入 `归纳冻结.json` 后单向只读评测。全量基线保留未召回题、无卡题与无输出题在分母内；所有指标均为结构化证据代理指标，不替代专家人工金标准。",
        "",
        "|评测口径|题数 / 簇数 / 无卡数|常规小问覆盖|全体小问覆盖|首推前提精度|未推荐率|反例识别|",
        "|---|---:|---|---|---|---|---|",
        f"|全高三全量基线|{full_v['questions']} / {full_v['clusters']} / {full_v['missing']}|{show_rate(full_v['常规'])}|{show_rate(full_v['全体'])}|{show_rate(full_v['首推'])}|{show_rate(full_v['未推荐'])}|{show_rate(full_v['反例'])}|",
        f"|全高三渐进召回并集|{rec_v['questions']} / {rec_v['clusters']} / {rec_v['missing']}|{show_rate(rec_v['常规'])}|{show_rate(rec_v['全体'])}|{show_rate(rec_v['首推'])}|{show_rate(rec_v['未推荐'])}|{show_rate(rec_v['反例'])}|",
        f"|P2可比三专题基线|{comp_v['questions']} / {comp_v['clusters']} / {comp_v['missing']}|{show_rate(comp_v['常规'])}|{show_rate(comp_v['全体'])}|{show_rate(comp_v['首推'])}|{show_rate(comp_v['未推荐'])}|{show_rate(comp_v['反例'])}|",
        "",
        "### 相对 P2 可比三专题基线（707 题 / 655 簇）簇配对变化",
        "",
        "|配对指标|P2 → P3 簇等权变化与 95% 配对区间|",
        "|---|---|",
    ]
    for k, val in validation["P2可比配对变化"].items():
        lines.append(f"|{k}|{show_paired(val)}|")
    lines += [
        "",
        "### 14 个高中数学主题域验证集分层表现",
        "",
        "|主题域|题 / 簇|常规小问覆盖|首推前提精度|未推荐率|",
        "|---|---:|---|---|---|",
    ]
    for rid, item in validation["十四主题域分层"].items():
        vm = item["metrics"]
        lines.append(
            f"|{item['name']}（`{rid}`）|{vm['questions']} / {vm['clusters']}|{show_rate(vm['常规'])}|{show_rate(vm['首推'])}|{show_rate(vm['未推荐'])}|"
        )
    lines += [
        "",
        "### 全高三验证集离线难度沙盒四档分布与历史对照（簇等权折算）",
        "",
        *matrix_table(full_v["簇等权矩阵"]),
        "",
        "## 五、距成熟目标差距与进入 P4 任务重点",
        "",
        f"- 全高三全量基线常规小问代理覆盖率为 {full_v['常规']['rate']:.1%}（距 95% 成熟目标差 {validation['距成熟目标差距']['全高三常规覆盖距成熟目标(95%)']:+.1%}），首推前提代理精度为 {full_v['首推']['rate']:.1%}（距 95% 目标差 {validation['距成熟目标差距']['全高三首推精度距成熟目标(95%)']:+.1%}），反例代理识别率为 {full_v['反例']['rate']:.1%}（距 95% 目标差 {validation['距成熟目标差距']['全高三反例识别距成熟目标(95%)']:+.1%}）。",
        "- 开发回归 10 项设计案例断言、283 组 D2 同题组及 523 组历史归并分歧组 100% 保持确定性通过（确定性回归断言零退化；受 P3 扩充算子与权重影响，开发回归池有 91 题三维评价发生预期重算，其中 65 题档位更新）。",
        f"- 发现集约 {discovery_missing:.1%}、验证集约 {full_v['missing'] / full_v['questions']:.1%} 的主记录尚缺结构化解答卡。含图立体几何、解析几何综合题与新定义压轴题的隐含关系需在 P4 通过受控自主循环按缺口优先级立项迭代，并对任何出现确定反例的候选规律执行反向依赖停用回滚。",
    ]
    (dst / TITLE_P3).write_text("\n".join(lines) + "\n")


def replay_p3(dst):
    p2_dir = verify_p2_history()
    groups = roster()
    dst.mkdir(mode=0o700)
    stats = inventory_p3(dst, load("发现", groups), p2_dir)
    lock = freeze_p3(dst)
    dev = regression(dst, groups)
    validation = validate_p3(lock, groups, p2_dir)
    report_p3(dst, stats, dev, validation, groups)
    verify_p2_history()
    check_lock_p3(lock)


def twice_p3():
    verify_p2_history()
    DEST_P3.mkdir(exist_ok=True, mode=0o700)
    if DEST_P3.is_symlink():
        raise ValueError("拒绝链接目录")
    runs = []
    for seed in ("1", "2"):
        dst = DEST_P3 / ("重放" + seed)
        subprocess.run(
            [
                sys.executable,
                "-B",
                "-m",
                "app.services.knowledge_research.discovery",
                "p3_child",
            ],
            env={**os.environ, "PYTHONHASHSEED": seed},
            cwd=c.ROOT / "backend",
            check=True,
        )
        runs.append({p.name: c.sha(p) for p in sorted(dst.iterdir())})
    verify_p2_history()
    if not runs[0] or runs[0] != runs[1]:
        raise ValueError("P3 重放不一致")
    c.save(
        DEST_P3 / "重放一致性.json",
        dict(
            identical=True,
            seeds=[1, 2],
            files=len(runs[0]),
            runs=runs,
            seal=c.sha(BASE / "seal.json"),
            p2_manifest=P2_MANIFEST,
            code=fingerprints(),
        ),
    )
    with (DEST_P3 / TITLE_P3).open("xb") as f:
        f.write((DEST_P3 / "重放1" / TITLE_P3).read_bytes())


if __name__ == "__main__":
    os.umask(0o077)
    if sys.argv[1:] == ["child"] and os.environ.get("PYTHONHASHSEED") in ("1", "2"):
        replay(DEST / ("重放" + os.environ["PYTHONHASHSEED"]))
    elif sys.argv[1:] == ["p3_child"] and os.environ.get("PYTHONHASHSEED") in (
        "1",
        "2",
    ):
        replay_p3(DEST_P3 / ("重放" + os.environ["PYTHONHASHSEED"]))
    elif sys.argv[1:] == ["p3"]:
        twice_p3()
    elif not sys.argv[1:]:
        twice()
    else:
        raise SystemExit("无效的重放参数")
