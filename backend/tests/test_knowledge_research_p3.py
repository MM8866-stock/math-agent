"""阶段 P3 全高三 14 主题域扩展、增量幂等重放与簇配对评测合成单测（不依赖正式库与网络）。"""

import json
import socket

import pytest
from pydantic import ValidationError

from app.services.knowledge_research import (
    difficulty_policy as policy,
    discovery as d,
    extraction as e,
    schemas as s,
)

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def prohibit_io(monkeypatch):
    import asyncpg
    import psycopg2

    def deny(*args, **kwargs):
        pytest.fail("禁止数据库或网络")

    for obj, key in (
        (psycopg2, "connect"),
        (asyncpg, "connect"),
        (socket.socket, "connect"),
        (socket, "create_connection"),
    ):
        monkeypatch.setattr(obj, key, deny)


def make_q(stem, **extra):
    return {
        "id": "q-p3",
        "hash": "a" * 64,
        "stem_text": stem,
        "version": 1,
        "occurrences": ("occ-1",),
        "links": [],
        "scopes": [],
        "topics": [],
        "tags": [],
        "search": stem,
        "review": None,
        "trace": True,
        "image": False,
        **extra,
    }


def make_card(*actions):
    return {
        "run_id": "run-p3",
        "input_hash": "b" * 64,
        "result": {
            "steps": [
                {
                    "id": f"step:{i + 1}",
                    "action": act,
                    "depends_on": [f"step:{i}"] if i else [],
                }
                for i, act in enumerate(actions)
            ],
            "completeness": {"status": "analyzable"},
            "final_answer": {
                "text": "ok",
                "step_ids": [f"step:{len(actions)}"],
            },
        },
    }


def test_p2_and_p3_rule_partition_intact():
    assert len(e.P2_RULE_KEYS) == 16
    assert len(e.RULES) >= 31
    assert e.P2_RULE_KEYS < set(e.RULES)
    assert set(d.c.TOPICS) == {"基本不等式", "平面向量", "圆锥曲线"}
    assert d.c.TOPICS["基本不等式"] == "hs.inequality.am_gm"


