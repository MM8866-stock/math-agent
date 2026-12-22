"""P4 纯离线边界与合成闭环。所有登记和持久化只指向 tmp_path。"""

from __future__ import annotations

from contextlib import closing
import json
import math
import socket
import sqlite3

import pytest
from app.services.knowledge_research import rounds as r

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    import psycopg2
    import asyncpg

    def deny(*args, **kwargs):
        pytest.fail("禁止网络或数据库")

    for obj, key in [
        (socket.socket, "connect"),
        (socket, "create_connection"),
        (psycopg2, "connect"),
        (asyncpg, "connect"),
    ]:
        monkeypatch.setattr(obj, key, deny)
    monkeypatch.setattr(r, "DEST_P4", tmp_path / "result")
    monkeypatch.setattr(r, "GLOBAL", tmp_path / "global.json")
    monkeypatch.setattr(r, "P3", tmp_path / "p3")
    monkeypatch.setattr(r.d, "BASE", tmp_path / "seal")
    monkeypatch.setattr(r.d, "P0", tmp_path / "p0")
    monkeypatch.setattr(r.d, "DEST", tmp_path / "p2")
    monkeypatch.setattr(r.d, "DEST_P3", tmp_path / "p3")
    monkeypatch.setattr(r.c, "OUT", tmp_path / "history")
    r.DEST_P4.mkdir()


def test_budget_caps_urgent_and_rollover():
    tasks = [
        dict(id=str((t, n)), track=t, family=str(n % 17))
        for t in range(5)
        for n in range(60)
    ]
    out = r.allocate(tasks)
    assert out["spent"] == [30, 25, 20, 15, 10] and not out["remaining"]
    assert max(out["family_units"].values()) <= 10
    ties = [dict(x, family="集中") for x in tasks]
    assert len(r.allocate(ties)["tasks"]) == 10
    assert len(r.allocate([dict(x, urgent=True) for x in ties])["tasks"]) == 100
    extra = r.allocate([x for x in tasks if x["track"] > 0])
    assert extra["spent"][0] == 0 and sum(extra["spent"]) == 100
    assert len({x["id"] for x in extra["tasks"]}) == 100
    assert max(r.allocate(tasks, 70)["family_units"].values()) <= 7


def question(action="竖直线 $x=3$，其斜率不存在。"):
    q = dict(
        id="q",
        hash="a" * 64,
        version=1,
        stem_text="求这条直线的斜率。",
        occurrences=("occ",),
        image=False,
        scopes=[],
        trace=True,
        review=None,
    )
    card = dict(
        run_id="run",
        input_hash="b" * 64,
        result=dict(
            steps=[dict(id="s", action=action, depends_on=[])],
            completeness={"status": "analyzable"},
            final_answer=dict(text="ok", step_ids=["s"]),
        ),
    )
    return q, r.e.extract(q, card)


def test_real_path_counterexample_disables_chain_and_preserves_others():
    _, fact = question()
    w = r.vertical_witness(fact.card[0])
    assert w["points"] == [[3, 0], [3, 1]] and len(w["ref"]) == 7
    assert r.vertical_witness(question("竖直线 x=3.5，不取整。")[1].card[0]) is None
    stable = r.chain("other", 1)
    candidate = dict(
        key=r.SLOPE,
        evidence=[dict(number=1, cluster="one")],
        template=r.TEMPLATES[r.SLOPE],
    )
    with closing(sqlite3.connect(":memory:")) as db:
        store = r.RuleStore(db)
        out = r.refute(
            store,
            candidate,
            [dict(**w, cluster="two", number=2)],
            stable,
            {"passed": True},
        )
        assert out["after"] == stable and out[
            "candidate_evidence_and_counterexample_numbers"
        ] == [1, 2]
        assert set(out["tombstones"]) == set(r.chain(r.SLOPE, 1))
        assert store.state()[1] == stable | r.chain(r.SLOPE, 2)
        with pytest.raises(sqlite3.IntegrityError, match="墓碑"):
            store.switch("late", out["before"])
        assert store.state()[0] == "candidate_v2"
        with pytest.raises(RuntimeError, match="没有独立真实反例"):
            r.refute(
                r.RuleStore(sqlite3.connect(":memory:")),
                candidate,
                [],
                stable,
                {"passed": True},
            )


