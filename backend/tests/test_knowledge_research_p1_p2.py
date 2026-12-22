"""仅用合成双图和内存中的可核验数学关系，不依赖 P0 原件。"""

import gzip
import json
import socket
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from app.services.knowledge_research import (
    discovery as d,
    extraction as e,
    schemas as s,
)
from app.services.knowledge_research import difficulty_policy as policy
from app.services.metadata.matrix import matrix_label

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def prohibit_io(monkeypatch):
    import psycopg2
    import asyncpg

    def deny(*args, **kwargs):
        pytest.fail("禁止数据库或网络")

    for obj, key in (
        (psycopg2, "connect"),
        (asyncpg, "connect"),
        (socket.socket, "connect"),
        (socket, "create_connection"),
    ):
        monkeypatch.setattr(obj, key, deny)


def q(stem="已知正实数x，求x+4/x的最小值"):
    return dict(
        id="q",
        hash="a" * 64,
        stem_text=stem,
        version=1,
        occurrences=("o",),
        links=[],
        scopes=[],
        topics=[],
        tags=[],
        search=stem,
        review=None,
        trace=True,
        image=False,
    )


def card(*actions):
    return dict(
        run_id="r",
        input_hash="b" * 64,
        result=dict(
            steps=[
                dict(action=t, id=str(i), depends_on=[str(i - 1)] if i else [])
                for i, t in enumerate(actions)
            ],
            completeness={"status": "analyzable"},
            final_answer={"text": "已求得", "step_ids": [str(len(actions) - 1)]},
        ),
    )


def ref(**kw):
    return s.StepRef(
        **{
            **dict(
                question_id="q",
                question_input_hash="a" * 64,
                source_kind="processing_run",
                source_record_id="r",
                part_id="whole",
                route_id="card",
                step_id="0",
            ),
            **kw,
        }
    )


def step(key="0", parents=()):
    return s.StepFact(
        ref=ref(step_id=key),
        source_input_hash="b" * 64,
        action="代入",
        depends_on=tuple(ref(step_id=k) for k in parents),
        provenance="derived",
        direction="implies",
    )


@pytest.mark.parametrize("key", list(s.StepRef.model_fields))
def test_required_namespace(key):
    obj = ref().model_dump()
    del obj[key]
    with pytest.raises(ValidationError):
        s.StepRef(**obj)


@pytest.mark.parametrize("value", ("yes", "no", "unknown"))
def test_explicit_tri(value):
    item = s.TriBool(value=value, unknown_reason="待核" if value == "unknown" else None)
    with pytest.raises(TypeError):
        bool(item)
    with pytest.raises(ValidationError):
        s.TriBool(value=value, unknown_reason=None if value == "unknown" else "无")


@pytest.mark.parametrize(
    "key",
    ("difficulty", "level", "global_label", "family_baseline", "thinking", "score"),
)
def test_no_policy_in_facts(key):
    with pytest.raises(ValidationError):
        s.StepFact(**step().model_dump(), **{key: "L4"})


def test_dag_not_storage_order():
    steps = (step("3", ("0", "2")), step("1", ("0",)), step("2", ("1",)), step())
    assert [x.step_id for x in s.longest_chain(steps)] == ["0", "1", "2", "3"]


@pytest.mark.parametrize(
    "steps",
    [
        (),
        (step(), step()),
        (step("1", ("missing",)),),
        (step("1", ("2",)), step("2", ("1",))),
    ],
)
def test_invalid_graph(steps):
    with pytest.raises(ValueError):
        s.longest_chain(steps)


@pytest.mark.parametrize(
    "action,risk",
    [
        ("两边平方", s.Risk.POWER),
        ("除以 $k$", s.Risk.DIVIDE),
        ("同乘参数", s.Risk.SIGN),
        ("换元", s.Risk.DOMAIN),
        ("对任意实数", s.Risk.QUANTIFIER),
        ("等号何时取得", s.Risk.EXTREMUM),
        ("斜率不存在", s.Risk.GEOMETRY),
        ("利用前问", s.Risk.REUSE),
    ],
)
def test_risks_with_no_turning_points(action, risk):
    f = e.extract(q(), card(action))
    assert risk in {x.risk for x in f.card[0].checks}