@pytest.mark.parametrize(
    "transform,stem,step_text",
    [
        (
            "导数单调极值",
            "已知函数 $f(x)=x^3-3x$，求曲线在 $x=2$ 处的切线方程与极小值。",
            "求导得 $f'(x)=3x^2-3$，由驻点两侧递增递减得极小值并求切线斜率。",
        ),
        (
            "参变分离恒成立",
            "对任意实数 $x>0$，不等式 $e^x-\\lambda x\\ge 0$ 恒成立，求实数 $\\lambda$ 范围。",
            "因 $x>0$，分离参数等价于 $\\lambda\\le e^x/x$，构造函数求最小值得下界。",
        ),
        (
            "指对单调换底",
            "已知对数函数 $\\ln x + \\lg y$，比较 $2^a$ 与 $3^b$ 的大小。",
            "由真数大于零及换底公式化同底，利用对数单调递增得大小关系。",
        ),
        (
            "函数奇偶周期",
            "设 $f(x)$ 是定义在 $\\mathbb{R}$ 上的奇函数，且最小周期为 4，求 $f(5)$。",
            "由奇函数 $f(-x)=-f(x)$ 与周期折叠区间得 $f(5)=f(1)$。",
        ),
        (
            "三角恒等辅助角",
            "求函数 $f(x)=\\sqrt{3}\\sin 2x + \\cos 2x$ 的最小正周期与值域。",
            "由两角和辅助角公式得 $2\\sin(2x+\\pi/6)$，最小正周期为 $2\\pi/2=\\pi$，求值域。",
        ),
        (
            "正余弦定理解三角形",
            "在 $\\triangle ABC$ 中，内角对边满足 $a\\sin B=\\sqrt{3}b\\cos A$，求角 $A$。",
            "由正弦定理边化角得 $\\sin A\\sin B=\\sqrt{3}\\sin B\\cos A$，结合余弦定理核验。",
        ),
        (
            "等差等比通项求和",
            "设等差数列 $\\{a_n\\}$ 的前 $n$ 项和为 $S_n$，$a_2+a_8=10$，求 $S_9$。",
            "设公差 $d=2$，由等差对称性质与求和公式得 $S_9=45$。",
        ),
        (
            "递推累加累乘裂项",
            "已知数列 $\\{a_n\\}$ 前 $n$ 项和 $S_n$ 满足 $a_{n+1}-a_n=2n$，求通项。",
            "由 $S_n-S_{n-1}$ 相减并用累加法与裂项相消求得通项。",
        ),
        (
            "空间建系法向量",
            "在直三棱柱中，求二面角与线面角的正弦值。",
            "建立空间直角坐标系，设平面法向量由数量积 $=0$ 解出坐标。",
        ),
        (
            "线面平行垂直判定",
            "在四棱锥中，求证直线 $BE\\perp$ 平面 $ACD$。",
            "由平面内两条相交直线均与 $BE$ 垂直，按线面垂直判定定理得证。",
        ),
        (
            "圆的切线弦长圆心距",
            "已知圆 $(x-1)^2+y^2=4$ 与直线相交，求弦长与切线。",
            "读取圆心与半径 $2$，计算点到直线距离，由勾股公式求弦长。",
        ),
        (
            "排列组合分步分类",
            "求二项式 $(x+2)^{10}$ 展开式中系数最大的项及不同分配方案种数。",
            "写出通项 $\\binom{10}{k}2^k x^{10-k}$，按分类相加与分步相乘计数。",
        ),
        (
            "分布列期望条件概率",
            "求随机变量 $X$ 的分布列、数学期望与条件概率。",
            "列出分布列校验概率和，计算 $P(A\\mid B)$ 与数学期望 $E(X)$。",
        ),
        (
            "复数共轭模运算",
            "已知复数 $z$ 与虚数单位 $\\mathrm{i}$，若 $(m+\\mathrm{i})(1-\\mathrm{i})$ 为纯虚数，求实部虚部。",
            "分母同乘共轭化简，比较实部与虚部并由纯虚数条件求解。",
        ),
        (
            "集合充要条件",
            "设集合 $A,B$，若 $\\alpha$ 是 $\\beta$ 的充分条件且 $A\\subseteq B$，求参数。",
            "充分条件转化为子集 $A\\subseteq B$，比较交集与区间端点元素。",
        ),
    ],
)
def test_p3_new_transforms_candidates_evidence_and_premise(transform, stem, step_text):
    query = make_q(stem)
    fact = e.extract(query, make_card(step_text))
    assert transform in e.candidates(stem)
    assert transform in fact.routes[0].transforms
    assert d.premise(transform, stem, step_text)


@pytest.mark.parametrize(
    "stem,action,rejected_key",
    [
        (
            "已知曲线 $y=x^3/3$ 上一点 $P(2,8/3)$，求过 $P$ 点的切线斜率。",
            "设切点横坐标为 $t$，得 $t=2$ 或 $t=-1$，在 $P$ 处才特指 $4$。",
            "导数单调极值",
        ),
        (
            "若复数 $z=(m^2-4)+(m+2)i$ 是纯虚数，求 $m$。",
            "纯虚数要求实部为零且虚部不为零，排除 $-2$。",
            "复数共轭模运算",
        ),
        (
            "已知集合 $A\\subseteq B$，求实数 $m$ 范围。",
            "先讨论 $A=\\varnothing$ 空集情形，再列非空端点。",
            "集合充要条件",
        ),
        (
            "求含参等比数列前 $n$ 项和 $S_n$。",
            "分情况讨论：当公比为1即 $q=1$ 时 $S_n=na_1$。",
            "等差等比通项求和",
        ),
        (
            "已知数列前 $n$ 项和 $S_n=n^2+1$，求 $a_n$。",
            "验证 $n=1$ 时 $a_1=S_1=2$ 不满足 $n\\ge2$ 通式，故分段写出。",
            "递推累加累乘裂项",
        ),
        (
            "过点 $(2,3)$ 作圆 $(x-1)^2+y^2=1$ 的切线。",
            "点斜式只得一解，补查斜率不存在的竖直切线 $x=2$。",
            "圆的切线弦长圆心距",
        ),
    ],
)
def test_p3_new_counterexample_rejections(stem, action, rejected_key):
    out = e.rejection(stem, action)
    assert rejected_key in out


