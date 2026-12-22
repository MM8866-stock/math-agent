"""冻结样本。运行 python -m app.services.knowledge_research.gold.build --help 查看入口。"""

import csv
import gzip
import json
import random
import re
from collections import defaultdict

from ..assessment_14m import recommend_14m
from ..catalog import DATA
from ..extraction import split_parts

MANIFEST = DATA / "monotonicity_v1.csv"
SEED = 20261222
MONO = re.compile("单调|增函数|减函数|递增|递减|增区间|减区间|增减性|严格增|严格减")
NEIGHBOR = re.compile(
    "极[值大小]|最[值大小少多](?!正周期)|恒成立|零点|实根|实数根|值域|证明.{0,10}不等式|不等式.{0,16}成立"
)
FUNCTION = re.compile(r"函数|导数|[fgh]\(|log|sin|cos|tan|零点|极值|值域|恒成立")
EXAMS = {
    "春考线索": "春考",
    "秋考线索": "秋考",
    "一模": "一模",
    "二模": "二模",
    "校考期中": "校考",
    "校考期末": "校考",
}
GROUPS = (("春考", "秋考"), ("一模", "二模"), ("校考",))
GRADES = ("简单", "中等", "较难", "极难")
FIELDS = (
    "题目ID",
    "题库号",
    "小问",
    "同源簇",
    "卷ID",
    "年份",
    "题位",
    "卷类",
    "含图",
    "AI未召回",
    "易混淆",
    "曾用于发现",
    "讲义同源",
    "复标",
)