@pytest.mark.parametrize(
    "action,context,expected",
    [
        ("除以 $k$", "", "unknown"),
        ("除以 $k$", r"$k\ne0$", "yes"),
        ("除以 0", "", "no"),
    ],
)
def test_divisor(action, context, expected):
    assert (
        next(x for x in e.risks(action, context) if x.risk == s.Risk.DIVIDE).legal.value
        == expected
    )


@pytest.mark.parametrize(
    "action,value",
    [
        ("两边相等", "implies"),
        ("等价于", "equivalent"),
        ("若为零则另算", "case_split"),
        ("构造见证", "construction"),
        ("回代核实", "verification"),
    ],
)
def test_direction(action, value):
    assert e.direction(action) == value


def test_same_step_name_is_not_alignment():
    f = e.extract(
        q(),
        card("苹果"),
        dict(id="a", input_hash="c" * 64, steps=[dict(id="0", action="直线方程")]),
    )
    assert [x.relation for x in f.alignment] == ["unaligned", "unaligned"]
    assert (
        f.card[0].source_input_hash
        != f.assessment[0].source_input_hash
        != f.question_input_hash
    )
    with pytest.raises(ValidationError):
        s.StepAlignmentMap(
            card=(ref(),),
            assessment=(f.assessment[0].ref,),
            relation="1:1",
            basis="step_id",
        )


@pytest.mark.parametrize(
    "left,right,relation", [(1, 1, "1:1"), (2, 1, "N:1"), (1, 3, "1:N")]
)
def test_split_join(left, right, relation):
    action = "配方得到平方项加四"
    f = e.extract(
        q(),
        card(*([action] * left)),
        dict(
            id="a",
            input_hash="c" * 64,
            steps=[dict(id=str(i), action=action) for i in range(right)],
        ),
    )
    assert len(f.alignment) == 1 and f.alignment[0].relation == relation
    assert s.QuestionFact.model_validate_json(f.model_dump_json()) == f


def test_alignment_cannot_cross_questions():
    other = ref(question_id="other", source_kind="metadata_assessment")
    with pytest.raises(ValidationError):
        s.StepAlignmentMap(
            card=(ref(),), assessment=(other,), relation="1:1", basis="匹配公式"
        )


def test_derived_chain_is_checked():
    route = e.extract(q(), card("展开", "化简")).routes[0]
    with pytest.raises(ValidationError):
        s.RouteFact(**{**route.model_dump(), "chain": (route.steps[0].ref,)})


def test_three_question_five_to_three():
    query = q(
        "已知抛物线与直线交于两点。（1）证明数量积为定值；（2）求中点的范围；（3）证明直线过定点。"
    )
    a = card(
        "（1）联立代入",
        "由韦达得到数量积",
        "（2）求中点坐标",
        "检查范围",
        "（3）直线过定点",
    )
    a["result"]["steps"][4]["depends_on"] = ["1"]
    b = dict(
        id="assess",
        input_hash="c" * 64,
        steps=[
            dict(id=str(i), action=t, depends_on=["0"] if i else [])
            for i, t in enumerate(("联立代入与韦达", "求中点坐标", "直线过定点"))
        ],
        knowledge_result=dict(
            entries=[
                dict(sub_question=str(i + 1), evidence=[{"ref": str(i)}])
                for i in range(3)
            ]
        ),
    )
    f = e.extract(query, a, b)
    assert [x.prior_parts for x in f.parts] == [(), ("1",), ("1",)]
    assert [x.relation for x in f.alignment] == ["N:1", "N:1", "1:1"]
    scenario = policy.evaluate(f)
    assert scenario.distinct_cost < scenario.raw_cost
    assert scenario.parts[-1].hinted is not None


def test_undefined_prior_object():
    f = e.extract(
        q("已知一点。（1）设 $P$ 为交点，求其坐标。（2）求 $P$ 的轨迹。"),
        card("（1）求交点", "（2）代入坐标"),
    )
    assert f.parts[1].independent.value == "no"
    assert policy.evaluate(f).parts[1].independent == "不可独立评价"