def test_sqlite_rollback_and_reopening(tmp_path):
    p = tmp_path / "local.sqlite"
    assert r.drill(p)["sequence"] == ["v_stable", "v_faulty", "v_stable"]
    with closing(sqlite3.connect(p)) as db:
        store = r.RuleStore(db)
        assert store.state()[0] == "v_stable"
        assert db.execute("SELECT count(*) FROM tombstones").fetchone() == (4,)
        assert db.execute("SELECT count(*) FROM versions").fetchone() == (2,)
        with pytest.raises(sqlite3.IntegrityError):
            store.switch("v_faulty")
        with pytest.raises(RuntimeError):
            store.switch("v_stable", expected="stale")
        assert store.state()[0] == "v_stable"


def metrics():
    return {k: dict(rate=0.25, groups=30) for k in (*r.METRICS, "跨章常规", "跨章首推")}


@pytest.mark.parametrize(
    "changed", ["常规", "跨章常规", "跨章首推", "反例", "分母", "缺失"]
)
def test_joint_circuit_breaker(changed):
    a = metrics()
    b = metrics()
    if changed == "分母":
        b["跨章首推"]["groups"] = 29
    elif changed == "缺失":
        b["跨章常规"]["rate"] = None
    else:
        b[changed]["rate"] += 0.01
    out = r.breaker(1, int(changed == "反例"), a, b, 3, 4)
    assert out["streak"] == 0 and out["state"] == "active"
    if changed in ("分母", "缺失"):
        assert out["transfer"] == "证据不足"
    first = r.breaker(0, 0, a, a, 3, 4)
    assert first["state"] == "active" and first["streak"] == 1
    assert (
        r.breaker(first["streak"], 0, a, a, 3, 4)["state"]
        == "paused_by_circuit_breaker"
    )


def test_exclusive_global_registration_and_local_conflict(tmp_path):
    dst = r.DEST_P4
    inputs = ("a" * 64, "b" * 64, "c" * 64)
    entry = r.register_once(dst, r.GLOBAL, *inputs)
    assert r.read(dst / r.LOCAL) == r.read(r.GLOBAL) == entry
    other = tmp_path / "second"
    other.mkdir()
    for folder in (dst, other):
        with pytest.raises(RuntimeError, match="拒绝二次"):
            r.register_once(folder, r.GLOBAL, *inputs)
    assert not (other / r.LOCAL).exists()
    fresh = tmp_path / "fresh"
    with pytest.raises(RuntimeError):
        r.register_once(dst, fresh, *inputs)
    assert fresh.exists()
    with pytest.raises(RuntimeError):
        r.register_once(other, fresh, *inputs)


def test_loop_mismatch_prevents_registration(monkeypatch):
    dst = r.DEST_P4
    for i in (1, 2):
        p = dst / f"重放{i}"
        p.mkdir()
        r.c.save(p / r.LOCK, dict(x=i))
    monkeypatch.setattr(r, "verify_all_history", lambda: {})
    monkeypatch.setattr(
        r, "roster", lambda _: {str(i): dict(cluster=i) for i in range(2524)}
    )
    monkeypatch.setattr(r.d, "table", lambda *args: pytest.fail("禁止提前读取"))
    with pytest.raises(RuntimeError, match="双种子"):
        r.evaluation_input(r.HOLD)
    assert not r.GLOBAL.exists() and not (dst / r.LOCAL).exists()


def test_interruption_is_fail_closed(monkeypatch):
    monkeypatch.setattr(
        r, "roster", lambda _: {str(i): dict(cluster=i) for i in range(2524)}
    )
    monkeypatch.setattr(r, "verify_loops", lambda _: dict(lock="c" * 64))
    r.d.BASE.mkdir()
    r.c.save(r.d.BASE / "seal.json", {})

    def crash(*args):
        assert r.GLOBAL.exists() and (r.DEST_P4 / r.LOCAL).exists()
        raise InterruptedError

    monkeypatch.setattr(r.d, "table", crash)
    with pytest.raises(InterruptedError):
        r.evaluation_input(r.HOLD)
    with pytest.raises(RuntimeError, match="拒绝二次"):
        r.evaluation_input(r.HOLD)