def test_controlled_alignment_basis_rejects_arbitrary_free_text():
    ref_a = s.StepRef(
        question_id="q-p3",
        question_input_hash="a" * 64,
        source_kind="processing_run",
        source_record_id="r",
        part_id="whole",
        route_id="card",
        step_id="step:1",
    )
    ref_b = ref_a.model_copy(
        update={"source_kind": "metadata_assessment", "source_record_id": "m"}
    )
    for bad_basis in ("序号对齐", "随便写的理由", "位置1对1", "step_id"):
        with pytest.raises(ValidationError):
            s.StepAlignmentMap(
                card=(ref_a,), assessment=(ref_b,), relation="1:1", basis=bad_basis
            )


def test_incremental_extract_distinguishes_direct_reuse_and_derived_recompute():
    card_unchanged = make_card("由基本不等式得 $x+y\\ge 2$，当且仅当 $x=y=1$ 取等。")
    q_unchanged = make_q(
        "已知正实数 $x,y$ 满足 $xy=1$，求 $x+y$ 最小值。", card=card_unchanged
    )
    fact_p2 = e.extract(q_unchanged, card_unchanged)
    reused, mode = d.incremental_extract_p3(
        q_unchanged, json.loads(fact_p2.model_dump_json())
    )
    assert mode == "direct_fact_reused" and reused == fact_p2

    # Simulate a P2 snapshot record that lacked P3's newly added transform/operation
    card_p3 = make_card("展开比较实部与虚部，纯虚数实部为零且虚部非零。")
    q_p3 = make_q("已知复数 $z=(m+i)(1-2i)$ 是纯虚数，求实数 $m$。", card=card_p3)
    fresh_p3 = e.extract(q_p3, card_p3)
    stale_dump = json.loads(fresh_p3.model_dump_json())
    stale_dump["card"][0]["operations"] = []
    stale_dump["routes"][0]["transforms"] = []
    recomputed, mode2 = d.incremental_extract_p3(q_p3, stale_dump)
    assert mode2 == "derived_recomputed"
    assert "共轭实部虚部" in recomputed.card[0].operations
    assert "复数共轭模运算" in recomputed.routes[0].transforms


def test_paired_interval_and_cluster_gap_classification():
    pairs = [("c1", False, True)] * 10 + [("c2", True, True)] + [("c3", False, False)]
    res = d.paired_interval(pairs)
    assert res["groups"] == 3 and res["note"] == "证据不足"
    assert abs(res["delta"] - (1 / 3)) < 1e-9

    primary, secondary = d.classify_cluster_gaps(
        [
            {
                "card": False,
                "gaps": ("无结构化解答待补",),
                "image": True,
                "review": "needs_review",
                "blocked": False,
                "hits": False,
            }
        ]
    )
    assert primary == "无结构化解答待补"
    assert "含图几何或图示条件待验" in secondary
    assert "现有知识评估处于待审状态" in secondary


def test_14109_unassigned_cluster_and_mixed_routed_member():
    q = make_q(
        "已知三角函数 $f(x)$。（1）求值域；（2）若区间恰有两个零点，求 $m$ 范围。",
        question_number=14109,
    )
    card = make_card("化简辅助角并求值域", "由周期写出零点通式", "由零点个数求范围")
    card["result"]["final_answer"]["step_ids"] = ["step:3", "step:1"]
    fact = e.extract(q, card)
    assert [x.ref.part_id for x in fact.card] == ["unassigned"] * 3
    assert fact.routes == () and fact.gaps == ("1缺明确路线", "2缺明确路线")
    unassigned = dict(
        card=True,
        unassigned_steps=True,
        has_routes=False,
        missing_part_route=True,
        gaps=fact.gaps,
        image=False,
        review=None,
        blocked=False,
        hits=False,
    )
    assert d.classify_cluster_gaps([unassigned]) == ("步骤问别或跨路线未定", [])
    routed = dict(
        unassigned,
        unassigned_steps=False,
        has_routes=True,
        missing_part_route=False,
        gaps=(),
    )
    for members in ([unassigned, routed], [routed, unassigned]):
        assert d.classify_cluster_gaps(members) == (
            "步骤问别或跨路线未定",
            ["已有解答步骤但缺转化规则命中"],
        )