def test_no_card_remains_in_denominator():
    query = q("椭圆上有一点，求到两焦点的距离。")
    assert any(d.recall(query))
    fact = e.extract(query)
    assert fact.gaps[0] == "无结构化解答待补"
    assert policy.evaluate(fact).total is None
    item = d.assess_part(query, fact.parts[0], fact, set(e.RULES), set())
    assert not item["covered"] and item["controls"] and not item["rejected"]


@pytest.mark.parametrize(
    "role,index", [("primary", 0), ("supporting", 1), ("prerequisite", 1)]
)
def test_book_recall(role, index):
    query = q("求值")
    query["links"] = [(role, "required-2:8.2", "1")]
    assert d.recall(query)[index]


def test_missing_label_and_open_search():
    query = q("求值")
    query["search"] = r"|\vec{a}|"
    assert d.recall(query)[3]
    query["topics"] = ["圆锥曲线"]
    assert d.recall(query)[2]


@pytest.mark.parametrize("split", ("高疑待核", "常规封存", "整年封存", "验证", "任意"))
def test_closed_splits(split):
    with pytest.raises(ValueError):
        d.load(split, {})


def test_raw_filter_before_json(tmp_path, monkeypatch):
    monkeypatch.setattr(d, "BASE", tmp_path)
    with gzip.open(tmp_path / "cards.jsonl.gz", "wb") as f:
        f.write(b'invalid "question_id":"' + b"c" * 36 + b'"\n')
        f.write(
            json.dumps({"question_id": "a" * 36}, separators=(",", ":")).encode()
            + b"\n"
        )
    assert list(d.selected("cards", {"a" * 36})) == [{"question_id": "a" * 36}]


def test_lock_mutation(tmp_path):
    p = tmp_path / "rules"
    p.write_text("v1")
    token = d.freeze(tmp_path)
    d.check_lock(token)
    p.write_text("v2")
    with pytest.raises(ValueError):
        d.check_lock(token)


def test_admission():
    kwargs = dict(
        key="x",
        transform="x",
        necessary="正",
        variable="k",
        reversible=(),
        non_equivalent=(),
        boundary="零",
        counterexamples=(ref(question_id="neg"),),
        structures=("甲", "乙", "丙"),
        source_groups=("a", "b"),
        independently_checked=s.YES,
        status="reusable",
        evidence=tuple(ref(question_id=i) for i in "abc"),
    )
    assert s.FamilyEntry(**kwargs).status == "reusable"
    for k, v in [
        ("structures", ("a", "a", "b")),
        ("source_groups", ("x",)),
        ("counterexamples", ()),
        ("independently_checked", s.UNKNOWN),
        ("counterexamples", (ref(question_id="a"),)),
    ]:
        with pytest.raises(ValidationError):
            s.FamilyEntry(**{**kwargs, k: v})


def test_choice_no_splicing_and_all_ties():
    f = e.extract(q(), card("展开", "代入", "通分化简"))
    r = f.routes[0]
    a = r.model_copy(update=dict(route_id="ordinary", domains=("三角", "向量")))
    b = r.model_copy(update=dict(route_id="simple", domains=(), ordinary=False))
    tie = a.model_copy(update=dict(route_id="second"))
    value = policy.evaluate(
        SimpleNamespace(question_id="q", parts=f.parts, routes=(b, tie, a))
    )
    assert value.parts[0].selected == "ordinary"
    assert value.parts[0].ties == ("ordinary", "second")
    assert value.total == policy.grade(policy.measure(a))
    assert value.total.knowledge != "L0"


def test_copy_unavailable_and_zero_division():
    assert policy.measure(e.extract(q(), card("誊写代入式")).routes[0]).cost == 0
    assert policy.evaluate(e.extract(q(), card("除以 0"))).total is None


def test_counterexample_needs_reason():
    assert "椭圆焦点定和" in e.rejection("双曲线焦点", "右支上作差")
    assert not e.rejection("双曲线焦点", "")
    assert "椭圆焦点定和" in d.controls("双曲线焦点")