def test_clopper_pearson_exact_and_union():
    assert r.clopper_pearson_upper(0, 598) <= 0.005 < r.clopper_pearson_upper(0, 597)
    assert r.clopper_pearson_upper(5, 5) == 1
    assert r.clopper_pearson_upper(1, 2) == pytest.approx(math.sqrt(0.95))
    assert 0 < r.clopper_pearson_upper(1, 598) < r.clopper_pearson_upper(2, 598) < 1
    groups = {
        "a": [["简单", "较难", None]],
        "b": [["简单", None, None]],
        "c": [["简单"] * 3],
        "d": [["中等"] * 3, ["较难"] * 3],
    }
    out = r.stability(groups, 3)
    assert (out["serious"], out["undetermined"], out["same_grade"], out["union"]) == (
        1,
        1,
        2,
        2,
    )
    assert out["upper95"] == r.clopper_pearson_upper(2, 4)


@pytest.mark.parametrize(
    "k,n,alpha", [(-1, 1, 0.05), (2, 1, 0.05), (0, 0, 0.05), (0, 1, 0), (0, 1, 1)]
)
def test_invalid_confidence_inputs(k, n, alpha):
    with pytest.raises(ValueError):
        r.clopper_pearson_upper(k, n, alpha)


def test_only_proven_equivalence_counts():
    rows = {
        k: dict(number=n, cluster="g", label="简单")
        for k, n in zip("ab", (22976, 22727), strict=True)
    }
    edge = dict(a="a", b="b", basis="规范化题面一致")
    assert r.twins([edge], rows)["pairs"] == 0
    out = r.twins([dict(edge, basis="设计2.2变量互换等价")], rows)
    assert out["rate"] == 1 and out["groups"] == 1 and "证据不足" in out["status"]


def test_old_assessment_pair_blocked():
    a = json.dumps(dict(state="一致", original="待核", id="k"))
    b = json.dumps(dict(state="一致", original="一致", id="d"))
    assert r.audit_refs(dict(knowledge=a, difficulty=b)) == (
        dict(k_blocked=True, d_blocked=False, blocked=True),
        dict(knowledge=None, difficulty=None),
    )


def test_mining_and_full_denominator():
    q, fact = question("直线斜率为3，故 y=3x+2。")
    parts = r.profile(q, fact, False, (set(), set()))
    hit = parts[0]["hits"][r.SLOPE]
    pos, risks = synthetic_support(hit)
    assert (
        r.mine({r.SLOPE: dict(list(pos.items())[:2])}, risks)[r.SLOPE]["status"]
        == "observation"
    )
    assert (
        r.mine(
            {r.SLOPE: {i: dict(x, source_groups=["same"]) for i, x in pos.items()}},
            risks,
        )[r.SLOPE]["status"]
        == "observation"
    )
    assert r.mine({r.SLOPE: pos})[r.SLOPE]["status"] == "observation"
    unverified = {k: dict(x, premise_verified=False) for k, x in pos.items()}
    assert r.mine({r.SLOPE: unverified}, risks)[r.SLOPE]["status"] == "observation"
    rules = r.mine({r.SLOPE: pos}, risks)
    assert rules[r.SLOPE]["status"] == "reusable"
    rows = [
        dict(cluster="g", parts=parts, roots=["a", "b"], card=True),
        dict(
            cluster="g2", parts=[dict(parts[0], hits={}, cues=[])], roots=[], card=False
        ),
    ]
    assert r.aggregate(rows, rules)["常规"]["rate"] == 0.5
    assert r.aggregate(rows, rules)["missing"] == 1
    out = r.paired(rows, rules)
    assert (
        out["常规"]["delta"] == 0.5
        and out["全体"]["groups"] == 2
        and out["首推"]["delta"] is None
    )


