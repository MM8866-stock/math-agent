"""P4 离线研究。--loop-only 只做双种子预演。默认入口核对已有预演后单次终验。"""

from __future__ import annotations

from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime, timezone
import csv
import json
import math
import os
from pathlib import Path
import random
import re
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory

from . import corpus as c, discovery as d, extraction as e, difficulty_policy as policy
from . import schemas as s, evaluation as ev

DEST_P4 = c.REPORTS / "上海高三知识体系P4_终验闭环_20261218"
GLOBAL = c.REPORTS / "上海高三知识体系_常规封存单次解封全局账本.json"
LOCAL = "终验单次解封登记.json"
TITLE = "P4_上海高三知识体系受控循环与终验闭环报告.md"
P3 = d.DEST_P3 / "重放1"
P3_MANIFEST = "c2d1e7323b7d7b5f0134877717079e68ee02d42f524295e9b601c43257ca4789"
HISTORY = {"P0": d.P0_MANIFEST, "P2": d.P2_MANIFEST, "P3": P3_MANIFEST}
HOLD = "常规封存"
HOLD_CLUSTERS = 2524
ARCHIVE = "首次中断留存_v1"
RESUME = "终验受控恢复解封登记.json"
ARCHIVE_DIGEST = "01c0b7a42c73e6ab970339f2efb2b361a840311046b25388980aaee5150b3228"
ORIGINAL_LEDGER = "73f0a4590a6702b43b8acc02b76a426077240e68efaf7aaa585408b348169d2a"
LOCK = "终验冻结锁.json"
PROOF = "循环重放一致性.json"
SUMMARY = "常规封存终验汇总.json"
UNTESTED = "未验证（待付费预算授权保留项，按实施计划 §1.3 未发起外部付费模型调用，不以确定性重放替代）"
METRICS = ("常规", "全体", "首推", "未推荐", "反例")
TRACKS = (
    "冲突与缺前提",
    "未解释结构与缺卡",
    "隐含条件与变式",
    "跨章多解多问",
    "无标签含图低频",
)
WEIGHTS = (30, 25, 20, 15, 10)
CRITERIA = dict(
    version="P4.2",
    admission="同一问实作步骤、可核实前提、重复操作目标组合，至少三种结构、两个独立卷组和一个不同发现簇的真实边界反例",
    falsification="按本轮入选发现簇复查活跃规则，以七元步骤去重。新增只计本轮证伪初版的步骤及首次发现的额外失效边界，准入已知对照复核单列。未检验记 null。",
    exhaustion="候选队列清空即停止，未满足实测熔断条件时记 candidate_exhausted",
    metrics=METRICS,
    unit="各指标适用小问先簇内均值，再独立簇等权",
    cross="关联至少两个课程主题域，常规覆盖与首推均须至少30个适用簇",
    regular="沿用P3 assess_part 常规口径，未召回和缺卡保留",
    comparison="共同适用小问配对，首推限定共同推荐，反例限定共同对照",
    bootstrap=1000,
    seed=20261218,
    min_groups=30,
    alpha=0.05,
    targets=dict(常规=0.95, 首推=0.95, 反例=0.95, 严重分歧及未判上界=0.005),
    stop="同方向连续两轮均有实检簇与步骤、无新反例、常规增量小于0.01、跨章两项有效且均未提升",
    twins="P0显式可逆变量互换且提示及教学负担保持，同源或相同题面不作证明",
    work_units=100,
    max_rounds=6,
    per_family=10,
    tracks=WEIGHTS,
)


def read(path):
    if path.is_symlink() or not path.is_file():
        raise RuntimeError(f"缺失或链接文件 {path.name}")
    return json.loads(path.read_text())


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def p4_fingerprints():
    files = d.fingerprints()
    require(len(files) == 9 and "rounds.py" in files, "P4 源码集合异常")
    return files


def hashes(folder):
    require(folder.is_dir() and not folder.is_symlink(), "目录缺失或为链接")
    out = {}
    for file in sorted(folder.iterdir()):
        require(file.is_file() and not file.is_symlink(), "不能使用链接或子目录")
        out[file.name] = c.sha(file)
    return out


def verify_all_history():
    d.verify_p2_history()
    code = p4_fingerprints()
    seal = c.sha(d.BASE / "seal.json")
    require(len(c.verify_seal(d.BASE)) == 13, "P0 冻结输入不全")
    checks = (c.OUT / "SHA256SUMS").read_text().splitlines()
    require(len(checks) == 66, "P0 清单长度变化")
    for line in checks:
        expected, name = line.split("  ", 1)
        path = c.OUT / name
        require(
            not path.is_symlink()
            and path.resolve().is_relative_to(c.OUT.resolve())
            and c.sha(path) == expected,
            "P0 文件变化",
        )
    for folder, stage, size in (
        (c.OUT, "P0", 22),
        (d.DEST, "P2", 20),
        (d.DEST_P3, "P3", 23),
    ):
        path = folder / "重放一致性.json"
        doc = read(path)
        require(
            c.sha(path) == HISTORY[stage]
            and doc["identical"]
            and len(doc["runs"]) == 2,
            "历史清单变化 " + stage,
        )
        require(doc.get("seal_sha256", doc.get("seal")) == seal, "历史快照不一致")
        for idx, run in enumerate(doc["runs"], 1):
            expected = run["outputs"] if stage == "P0" else run
            require(
                len(expected) == size and hashes(folder / f"重放{idx}") == expected,
                "历史产物变化 " + stage,
            )
        if stage in ("P0", "P3"):
            require(
                len(doc["code"]) == (3 if stage == "P0" else 8)
                and all(code.get(k) == v for k, v in doc["code"].items()),
                "历史源码指纹变化 " + stage,
            )
        if stage == "P3":
            require(
                doc["p2_manifest"] == d.P2_MANIFEST
                and set(doc["code"]) == set(code) - {"rounds.py"},
                "P3 历史链异常",
            )
    return code


def roster(split):
    # 只读分区键，先在字节流上排除其他分区，避免解析其他题的元数据。
    with (d.P0 / "同源分组与切分.csv").open("rb") as stream:
        header = next(stream).decode("utf-8-sig").strip().split(",")
        lines = (
            line.decode() for line in stream if line.split(b",", 4)[3] == split.encode()
        )
        rows = list(csv.DictReader(lines, fieldnames=header))
    groups = {r["id"]: r for r in rows}
    require(len(rows) == len(groups) == d.COUNTS[split], "切分数量异常")
    return groups