@pytest.mark.parametrize(
    "signal",
    [
        {"unassigned_steps": True},
        {"has_routes": False},
        {"missing_part_route": True},
        {"gaps": ("1跨路线或问别未定",)},
    ],
)
def test_route_gap_precedes_image_review_block_and_rule_gap(signal):
    member = dict(
        card=True, gaps=(), image=True, review="needs_review", blocked=True, hits=False
    )
    primary, secondary = d.classify_cluster_gaps([member | signal])
    assert primary == "步骤问别或跨路线未定"
    assert secondary[:3] == [
        "含图几何或图示条件待验",
        "现有知识评估处于待审状态",
        "原始输入摘要待核关闭旧评估引用",
    ]
    assert ("已有解答步骤但缺转化规则命中" in secondary) == signal.get(
        "has_routes", True
    )


def test_p3_recall_covers_non_p2_chapters_and_full_denominator_kept():
    meta = {
        "roots": {"hs.derivative": "导数及应用", "hs.conic": "圆锥曲线"},
        "entries": {"hs.derivative"},
        "chapters": {"selective-2:5": "导数及其应用"},
        "volumes": {"selective-2": "选择性必修第二册"},
        "sections": {"selective-2:5.3": "导数在研究函数中的应用"},
    }
    query = make_q(
        "已知函数 $f(x)=x^3-3x$，求极值。",
        links=[("primary", "selective-2:5.3", "whole")],
        tags=["hs.derivative"],
    )
    lv = d.recall_p3(query, meta)
    assert lv[0] and "导数及应用" in lv[2] and "导数单调极值" in lv[2]

    unrecalled = make_q("阅读材料完成新定义问题。")
    f_unrec = e.extract(unrecalled)
    p_eval = d.assess_part(
        unrecalled, f_unrec.parts[0], f_unrec, set(), set(), full_controls=True
    )
    m = d.metrics(
        [
            {
                "cluster": "c-hit",
                "parts": [{**p_eval, "covered": True, "regular": True}],
                "old": None,
                "label": "中等",
                "card": True,
            },
            {
                "cluster": "c-miss",
                "parts": [p_eval],
                "old": None,
                "label": None,
                "card": False,
            },
        ]
    )
    assert m["questions"] == 2 and m["clusters"] == 2 and m["常规"]["rate"] == 0.5


def test_p3_parameter_separation_thinking():
    q_sep = make_q(
        "对任意实数 $x>0$，不等式 $e^x-\\lambda x\\ge 0$ 恒成立，求实数 $\\lambda$ 的范围。"
    )
    f_sep = e.extract(
        q_sep,
        make_card("因 $x>0$，参变分离等价于 $\\lambda\\le e^x/x$，求导得最小值 $e$。"),
    )
    sc = policy.evaluate(f_sep)
    assert sc.total is not None and sc.total.thinking in ("L3", "L4")


@pytest.fixture
def sealed_p2(tmp_path, monkeypatch):
    p2_dir = tmp_path / "p2"
    r1 = p2_dir / "重放1"
    r1.mkdir(parents=True)
    seal_dir = tmp_path / "seal"
    seal_dir.mkdir()
    (seal_dir / "seal.json").write_text('{"ok":true}\n')
    (r1 / "a.json").write_text(json.dumps({"v": 1}) + "\n")
    manifest = {
        "identical": True,
        "seal": d.c.sha(seal_dir / "seal.json"),
        "code": {"old.py": "0" * 64},
        "runs": [{"a.json": d.c.sha(r1 / "a.json")}],
    }
    (p2_dir / "重放一致性.json").write_text(json.dumps(manifest) + "\n")
    monkeypatch.setattr(d, "verify", lambda: None)
    monkeypatch.setattr(d, "BASE", seal_dir)
    monkeypatch.setattr(d, "DEST", p2_dir)
    monkeypatch.setattr(d, "P2_MANIFEST", d.c.sha(p2_dir / "重放一致性.json"))
    return r1


def test_p3_can_verify_p2_history_but_cannot_replay_it(
    sealed_p2, tmp_path, monkeypatch
):
    assert d.verify_p2_history() == sealed_p2
    dst = tmp_path / "fake_p2"
    monkeypatch.setattr(d, "roster", lambda: pytest.fail("不应读取分组"))
    monkeypatch.setattr(
        d.subprocess, "run", lambda *a, **kw: pytest.fail("不应启动重放")
    )
    with pytest.raises(ValueError, match="源码指纹不一致.*请使用 p3 入口"):
        d.replay(dst)
    assert not dst.exists()
    with pytest.raises(ValueError, match="源码指纹不一致.*请使用 p3 入口"):
        d.twice()
    assert not (d.DEST / "重放2").exists()