def synthetic_holdout(monkeypatch, overlap=True):
    # 两个主记录，一个有解答、一个待核无卡。用真正的提取、评测、配对统计与报告代码。
    q, _ = question()
    attrs = dict(
        stem_text=q["stem_text"],
        options_json=[],
        formulas=[],
        figures=[],
        version=1,
        knowledge_review_status=None,
    )
    questions = [dict(attrs, id=k, question_number=i) for i, k in enumerate("ab", 1)]
    groups = {k: dict(cluster=k, number=str(i)) for i, k in enumerate("ab", 1)}
    no_ref = json.dumps(dict(state="无指针"))
    old = json.dumps(dict(state="一致", original="待核", id="old"))
    card_hash = r.c.digest({"snapshot": 1})
    audits = [
        dict(
            id=k,
            cluster=k,
            number=str(i),
            dataset=r.HOLD,
            knowledge=no_ref if k == "a" else old,
            difficulty=old if k == ("b" if overlap else "a") else no_ref,
            question_input_hash="a" * 64,
            eligible_source="True",
            card_valid=str(k == "a"),
            links="[]",
            topics="[]",
            card_run="run",
            card_hash=card_hash,
        )
        for i, k in enumerate("ab", 1)
    ]
    cards = [
        dict(
            question_id="a",
            status="ready",
            owner="a",
            run_id="run",
            projection_hash=card_hash,
            input_hash=card_hash,
            input_snapshot={"snapshot": 1},
            result=dict(
                steps=[dict(id="s", action="直线斜率为3，故 y=3x+1。", depends_on=[])],
                completeness={"status": "analyzable"},
                final_answer=dict(text="3", step_ids=["s"]),
            ),
        )
    ]
    tables = {
        "题目与来源核验": audits,
        "题次与分组": [dict(id=k, question_id=k) for k in "ab"],
        "同场对应及已证等价": [],
    }

    def selected(name, ids):
        assert r.GLOBAL.exists() and any(
            (r.DEST_P4 / n).exists() for n in (r.LOCAL, r.RESUME)
        )
        if name == "assessments":
            assert not ids
        return {"questions": questions, "cards": cards, "assessments": []}[name]

    monkeypatch.setattr(r.d, "selected", selected)
    monkeypatch.setattr(r.d, "table", lambda name, *args: tables[name])
    monkeypatch.setattr(r, "roster", lambda split: groups)
    monkeypatch.setattr(r, "p3_policy", lambda: (set(), set()))
    monkeypatch.setattr(
        r.d,
        "catalog_meta",
        lambda: dict(roots={f"hs.{i}": str(i) for i in range(14)}, chapters={}),
    )
    monkeypatch.setattr(r, "HOLD_CLUSTERS", 2)
    r.d.BASE.mkdir()
    r.c.save(r.d.BASE / "seal.json", {})


def synthetic_loop(monkeypatch, overlap=True):
    synthetic_holdout(monkeypatch, overlap)
    root = r.DEST_P4 / "重放1"
    root.mkdir()
    dev = dict(questions=935, assertions=10, twins=dict(rate=1.0))
    r.c.save(root / r.LOCK, dict(code={}, seal="s", development=dev, rules={}))
    proof = dict(lock=r.c.sha(root / r.LOCK))
    r.c.save(r.DEST_P4 / r.PROOF, proof)
    monkeypatch.setattr(r, "run_loops", lambda: proof)
    monkeypatch.setattr(r, "verify_loops", lambda dst: proof)
    scores = dict(
        metrics=metrics(),
        Δ_prev={"常规": 0.0},
        Δ_p3={"常规": 0.0},
        new_counterexamples=0,
        rechecked_boundaries=0,
        falsification_checked_clusters=2,
        falsification_checked_steps=3,
        state="active",
        transfer="可判",
    )
    r.c.save(
        root / "每轮评测汇总.json",
        dict(
            stopped_reason="candidate_exhausted",
            rounds=[
                dict(round=1, discovery=metrics(), validation={"完整路线增量": scores})
            ],
        ),
    )
    r.c.save(
        root / "真实反例与反向回滚.json",
        dict(
            counterexamples=[
                dict(number=33, ref=dict(part_id="1", step_id="s"), equation="x=3")
            ],
            claim_v1="v1",
            claim_v2="v2",
            unaffected=1,
            retained=1,
        ),
    )
    return proof


@pytest.mark.parametrize("overlap", [True, False])
def test_synthetic_blind_execution_and_summary_only(monkeypatch, overlap):
    synthetic_loop(monkeypatch, overlap)
    r.finish()
    summary = r.read(r.DEST_P4 / r.SUMMARY)
    assert summary["p4"]["questions"] == 2 and summary["p4"]["missing"] == 1
    assert summary["k_blocked"] == summary["d_blocked"] == 1
    assert summary["inter_blocked"] == int(overlap)
    assert summary["blocked"] == summary["union_blocked"] == 2 - int(overlap)
    assert len(summary["domains"]) == 14
    assert summary["grades"]["replay"]["conservative"]["undetermined"] == 1
    assert summary["paid_three_runs_upper"] is None and summary["whole_year"] == 0
    assert not list(r.DEST_P4.glob("*.jsonl"))
    for name in (r.SUMMARY, r.TITLE, "重放一致性.json"):
        text = (r.DEST_P4 / name).read_text()
        assert (
            "求这条直线" not in text
            and "故 y=3x+1" not in text
            and "question_id" not in text
        )
    with pytest.raises(RuntimeError, match="拒绝二次"):
        r.finish()