def rows(path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        yield from csv.DictReader(f)


def s7_dir(root):
    return root / "上海高三S7_细分题型与考查频率_20261221" / "单调性试点"


def sources(p0, s7):
    papers = {
        p["卷ID"]: p for p in rows(s7 / "考试与试卷清单.csv") if p["研究卷类"] in EXAMS
    }
    found = {}
    for x in rows(p0 / "题次与分组.csv"):
        p = papers.get(x["paper_id"])
        if not p or x["dataset"] not in ("发现", "验证"):
            continue
        kind = EXAMS[p["研究卷类"]]
        priority = (
            next(i for i, g in enumerate(GROUPS) if kind in g),
            -int(p["分组年"]),
            p["卷ID"],
            x["source_order"],
        )
        q = x["question_id"]
        if q not in found or priority < found[q][0]:
            found[q] = (priority, kind, x)
    return found


def policies(root):
    result = {}
    for split in ("发现", "验证"):
        with (
            root
            / "上海高三知识体系P3_全模块_20261218"
            / "重放1"
            / f"{split}集场景评价.jsonl"
        ).open() as f:
            for line in f:
                item = json.loads(line)
                if item["context_id"] != "g12_review":
                    continue
                for part in item["parts"]:
                    if isinstance(part["independent"], dict):
                        result[item["question_id"], part["part_id"]] = part[
                            "independent"
                        ]["label"]
    return result


def difficulty(fact, part, policy):
    d = json.loads(fact["difficulty"])
    if (
        part == "whole"
        and fact["parts"] == "False"
        and d.get("source") == "model"
        and d["state"] == "一致"
        and fact["level"] in GRADES
    ):
        return fact["level"], "P0/库内模型"
    if policy in GRADES:
        return policy, "P3/独立解题"
    return None, None


def candidates(root, catalog, *, reviewed=None):
    """默认走 v1 召回。传入已核来源时重建指定题的所有小问与预测。"""
    base = root / "上海高三知识体系P0_20261218"
    p0 = base / "重放1"
    s7 = s7_dir(root)
    source = sources(p0, s7) if reviewed is None else reviewed
    exposed = {
        x["同源簇ID"]
        for x in rows(
            root
            / "上海高三全学科14模块_S3S4收官实证_20261220"
            / "全库讲义同源曝光隔离清单.csv"
        )
    }
    data = {x["id"]: x for x in rows(p0 / "题目与来源核验.csv") if x["id"] in source}
    policy = policies(root)
    pilot = {
        (x["题目UUID"], x["小问"]): x["主考或角色"] for x in rows(s7 / "小问判定.csv")
    }
    missed = {
        (x["题目UUID"], x["小问"])
        for x in rows(s7 / "未召回与缺证.csv")
        if x["状态"] == "未召回，未判负"
    }
    linked = {
        fid
        for t in rows(s7 / "题型与变式字典.csv")
        for fid in t["旧题族候选入口（仅供召回）"].split("、")
    }
    linked.update(f["family_id"] for f in catalog if "单调" in f["canonical_name"])
    hits = {
        x["原题号"].lstrip("#"): x["命中标准题族编号"].split("、")
        if x["命中标准题族编号"]
        else []
        for x in rows(
            root
            / "上海高三S5A_真题一二模缺卡补齐与复测_20261220"
            / "全库补卡与残缺路线修复逐题台账.csv"
        )
        if x["小问总数"] == "1"
    }
    with gzip.open(base / "冻结" / "questions.jsonl.gz") as f:
        for line in f:
            q = json.loads(line)
            uid = q["id"]
            if uid not in data:
                continue
            fact = data[uid]
            if fact["images_ok"] != "True" or not all(
                (q[k] or "").strip() for k in ("answer_text", "solution_text")
            ):
                continue
            rank, kind, x = source[uid]
            stem = q["stem_text"]
            related = "monoton" in fact["knowledge_ids"] or any(
                t[1] in {"required-1:5.2", "selective-2:5.3"}
                for t in json.loads(fact["links"])
            )
            for part in split_parts(stem, json.loads(fact["part_scopes"])):
                pid = part.part_id
                key = uid, pid
                role = pilot.get(key)
                missing = key in missed
                main = role in ("判定", "解不等式", "反求参数", "其他主考")
                ranked = recommend_14m(part.shared, part.condition, [], catalog)
                archived = hits.get(fact["number"]) if pid == "whole" else None
                family = bool(linked.intersection(ranked + (archived or [])))
                explicit = bool(MONO.search(part.condition))
                edge = bool(
                    NEIGHBOR.search(part.condition) and not main and not explicit
                )
                # 真题补充反函数、分段、保序等近邻对照，避免只按词面选正例。
                control = bool(
                    FUNCTION.search(stem)
                    or re.search("最小|最大|最少|最值", part.condition)
                )
                if not (
                    reviewed is not None
                    or role
                    or missing
                    or family
                    or related
                    or MONO.search(stem)
                    or (kind in GROUPS[0] and control)
                ):
                    continue
                grade, origin = difficulty(fact, pid, policy.get(key))
                yield dict(
                    zip(
                        FIELDS,
                        (
                            uid,
                            fact["number"],
                            pid,
                            x["cluster"],
                            x["paper_id"],
                            -rank[1],
                            x["source_order"],
                            kind,
                            int(fact["image"] == "True"),
                            int(missing),
                            int(edge),
                            int(x["dataset"] == "发现"),
                            int(x["cluster"] in exposed),
                            0,
                        ),
                        strict=True,
                    ),
                    question=q,
                    shared=part.shared,
                    body=part.condition,
                    focus=main or explicit,
                    prediction=dict(
                        families=ranked[:3],
                        s5a=archived,
                        s7=role or ("未召回" if missing else None),
                        difficulty=grade,
                        difficulty_source=origin,
                    ),
                )


def sample(pool, near=()):
    rng = random.Random(SEED)
    pool = sorted(pool, key=lambda x: (x["题目ID"], x["小问"]))
    rng.shuffle(pool)
    neighbors = defaultdict(set)
    clusters = {x["题目ID"]: x["同源簇"] for x in pool}
    for pair in near:
        for a, b in (("a", "b"), ("b", "a")):
            neighbors[clusters.get(pair[a])].add(clusters.get(pair[b]))
    # P0 分簇之外，人工核实的改编对（同一 mx+sin x 三问题，改写了第二问）。
    duplicates = {x["同源簇"] for x in pool if x["题库号"] in {"3745", "12119"}}
    for c in duplicates:
        neighbors[c].update(duplicates)
    selected = []
    used = set()

    def pick(kinds, n, test):
        eligible = [
            x
            for x in pool
            if x["卷类"] in kinds
            and test(x)
            and not (
                x["小问"] != "whole"
                and re.search(
                    "以下四个命题|下列命题|以下命题|下列说法",
                    x["question"]["stem_text"],
                )
            )
        ]
        eligible.sort(
            key=lambda x: (
                x["曾用于发现"] or x["讲义同源"],
                x["曾用于发现"],
                x["讲义同源"],
                not x["focus"],
                not bool(MONO.search(x["body"]) or "求解不等式" in x["body"]),
                not bool(
                    re.search(
                        "求 .{1,5} 的取值范围|解不等式|求解不等式|零点|极[大小值]|恒成立",
                        x["body"],
                    )
                ),
                not x["易混淆"],
                -x["年份"],
            )
        )
        for x in eligible:
            c = x["同源簇"]
            if c in used:
                continue
            selected.append(x)
            used.add(c)
            used.update(neighbors[c])
            n -= 1
            if not n:
                return
        raise ValueError(f"{kinds} 差 {n} 问")

    def function(x):
        return re.search(
            r"函数|(?<![a-z])[fg]\(|导数|零点|值域", x["question"]["stem_text"]
        )

    pick(
        GROUPS[0],
        20,
        lambda x: (
            function(x)
            or (
                x["易混淆"]
                and re.search(r"sin|cos|theta|层数", x["question"]["stem_text"])
            )
        ),
    )
    for kinds, n in ((GROUPS[1], 40), (GROUPS[2], 30)):
        pick(
            kinds,
            8,
            lambda x: (
                x["含图"]
                and (x["小问"] == "whole" or x["易混淆"] or "如图" in x["body"])
                and (function(x) or x["易混淆"])
            ),
        )
        pick(kinds, 8, lambda x: x["易混淆"] and function(x))
        pick(kinds, n - 16, lambda x: x["focus"] and function(x))
    if sum(x["AI未召回"] for x in selected) < 10:
        raise ValueError("未召回配额不足")
    # 复标覆盖各卷类、图题、边界和未召回。先在各层内随机，再独立洗牌。
    for kinds, n in zip(GROUPS, (7, 13, 10), strict=True):
        group = [x for x in selected if x["卷类"] in kinds]
        rng.shuffle(group)
        for label, quota in (
            ("含图", 2),
            ("AI未召回", 4 if kinds == GROUPS[0] else 0),
            ("易混淆", 3),
        ):
            for x in [y for y in group if y[label]][:quota]:
                x["复标"] = 1
        rest = n - sum(x["复标"] for x in group)
        for x in [y for y in group if not y["复标"]][:rest]:
            x["复标"] = 1
    if sum(x["复标"] for x in selected) != 30:
        raise ValueError("复标配额冲突")
    rng.shuffle(selected)
    return selected