def allocate(tasks, work_units=100):
    """每项消耗一单元。未用配额优先给未查样本，再给边界复查。"""
    quota = [work_units * w // 100 for w in WEIGHTS]
    for i in sorted(range(5), key=lambda i: -(work_units * WEIGHTS[i] % 100))[
        : work_units - sum(quota)
    ]:
        quota[i] += 1
    used = Counter()
    families = Counter()
    selected = []
    seen = set()

    def take(t):
        if t["id"] in seen or (
            not t.get("urgent") and families[t["family"]] >= work_units // 10
        ):
            return False
        seen.add(t["id"])
        if not t.get("urgent"):
            families[t["family"]] += 1
        selected.append(t)
        used[t["track"]] += 1
        return True

    ranked = sorted(
        tasks, key=lambda t: (not t.get("urgent"), -t.get("priority", 0), t["id"])
    )
    for t in ranked:
        if used[t["track"]] < quota[t["track"]]:
            take(t)
    for t in sorted(ranked, key=lambda t: (not t.get("unseen", True), t["track"] != 0)):
        if len(selected) >= work_units:
            break
        take(t)
    return dict(
        work_units=work_units,
        quota=quota,
        tracks=TRACKS,
        spent=[used[i] for i in range(5)],
        remaining=work_units - len(selected),
        family_units=dict(families),
        tasks=selected,
    )


def chain(key, version):
    nodes = [
        f"{key}/{kind}@v{version}"
        for kind in ("claim", "transform", "family", "teaching_path")
    ]
    return {node: nodes[i - 1 : i] if i else [] for i, node in enumerate(nodes)}


def cascade(graph, root):
    require(root in graph, "未知证伪节点")
    removed = {root}
    while True:
        dependents = {
            k for k, parents in graph.items() if removed.intersection(parents)
        }
        if dependents <= removed:
            return {k: v for k, v in graph.items() if k not in removed}, sorted(removed)
        removed.update(dependents)


class RuleStore:
    """快照只增不改。数据库触发器对切换读指针的迟到写入也检查墓碑。"""

    def __init__(self, db):
        self.db = db
        db.executescript("""
        CREATE TABLE IF NOT EXISTS versions(version TEXT PRIMARY KEY, graph TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS tombstones(node TEXT PRIMARY KEY);
        CREATE TABLE IF NOT EXISTS current(id INTEGER PRIMARY KEY CHECK(id=1), version TEXT NOT NULL);
        CREATE TRIGGER IF NOT EXISTS guard_update BEFORE UPDATE ON current BEGIN
          SELECT CASE WHEN NOT EXISTS (SELECT 1 FROM versions WHERE version=NEW.version)
            OR EXISTS (SELECT 1 FROM versions v,json_each(v.graph) j JOIN tombstones t ON t.node=j.key WHERE v.version=NEW.version)
            THEN RAISE(ABORT,'禁用墓碑或未知版本') END;
        END;
        CREATE TRIGGER IF NOT EXISTS guard_insert BEFORE INSERT ON current BEGIN
          SELECT CASE WHEN NOT EXISTS (SELECT 1 FROM versions WHERE version=NEW.version)
            OR EXISTS (SELECT 1 FROM versions v,json_each(v.graph) j JOIN tombstones t ON t.node=j.key WHERE v.version=NEW.version)
            THEN RAISE(ABORT,'禁用墓碑或未知版本') END;
        END;
        """)

    def state(self):
        version, graph = self.db.execute(
            "SELECT version,graph FROM current JOIN versions USING(version)"
        ).fetchone()
        return version, json.loads(graph)

    def switch(self, version, graph=None, disabled=(), *, expected=None):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if expected is not None:
                require(self.state()[0] == expected, "读版本已变化")
            self.db.executemany(
                "INSERT OR IGNORE INTO tombstones VALUES(?)", [(x,) for x in disabled]
            )
            if graph is not None:
                require(all(set(v) <= graph.keys() for v in graph.values()), "缺失依赖")
                self.db.execute(
                    "INSERT INTO versions VALUES(?,?)", (version, c.encode(graph))
                )
            self.db.execute(
                "INSERT INTO current VALUES(1,?) ON CONFLICT(id) DO UPDATE SET version=excluded.version",
                (version,),
            )


def drill(path):
    stable = chain("正确恒等式", 1)
    faulty = stable | chain("任意实数平方严格为正", 1)
    with closing(sqlite3.connect(path)) as db:
        store = RuleStore(db)
        store.switch("v_stable", stable)
        store.switch("v_faulty", faulty, expected="v_stable")
        kept, disabled = cascade(store.state()[1], "任意实数平方严格为正/claim@v1")
        require(0**2 == 0 and kept == stable, "故障隔离失败")
        store.switch("v_stable", disabled=disabled, expected="v_faulty")
    with closing(sqlite3.connect(path)) as db:
        store = RuleStore(db)
        for version, graph in (("v_faulty", None), ("late", faulty)):
            try:
                store.switch(version, graph)
            except sqlite3.IntegrityError as exc:
                if "禁用墓碑" not in str(exc):
                    raise
            else:
                raise RuntimeError("墓碑失效")
        require(store.state() == ("v_stable", stable), "回滚没有持久化")
    return dict(
        simulated=True,
        sequence=["v_stable", "v_faulty", "v_stable"],
        witness="x=0，平方为零",
        disabled=disabled,
        late_blocked=True,
        replay_blocked=True,
    )


def clopper_pearson_upper(k, n, alpha=0.05):
    """求解 P_p(X<=k)=alpha。以对数二项式质量和二分反演，避免尾部下溢。"""
    if (
        type(n) is not int
        or type(k) is not int
        or not 0 <= k <= n
        or not n
        or not 0 < alpha < 1
    ):
        raise ValueError("二项分布参数无效")
    if k == n:
        return 1.0
    if not k:
        return -math.expm1(math.log(alpha) / n)
    coeff = [
        math.lgamma(n + 1) - math.lgamma(i + 1) - math.lgamma(n - i + 1)
        for i in range(k + 1)
    ]
    lo, hi = 0.0, 1.0
    for _ in range(60):
        mid = (lo + hi) / 2
        if mid in (lo, hi):
            break
        a, b = math.log(mid), math.log1p(-mid)
        cdf = math.fsum(math.exp(x + i * a + (n - i) * b) for i, x in enumerate(coeff))
        if cdf > alpha:
            lo = mid
        else:
            hi = mid
    return hi


def stability(groups, repetitions):
    """每组含若干原题的重放序列。只比较同一原题，组内严重分歧优先。"""
    severe = missing = same = 0
    for records in groups.values():
        graded = [
            [policy.LABELS.index(x) for x in row if x is not None] for row in records
        ]
        if any(v and max(v) - min(v) >= 2 for v in graded):
            severe += 1
        elif not graded or any(len(v) != repetitions for v in graded):
            missing += 1
        elif all(len(set(v)) == 1 for v in graded):
            same += 1
    n = len(groups)
    return dict(
        groups=n,
        serious=severe,
        undetermined=missing,
        same_grade=same,
        same_rate=same / n if n else None,
        union=severe + missing,
        upper95=clopper_pearson_upper(severe + missing, n) if n else None,
        assumption="仅作独立同分布伯努利假设下的条件上界，不作三抽达标声明",
    )


def twins(edges, rows):
    passed = defaultdict(list)
    for edge in edges:
        a, b = edge["a"], edge["b"]
        if (
            edge["basis"] != "设计2.2变量互换等价"
            or a not in rows
            or b not in rows
            or a == b
        ):
            continue
        x, y = rows[a], rows[b]
        if {x["number"], y["number"]} != {22976, 22727}:
            continue
        require(x["cluster"] == y["cluster"], "孪生题跨簇")
        passed[x["cluster"]].append(x["label"] is not None and x["label"] == y["label"])
    n = len(passed)
    return dict(
        pairs=sum(map(len, passed.values())),
        groups=n,
        same=sum(map(all, passed.values())),
        rate=sum(map(all, passed.values())) / n if n else None,
        status="证据不足 / 统计待扩样" if n < 30 else "可统计",
        proof="只接受设计2.2实数域 xy=1 的变量对换，逆映射为自身，平方目标逐项对应，无追加提示，运算负担保持",
    )


# 题面入口、可复核的推导片段与边界均预先声明。允许的操作与目标组合由发现集学习。
SLOPE = "直线斜率"
VERTICAL = r"竖直(?:直)?线(?:为|是|方程为)?x=(-?\d+)(?=[，。；、：]|$)"
TEMPLATES = {
    SLOPE: dict(
        cue="直线|斜率|倾斜角",
        action=r"斜率(?:为|是|等于|[a-z]=|=)[+\-]?(?:\d|\\(?:d?frac|sqrt))|斜率存在|非竖直|斜截式",
        exclude="斜率不存在|竖直|纵轴|垂直于横轴",
        ops=["斜率计算", "设直线"],
        claim="非竖直直线可写为 y=kx+b，先检查横坐标差非零或确认有限斜率，再求截距",
        proof="Ax+By+C=0 且 B≠0 时，移项除以 B 得 k=−A/B；B=0 时另列 x=常数。",
        positive="直线 y=3x+1 的斜率为3",
        negative="竖直线 x=2，斜率不存在",
    ),
    "等可能组合计数": dict(
        cue="概率|随机|任取|抽取",
        action=r"(?=.*等可能)(?=.*\\binom)",
        exclude="非等可能|不等可能|并非等可能|不是等可能|有放回|放回后|放回再|有序抽|有序对|放回抽取后",
        ops=["二项式通项"],
        claim="等可能无序抽取中，用组合数求样本空间大小，再计有利组合",
        proof="有限等可能样本每个质量为 1/N，事件概率为有利样本数除以 N。有序抽取须先核对纤维等势。",
        positive=r"等可能的无序组合共有 $\binom53=10$ 种",
        negative=r"非等可能的 $\binom53$ 种抽取",
    ),
    "正态分布对称": dict(
        cue="正态分布",
        action=r"(?=.*(?:正态|均值|密度))(?=.*对称)(?=.*(?:P\(|概率|Φ|\\Phi))",
        exclude="不对称|偏态|非正态|并非正态",
        ops=["对称反射"],
        claim="正态变量关于均值的等距两端尾概率相同",
        proof="密度在 μ+t 与 μ−t 相同，作变量代换即可，连续分布单点质量为零。",
        positive="正态分布关于均值对称，故 P(X<1)=P(X>3)",
        negative="偏态密度不对称，尾概率不同",
    ),
    "向量坐标内积": dict(
        cue=r"向量|数量积|\\vec|overrightarrow",
        action=r"(?=.*(?:数量积|点积|\\cdot|·))(?=.*=)",
        exclude="斜基|非正交|非标准内积|不是正交基|不正交|非单位正交|不能直接|投影分解|坐标系不正交",
        ops=["数量积展开"],
        claim="直角坐标系中向量内积转为对应分量乘积求和",
        proof="在标准正交基下展开双线性式，异基项为零，同基项系数为一。斜基须用 Gram 矩阵。",
        positive=r"建系得点积 $(1,2)\cdot(3,4)=3+8=11$",
        negative="斜基下数量积不能直接按坐标计算 a·b=2+3",
    ),
    "二次根系关系": dict(
        cue="两根|根|方程|交点|交于",
        action=r"(?=.*(?:韦达|根与系数))(?=.*(?:两根之和|[xyzt]_?1\+[xyzt]_?2|根和))(?=.*=)",
        exclude="退化为一次|二次项系数为零|不能用韦达|无实根",
        ops=["韦达取和"],
        claim="二次方程两根之和等于一次项系数与二次项系数之比的相反数",
        proof="a≠0 时比较 a(x−r₁)(x−r₂) 的一次项；实交点问题另验判别式和原约束。",
        positive="由韦达得两根之和 x_1+x_2=3",
        negative="退化为一次，不能用韦达写两根之和=3",
    ),
    "最值等号可达": dict(
        cue="最小|最大|最值|范围",
        action=r"(?=.*(?:取等|等号))(?=.*(?:可取|满足题|符合题|可以取到|可达|可以达到|能够取到|取到等号))(?=.*=)",
        exclude="不可达|不能|不满足|不可能|无法|不成立|取不到|不符合|不可取|不能取到",
        ops=["取等条件"],
        claim="证明全局界后，将取等点代回原约束核实可达，才能把界写成最值",
        proof="若所有可行点都满足 f≥m 且可行点 x₀ 满足 f(x₀)=m，则最小值为 m。上界同理。",
        positive="等号在 x=1 可取",
        negative="等号在 x=1 不可达",
    ),
}


for _key, _spec in TEMPLATES.items():
    _spec["key"] = _key

VECTOR = "向量坐标内积"
COUNTING = "等可能组合计数"
VIETA = "二次根系关系"
NORMAL = "正态分布对称"
ATTAIN = "最值等号可达"
COORD = r"\([^(),，]{1,16}(?:[,，][^(),，]{1,16}){1,2}\)"


# 只接受可局部核实的结构。每个选择器都作用于单个解答步骤。
def action_matches(spec, action):
    text = e.compact(action).replace("−", "-").replace(r"\,", "")
    if re.search(spec["exclude"], text) or not re.search(spec["action"], text):
        return False
    key = spec["key"]
    if key == VECTOR:
        tuples = re.findall(COORD, text)
        pair = re.search(COORD + r"(?:\\cdot|·)" + COORD + r"=[^，。；=]+", text)
        if pair:
            left, right = re.findall(COORD, pair[0])[:2]
            return len(re.split("[,，]", left)) == len(re.split("[,，]", right))
        # 显式建系后的向量等式，或逐分量乘积相加。裸点积、投影及范围复核均不足。
        transformed = re.search(
            r"\\overrightarrow[A-Za-z_0-9]+\\cdot\\overrightarrow[A-Za-z_0-9]+=[^，。；=]+",
            text,
        )
        coordinate_sum = re.search(
            r"=[^，。；=]{0,22}\\cdot[-()0-9]+[+-][^，。；=]{0,22}\\cdot[-()0-9]+", text
        )
        return bool(
            (transformed and len(tuples) >= 2 and re.search("直角坐标系|建系", text))
            or (
                coordinate_sum
                and re.search(
                    "坐标公式|坐标数量积|按坐标|同一坐标分量|对应坐标|端点坐标", text
                )
            )
        )
    if key == SLOPE:
        # 限定同一步已化为显式斜截式，且其 x 系数与所报斜率一致。
        coeff = r"(?:[0-9]+(?:/[1-9][0-9]*)?|\\sqrt[1-9][0-9]*|\\(?:d?frac)[0-9][1-9]|1/\\sqrt[1-9])"
        equation = re.search(r"y=([+-]?" + coeff + r"?)x(?=[+\-，。；、]|$)", text)
        slope = re.search(
            r"斜率(?:为|是|等于|[a-z]=|=)([+-]?" + coeff + r")(?=[，。；、<>]|$)", text
        )
        if not equation or not slope:
            return False
        k = equation[1]
        return (k + "1" if k in ("", "-", "+") else k).lstrip("+") == slope[1].lstrip(
            "+"
        )
    if key == COUNTING:
        choice = re.search(
            r"\\binom(?:\{(\d+)\}|(\d))(?:\{(\d+)\}|(\d))\s*=\s*(\d+)(?![\d./])",
            re.sub(r"[\s$]", "", action),
        )
        if (
            not choice
            or re.search("按等可能.*理解|假定等可能|假设等可能", text)
            or not re.search(
                "无序|组合|子集|不计顺序|不计先后|没有次序|不放回|无放回|任选|任取|人组",
                text,
            )
        ):
            return False
        n, k = int(choice[1] or choice[2]), int(choice[3] or choice[4])
        return 0 < k <= n <= 10000 and math.comb(n, k) == int(choice[5])
    if key == VIETA:
        return bool(
            re.search(r"([xz])_?1\+\1_?2=[+-]?\d+(?:/\d+)?(?=[,，。；、=]|$)", text)
        )
    if key == NORMAL:
        return bool(re.search(r"对称.*P\(.+?\)=P\(", text))
    return key == ATTAIN and bool(
        re.search("等号|取等", text) and re.search("[a-z]=[^，。；]+", text)
    )


def applicable(key, text, action):
    spec = TEMPLATES[key]
    if (
        not re.search(spec["cue"], text)
        or re.search(spec["exclude"], text)
        or not action_matches(spec, action)
    ):
        return False
    if key == COUNTING:
        return bool(
            re.search("任取|任选|随机|任意取|等可能", text)
            and not re.search("非均匀|不均匀|权重|依次放回|概率不同|依次有序", text)
        )
    if key == VECTOR:
        return bool(
            re.search(r"数量积|点积|\\cdot|向量|\\vec|overrightarrow", text)
            and not re.search("非正交|斜坐标|斜基", text)
        )
    if key == VIETA:
        # 只支持数值首项及一次项。精确检验同一未知量的两根和，不推断含参首项非零。
        m = re.search(
            r"(?:^|方程|[，。:：])([1-9]\d*)?([xz])\^2([+-])(\d*)\2[+-][0-9a-z]+?=0",
            text,
        )
        if not m:
            return False
        v = re.search(
            m[2] + r"_?1\+" + m[2] + r"_?2=([+-]?\d+)(?:/(\d+))?(?=[,，。；、=]|$)",
            e.compact(action).replace("−", "-"),
        )
        return bool(
            v
            and int(v[2] or 1) > 0
            and int(v[1]) * int(m[1] or 1)
            == (-1 if m[3] == "+" else 1) * int(m[4] or 1) * int(v[2] or 1)
        )
    # 现阶段不自动证明任意等号点满足全部原始约束。
    return key != ATTAIN


def boundary(key, step):
    text = e.compact(step.action)
    if key == SLOPE:
        return vertical_witness(step)
    reason = None
    if (
        key == COUNTING
        and re.search("有放回|放回后再抽", text)
        and re.search("有序对|有序记录", text)
    ):
        reason = "有放回的有序记录允许重复，不能把样本空间直接当作不放回无序组合。"
    elif key == VECTOR and "斜基坐标" in text and len(re.findall(COORD, text)) >= 2:
        reason = "斜基的两个基向量坐标为 (1,0)、(0,1)，逐项相乘求和得零，而基向量不正交。须保留内积矩阵的交叉项。"
    elif (
        key == VIETA
        and re.search("退化为一次式|退化为一次方程", text)
        and "唯一根" in text
    ):
        reason = "二次项消失后只有一次方程，不能除以原二次项系数。"
    elif key == ATTAIN and re.search("等号不能同时|等号要求.{1,42}不能同时成立", text):
        reason = "两处取等条件互斥，不能把逐项下界直接当成可达最值。"
    elif (
        key == NORMAL and re.search("不服从正态|非正态分布", text) and "不对称" in text
    ):
        reason = "分布不关于均值对称，不能对换两侧尾概率。"
    if reason:
        return dict(ref=step.ref.model_dump(), reason=reason)
    return None


def vertical_witness(step):
    """绑定具体的 x=c 调用代数判据，不能仅以出现‘斜率’判反例。"""
    match = re.search(VERTICAL, e.compact(step.action))
    if not match or "斜率特判" not in step.operations:
        return None
    x = int(match[1])
    return dict(
        ref=step.ref.model_dump(),
        equation=f"x={x}",
        points=[[x, 0], [x, 1]],
        dx=0,
        dy=1,
        reason="同一横坐标对应两个纵坐标，任何有限 k,b 都无法同时满足 y=kx+b",
    )


def signals(fact, part):
    text = e.compact(part.shared + part.condition)
    cues = [k for k, spec in TEMPLATES.items() if re.search(spec["cue"], text)]
    hits = {}
    for route in fact.routes:
        if (
            route.part_id != part.part_id
            or route.complete.value != "yes"
            or route.answer_verified.value == "no"
        ):
            continue
        if any(
            check.legal.value == "no" for step in route.steps for check in step.checks
        ):
            continue
        for step in route.steps:
            if step.ref.part_id != part.part_id or step.provenance in (
                "given",
                "copied",
                "restatement",
            ):
                continue
            for k in cues:
                spec = TEMPLATES[k]
                if (
                    hits.get(k, {}).get("premise_verified")
                    or not action_matches(spec, step.action)
                    or boundary(k, step)
                ):
                    continue
                op = next((op for op in spec["ops"] if op in step.operations), None)
                if op:
                    pattern = c.encode([op, sorted(part.targets)])
                    shape = c.digest(
                        [
                            re.sub(r"[a-zA-Z]+|\d+", "_", ev.skeleton(text)),
                            [list(x.operations) for x in route.steps],
                        ]
                    )
                    hits[k] = dict(
                        ref=step.ref.model_dump(),
                        pattern=pattern,
                        structure=shape,
                        premise_verified=applicable(k, text, step.action),
                    )
    return cues, hits


def p3_policy():
    return (
        {x["key"] for x in read(P3 / "条件转化.json")},
        {x["key"] for x in read(P3 / "题族.json") if x["status"] == "reusable"},
    )


PROMPTS = {
    SLOPE: "求.*斜率|倾斜角|斜率为",
    "向量坐标内积": r"(?=.*(?:数量积|点积|\\cdot))(?=.*(?:坐标|[（(][^()（）,，]{1,10}[,，]))",
    "最值等号可达": "等号|取等",
    "二次根系关系": "一元二次|两根之和|根与系数",
    "等可能组合计数": "(?=.*(?:任取|随机抽取|任意抽取))(?=.*概率)",
    "正态分布对称": "正态分布",
}


def profile(q, fact, selected, base):
    parts = []
    for p in fact.parts:
        ref = d.assess_part(
            q, p, fact, *(base if selected else (set(), set())), full_controls=True
        )
        cues, hits = signals(fact, p)
        text = e.compact(p.shared + p.condition)
        prompts = [
            k
            for k in cues
            if re.search(PROMPTS[k], text)
            and not re.search(TEMPLATES[k]["exclude"], text)
        ]
        parts.append(
            dict(
                prompts=prompts,
                regular=ref["regular"],
                first=ref["first"],
                precision=ref["precision"],
                covered=ref["covered"],
                controls=[k in ref["rejected"] for k in ref["controls"]],
                cues=cues,
                hits=hits if q["trace"] else {},
            )
        )
    return parts


def discovery_index():
    groups = roster("发现")
    switches = {r["id"]: r for r in d.table("发现集题单")}
    require(set(groups) == set(switches), "发现集白名单变化")
    ledger = read(P3 / "未覆盖簇与缺口台账.json")
    gaps = {r["cluster"]: r for r in ledger["clusters"]}
    expected = {
        "无结构化解答待补": 7015,
        "已有解答步骤但缺转化规则命中": 3795,
        "步骤问别或跨路线未定": 269,
        "含图几何或图示条件待验": 616,
    }
    require(
        all(ledger["primary_gap_summary"][k] == v for k, v in expected.items()),
        "P3 缺口基线变化",
    )
    base = p3_policy()
    records = []
    supports = defaultdict(dict)
    risks = defaultdict(list)
    blocked = 0
    pool = []
    paper_ids = {pid for r in groups.values() for pid in json.loads(r["papers"])}
    papers = {p["id"]: p for p in d.table("来源卷") if p["id"] in paper_ids}
    meta = {r["id"]: r for r in d.table("题目与来源核验", set(groups))}
    seen = set()
    with (
        (P3 / "发现集事实.jsonl").open() as fs,
        (P3 / "发现集四级召回.jsonl").open() as rs,
    ):
        for raw, line in zip(fs, rs, strict=True):
            r = json.loads(line)
            i = r["id"]
            require(i in groups and i not in seen, "非发现集记录或重复")
            seen.add(i)
            fact = s.QuestionFact.model_validate_json(raw)
            g = groups[i]
            cid = g["cluster"]
            require(
                cid == r["cluster"]
                and fact.question_id == i
                and fact.question_input_hash == switches[i]["question_input_hash"],
                "证据来源不一致",
            )
            if r["blocked"]:
                blocked += 1
                require(
                    not fact.assessment
                    and not r["tags"]
                    and all(
                        switches[i][k] == "False"
                        for k in ("knowledge_reference", "difficulty_reference")
                    ),
                    "旧双评估泄漏",
                )
            m = meta[i]
            q = dict(
                trace=m["eligible_source"] == "True",
                image=m["image"] == "True",
                review=m["k_review"],
            )
            parts = profile(q, fact, bool(r["first"]), base)
            scan_steps = []
            if q["trace"]:
                by_part = {
                    p.part_id: e.compact(p.shared + p.condition) for p in fact.parts
                }
                for st in fact.card:
                    if st.ref.part_id not in by_part or st.provenance in (
                        "given",
                        "copied",
                        "restatement",
                    ):
                        continue
                    require(
                        st.ref.question_id == i
                        and st.ref.question_input_hash == fact.question_input_hash
                        and st.ref.source_kind == "processing_run",
                        "步骤命名空间不符",
                    )
                    scan_steps.append((by_part[st.ref.part_id], st))
                    for key in TEMPLATES:
                        neg = boundary(key, st)
                        if neg:
                            risks[key].append(
                                dict(**neg, number=r["number"], cluster=cid)
                            )
            records.append(
                dict(
                    cluster=cid,
                    roots=r["roots"],
                    parts=parts,
                    card=bool(fact.card),
                    scan_steps=scan_steps,
                    number=r["number"],
                )
            )
            gap = gaps.get(cid, {}).get("primary_gap")
            sources = json.loads(g["papers"])
            groups_of_origin = sorted(
                {
                    papers[x]["content_hash"] or papers[x]["source_external_id"] or x
                    for x in sources
                }
            )
            exam = sorted({papers[x]["exam_type"] or "未标" for x in sources})
            if gap == "已有解答步骤但缺转化规则命中":
                for part in parts:
                    for key, hit in part["hits"].items():
                        if cid not in supports[key] or (
                            hit["premise_verified"]
                            and not supports[key][cid]["premise_verified"]
                        ):
                            supports[key][cid] = dict(
                                **hit,
                                number=r["number"],
                                cluster=cid,
                                source_groups=groups_of_origin,
                            )
            family = (
                next((key for part in parts for key in part["cues"]), None)
                or (r["roots"] or ["未标"])[0]
            )
            task = dict(
                cluster=cid, number=r["number"], family=family, types=exam, gap=gap
            )
            flagged = next(
                (
                    st
                    for st in fact.card
                    if st.checks and any(v.legal.value != "yes" for v in st.checks)
                ),
                None,
            )
            choices = [
                bool(flagged),
                bool(gap),
                bool(r["hits"]),
                len(fact.parts) > 1 or len(fact.routes) > 1 or len(r["roots"]) >= 2,
                not r["roots"] or q["image"] or "新定义" in fact.parts[0].condition,
            ]
            for track, ok in enumerate(choices):
                if ok:
                    item = dict(
                        task,
                        id=f"{track}/{cid}",
                        track=track,
                        priority=len(groups_of_origin)
                        + int(c.TAG in exam or any("模" in x for x in exam)) * 4,
                    )
                    item["outcome"] = [
                        "风险前提需核"
                        if not flagged
                        else flagged.checks[0].prerequisite,
                        gap,
                        sorted(r["hits"]),
                        dict(
                            parts=len(fact.parts),
                            routes=len(fact.routes),
                            domains=len(r["roots"]),
                        ),
                        dict(image=q["image"], unlabelled=not r["roots"]),
                    ][track]
                    if track == 0:
                        item["ref"] = flagged.ref.model_dump()
                    pool.append(item)
    require(seen == set(groups) and blocked == 20, "发现分母或禁引数异常")
    return records, supports, risks, pool, ledger["primary_gap_summary"]


def independent_sources(positives):
    return any(
        a["source_groups"]
        and b["source_groups"]
        and set(a["source_groups"]).isdisjoint(b["source_groups"])
        for a in positives
        for b in positives
    )


def original_step(x):
    return (
        not x.get("synthetic")
        and s.StepRef.model_validate(x["ref"]).source_kind == "processing_run"
    )


def mine(supports, risks=None):
    candidates = {}
    for key in sorted(TEMPLATES):
        by_cluster = supports.get(key, {})
        raw = list(by_cluster.values())
        evidence = [
            v for v in raw if v.get("premise_verified") is True and original_step(v)
        ]
        patterns = Counter(x["pattern"] for x in evidence)
        frequent = sorted(k for k, n in patterns.items() if n >= 2)
        positives = [x for x in evidence if x["pattern"] in frequent]
        negative = [
            x
            for x in (risks or {}).get(key, [])
            if x["cluster"] not in by_cluster and original_step(x)
        ]
        reasons = []
        if len({x["structure"] for x in positives}) < 3:
            reasons.append("不同结构正例不足三种")
        if not independent_sources(positives):
            reasons.append("独立来源不足")
        if not negative:
            reasons.append("缺发现集真实近似反例")
        if not evidence:
            reasons.append("不能自动核实适用前提")
        spec = TEMPLATES[key]
        require(
            action_matches(spec, spec["positive"])
            and not action_matches(spec, spec["negative"]),
            "正负边界检验未通过",
        )
        candidates[key] = dict(
            key=key,
            status="observation" if reasons else "reusable",
            reasons=reasons,
            counterexamples=negative,
            unverified=[x for x in raw if not x.get("premise_verified")],
            patterns=frequent,
            frequencies=dict(patterns),
            evidence=positives,
            structures=len({x["structure"] for x in positives}),
            sources=len({v for x in positives for v in x["source_groups"]}),
            template=spec,
            version=1,
        )
    return candidates


def refute(store, candidate, witnesses, stable, dev):
    """将高频有限斜率个案推广为待证命题，按真实竖直线证据否定，补上非竖直前提。"""
    key = candidate["key"]
    require(key == SLOPE and bool(candidate["evidence"]), "缺初版正例")
    v1 = dict(
        version=1,
        claim="所有平面直线都可写为 y=kx+b，其中 k 是有限实数",
        precondition="平面直线",
        transform="取有限斜率并化为斜截式",
        family="由直线求斜率与截距",
        teaching_path=["确定斜率", "求截距"],
        patterns=candidate.get("patterns", []),
        support=[x["number"] for x in candidate["evidence"]],
    )
    initial = stable | chain(key, 1)
    store.switch("candidate_v1", initial)
    examples = []
    support_clusters = {x["cluster"] for x in candidate["evidence"]}
    for w in witnesses:
        (x1, y1), (x2, y2) = w["points"]
        if x1 == x2 and y1 != y2 and w["cluster"] not in support_clusters:
            examples.append(w)
    require(bool(examples), "没有独立真实反例，不得伪造回滚")
    kept, disabled = cascade(initial, key + "/claim@v1")
    store.switch("quarantine", kept, disabled, expected="candidate_v1")
    require(kept == stable and store.state()[1] == stable, "误停用无关规则")
    require(
        dev["passed"]
        and action_matches(candidate["template"], candidate["template"]["positive"])
        and all(
            not action_matches(candidate["template"], "竖直线" + w["equation"])
            for w in examples
        ),
        "补前提复核失败",
    )
    v2 = dict(
        v1,
        version=2,
        claim=candidate["template"]["claim"],
        precondition="非竖直，即两不同点的横坐标差非零",
        transform="横坐标差为零时单列 x=c，否则才可求斜率",
        teaching_path=["判竖直分支", "检查除数非零", "确定斜率", "求截距"],
    )
    candidate.update(version=2, revision=v2)
    revised = stable | chain(key, 2)
    store.switch("candidate_v2", revised, expected="quarantine")
    try:
        store.switch("candidate_v1")
    except sqlite3.IntegrityError as exc:
        if "禁用墓碑" not in str(exc):
            raise
    else:
        raise RuntimeError("迟到任务复活")
    return dict(
        simulated=False,
        claim_v1=v1["claim"],
        versions=[v1, v2],
        source="发现集缺规则簇中的斜率计算与目标共现，待证推广",
        before=initial,
        after=kept,
        reactivated=store.state()[1],
        tombstones=disabled,
        number_scope="候选正例证据与反例样本集合，不代表线上服务影响范围",
        candidate_evidence_and_counterexample_numbers=sorted(
            {x["number"] for x in candidate["evidence"] + examples}
        ),
        counterexamples=examples,
        unaffected=len(stable),
        retained=len(kept),
        claim_v2=candidate["template"]["claim"],
        proof=candidate["template"]["proof"],
        late_blocked=True,
    )


def audit_refs(audit):
    src = {k: json.loads(audit[k]) for k in ("knowledge", "difficulty")}
    k_blocked = src["knowledge"].get("original") == "待核"
    d_blocked = src["difficulty"].get("original") == "待核"
    blocked = k_blocked or d_blocked
    return dict(k_blocked=k_blocked, d_blocked=d_blocked, blocked=blocked), {
        k: v["id"] if not blocked and v["state"] == "一致" else None
        for k, v in src.items()
    }


def audit_counts(data):
    rows = list(data.values())
    require(
        all(q["blocked"] == (q["k_blocked"] or q["d_blocked"]) for q in rows),
        "逐题待核开关不一致",
    )
    k = sum(q["k_blocked"] for q in rows)
    d_count = sum(q["d_blocked"] for q in rows)
    both = sum(q["k_blocked"] and q["d_blocked"] for q in rows)
    union = sum(q["blocked"] for q in rows)
    require(
        k == 1 and d_count == 1 and union == k + d_count - both and union in (1, 2),
        "待核维度或集合核账失败",
    )
    return dict(k_blocked=k, d_blocked=d_count, inter_blocked=both, union_blocked=union)


def evaluation_input(split, *, approval=None):
    """终验唯一读取路径。登记之前只读分区键和已封存文件摘要。"""
    require(split in ("验证", HOLD), "评测分区错误")
    if split == HOLD:
        proof = verify_loops(DEST_P4)
        if approval is not None:
            original = verify_resume_approval(approval, proof)
        else:
            require(
                not GLOBAL.exists() and not (DEST_P4 / LOCAL).exists(),
                "已登记，拒绝二次解封",
            )
    groups = roster(split)
    ids = set(groups)
    require(
        len({r["cluster"] for r in groups.values()})
        == (HOLD_CLUSTERS if split == HOLD else 5049),
        "独立簇数量异常",
    )
    if split == HOLD:
        seal = c.sha(d.BASE / "seal.json")
        roster_sha = c.digest(groups)
        if approval is None:
            register_once(DEST_P4, GLOBAL, seal, roster_sha, proof["lock"])
        else:
            require(
                original["p0_seal_sha256"] == seal
                and original["regular_holdout_roster_sha256"] == roster_sha,
                "首次登记样本不一致",
            )
            exclusive_entry(
                DEST_P4 / RESUME,
                dict(
                    approval=approval,
                    original_ledger_sha256=ORIGINAL_LEDGER,
                    p0_seal_sha256=seal,
                    regular_holdout_roster_sha256=roster_sha,
                    final_freeze_lock_sha256=proof["lock"],
                    pid=os.getpid(),
                    timestamp=datetime.now(timezone.utc).isoformat(),
                ),
            )
    audits = {r["id"]: r for r in d.table("题目与来源核验", ids)}
    require(set(audits) == ids, "缺评测审计")
    occurrences = defaultdict(list)
    for r in d.table("题次与分组"):
        if r["question_id"] in ids:
            occurrences[r["question_id"]].append(r["id"])
    data = {}
    for raw in d.selected("questions", ids):
        i = raw["id"]
        a = audits[i]
        require(
            i not in data
            and a["cluster"] == groups[i]["cluster"]
            and a["dataset"] == split
            and int(a["number"]) == raw["question_number"]
            and occurrences[i],
            "评测来源错配",
        )
        flags, refs = audit_refs(a)
        links = json.loads(a["links"])
        data[i] = dict(
            id=i,
            question_number=raw["question_number"],
            cluster=a["cluster"],
            stem_text=raw["stem_text"],
            hash=a["question_input_hash"],
            version=raw["version"],
            occurrences=tuple(occurrences[i]),
            links=links,
            scopes=[v[2] for v in links],
            trace=a["eligible_source"] == "True",
            review=raw["knowledge_review_status"],
            image=bool(raw.get("figures")),
            search=raw["stem_text"]
            + c.encode(raw["options_json"])
            + c.encode(raw["formulas"]),
            **flags,
            refs=refs,
            baseline=not flags["blocked"] and bool(json.loads(a["topics"])),
            tags=[],
            topics=[],
        )
        for k, v in refs.items():
            require(not v or v == raw[f"current_{k}_assessment_id"], "审计指针失配")
    require(set(data) == ids, "全分母缺题")
    cards = {i for i in ids if audits[i]["card_valid"] == "True"}
    for card in d.selected("cards", cards):
        i = card["question_id"]
        require(
            card["owner"] == i
            and card["status"] == "ready"
            and card["run_id"] == audits[i]["card_run"]
            and card["input_hash"]
            == card["projection_hash"]
            == c.digest(card["input_snapshot"])
            == audits[i]["card_hash"],
            "卡引用不一致",
        )
        data[i]["card"] = {k: card[k] for k in ("run_id", "input_hash", "result")}
    require(sum("card" in q for q in data.values()) == len(cards), "解答卡分母错误")
    allowed = {i for i, q in data.items() if any(q["refs"].values())}
    for a in d.selected("assessments", allowed):
        q = data[a["question_id"]]
        if a["id"] not in q["refs"].values():
            continue
        require(
            a["owner"] == q["id"]
            and a["input_hash"] == a["run_hash"] == c.digest(a["input_snapshot"]),
            "评估摘要待核",
        )
        if a["id"] == q["refs"]["knowledge"]:
            q["assessment"] = {
                k: a[k] for k in ("id", "input_hash", "knowledge_result", "steps")
            }
            q["tags"] = sorted(
                {
                    v["stable_id"]
                    for v in (a.get("knowledge_result") or {}).get("entries", [])
                }
            )
            q["topics"] = d.question_roots(q, {v: k for k, v in c.TOPICS.items()})
        if a["id"] == q["refs"]["difficulty"]:
            q["old"] = a["difficulty_label"]
    for q in data.values():
        require(
            bool(q["refs"]["knowledge"]) == ("assessment" in q)
            and bool(q["refs"]["difficulty"]) == ("old" in q),
            "评估缺失",
        )
        require(
            not q["blocked"] or not (q["tags"] or "assessment" in q or "old" in q),
            "待核旧评估泄漏",
        )
    if split == HOLD:
        audit_counts(data)
    return data


def evaluate_input(data, *, reverse=False):
    meta = d.catalog_meta()
    base = p3_policy()
    rows = {}
    for i in sorted(data, reverse=reverse):
        q = data[i]
        fact = e.extract(q, q.get("card"), q.get("assessment"))
        grade = policy.evaluate(fact).total
        selected = bool(any(d.recall_p3(q, meta)) or q["baseline"])
        rows[i] = dict(
            cluster=q["cluster"],
            number=q["question_number"],
            roots=d.question_roots(q, meta["roots"]),
            parts=profile(q, fact, selected, base),
            card=bool(fact.card),
            selected=selected,
            old=q.get("old"),
            blocked=q["blocked"],
            label=grade.label if grade else None,
            grade=grade.model_dump() if grade else None,
        )
    return rows


def calibrate(records, candidates):
    # 只在发现集拟合首推入口。样本过少或前提支持过低时只给步骤索引，不主动推荐。
    for key, rule in candidates.items():
        values = defaultdict(list)
        for row in records:
            for part in row["parts"]:
                if not part["first"] and key in part["prompts"]:
                    values[row["cluster"]].append(
                        key in part["hits"]
                        and part["hits"][key]["premise_verified"]
                        and part["hits"][key]["pattern"] in rule["patterns"]
                    )
        support = stats(values)
        rule["recommendation"] = dict(
            prompt=PROMPTS[key],
            discovery=support,
            enabled=rule["status"] == "reusable"
            and support["groups"] >= 3
            and support["rate"] >= 0.30,
        )


def observations(rows, rules):
    metrics = {k: defaultdict(list) for k in METRICS}
    for row in rows:
        cid = row["cluster"]
        for p in row["parts"]:
            additions = {
                k
                for k, v in p["hits"].items()
                if k in rules
                and rules[k].get("status") == "reusable"
                and v.get("premise_verified") is True
                and v["pattern"] in rules[k]["patterns"]
            }
            first = p["first"] or next(
                (
                    k
                    for k in p["prompts"]
                    if k in additions
                    and rules[k].get("recommendation", {}).get("enabled")
                ),
                None,
            )
            covered = p["covered"] or bool(additions)
            metrics["全体"][cid].append(covered)
            if p["regular"]:
                metrics["常规"][cid].append(covered)
            if first:
                metrics["首推"][cid].append(
                    p["precision"] if p["first"] else first in additions
                )
            metrics["未推荐"][cid].append(not first)
            if p["controls"]:
                metrics["反例"][cid].extend(p["controls"])
    return metrics


def stats(values):
    n = len(values)
    return dict(
        groups=n,
        n=sum(map(len, values.values())),
        success=sum(map(sum, values.values())),
        rate=math.fsum(sum(v) / len(v) for v in values.values()) / n if n else None,
        note="证据不足" if n < 30 else "独立簇等权",
    )


def aggregate(rows, rules):
    result = {k: stats(v) for k, v in observations(rows, rules).items()}
    cross = [x for x in rows if len(x["roots"]) >= 2]
    sub = observations(cross, rules)
    result.update({"跨章" + k: stats(sub[k]) for k in ("常规", "首推")})
    result.update(
        questions=len(rows),
        clusters=len({x["cluster"] for x in rows}),
        missing=sum(not r["card"] for r in rows),
        cross_groups=len({x["cluster"] for x in cross}),
    )
    return result


def differences(after, before):
    return {
        k: after[k]["rate"] - before[k]["rate"]
        if after[k]["rate"] is not None and before[k]["rate"] is not None
        else None
        for k in (*METRICS, "跨章常规", "跨章首推")
    }


def breaker(
    streak,
    new_counterexamples,
    prev,
    now,
    falsification_checked_clusters=0,
    falsification_checked_steps=0,
):
    delta = differences(now, prev)
    enough = all(
        min(prev[k]["groups"], now[k]["groups"]) >= 30 and delta[k] is not None
        for k in ("跨章常规", "跨章首推")
    )
    flat = (
        enough
        and falsification_checked_clusters > 0
        and falsification_checked_steps > 0
        and new_counterexamples == 0
        and delta["常规"] is not None
        and delta["常规"] < 0.01
        and delta["跨章常规"] <= 0
        and delta["跨章首推"] <= 0
    )
    streak = streak + 1 if flat else 0
    return dict(
        streak=streak,
        transfer="可判" if enough else "证据不足",
        state="paused_by_circuit_breaker" if streak >= 2 else "active",
    )


def paired(rows, rules):
    old = observations(rows, {})
    new = observations(rows, rules)
    result = {}
    for k in METRICS:
        # 增量只补空缺首推。配对精度只比较原本已有推荐的小问，另报新增推荐的精度。
        if k == "首推":
            common = [
                dict(r, parts=[p for p in r["parts"] if p["first"]]) for r in rows
            ]
            new[k] = observations(common, rules)[k]
        require(old[k].keys() == new[k].keys(), "配对分母变化")
        diffs = []
        for cid in sorted(old[k]):
            left, right = old[k][cid], new[k][cid]
            require(len(left) == len(right), "配对小问变化")
            diffs.append((sum(right) - sum(left)) / len(left))
        n = len(diffs)
        rng = random.Random(CRITERIA["seed"])
        boots = (
            sorted(
                sum(rng.choices(diffs, k=n)) / n for _ in range(CRITERIA["bootstrap"])
            )
            if n
            else []
        )
        result[k] = dict(
            groups=n,
            p3=stats(old[k]),
            p4=stats(new[k]),
            delta=math.fsum(diffs) / n if n else None,
            ci=[boots[24], boots[974]] if n else None,
            note="证据不足" if n < 30 else "簇配对重抽样",
        )
    return result


def development(dst):
    groups = roster("开发回归")
    result = d.regression(dst, groups)
    with (dst / "开发回归逐题.jsonl").open() as f:
        grades = {x["id"]: x["grade"] for x in map(json.loads, f)}
    with (P3 / "开发回归逐题.jsonl").open() as f:
        baseline = {x["id"]: x["grade"] for x in map(json.loads, f)}
    require(grades == baseline and set(grades) == set(groups), "开发逐题评价变化")
    checks = result["checks"]
    pools = {k: result["pools"][k]["consistent"] for k in ("d2全部", "merge全部")}
    require(
        len(checks) == 10
        and all(checks.values())
        and list(pools.values()) == [283, 523],
        "开发回归不通过",
    )
    rows = {
        i: dict(
            cluster=g["cluster"],
            number=int(g["number"]),
            label=(grades[i]["total"] or {}).get("label"),
        )
        for i, g in groups.items()
    }
    matched = twins(d.table("同场对应及已证等价", set(groups)), rows)
    require(matched["pairs"] == 1 and matched["rate"] == 1, "开发孪生回归失败")
    return dict(
        passed=True,
        questions=len(grades),
        assertions=len(checks),
        pools=pools,
        twins=matched,
        grade_sha256=c.digest(grades),
    )


def check_increment(dev_data, rules):
    # 开发池只检验快照，不进入候选统计。推荐补充不改变三维评价。
    rows = list(dev_data.values())
    actual = observations(rows, rules)
    reversed_run = observations(reversed(rows), rules)
    require(
        all(stats(actual[k]) == stats(reversed_run[k]) for k in METRICS),
        "开发回归遍历次序不一致",
    )
    require(
        sum(map(sum, actual["全体"].values()))
        >= sum(p["covered"] for row in rows for p in row["parts"]),
        "开发覆盖退化",
    )
    return {k: stats(v) for k, v in actual.items()}


def dev_cases(dst):
    examples = read(dst / "设计案例回归.json")["examples"]
    cases = []
    for title, numbers, scope in (
        (
            "向量恒成立与距离",
            [3735, 5540],
            "参数为全实数时投影可达，改为射线须查端点。",
        ),
        (
            "定积与等号可达",
            [10103, 10104, 16670, 22976, 22727, 16400, 4550],
            "先验正性、构造定积，再验等号。互换变量保持平方目标，改整数域须重新求解。",
        ),
        (
            "同题、多问与焦点边界",
            [8408, 3660, 4411],
            "同源只计一次，后问沿实际依赖回溯。双曲线不能套椭圆焦点定和。",
        ),
    ):
        items = []
        for n in numbers:
            x = examples[str(n)]
            items.append(
                dict(
                    number=n,
                    refs=[st["ref"] for st in x["fact"]["card"]],
                    prior=[p["prior_parts"] for p in x["fact"]["parts"]],
                    grade=x["scenario"]["total"],
                )
            )
        cases.append(
            dict(
                title=title,
                scope=scope,
                examples=items,
                source="仅开发回归，未参与归纳",
            )
        )
    return cases


def feedback(rows, rules):
    summary = {"完整路线增量": aggregate(rows, rules)}
    for key in TEMPLATES:
        subset = [r for r in rows if any(key in p["cues"] for p in r["parts"])]
        summary[key] = aggregate(subset, rules)
    return summary


def serving_rules(snapshot):
    graph = snapshot["graph"]
    disabled = set(snapshot["tombstones"])
    require(not disabled.intersection(graph), "禁用节点复活")
    for key, rule in snapshot["rules"].items():
        require(
            key in TEMPLATES
            and rule["template"] == TEMPLATES[key]
            and rule["key"] == key,
            "未登记的声明式模板",
        )
        require(rule["version"] == (2 if key == SLOPE else 1), "版本未准入")
        evidence = rule["evidence"]
        positive_clusters = {x["cluster"] for x in evidence}
        require(
            rule.get("status") == "reusable"
            and len(positive_clusters) == len(evidence)
            and len({x["structure"] for x in evidence}) >= 3
            and independent_sources(evidence)
            and rule.get("counterexamples")
            and all(
                original_step(w) and w["cluster"] not in positive_clusters
                for w in rule["counterexamples"]
            )
            and all(
                v.get("premise_verified") is True and original_step(v) for v in evidence
            )
            and set(rule["patterns"]) == {x["pattern"] for x in evidence}
            and min(Counter(x["pattern"] for x in evidence).values()) >= 2,
            "缺真实反例或有效前提",
        )
        require(
            all(
                graph.get(node) == edges
                for node, edges in chain(key, rule["version"]).items()
            ),
            "生效规则依赖不全",
        )
        if key == SLOPE:
            require(
                set(chain(key, 1)) <= disabled and rule["revision"]["version"] == 2,
                "缺少旧版禁用凭据",
            )
    return snapshot["rules"]


def validation_oracle():
    """评测端保留逐题数据，研究端只能提交已冻结版本并获得汇总。"""
    rows = None

    def evaluate(path, expected):
        nonlocal rows
        snapshot = read(path)
        require(
            c.digest(snapshot) == expected and snapshot["code"] == p4_fingerprints(),
            "评测前快照变化",
        )
        if rows is None:
            rows = list(evaluate_input(evaluation_input("验证")).values())
        result = feedback(rows, serving_rules(snapshot))
        require(c.digest(read(path)) == expected, "评测后快照变化")
        return result

    return evaluate


def frozen_feedback(dst, index, rules, graph, disabled, oracle):
    snapshot = dict(
        code=p4_fingerprints(),
        history=HISTORY,
        criteria=CRITERIA,
        graph=graph,
        rules=rules,
        tombstones=disabled,
    )
    path = dst / f"第{index}轮候选冻结.json"
    c.save(path, snapshot)
    return oracle(path, c.digest(snapshot))


def tasks_for(batch, candidates):
    tasks = []
    for key in batch:
        seen = set()
        for x in candidates[key]["evidence"]:
            if x["structure"] in seen:
                continue
            seen.add(x["structure"])
            tasks.append(
                dict(
                    id=f"归纳/{key}/{x['cluster']}",
                    track=1,
                    family=key,
                    priority=1000,
                    ref=x["ref"],
                    number=x["number"],
                    cluster=x["cluster"],
                    outcome=x["pattern"],
                )
            )
            if len(seen) == 3:
                break
        for w in candidates[key]["counterexamples"]:
            tasks.append(
                dict(
                    id="证伪/" + key + "/" + c.digest(w["ref"]),
                    track=0,
                    urgent=key == SLOPE,
                    family=key,
                    priority=1000,
                    ref=w["ref"],
                    number=w["number"],
                    cluster=w["cluster"],
                    outcome=w["reason"],
                )
            )
    return tasks


def next_action(gap):
    if gap == "已有解答步骤但缺转化规则命中":
        return "待授权转化规律研究"
    if gap in ("无结构化解答待补", "簇内部分题缺结构化解答"):
        return "待授权补卡"
    return "待授权核对步骤与原图"


def candidate_order(candidates):
    return sorted(
        candidates, key=lambda k: (k != SLOPE, -len(candidates[k]["evidence"]), k)
    )


def extra_boundary(key, step):
    """独立复查更宽的失效条件，既有准入样本之外仍能发现新的反证。"""
    action = e.compact(step.action)
    if (
        key == SLOPE
        and re.search("斜率不存在|斜率无定义", action)
        and re.search("竖直|平行于y轴|横坐标相同", action)
    ):
        return dict(reason="明确指出竖直方向缺有限斜率，不能套用斜截式。")
    if (
        key == COUNTING
        and re.search("不等可能|非等可能|并非等可能", action)
        and re.search("样本点|基本事件|组合|取法", action)
    ):
        return dict(reason="基本结果不等可能，不能直接按结果个数求概率。")
    if (
        key == VECTOR
        and re.search("非正交基|基底不正交|不是正交基", action)
        and re.search("坐标|内积|数量积", action)
    ):
        return dict(reason="基底不正交，按分量求和缺交叉项。")
    return None


def falsification_scan(sampled, active, seen):
    """只计当轮发现集内实际复查的相关步骤，跨方向总数按七元引用去重。"""
    total = "完整路线增量"
    checked = {k: {} for k in (*TEMPLATES, total)}
    for row in sampled:
        for text, step in row["scan_steps"]:
            for key in active:
                spec = TEMPLATES[key]
                witness = boundary(key, step) or extra_boundary(key, step)
                if not witness and not (
                    re.search(spec["cue"], text)
                    and (
                        set(spec["ops"]).intersection(step.operations)
                        or re.search(spec["action"], e.compact(step.action))
                    )
                ):
                    continue
                # 前提未证与已证失效分账。仅已证的边界反例可计入新增。
                matched = action_matches(spec, step.action)
                valid = applicable(key, text, step.action)
                require(not (valid and witness), "命中失效边界，拒绝发布")
                ref = step.ref.model_dump()
                identity = c.digest(ref)
                if identity in checked[key]:
                    continue
                fresh = bool(witness and (key, identity) not in seen)
                if witness:
                    seen.add((key, identity))
                entry = dict(
                    cluster=row["cluster"],
                    number=row["number"],
                    ref=ref,
                    premise_verified=valid,
                    action_matches=matched,
                    boundary=witness["reason"] if witness else None,
                    new=fresh,
                )
                checked[key][identity] = entry
                if identity not in checked[total] or fresh:
                    checked[total][identity] = entry
    result = {}
    for key, entries in checked.items():
        result[key] = dict(
            falsification_checked_clusters=len(
                {x["cluster"] for x in entries.values()}
            ),
            falsification_checked_steps=len(entries),
            rechecked_boundaries=sum(
                bool(x["boundary"]) and not x["new"] for x in entries.values()
            ),
            new_counterexamples=sum(x["new"] for x in entries.values())
            if entries
            else None,
            checks=list(entries.values()) if key != total else [],
        )
    return result


def circuit_feedback(prev, baseline, current, scans, states):
    result = {}
    for key, metrics in current.items():
        scan = scans[key]
        n = scan["new_counterexamples"]
        old = states.get(key, {})
        state = breaker(
            old.get("streak", 0),
            n,
            prev[key],
            metrics,
            scan["falsification_checked_clusters"],
            scan["falsification_checked_steps"],
        )
        states[key] = state
        result[key] = dict(
            metrics=metrics,
            **{k: v for k, v in scan.items() if k != "checks"},
            Δ_prev=differences(metrics, prev[key]),
            Δ_p3=differences(metrics, baseline[key]),
            **state,
        )
    return result


def stop_reason(pending, state):
    if pending:
        return None
    if state["state"] == "paused_by_circuit_breaker":
        return state["state"]
    return "candidate_exhausted"


def loop(dst):
    code = verify_all_history()
    dst.mkdir(mode=0o700)
    dev = development(dst)
    dev_data = evaluate_input(d.load("开发回归", roster("开发回归")))
    with (dst / "开发回归逐题.jsonl").open() as stream:
        require(
            all(
                dev_data[x["id"]]["grade"] == x["grade"]["total"]
                for x in map(json.loads, stream)
            ),
            "开发重算不一致",
        )
    c.save(dst / "三组代表性案例闭环.json", dev_cases(dst))
    records, supports, witnesses, pool, gaps = discovery_index()
    candidates = mine(supports, witnesses)
    calibrate(records, candidates)
    observations_only = {
        k: v for k, v in candidates.items() if v["status"] == "observation"
    }
    candidates = {k: v for k, v in candidates.items() if v["status"] == "reusable"}
    require(SLOPE in candidates, "缺真实可检验斜率命题")
    with TemporaryDirectory(dir=dst) as scratch:
        c.save(dst / "故障注入回滚演练.json", drill(Path(scratch) / "local.db"))
    pending = candidate_order(candidates)
    active = {}
    states = {}
    stable = {f"P3/{k}": [] for k in sorted(p3_policy()[0])}
    graph = stable
    disabled = []
    # 每个解答路线只按本轮入选的发现簇复查；不把验证集内容送入研究队列。
    by_cluster = defaultdict(list)
    for rec in records:
        by_cluster[rec["cluster"]].append(rec)
    oracle = validation_oracle()
    prev = baseline = frozen_feedback(dst, 0, active, graph, disabled, oracle)
    expected = read(P3 / "验证集统计.json")["全高三全量基线"]
    for k in METRICS:
        actual = baseline["完整路线增量"][k]
        require(
            all(actual[t] == expected[k][t] for t in ("n", "groups", "success"))
            and math.isclose(actual["rate"], expected[k]["rate"], abs_tol=1e-12),
            "验证基线未复现 " + k,
        )
    discovered = aggregate(records, {})
    budgets = []
    briefs = []
    changes = []
    research = []
    used = set()
    seen_boundaries = set()
    stopped_reason = "max_rounds"
    for index in range(1, CRITERIA["max_rounds"] + 1):
        batch = pending[:1]
        proposals = tasks_for(batch, candidates)
        available = [
            x
            for x in pool
            if x["id"] not in used
            and states.get(x["family"], {}).get("state") != "paused_by_circuit_breaker"
        ]
        budget = allocate(proposals + available)
        used.update(x["id"] for x in budget["tasks"])
        require(all(x["id"] in used for x in proposals), "审阅预算不足，拒绝发布")
        reviewed = {x["cluster"] for x in budget["tasks"] if "cluster" in x}
        sampled = [r for cid in sorted(reviewed) for r in by_cluster[cid]]
        prior_sample = aggregate(sampled, active)
        budgets.append(dict(round=index, **budget))
        events = []
        for key in batch:
            candidate = candidates[key]
            if key == SLOPE:
                with closing(sqlite3.connect(":memory:")) as db:
                    rollback = refute(
                        RuleStore(db),
                        candidate,
                        candidate["counterexamples"],
                        graph,
                        dev,
                    )
                disabled = rollback["tombstones"]
                graph = rollback["reactivated"]
                c.save(dst / "真实反例与反向回滚.json", rollback)
                events.append(
                    dict(
                        event="证伪并停用有限斜率全称命题",
                        ref=rollback["counterexamples"][0]["ref"],
                    )
                )
            else:
                # 这些是已补前提模板的准入对照。斜率初版则在本轮实际被证伪。
                seen_boundaries.update(
                    (key, c.digest(w["ref"])) for w in candidate["counterexamples"]
                )
                graph = graph | chain(key, 1)
            pending.remove(key)
            active[key] = candidate
            events.append(
                dict(
                    event=key + "准入",
                    ref=candidate["evidence"][0]["ref"],
                    claim=candidate["template"]["claim"],
                )
            )
            changes.append(
                dict(
                    round=index,
                    rule=candidate,
                    development=dev["grade_sha256"],
                    status=candidate["status"],
                )
            )
        reviewed_after = aggregate(sampled, active)
        budget_review = dict(
            clusters=len(reviewed),
            before=prior_sample,
            after=reviewed_after,
            insufficient_card=sum(not r["card"] for r in sampled),
            pending_patterns=sorted(
                {
                    key
                    for row in sampled
                    for p in row["parts"]
                    for key, v in p["hits"].items()
                    if key not in active or v["pattern"] not in active[key]["patterns"]
                }
            ),
        )
        scans = falsification_scan(sampled, active, seen_boundaries)
        budget_review["falsification"] = scans
        budgets[-1]["review"] = budget_review
        dev_metrics = check_increment(dev_data, active)
        current = frozen_feedback(dst, index, active, graph, disabled, oracle)
        scores = circuit_feedback(prev, baseline, current, scans, states)
        discovery = aggregate(records, active)
        research.append(
            dict(
                round=index,
                validation=scores,
                discovery=discovery,
                active=list(active),
                development=dev,
                dev_metrics=dev_metrics,
            )
        )
        prev = current
        todo = sorted(
            (
                x
                for x in available
                if x["id"] not in used
                and x["gap"]
                and states.get(x["family"], {}).get("state")
                != "paused_by_circuit_breaker"
            ),
            key=lambda x: (-x["priority"], x["id"]),
        )
        requests = {}
        for t in todo:
            requests.setdefault(
                t["gap"],
                dict(
                    number=t["number"],
                    gap=t["gap"],
                    priority=t["priority"],
                    action=next_action(t["gap"]),
                    status="未发起",
                ),
            )
            if len(requests) == 3:
                break
        briefs.append(
            dict(
                round=index,
                changes=events[:5],
                next_tasks=list(requests.values()),
                cost=0,
                failed=0,
                exceptions="封存隔离，耗时仅记在循环外",
            )
        )
        reason = stop_reason(pending, states["完整路线增量"])
        if reason:
            stopped_reason = reason
            break
    require(bool(active) and bool(disabled), "准入或回滚证据不全")
    research[-1]["stopped_reason"] = briefs[-1]["stopped_reason"] = stopped_reason
    c.save(dst / "预算与任务队列.json", dict(p3_primary=gaps, rounds=budgets))
    c.save(
        dst / "候选规律演进台账.json",
        dict(
            changes=changes,
            observations=observations_only,
            stopped_reason=stopped_reason,
            blocked=20,
            unpublished=pending,
            tombstones=disabled,
        ),
    )
    c.save(dst / "每轮研究简报.json", briefs)
    c.save(
        dst / "每轮评测汇总.json",
        dict(
            discovery_baseline=discovered,
            validation_baseline=baseline,
            rounds=research,
            stopped_reason=stopped_reason,
        ),
    )
    require(code == verify_all_history(), "研究期间源文件发生变化")
    c.save(
        dst / LOCK,
        dict(
            code=code,
            history=HISTORY,
            seal=c.sha(d.BASE / "seal.json"),
            criteria=CRITERIA,
            policy=code["difficulty_policy.py"],
            base_dictionary=read(d.DEST_P3 / "重放一致性.json")["runs"][0],
            rules=active,
            graph=graph,
            tombstones=disabled,
            development=dev,
            files=hashes(dst),
        ),
    )


def compare_loops(dst):
    first, second = (hashes(dst / f"重放{n}") for n in (1, 2))
    require(LOCK in first and first == second, "双种子内容不一致，禁止解封")
    for name in first:
        require(
            (dst / "重放1" / name).read_bytes() == (dst / "重放2" / name).read_bytes(),
            "字节不同，禁止解封",
        )
    return dict(
        identical=True,
        seeds=[1, 2],
        files=len(first),
        runs=[first, second],
        lock=first[LOCK],
    )


def verify_loops(dst):
    code = verify_all_history()
    proof = compare_loops(dst)
    require(proof == read(dst / PROOF), "重放清单与产物不一致")
    lock = read(dst / "重放1" / LOCK)
    require(
        lock["code"] == code
        and lock["history"] == HISTORY
        and lock["seal"] == c.sha(d.BASE / "seal.json")
        and lock["criteria"] == json.loads(c.encode(CRITERIA)),
        "冻结依赖变化",
    )
    require(
        lock["files"] == {k: v for k, v in proof["runs"][0].items() if k != LOCK},
        "冻结文件变化",
    )
    require(
        lock["policy"] == code["difficulty_policy.py"]
        and lock["base_dictionary"] == read(d.DEST_P3 / "重放一致性.json")["runs"][0],
        "政策或P3字典变化",
    )
    rules = serving_rules(lock)
    require(
        SLOPE in rules and lock["development"]["passed"],
        "研究门槛未通过",
    )
    root = dst / "重放1"
    rounds = read(root / "每轮评测汇总.json")["rounds"]
    last = read(root / f"第{len(rounds)}轮候选冻结.json")
    require(
        all(
            last[k] == lock[k]
            for k in ("rules", "tombstones", "graph", "criteria", "code", "history")
        ),
        "终验版本未经验评",
    )
    require(
        read(root / "真实反例与反向回滚.json")["tombstones"] == lock["tombstones"],
        "真实墓碑未传递",
    )
    return proof


def run_loops():
    verify_all_history()
    DEST_P4.mkdir(mode=0o700, exist_ok=True)
    require(not DEST_P4.is_symlink(), "拒绝链接目录")
    if not (DEST_P4 / PROOF).exists():
        for seed in ("1", "2"):
            subprocess.run(
                [sys.executable, "-B", "-m", __spec__.name, "--child"],
                cwd=c.ROOT / "backend",
                env={**os.environ, "PYTHONHASHSEED": seed},
                check=True,
            )
        c.save(DEST_P4 / PROOF, compare_loops(DEST_P4))
    return verify_loops(DEST_P4)


def register_once(dst, global_path, seal, roster_sha, lock):
    """全局先占位。任意后续故障都保留占位，不自动清理或恢复。"""
    require(not dst.is_symlink() and dst.is_dir(), "登记目录不安全")
    entry = dict(
        p0_seal_sha256=seal,
        regular_holdout_roster_sha256=roster_sha,
        final_freeze_lock_sha256=lock,
        pid=os.getpid(),
        timestamp=datetime.now(timezone.utc).isoformat(),
    )
    for path in (global_path, dst / LOCAL):
        exclusive_entry(path, entry)
    return entry


def exclusive_entry(path, entry):
    try:
        with path.open("x", encoding="utf8") as f:
            f.write(c.encode(entry) + "\n")
            f.flush()
            os.fsync(f.fileno())
        fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError as exc:
        raise RuntimeError("单次解封登记失败或已占用，拒绝二次解封") from exc


def verify_resume_approval(spec, proof):
    """仅接受外部独立审核明确提供的审计配置，代码不生成授权。"""
    require(
        isinstance(spec, dict)
        and spec.get("approved") is True
        and spec.get("scope") == "p4.resume.once"
        and spec.get("final_freeze_lock_sha256") == proof["lock"]
        and all(
            isinstance(spec.get(k), str) and spec[k].strip()
            for k in ("reviewer", "audit_id")
        )
        and set(spec)
        == {"approved", "scope", "final_freeze_lock_sha256", "reviewer", "audit_id"},
        "缺少针对当前冻结锁的一次性恢复审核授权",
    )
    archive = DEST_P4 / ARCHIVE
    require(
        DEST_P4.is_dir()
        and not DEST_P4.is_symlink()
        and archive.is_dir()
        and not archive.is_symlink(),
        "首次中断归档缺失或链接",
    )
    files = {}
    for path in [archive, *archive.rglob("*")]:
        require(
            not path.is_symlink() and not path.stat().st_mode & 0o222,
            "首次中断归档非只读",
        )
        if path.is_file():
            files[str(path.relative_to(archive))] = c.sha(path)
    require(c.digest(files) == ARCHIVE_DIGEST, "首次中断归档摘要变化")
    original = read(GLOBAL)
    log = read(archive / "终验中断核验.log")
    require(
        c.sha(GLOBAL) == files[LOCAL] == ORIGINAL_LEDGER
        and original == read(archive / LOCAL)
        and original["final_freeze_lock_sha256"] == log["lock_sha256"] != proof["lock"]
        and log["status"] == "BLOCKED"
        and log["stage"] == "evaluation_input"
        and log["holdout_measurement_completed"] is False
        and log["registered"] is True,
        "原始排他登记或中断证据不一致",
    )
    require(
        not (DEST_P4 / RESUME).exists() and not (DEST_P4 / LOCAL).exists(),
        "拒绝二次恢复",
    )
    return original


def resume_authorized_holdout(approval_token_or_audit_spec):
    """只供后续获得批准的受控恢复使用，无命令行恢复开关。"""
    proof = verify_loops(DEST_P4)
    verify_resume_approval(approval_token_or_audit_spec, proof)
    _finish(proof, approval=dict(approval_token_or_audit_spec))


def grade_summary(rows, other):
    runs = defaultdict(list)
    labels = (*policy.LABELS, "未判")
    matrix = {k: dict.fromkeys(labels, 0.0) for k in labels}
    counts = Counter(row["cluster"] for row in rows.values())
    dimensions = {k: Counter() for k in ("knowledge", "computation", "thinking")}
    for i, row in rows.items():
        label = row["label"]
        cluster = row["cluster"]
        runs[cluster].append([label, other[i]["label"]])
        matrix[row["old"] or "未判"][label or "未判"] += 1 / counts[cluster]
        for dim in dimensions:
            dimensions[dim][(row["grade"] or {}).get(dim, "未判")] += 1
    hist = d.histogram((row["old"], row["label"]) for row in rows.values())
    determined = len(rows) - hist["new"]["未判"]
    return dict(
        histogram=hist,
        dimensions=dimensions,
        cluster_matrix=matrix,
        refusal_rate=hist["new"]["未判"] / len(rows),
        replay=dict(
            equal_results=sum(rows[i] == other[i] for i in rows),
            total=len(rows),
            graded=determined,
            same_grade_rate=sum(
                x["label"] is not None and other[i]["label"] == x["label"]
                for i, x in rows.items()
            )
            / determined
            if determined
            else None,
            conservative=stability(runs, 2),
        ),
        expert_anchor="无独立专家金标准，历史标签仅作对照",
    )


def blinded_summary(data, rules, edges):
    forward = evaluate_input(data)
    backward = evaluate_input(data, reverse=True)
    require(forward == backward, "正逆序逐题结构或三维评价不一致")
    rows = list(forward.values())
    old = aggregate(rows, {})
    new = aggregate(rows, rules)
    require(new == aggregate(list(backward.values()), rules), "遍历顺序改变配对结果")
    by_domain = {}
    for k, name in d.catalog_meta()["roots"].items():
        subset = [x for x in rows if k in x["roots"]]
        v = aggregate(subset, rules)
        by_domain[k] = dict(
            name=name,
            status="证据不足" if v["clusters"] < 30 else "可分层",
            p3=aggregate(subset, {}),
            p4=v,
            paired=paired(subset, rules),
        )
    cross = [x for x in rows if len(x["roots"]) >= 2]
    extra = [dict(r, parts=[p for p in r["parts"] if not p["first"]]) for r in rows]
    return dict(
        added_first=stats(observations(extra, rules)["首推"]),
        p3=old,
        p4=new,
        delta=differences(new, old),
        paired=paired(rows, rules),
        cross_paired=paired(cross, rules),
        domains=by_domain,
        grades=grade_summary(forward, backward),
        unselected=sum(not x["selected"] for x in rows),
        blocked=sum(x["blocked"] for x in rows),
        **audit_counts(data),
        twins=twins(edges, forward),
        paid_three_runs=UNTESTED,
        paid_three_runs_upper=None,
        whole_year=0,
        held_reason="2026 春秋考与开发回归保护池存在同簇重叠，整年封存 = 0",
        model_calls=0,
        embedding_calls=0,
        cost=0,
        criteria=CRITERIA,
    )


def pct(value):
    return "无适用样本" if value is None else f"{value:.2%}"


def rate_cell(v):
    return f"{pct(v['rate'])}（{v['success']}/{v['n']}，{v['groups']} 簇）"


def render(summary, history, rollback, lock):
    a, b = summary["p3"], summary["p4"]
    grades = summary["grades"]
    replay = grades["replay"]
    cons = replay["conservative"]
    dev = lock["development"]
    last = history["rounds"][-1]
    lines = [
        "# 上海高三数学知识体系受控循环与终验闭环报告（P4）",
        "",
        "## 一、结论与适用范围",
        "",
        f"常规封存共 {b['questions']:,} 题、{b['clusters']:,} 个独立簇。{summary['held_reason']}。常规封存是本次唯一盲测主池。",
        f"其中 {b['missing']:,} 题缺结构化卡，{summary['unselected']} 题未被 P3 召回，均保留在分母中。{summary['blocked']} 题原始输入摘要待核，知识及难度两项旧引用均已关闭。",
        f"知识维度待核 {summary['k_blocked']} 题，难度维度待核 {summary['d_blocked']} 题，交集 {summary['inter_blocked']} 题，并集 {summary['union_blocked']} 题。",
        f"常规小问覆盖由 {pct(a['常规']['rate'])} 变为 {pct(b['常规']['rate'])}，全体小问覆盖由 {pct(a['全体']['rate'])} 变为 {pct(b['全体']['rate'])}。首推前提精度为 {pct(b['首推']['rate'])}，反例识别为 {pct(b['反例']['rate'])}。",
        "这些指标来自已有解答卡和步骤证据，衡量规则能否解释已有路线。它们无法证明独立盲解收益或教学效果。成熟门槛为常规覆盖、首推精度和反例识别各 95%。未达到门槛的指标继续研究，不发布正式规则。",
        "",
        "## 二、证据归纳与反例",
        "",
        "只从发现集的 3,795 个主缺口为缺转化规则的簇归纳新模式。每条准入规则至少有三种结构及两个独立来源组。关闭 20 题旧双评估。六类数学模板提前声明，具体可用操作与目标组合取自不同簇的重复共现。结构数按匿名化题面骨架与路线操作序列计，来源按卷内容摘要去重。",
        "题面先独立产生推荐候选。只有完整路线、同问步骤、前提、操作与目标模式均通过时才计新增支持。现有首推顺序保留，补充首推须在发现集中有至少 3 个适用簇，簇等权支持率至少 30%。新增首推用命中步骤核验，指标反映已有证据支持。每个生效模板都须有独立发现簇的真实近似反例，合成对照仅作边界检查。",
        "",
        "|入口|支持簇 / 结构 / 来源|前提与推导|发现集代表步骤|",
        "|---|---:|---|---|",
    ]
    for key, v in lock["rules"].items():
        x = v["evidence"][0]
        lines.append(
            f"|{key} v{v['version']}|{len(v['evidence'])} / {v['structures']} / {v['sources']}|{v['template']['claim']}。{v['template']['proof']}|#{x['number']} · {x['ref']['part_id']} · {x['ref']['step_id']}|"
        )
    w = rollback["counterexamples"][0]
    lines += [
        "",
        f"初版假设“{rollback['claim_v1']}”。发现集 #{w['number']} 的第 {w['ref']['part_id']} 问 {w['ref']['step_id']} 明列 {w['equation']}。取同横坐标、不同纵坐标两点便可证伪。共 {len(rollback['counterexamples'])} 条反例证据。停用命题、转化、题族和教学路径四个节点，保留 {rollback['retained']}/{rollback['unaffected']} 个无关节点。修订为“{rollback['claim_v2']}”。旧版墓碑拦截迟到任务。",
        "另用 SQLite 注入“任意实数平方严格为正”，以零为反例。从故障版原子切回稳定版，关闭再打开数据库后，历史重放和迟到写入仍被阻止。演练不计入发现统计。",
        "",
        "## 三、研究预算、验证与停止",
        "",
        "每轮 100 个离线审阅单元，五轨依次为 30、25、20、15、10。除紧急纠错外，同题族最多 10 个。验证端只回传汇总，按同一方向连续两轮有实检簇及步骤、无新增反例、常规增量低于 1 个百分点且跨章两项均无提升才暂停。跨章有效样本不足 30 簇时保持证据不足。",
        "",
        "|轮次|实检簇 / 步骤 / 已知边界复检 / 新增反例|发现常规|验证常规|较上轮 / 较 P3|跨章常规 / 首推|状态|",
        "|---|---:|---:|---:|---:|---:|---|",
    ]
    for item in history["rounds"]:
        sc = item["validation"]["完整路线增量"]
        m = sc["metrics"]
        lines.append(
            f"|{item['round']}|{sc['falsification_checked_clusters']} / {sc['falsification_checked_steps']} / {sc['rechecked_boundaries']} / {sc['new_counterexamples']}|{pct(item['discovery']['常规']['rate'])}|{pct(m['常规']['rate'])}|{pct(sc['Δ_prev']['常规'])} / {pct(sc['Δ_p3']['常规'])}|{pct(m['跨章常规']['rate'])} / {pct(m['跨章首推']['rate'])}|{sc['state']}|"
        )
    insufficient = [
        k for k, v in last["validation"].items() if v["transfer"] == "证据不足"
    ]
    lines += [
        "",
        f"停止原因为 {history['stopped_reason']}。候选耗尽与实测熔断分别记录。跨章证据不足的方向为 {'、'.join(insufficient) or '无'}。开发回归 {dev['questions']} 题评价与 P3 一致，{dev['assertions']} 项设计断言、283 组 D2 与 523 组历史分歧检查通过。三组案例按向量投影、定积与等号、多问和跨章边界分别追踪，详见重放目录。",
        "",
        "## 四、常规封存配对结果",
        "",
        "先求簇内适用小问平均，再对簇等权。括号内列原始成功数、适用数及独立簇数。区间由固定种子按簇有放回重抽 1,000 次得到。首推精度配对仅用共同推荐的小问，其余指标用共同适用对照。未推荐率越低越好。",
        "",
        "|指标|P3|P4|配对簇|配对增量与 95% 区间|",
        "|---|---:|---:|---:|---:|",
    ]
    for k in (*METRICS, "跨章常规", "跨章首推"):
        pair = (
            summary["cross_paired"][k[2:]]
            if k.startswith("跨章")
            else summary["paired"][k]
        )
        ci = pair["ci"]
        interval = (
            f"{pct(pair['delta'])} [{pct(ci[0])}, {pct(ci[1])}]" if ci else "证据不足"
        )
        lines.append(
            f"|{k}|{rate_cell(a[k])}|{rate_cell(b[k])}|{pair['groups']}|{interval}|"
        )
    lines += [
        "",
        f"新增首推的前提支持为 {rate_cell(summary['added_first'])}。共同推荐比较与各版本实际首推率的分母不同，不能将共同首推差值解读为总体精度变化。",
        "",
        "### 主题域分层",
        "",
        "同一题可归入多个主题域。无标签题仍在全体分母。各项适用簇数、原始计数及配对区间见汇总。",
        "",
        "|主题域|题 / 簇|常规 P3 → P4|P4 首推|证据|",
        "|---|---:|---:|---:|---|",
    ]
    for v in summary["domains"].values():
        m = v["p4"]
        lines.append(
            f"|{v['name']}|{m['questions']} / {m['clusters']}|{pct(v['p3']['常规']['rate'])} → {pct(m['常规']['rate'])}|{pct(m['首推']['rate'])}|{v['status']}|"
        )
    lines += [
        "",
        "## 五、三维难度与稳定性",
        "",
        f"沿用冻结的高三全课程难度政策。四档分布与未判数为 {c.encode(grades['histogram']['new'])}，未判率 {pct(grades['refusal_rate'])}。{grades['expert_anchor']}。",
        "",
        "历史标签为行，本轮档位为列。下表按主记录计，簇等权矩阵与三维分布另见汇总。",
        "",
        "|历史档位|简单|中等|较难|极难|未判|",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for k, row in grades["histogram"]["matrix"].items():
        lines.append("|" + k + "|" + "|".join(str(v) for v in row.values()) + "|")
    lines += [
        "",
        f"同一冻结证据正逆序重算，结果一致 {replay['equal_results']}/{replay['total']}，其中可定档 {replay['graded']} 题同档率 {pct(replay['same_grade_rate'])}，严重分歧 {cons['serious']} 组。未判不计为成功定档。保守口径下 {cons['groups']} 组中未判 {cons['undetermined']} 组，严重分歧与未判并集 {cons['union']} 组，单侧 95% Clopper–Pearson 上界 {pct(cons['upper95'])}。{cons['assumption']}。",
        f"已证可逆且教学负担保持的封存孪生题 {summary['twins']['pairs']} 对、{summary['twins']['groups']} 簇，{summary['twins']['status']}。开发回归 #22976 与 #22727 通过变量互换证明，已证对同档率 {pct(dev['twins']['rate'])}。普通同源组未计入。",
        f"关闭缓存三次独立付费模型抽取稳定性为{UNTESTED}。有效首步、整题盲解及独立抽取的统计上界均无实测依据。整年封存 = 0。",
        "",
        "## 六、复核边界",
        "",
        (
            "首次在输入核账断言处中止（0 指标计算），经独立只读审核核准新冻结版本后完成唯一一次正式评测汇总。共两次输入读取，首次登记及中断现场只读留存，恢复另行排他登记。"
            if summary.get("controlled_resume")
            else "本次仅登记一次输入读取。"
        ),
        "两种哈希种子仅重放研究阶段。正式评测在同一内存生命周期内比较正逆序，不输出封存逐题信息。正式库连接、模型和向量调用、新增计费、正式题修改均为零。",
    ]
    return "\n".join(lines) + "\n"


def finish():
    require(
        not GLOBAL.exists() and not (DEST_P4 / LOCAL).exists(), "已登记，拒绝二次解封"
    )
    _finish(run_loops())


def _finish(proof, *, approval=None):
    root = DEST_P4 / "重放1"
    lock = read(root / LOCK)
    history = read(root / "每轮评测汇总.json")
    rollback = read(root / "真实反例与反向回滚.json")
    require(
        not any((DEST_P4 / f).exists() for f in (SUMMARY, TITLE, "重放一致性.json")),
        "终验目标已占用",
    )
    require(c.sha(root / LOCK) == proof["lock"], "冻结锁变化")
    data = evaluation_input(HOLD, approval=approval)
    result = blinded_summary(
        data, lock["rules"], d.table("同场对应及已证等价", set(data))
    )
    result.update(
        input_readings=2 if approval else 1,
        completed_evaluations=1,
        controlled_resume=bool(approval),
    )
    report = render(result, history, rollback, lock)
    require(verify_loops(DEST_P4) == proof, "终验后封存变化")
    c.save(DEST_P4 / SUMMARY, result)
    with (DEST_P4 / TITLE).open("x") as f:
        f.write(report)
    c.save(
        DEST_P4 / "重放一致性.json",
        dict(
            loops=proof,
            history=HISTORY,
            code=lock["code"],
            seal=lock["seal"],
            holdout_openings=result["input_readings"],
            completed_evaluations=1,
            controlled_resume=bool(approval),
            traversal_identical=True,
            outputs={name: c.sha(DEST_P4 / name) for name in (SUMMARY, TITLE, PROOF)},
        ),
    )


if __name__ == "__main__":
    os.umask(0o077)
    if sys.argv[1:] == ["--child"] and os.environ.get("PYTHONHASHSEED") in ("1", "2"):
        loop(DEST_P4 / ("重放" + os.environ["PYTHONHASHSEED"]))
    elif sys.argv[1:] == ["--loop-only"]:
        run_loops()
    elif not sys.argv[1:]:
        finish()
    else:
        raise SystemExit("只接受 --loop-only 或无参数终验")