def test_oracle_rejects_modified_freeze_before_read(tmp_path, monkeypatch):
    p = tmp_path / "candidate.json"
    r.c.save(p, dict(rules={}, code={}))
    monkeypatch.setattr(r, "evaluation_input", lambda *_: pytest.fail("不应读取验证"))
    with pytest.raises(RuntimeError, match="快照变化"):
        r.validation_oracle()(p, "bad")


def test_disjoint_and_stale_dependency():
    graph = r.chain("a", 1) | r.chain("b", 1)
    graph["joint"] = ["a/family@v1", "b/family@v1"]
    graph["more"] = ["joint"]
    active, removed = r.cascade(graph, "a/claim@v1")
    assert active == r.chain("b", 1) and len(removed) == 6


@pytest.mark.parametrize("key", list(r.TEMPLATES))
def test_positive_negative_guards(key):
    template = r.TEMPLATES[key]
    assert r.action_matches(template, template["positive"])
    assert not r.action_matches(template, template["negative"])


def test_replay_comparison_includes_non_lock_files():
    dst = r.DEST_P4
    for seed in (1, 2):
        directory = dst / f"重放{seed}"
        directory.mkdir()
        r.c.save(directory / r.LOCK, {"a": 1})
        (directory / "extra").write_bytes(b"123")
    proof = r.compare_loops(dst)
    assert proof["identical"] and proof["files"] == 2
    (dst / "重放2" / "extra").write_bytes(b"124")
    with pytest.raises(RuntimeError, match="内容不一致"):
        r.compare_loops(dst)


def test_deactivated_rules_cannot_serve_from_snapshots():
    key = r.SLOPE
    graph = r.chain(key, 2)
    pos, risks = synthetic_support()
    candidate = r.mine({key: pos}, risks)[key]
    snapshot = dict(
        graph=graph,
        tombstones=list(r.chain(key, 1)),
        rules={key: dict(candidate, version=2, revision={"version": 2})},
    )
    assert r.serving_rules(snapshot) == snapshot["rules"]
    with pytest.raises(RuntimeError, match="禁用节点复活"):
        r.serving_rules(dict(snapshot, graph=graph | r.chain(key, 1)))
    with pytest.raises(RuntimeError, match="依赖不全"):
        r.serving_rules(dict(snapshot, graph={}))
    with pytest.raises(RuntimeError, match="禁用凭据"):
        r.serving_rules(dict(snapshot, tombstones=[]))


