"""v2 定向扩样。冻结逐问筛查后的候选框，避免用关键词判定教学语义。

题库号.小问，无后缀为整题。题干、答解和历史模型标签均不进入候选框。
选入依据仅用于抽样核查。细分可兼项，不充当教师答案。
"""

import json
import random

from .sample import FIELDS, MANIFEST, SEED, candidates, rows, s7_dir, sources

V2 = MANIFEST.with_name("monotonicity_v2.csv")
V2_FIELDS = (*FIELDS, "分区", "抽样细分", "选入依据")
# 分层、判据、经核对的候选。优先保留稀有项和有图材料。
FRAME = (
    ("M06", "跨段比较两输入的符号或平台边界", "3628 9431 15121 25107"),
    ("M06", "分段控制值域并比较相邻区间的乘积界", "23970"),
    ("M06、M14", "缺口两侧分别递减，异侧另按符号比较", "19081.2"),
    ("M08", "由变向点锁定相邻单调段的共同端点", "16675 19920.1"),
    ("M08", "由两端变号确定最长单调段，再反求长度取等参数", "12161.3"),
    ("M08", "真数定义域与单调性共同限制左端不可延伸", "15464"),
    ("M08", "以变号或常值段证区间长度最大且可达", "5047.2 26248"),
    (
        "M09",
        "反求使导数在某非退化子区间有指定符号的参数",
        "8479 16320 24420.2 28589.2 29080 18876",
    ),
    ("M09", "须存在严格递增且覆盖指定值域的区间", "11006.3"),
    ("M10", "任意起点的平移区间都要有一支单调", "4806 6742"),
    ("M10", "整数全称量词同时改变函数和区间左端", "5668"),
    (
        "M11、M12、M13",
        "差商要求全域同向，须同时核查两支和接缝",
        "11917 18735 9413 19075 21507",
    ),
    (
        "M11、M12、M13",
        "各支单调并比较单侧界与实取端点，允许跳跃",
        "12560.1 17893 14773 19029 19851 23154 23452 28166 8546 19510 22621 28766 12449 9460",
    ),
    ("M11、M12、M13", "由奇性补全两支，核查斜率与原点两侧次序", "28266"),
    ("M11、M12、M13", "先用两支方向及跨界次序限参，再核零点", "4412"),
    ("M14", "缺口两侧分别单调，需检验跨缺口的全域次序", "1566 25339"),
    ("M14", "排除各支递增但跨未定义点不保序的选项", "5858 24853 12532"),
    ("M01", "任取两点作差或直接证明函数值次序", "3552.1 3913.3 62408.1 4816.1"),
    ("M02", "核对内层范围和外层单调方向", "490 62337.1 28691.2 4959.1"),
    ("M03", "以导数符号判断增减或划分单调区间", "1223.3 453.2 2293.3 3514.1 4942.2"),
    ("M04", "改写为同一函数值的比较并核定义域", "4688.1 3615.1 11987"),
    ("M05", "由偶性折回同一半轴再比较", "5085.2 3827.2 61363"),
    ("M07", "给定区间保持指定方向，无最大性要求", "1680.1 1643"),
    ("对照", "极值或最值条件，区别于求单调区间", "38.2 1112 2058 12572"),
    ("对照", "图示最优化，区分解题工具与主考目标", "1034.3 5214.3 4415.2"),
    ("对照", "交点或零点个数与单调分支的区别", "1178.2 1563 61836"),
    ("对照", "导数符号与图像不等式", "13148 12320 12486"),
    ("对照", "图像辨识、奇偶性或对称读图", "504 558 10279"),
    ("对照", "单点与左侧全体比较，区别于区间保序", "1218"),
    ("对照", "反函数存在性与单调性辨析", "1110"),
    ("对照", "固定区间上不等式恒成立", "1934"),
)


def expanded_sources(p0, s7, wanted):
    """沿用 S7 来源优先级，扩检逐卷核对过的历史真题、月考、专题等。"""
    found = sources(p0, s7)
    papers = {r["卷ID"]: r for r in rows(s7 / "考试与试卷清单.csv")}
    for x in rows(p0 / "题次与分组.csv"):
        uid = x["question_id"]
        if uid not in wanted:
            continue
        p = papers[x["paper_id"]]
        kind = p["库内卷类"]
        if kind == "高考真题":
            kind = "春考" if "春" in p["标题"] else "秋考"
        elif kind == "二轮复习":
            kind = "专题"
        elif kind in {"期中", "期末", "阶段检测", "开学考试"} or (
            kind == "模拟预测" and "四模" in p["标题"]
        ):
            kind = "校考"
        elif kind not in {"一模", "二模", "三模"}:
            continue
        year = int(p["分组年"] or p["库标年"])
        # 优先 S7 已核卷次。其余先取真题和模考，再取校考和专题。
        priority = (
            3 + ("春考", "秋考", "一模", "二模", "三模", "校考", "专题").index(kind),
            -year,
            x["paper_id"],
            x["source_order"],
        )
        if uid not in found or priority < found[uid][0]:
            found[uid] = (priority, kind, x)
    return found