def test_cluster_weight_not_occurrences():
    pairs = [("a", True)] * 50 + [("b", False)]
    value = d.interval(pairs)
    assert value["rate"] == 0.5 and value["groups"] == 2 and value["note"] == "证据不足"
    assert d.interval(list(reversed(pairs))) == value
    assert d.interval([])["rate"] is None


def test_confusion_includes_no_output():
    stats = d.histogram([(None, None), ("简单", None), ("中等", "较难")])
    assert stats["new"]["未判"] == 2 and stats["matrix"]["中等"]["较难"] == 1


@pytest.mark.parametrize("thinking", range(5))
@pytest.mark.parametrize("cost", [0, 1, 4, 12, 30])
def test_matrix(thinking, cost):
    burden = policy.Burden(
        frozenset((str(i), "代入") for i in range(cost)), frozenset(), thinking, 0, 1, 0
    )
    g = policy.grade(burden)
    assert g.label == matrix_label(g.knowledge, g.computation, g.thinking)


def test_action_granularity():
    f = e.extract(
        q(), card("设直线，联立代入，检查判别式，由韦达取和，代换目标，化简并回代验根")
    )
    assert {
        "设直线",
        "合并方程",
        "代入",
        "判别式检查",
        "韦达取和",
        "目标量代换",
        "合并化简",
        "回代验根",
    } <= set(f.card[0].operations)
    assert len(e.ATOMS) >= 40


def test_reject_inventory_before_reading_mixed_evidence(tmp_path):
    with pytest.raises(ValueError, match="归纳"):
        d.inventory(tmp_path, {"q": {"split": "开发回归"}})
    assert not list(tmp_path.iterdir())


def test_seal_is_first_gate(monkeypatch, tmp_path):
    events = []

    def bad_seal(base):
        events.append("seal")
        raise ValueError("损坏")

    monkeypatch.setattr(d.c, "verify_seal", bad_seal)
    monkeypatch.setattr(d, "roster", lambda: pytest.fail("不应读取分组"))
    with pytest.raises(ValueError, match="损坏"):
        d.replay(tmp_path / "out")
    assert events == ["seal"] and not (tmp_path / "out").exists()


def test_two_methods_keep_separate_graphs():
    a = card("方法一：配方求最小值", "方法二：用坐标求垂足")
    a["result"]["steps"][1]["depends_on"] = []
    f = e.extract(q(), a)
    assert len(f.routes) == 2
    assert all(len(r.steps) == 1 for r in f.routes)
    assert f.routes[0].approach != f.routes[1].approach
    a["result"]["steps"][1]["depends_on"] = ["0"]
    bad = e.extract(q(), a)
    assert len(bad.routes) == 1 and any("跨路线" in x for x in bad.gaps)


def test_same_name_alternative_source_is_not_a_dependency():
    f = e.extract(q(), card("代入条件", "求根并回代"))
    route = f.routes[0]
    foreign = ref(source_record_id="foreign")
    altered = route.steps[1].model_copy(update={"depends_on": (foreign,)})
    with pytest.raises(ValidationError):
        s.RouteFact(**{**route.model_dump(), "steps": (route.steps[0], altered)})


def test_formula_rewrite_swap():
    grades = []
    for expression in ("3x^2+y^2", "x^2+3y^2"):
        f = e.extract(
            q("实数x,y满足xy=1，求" + expression + "的最小值"),
            card("两项均为正，基本不等式给出下界", "取等时回代检验"),
        )
        assert "定积求和" in f.routes[0].transforms
        grades.append(policy.evaluate(f).total)
    assert grades[0] == grades[1] and grades[0] is not None


def test_projection_derivation_is_bound_to_stem_and_source():
    text = r"已知向量 $|\vec a|=1$，$\vec a\cdot\vec b=\sqrt{5}$，对任意实数t，$|\vec b-t\vec a|\geq 3$成立，求$|\vec b|$的最小值"
    fact = e.extract(q(text), card("模平方配方", "最小值在垂足处达到"))
    assert len(fact.routes) == 2
    alternative = fact.routes[1]
    assert "√14" in alternative.answer and alternative.basis
    assert all(x.ref.source_kind == "research_derivation" for x in alternative.steps)
    restricted = e.extract(
        q(text.replace("任意实数t", "任意正数t")), card("模平方配方")
    )
    assert len(restricted.routes) == 1