def test_offline_ledger_race_single_winner(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    def attempt(i):
        dst = tmp_path / f"run{i}"
        dst.mkdir()
        try:
            r.register_once(dst, r.GLOBAL, "p0", "hold", "freeze")
        except RuntimeError:
            return False
        return True

    with ThreadPoolExecutor(max_workers=4) as pool:
        assert sum(pool.map(attempt, range(8))) == 1
    winners = list(tmp_path.glob("run*/" + r.LOCAL))
    assert len(winners) == 1 and r.read(winners[0]) == r.read(r.GLOBAL)


def test_group_means_and_first_recommendation_denominators():
    k = r.SLOPE
    part = dict(
        regular=True,
        first=None,
        covered=False,
        precision=False,
        controls=[],
        prompts=[k],
        hits={k: dict(pattern="p", premise_verified=True)},
    )
    ungraded = dict(part, prompts=[], hits={})
    rows = [
        dict(cluster="a", parts=[part] * 5, roots=[], card=True),
        dict(cluster="b", parts=[ungraded], roots=[], card=False),
    ]
    rules = {
        k: dict(status="reusable", patterns=["p"], recommendation={"enabled": True})
    }
    for status, verified in [("observation", True), ("reusable", False)]:
        rejected = r.aggregate(
            [
                dict(
                    rows[0],
                    parts=[
                        dict(
                            part, hits={k: dict(pattern="p", premise_verified=verified)}
                        )
                    ],
                )
            ],
            {k: dict(rules[k], status=status)},
        )
        assert rejected["常规"]["success"] == rejected["首推"]["groups"] == 0
        assert rejected["未推荐"]["rate"] == 1
    result = r.aggregate(rows, rules)
    assert result["常规"]["rate"] == 0.5 and result["常规"]["success"] == 5
    assert result["首推"]["rate"] == 1
    pairs = r.paired(rows, rules)
    assert pairs["首推"]["groups"] == 0 and pairs["全体"]["groups"] == 2
    assert pairs == r.paired(list(reversed(rows)), rules)


def test_verification_ignores_unregistered_extra_syntax_only_in_old_history(
    monkeypatch,
):
    nine = {
        k: str(k)
        for k in (
            "rounds.py",
            "discovery.py",
            "schemas.py",
            "extraction.py",
            "difficulty_policy.py",
            "matrix.py",
            "evaluation.py",
            "corpus.py",
            "__init__.py",
        )
    }
    monkeypatch.setattr(r.d, "fingerprints", lambda: nine)
    assert r.p4_fingerprints() == nine
    monkeypatch.setattr(r.d, "fingerprints", lambda: nine | {"extra.py": "x"})
    with pytest.raises(RuntimeError, match="源码集合异常"):
        r.p4_fingerprints()


def synthetic_support(hit=None):
    _, fact = question()
    w = r.vertical_witness(fact.card[0])
    hit = hit or dict(pattern="p", premise_verified=True)
    pos = {
        str(i): dict(
            hit,
            number=i,
            cluster=str(i),
            ref=dict(w["ref"], question_id=f"q{i}"),
            source_groups=[str(i)],
            structure=str(i),
        )
        for i in range(3)
    }
    return pos, {r.SLOPE: [dict(w, cluster="other", number=4)]}


@pytest.mark.parametrize("clusters,steps", [(0, 0), (0, 3), (2, 0)])
def test_no_falsification_no_streak(clusters, steps):
    a = metrics()
    assert r.breaker(1, 0, a, a, clusters, steps)["streak"] == 0
    assert r.breaker(1, None, a, a, 3, 4)["streak"] == 0


def test_falsification_real_steps_and_repeated_boundary():
    _, fact = question()
    row = dict(number=123, cluster="first", scan_steps=[("直线", fact.card[0])])
    seen = set()
    first = r.falsification_scan([row, row], [r.SLOPE, r.VECTOR], seen)
    assert first[r.SLOPE]["new_counterexamples"] == 1
    assert first["完整路线增量"]["falsification_checked_steps"] == 1
    assert first[r.VECTOR]["new_counterexamples"] is None
    assert first[r.VECTOR]["falsification_checked_clusters"] == 0
    assert first[r.SLOPE]["checks"][0]["ref"] == fact.card[0].ref.model_dump()
    second = r.falsification_scan([row], [r.SLOPE], seen)
    assert second[r.SLOPE]["new_counterexamples"] == 0
    fresh = fact.card[0].model_copy(
        update={"ref": fact.card[0].ref.model_copy(update={"question_id": "q2"})}
    )
    third = r.falsification_scan(
        [dict(row, cluster="second", scan_steps=[("直线", fresh)])], [r.SLOPE], seen
    )
    assert third[r.SLOPE]["new_counterexamples"] == 1
    assert third[r.SLOPE]["checks"][0]["cluster"] == "second"
    assert (
        r.falsification_scan([], [r.SLOPE], seen)[r.SLOPE]["new_counterexamples"]
        is None
    )


def test_vector_binding_excludes_projection_and_range():
    template = r.TEMPLATES[r.VECTOR]
    projection = r"正交投影分解 $\mathbf v_i\cdot\mathbf v_j=a_i a_j+b_i b_j$"
    setup = r"取 A 为原点，沿三棱建系，点积 $(2,2,0)\cdot(x-2,y,z)=2(x+y)-4$。"
    check = "沿棱移动时 y=z=0，点积取遍 [-4,0]，故范围为 [-4,4]。"
    assert r.action_matches(template, setup)
    for action in (
        projection,
        check,
        r"正交投影 $v_i\cdot v_j=a_i a_j$",
        "斜基下" + setup,
        r"(1,2)\cdot(1,2,3)=5",
    ):
        assert not r.action_matches(template, action)
    assert not r.applicable(r.VECTOR, "向量采用非正交基", setup)
    _, fact = question(setup)
    route = fact.routes[0]
    st = route.steps[0]

    def step(i, action):
        return st.model_copy(
            update={
                "operations": ("数量积展开",),
                "action": action,
                "ref": st.ref.model_copy(update={"step_id": f"step:{i}"}),
            }
        )

    route = route.model_copy(
        update={"steps": (step(1, setup), step(2, projection), step(3, check))}
    )
    part = fact.parts[0].model_copy(update={"condition": "正方体中求向量数量积范围"})
    _, hits = r.signals(fact.model_copy(update={"routes": (route,)}), part)
    assert (
        hits[r.VECTOR]["ref"]["step_id"] == "step:1"
        and hits[r.VECTOR]["premise_verified"]
    )


def test_premise_and_algebra_guards():
    assert not r.applicable(r.SLOPE, "竖直直线", "直线 y=3x+1 的斜率为3")
    assert not r.action_matches(r.TEMPLATES[r.SLOPE], "y=3x+1，斜率为2")
    assert not r.applicable(
        r.COUNTING, "有放回随机抽取", r"等可能无序组合有 \binom53=10 种"
    )
    assert not r.action_matches(
        r.TEMPLATES[r.COUNTING], r"等可能无序组合有 \binom53=11 种"
    )
    for stem in ("方程ax^2+x+1=0的两根", "方程x^2+2x+1=0的两根"):
        assert not r.applicable(r.VIETA, stem, "由韦达得x_1+x_2=-1")
    assert r.applicable(r.VIETA, "方程x^2+x+1=0的两根", "由韦达得x_1+x_2=-1")
    assert not r.applicable(r.ATTAIN, "求最值", "等号在 x=1 可取")


def test_next_action_distinguishes_missing_rules_and_cards():
    assert r.next_action("已有解答步骤但缺转化规则命中") == "待授权转化规律研究"
    assert r.next_action("无结构化解答待补") == "待授权补卡"
    assert "补卡" not in r.next_action("步骤问别或跨路线未定")


@pytest.fixture
def recovery(monkeypatch):
    proof = synthetic_loop(monkeypatch)
    archive = r.DEST_P4 / r.ARCHIVE
    archive.mkdir()
    r.register_once(
        archive,
        r.GLOBAL,
        r.c.sha(r.d.BASE / "seal.json"),
        r.c.digest(r.roster(r.HOLD)),
        "old",
    )
    r.c.save(
        archive / "终验中断核验.log",
        dict(
            lock_sha256="old",
            status="BLOCKED",
            stage="evaluation_input",
            holdout_measurement_completed=False,
            registered=True,
        ),
    )
    monkeypatch.setattr(r, "ARCHIVE_DIGEST", r.c.digest(r.hashes(archive)))
    monkeypatch.setattr(r, "ORIGINAL_LEDGER", r.c.sha(r.GLOBAL))
    for p in archive.iterdir():
        p.chmod(0o400)
    archive.chmod(0o500)
    try:
        yield dict(
            approved=True,
            scope="p4.resume.once",
            reviewer="synthetic",
            audit_id="tmp",
            final_freeze_lock_sha256=proof["lock"],
        )
    finally:
        archive.chmod(0o700)
        for p in archive.iterdir():
            p.chmod(0o600)


def test_controlled_recovery_once_and_disclosure(recovery):
    r.resume_authorized_holdout(recovery)
    assert r.c.sha(r.GLOBAL) == r.ORIGINAL_LEDGER
    assert r.read(r.DEST_P4 / r.RESUME)["approval"] == recovery
    assert not (r.DEST_P4 / r.LOCAL).exists()
    summary = r.read(r.DEST_P4 / r.SUMMARY)
    assert summary["input_readings"] == 2 and summary["completed_evaluations"] == 1
    assert "共两次输入读取" in (r.DEST_P4 / r.TITLE).read_text()
    with pytest.raises(RuntimeError, match="二次恢复"):
        r.resume_authorized_holdout(recovery)


def test_recovery_unauthorized_or_tampered(recovery, monkeypatch):
    monkeypatch.setattr(r, "roster", lambda *_: pytest.fail("未授权不得读取分区"))
    for spec in (
        None,
        {},
        dict(recovery, approved=False),
        dict(recovery, reviewer=" "),
        dict(recovery, final_freeze_lock_sha256="old"),
    ):
        with pytest.raises(RuntimeError, match="授权"):
            r.resume_authorized_holdout(spec)
    log = r.DEST_P4 / r.ARCHIVE / "终验中断核验.log"
    log.chmod(0o600)
    log.write_text("{}")
    log.chmod(0o400)
    with pytest.raises(RuntimeError, match="归档摘要"):
        r.resume_authorized_holdout(recovery)
    assert not (r.DEST_P4 / r.RESUME).exists()


def test_recovery_interruption_fails_closed(recovery, monkeypatch):
    def crash(*args):
        assert (r.DEST_P4 / r.RESUME).exists()
        raise InterruptedError

    monkeypatch.setattr(r.d, "table", crash)
    with pytest.raises(InterruptedError):
        r.resume_authorized_holdout(recovery)
    with pytest.raises(RuntimeError, match="二次恢复"):
        r.resume_authorized_holdout(recovery)
    assert (
        r.c.sha(r.GLOBAL) == r.ORIGINAL_LEDGER and not (r.DEST_P4 / r.SUMMARY).exists()
    )


def test_no_synthetic_admission_and_no_idle_rounds():
    pos, risks = synthetic_support()
    fake = {r.SLOPE: [dict(risks[r.SLOPE][0], synthetic=True)]}
    assert r.mine({r.SLOPE: pos}, fake)[r.SLOPE]["status"] == "observation"
    a = metrics()
    unmeasured = r.breaker(1, 0, a, a)
    assert r.stop_reason([], unmeasured) == "candidate_exhausted"
    paused = r.breaker(1, 0, a, a, 1, 2)
    assert r.stop_reason(["queued"], paused) is None
    assert r.stop_reason([], paused) == "paused_by_circuit_breaker"


def test_previously_known_controls_do_not_count_as_new_findings():
    card = question("有放回抽取，有序对共有16个。")[1].card[0]
    extra = question("各组合并非等可能，不能直接用组合数作分母。")[1].card[0]
    extra = extra.model_copy(
        update={"ref": extra.ref.model_copy(update={"question_id": "extra"})}
    )
    seen = {(r.COUNTING, r.c.digest(card.ref.model_dump()))}
    sample = [
        dict(cluster="a", number=1, scan_steps=[("随机抽取", card)]),
        dict(cluster="b", number=2, scan_steps=[("随机抽取", extra)]),
    ]
    out = r.falsification_scan(sample, [r.COUNTING], seen)[r.COUNTING]
    assert (
        out["falsification_checked_clusters"] == out["falsification_checked_steps"] == 2
    )
    assert out["rechecked_boundaries"] == out["new_counterexamples"] == 1
    assert [x["new"] for x in out["checks"]] == [False, True]


@pytest.mark.parametrize("flags", [(True, False, True), (True, True, False)])
def test_wrong_dimension_totals_or_bad_union_are_rejected(flags):
    with pytest.raises(RuntimeError, match="待核"):
        r.audit_counts(
            {"q": dict(zip(("k_blocked", "d_blocked", "blocked"), flags, strict=True))}
        )


def test_recovery_rejects_changed_original_global_ledger(
    recovery, monkeypatch, tmp_path
):
    monkeypatch.setattr(r, "roster", lambda *_: pytest.fail("账本失配不得读取分区"))
    assert r.GLOBAL == tmp_path / "global.json"
    (tmp_path / "global.json").write_text(json.dumps(dict(r.read(r.GLOBAL), pid=-1)))
    with pytest.raises(RuntimeError, match="原始排他"):
        r.resume_authorized_holdout(recovery)
    assert not (r.DEST_P4 / r.RESUME).exists()


def test_recovery_rejects_changed_roster_before_content(recovery, monkeypatch):
    groups = r.roster(r.HOLD)
    groups["a"]["number"] = "9"
    monkeypatch.setattr(r.d, "table", lambda *_: pytest.fail("样本失配禁止读取"))
    with pytest.raises(RuntimeError, match="首次登记样本"):
        r.resume_authorized_holdout(recovery)
    assert not (r.DEST_P4 / r.RESUME).exists()


def test_recovery_requires_both_frozen_replays(recovery, monkeypatch):
    def mismatch(*args):
        raise RuntimeError("双种子内容不一致")

    monkeypatch.setattr(r, "verify_loops", mismatch)
    monkeypatch.setattr(r, "roster", lambda *_: pytest.fail("冻结失配不得读取分区"))
    with pytest.raises(RuntimeError, match="双种子"):
        r.resume_authorized_holdout(recovery)
    assert not (r.DEST_P4 / r.RESUME).exists()