def check_clusters(selected, facts, near):
    clusters = {x["同源簇"] for x in selected}
    if len(clusters) != len(selected) or "" in clusters:
        raise ValueError("同源簇重复或缺失")
    # 与 v1 一致，另排除 P0 未连边的已知改编对。
    if {"3745", "12119"} <= {x["题库号"] for x in selected}:
        raise ValueError("已知改编题重复")
    for pair in near:
        a, b = (facts[pair[key]]["cluster"] for key in ("a", "b"))
        if a != b and a in clusters and b in clusters:
            raise ValueError(f"跨簇近重复 {a} / {b}")


def repeat_sample(added):
    """每个细分先取一问，再分层补图题、真题及易混淆题。"""
    pool = sorted(added, key=lambda x: x["题目ID"])
    random.Random(SEED).shuffle(pool)
    for label in (f"M{i:02}" for i in range(1, 15)):
        x = next(
            x for x in pool if not x["复标"] and label in x["抽样细分"].split("、")
        )
        x["复标"] = 1
    for test in (
        lambda x: x["含图"],
        lambda x: x["卷类"] in ("春考", "秋考"),
        lambda x: x["易混淆"],
    ):
        group = [x for x in pool if not x["复标"] and test(x)]
        for x in group[:2]:
            x["复标"] = 1
    if sum(x["复标"] for x in pool) != 20:
        raise ValueError("新增复标配额不足")


def expand(root, catalog):
    p0 = root / "上海高三知识体系P0_20261218/重放1"
    original = list(rows(MANIFEST))
    frame = {}
    # 真题与稀有问法定向保留。常见给定区间题从已审一、二模各抽一题。
    rng = random.Random(SEED)
    mocks = (rng.choice(("3814", "14940")), rng.choice(("5770", "4653")))
    for labels, reason, numbers in (
        *FRAME,
        ("M07", "指定区间单调反求参数", " ".join(mocks)),
    ):
        for spec in numbers.split():
            number, _, part = spec.partition(".")
            if number in frame:
                raise ValueError(f"重复候选 #{number}")
            frame[number] = (part or "whole", labels, reason)
    facts = {x["id"]: x for x in rows(p0 / "题目与来源核验.csv")}
    added_ids = {uid for uid, f in facts.items() if f["number"] in frame}
    wanted = added_ids | {x["题目ID"] for x in original}
    source = expanded_sources(p0, s7_dir(root), added_ids)
    pool = {
        (x["题目ID"], x["小问"]): x
        for x in candidates(
            root, catalog, reviewed={uid: source[uid] for uid in wanted}
        )
    }
    selected = []
    for row in original:
        x = pool[row["题目ID"], row["小问"]]
        x["复标"] = int(row["复标"])
        if any(str(x[k]) != row[k] for k in FIELDS):
            raise ValueError(f"v1 元数据变化 #{row['题库号']}")
        x.update(
            分区=facts[x["题目ID"]]["dataset"], 抽样细分="", 选入依据="沿用 v1 冻结样本"
        )
        selected.append(x)
    added = []
    for uid in sorted(added_ids):
        fact = facts[uid]
        if fact["dataset"] not in {"发现", "验证"} and not (
            fact["dataset"] == "高疑待核"
            and json.loads(fact["isolation"]) == ["近重复"]
        ):
            raise ValueError(f"候选位于保护或隔离分区 {uid}")
        part, labels, reason = frame[fact["number"]]
        x = pool[uid, part]
        x.update(
            分区=fact["dataset"],
            抽样细分=labels,
            选入依据=reason,
            易混淆=int(labels == "对照"),
        )
        added.append(x)
    if len(added) != 90 or len(original) != 90:
        raise ValueError("清单数量不符")
    check_clusters(selected + added, facts, rows(p0 / "近重复待核.csv"))
    repeat_sample(added)
    return selected + added