@pytest.mark.parametrize("value", ["0", "0。", "$0$", " 0，"])
def test_explicit_zero_endings(value):
    assert policy.evaluate(e.extract(q(), card("除以" + value))).total is None


def test_no_recommendation_and_silence_count_against_coverage():
    query = q("双曲线焦点所对应的距离")
    fact = e.extract(query)
    p = d.assess_part(query, fact.parts[0], fact, set(), set())
    out = d.metrics([dict(cluster="g", parts=[p], old=None, label=None, card=False)])
    assert out["全体"]["rate"] == 0 and out["反例"]["rate"] == 0
    assert out["未推荐"]["rate"] == 1 and out["首推"]["rate"] is None
    assert out["沙盒分布"]["未判"]["rate"] == 1


@pytest.mark.parametrize(
    "stem,actions",
    [
        (
            "已知函数 $f(x)=mx-\\ln x$。（1）当 $m=1$ 时，求切线方程；（2）求 $m$ 的值；（3）在（1）的条件下，求 $\\lambda$ 的取值范围。",
            [
                ("$m=1$ 时求导得切线方程", []),
                ("分类讨论求 $m$", []),
                ("沿用 $m=1$ 分离参数求 $\\lambda$ 范围", ["0"]),
            ],
        ),
        (
            "已知抛物线 $x^2=2py$ 与圆。（1）若抛物线的焦点与圆心重合，求抛物线方程；（2）求 $p$ 范围；（3）在（1）的条件下，求弦 $AB$ 的长。",
            [
                ("焦点与圆心重合得 $p=2$，方程 $x^2=4y$", []),
                ("联立判别公共点个数得 $p\\ge1$", []),
                ("第(3)问由第(1)问知焦点、圆心同为 $F=(0,1)$，由焦半径求弦长", ["0"]),
            ],
        ),
        (
            "已知双曲线 $C$。（1）若双曲线的离心率为 $\\sqrt{2}$ 且正三角形高确定，求 $C$ 的方程；（2）若 $a=1$ 求 $b$；（3）在（1）的条件下，求面积倒数和最小值。",
            [
                ("由正三角形高与离心率得 $x^2/4-y^2/4=1$", []),
                ("第（2）问 $a=1$ 由正弦定理求 $b$", []),
                ("第（3）问由（1）得 $x^2-y^2=4$，化渐近线坐标求最值", ["0"]),
            ],
        ),
        (
            "已知双曲线 $\\Gamma$。（1）若 $\\vec{d}=(2,\\sqrt{3})$ 是渐近线方向向量，求夹角；（2）求方程；（3）在(1)的条件下，且 $|A_1A_2|=4$，判断圆是否恒过定点。",
            [
                ("（1）由方向向量得 $b/a=\\sqrt3/2$，数量积求夹角", []),
                ("（2）代入弦长求双曲线方程", []),
                ("（3）由 $2a=4$ 与（1）的 $b/a=\\sqrt3/2$ 得方程并验证定点", ["0"]),
            ],
        ),
    ],
)
def test_prior_condition_borrowing_blocks_independent_grade(stem, actions):
    raw_steps = [
        dict(id=str(i), action=act, depends_on=deps)
        for i, (act, deps) in enumerate(actions)
    ]
    c_obj = dict(
        run_id="r",
        input_hash="b" * 64,
        result=dict(
            steps=raw_steps,
            completeness={"status": "analyzable"},
            final_answer={"text": "ok", "step_ids": ["0", "1", "2"]},
        ),
    )
    fact = e.extract(q(stem), c_obj)
    assert fact.parts[2].independent.value == "no"
    ev = policy.evaluate(fact)
    assert ev.parts[2].independent == "不可独立评价"
    assert ev.parts[2].hinted is not None


def test_shared_step_with_prior_local_hypothesis_marks_pending_without_stem_clause():
    stem = "已知函数 $f(x)=a\\ln(x+1)+x^2/2-x$。（1）当 $a=1$ 时，求切线方程；（2）求函数极值点。"
    c_obj = dict(
        run_id="r",
        input_hash="b" * 64,
        result=dict(
            steps=[
                dict(
                    id="0", action="（1）求导得通式，当 $a=1$ 时求切线", depends_on=[]
                ),
                dict(
                    id="1", action="（2）按参数 $a$ 分类讨论导数零点", depends_on=["0"]
                ),
            ],
            completeness={"status": "analyzable"},
            final_answer={"text": "ok", "step_ids": ["0", "1"]},
        ),
    )
    fact = e.extract(q(stem), c_obj)
    assert fact.parts[1].independent.value == "unknown"
    ev = policy.evaluate(fact)
    assert ev.parts[1].independent == "待核"
    assert ev.parts[1].hinted is not None


def test_retrospective_first_part_citation_does_not_steal_second_part_steps():
    stem = "在三棱锥中。（1）证明：$BE\\perp$ 平面 $ACD$；（2）若二面角大小为 $\\pi/3$，求线面角正弦值最大值。"
    c_obj = dict(
        run_id="r",
        input_hash="b" * 64,
        result=dict(
            steps=[
                dict(id="s1", action="等腰三角形中 $BE\\perp AD$", depends_on=[]),
                dict(
                    id="s2",
                    action="作平行线得 $BE\\perp$ 平面 $ACD$",
                    depends_on=["s1"],
                ),
                dict(id="s3", action="由二面角得等边三角形边长关系", depends_on=[]),
                dict(
                    id="s4",
                    action="第一问已证 $E$ 为垂足，故正射影为 $EF$，只需使 $EF$ 最小",
                    depends_on=["s2", "s3"],
                ),
                dict(
                    id="s5",
                    action="求得线面角正弦值最大值为 $\\sqrt{6/7}$",
                    depends_on=["s4"],
                ),
            ],
            completeness={"status": "analyzable"},
            final_answer={"text": "ok", "step_ids": ["s2", "s5"]},
        ),
    )
    fact = e.extract(q(stem), c_obj)
    assert [x.ref.part_id for x in fact.card] == ["1", "1", "2", "2", "2"]
    assert fact.parts[0].prior_parts == ()
    assert fact.parts[1].prior_parts == ("1",)


def test_reversed_final_step_ids_rejected_without_future_part_dependency():
    stem = "已知三角函数 $f(x)$。（1）若 $\\omega=1$，求值域；（2）若最小正周期为 $\\pi$ 且恰有两个零点，求 $m$ 范围。"
    c_obj = dict(
        run_id="r",
        input_hash="b" * 64,
        result=dict(
            steps=[
                dict(
                    id="s1",
                    action="化简辅助角公式，当 $\\omega=1$ 时求得值域",
                    depends_on=[],
                ),
                dict(
                    id="s2",
                    action="由周期得 $\\omega=1$ 并写出零点通式",
                    depends_on=["s1"],
                ),
                dict(id="s3", action="由区间恰含两零点得 $m$ 范围", depends_on=["s2"]),
            ],
            completeness={"status": "analyzable"},
            final_answer={"text": "ok", "step_ids": ["s3", "s1"]},
        ),
    )
    fact = e.extract(q(stem), c_obj)
    assert all(x.ref.part_id == "unassigned" for x in fact.card)
    assert fact.routes == ()
    assert fact.parts[0].prior_parts == ()
    assert policy.evaluate(fact).total is None


def test_schema_forbids_future_part_in_prior_parts():
    base = e.extract(
        q("已知条件。（1）求值；（2）证明结论。"),
        card("（1）代入求值", "（2）化简证明"),
    )
    bad_part0 = base.parts[0].model_copy(update={"prior_parts": ("2",)})
    with pytest.raises(ValidationError, match="禁止后问充当前问依赖"):
        s.QuestionFact(**{**base.model_dump(), "parts": (bad_part0, base.parts[1])})
