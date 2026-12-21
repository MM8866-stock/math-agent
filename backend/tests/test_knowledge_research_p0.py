"""纯合成 P0 验证，无数据库 fixture、无正式题文。"""

import gzip
from hashlib import sha256
from itertools import combinations
import json

import pytest

from app.services.knowledge_research import corpus as c
from app.services.knowledge_research import evaluation as ev
from app.services.questions.merge_identity import identity

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    import psycopg2
    import socket
    import asyncpg

    def denied(*args, **kwargs):
        pytest.fail("离线单测禁止连接数据库或网络")

    monkeypatch.setattr(psycopg2, "connect", denied)
    monkeypatch.setattr(asyncpg, "connect", denied)
    monkeypatch.setattr(socket.socket, "connect", denied)


def question():
    return dict(
        id="x",
        subject="math",
        question_type="choice",
        stem_text="求 $x$ 的值",
        options_json={
            "options": [{"label": "A", "text": "1"}, {"label": "B", "text": "2"}]
        },
        formulas=None,
        solution_text="计算",
        answer_text="A",
        content_provenance={},
        version=5,
        current_knowledge_assessment_id="a",
        knowledge_applicability="current",
    )


def test_card_source_hash_is_not_current_ai_text():
    q = question()
    q["content_provenance"]["solution"] = {
        "source": "ai_generated",
        "content_hash": sha256("计算".encode()).hexdigest(),
    }
    payload = c.card_input(q, [])
    assert payload["solution_text"] is None
    h = c.digest(payload)
    r = dict(
        valid=True,
        owner="x",
        status="ready",
        input_snapshot=payload,
        input_hash=h,
        projection_hash=h,
    )
    assert c.check_card(q, r, [])["card_valid"]
    q["solution_text"] = "另解"
    state = c.check_card(q, r, [])
    assert state["ready"] and not state["card_valid"]
    assert not c.check_card(q, dict(r, owner="y"), [])["ready"]
    assert not c.check_card(q, dict(r, projection_hash="bad"), [])["card_valid"]


def test_metadata_scope_and_version_are_separate():
    q = question()
    payload = dict(c.card_input(q, []), schema_version=1, course_scope="hs_required")
    h = c.digest(payload)
    a = dict(
        id="a",
        owner="x",
        question_id="x",
        source="model",
        question_version=2,
        course_scope="hs_required",
        input_snapshot=payload,
        status="succeeded",
        input_hash=h,
        run_hash=h,
        original_hash=None,
        run_id="m",
        version_key="v",
    )
    check = c.check_assessment(q, "knowledge", a, [], {})
    assert check["state"] == "一致" and check["delta"] == 3
    assert (
        c.check_assessment(
            q, "knowledge", dict(a, course_scope="hs_required_plus_selective"), [], {}
        )["state"]
        == "待核"
    )
    assert (
        c.check_assessment(q, "knowledge", dict(a, owner="other"), [], {})["state"]
        == "待核"
    )
    assert (
        c.check_assessment(q, "knowledge", dict(a, input_hash="bad"), [], {})["state"]
        == "待核"
    )


def test_identity_preserves_images_options_and_end():
    q = question()
    assert identity(q, ()) != identity(q, ((None, "sha"),))
    assert identity(q, ()) != identity(
        dict(q, options_json={"options": list(reversed(q["options_json"]["options"]))}),
        (),
    )
    assert identity(dict(q, stem_text="字" * 800 + "甲"), ()) != identity(
        dict(q, stem_text="字" * 800 + "乙"), ()
    )
    assert identity(dict(q, stem_text="如图"), ()) is None


def test_chain_and_equivalence():
    links = {
        a: dict(merged_into_id=b) for a, b in (("a", "b"), ("b", "c"), ("c", None))
    }
    assert set(ev.roots(links).values()) == {"c"}
    links["c"]["merged_into_id"] = "a"
    with pytest.raises(ValueError):
        ev.roots(links)
    facts = {
        x: dict(identity=y)
        for x, y in zip("abcde", ["k", "k", "other", None, None], strict=True)
    }
    groups = ev.strong_groups(facts, [("b", "c", "同场对应")])
    assert groups["a"] == groups["b"] == groups["c"]
    assert groups["d"] != groups["e"]


@pytest.mark.parametrize(
    "title,bad",
    [
        ("2025年上海春季高考练习数学试题", True),
        ("2027年上海市春季高考数学仿真模拟卷", True),
        ("2026年高考上海卷数学高考真题（网络 收集版）", False),
    ],
)
def test_identity_gate(title, bad):
    p = dict(
        id="p", paper_title=title, exam_year=int(title[:4]), source_external_id="123"
    )
    record = c.classify(p, {i: str(i) for i in range(1, 22)})
    assert record["suspect"] == bad and not record["eligible"]
    assert record["pre_isolation_candidate"] != bad
    assert not c.classify(p, {i: str(i) for i in range(1, 21)})["eligible"]


def test_no_replacement_for_contaminated_year():
    pair = [dict(year=2026, eligible=True, season=s, id=s, dev=0) for s in ("春", "秋")]
    assert ev.select_year(pair, set()) == 2026
    assert ev.select_year(pair, {"春"}) is None
    pair[0]["dev"] = 1
    assert ev.select_year(pair, set()) is None
    assert ev.select_year(pair[1:], set()) is None


def test_strata_repeat_and_ratios():
    groups = [str(i) for i in range(100)]
    a = ev.stratify({"a": groups[:37], "b": groups[37:]})
    assert a == ev.stratify({"b": groups[37:][::-1], "a": groups[:37][::-1]})
    assert c.dist(a.values()) == {"发现": 70, "验证": 20, "常规封存": 10}


def test_weak_edges_do_not_merge_and_leak_fails():
    f = {q: dict(identity=q) for q in "abc"}
    group = ev.strong_groups(f, [])
    weak = [("a", "b", 0.96), ("b", "c", 0.91)]
    assert len(set(group.values())) == 3
    out, leaks, _ = ev.partition(f, {}, group, weak, {"a"}, set(), set("abc"))
    assert out == {"a": "开发回归", "b": "高疑待核", "c": "高疑待核"} and not any(
        leaks.values()
    )
    with pytest.raises(ValueError):
        ev.validate(group, dict(out, c="验证"), weak, {"a"}, set(), set())
    with pytest.raises(ValueError):
        ev.validate(
            {"a": "a", "b": "a"},
            {"a": "发现", "b": "常规封存"},
            [],
            set(),
            set(),
            set(),
        )
    with pytest.raises(ValueError):
        ev.partition(f, {}, group, [], {"a"}, {"a"}, set())


def test_annual_all_copies_and_near_screen():
    group = {"a": "a", "b": "a", "c": "c"}
    out, _, _ = ev.partition({}, {}, group, [], set(), {"a"}, {"c"})
    assert out["a"] == out["b"] == "整年封存"
    assert ev.near_pairs(dict(a="同一题干", b="同一题干", c="同一题干"), group) == [
        ("a", "c", 1.0),
        ("b", "c", 1.0),
    ]


def test_d2_protects_even_consistent_groups():
    lineage = {str(n): dict(question_number=n, merged_into_id=None) for n in ev.CASES}
    lineage.update(
        {x: dict(question_number=-i, merged_into_id=None) for i, x in enumerate("abcd")}
    )
    data = {
        "merge": {},
        "d2": {
            "same": [dict(id=x, levels=["L1"] * 3, label="简单") for x in "ab"],
            "diff": [
                dict(id="c", levels=["L1"] * 3, label="简单"),
                dict(id="d", levels=["L4"] * 3, label="极难"),
            ],
        },
    }
    protected, audit = ev.historical(data, lineage, ev.roots(lineage), set(lineage))
    assert all("d2" in protected[x] for x in "abcd")
    assert [(x["dimension_diff"], x["label_diff"]) for x in audit[-2:]] == [
        (False, False),
        (True, True),
    ]
    data["d2"]["diff"][1]["label"] = "简单"
    with pytest.raises(ValueError, match="查表"):
        ev.historical(data, lineage, ev.roots(lineage), set(lineage))


def test_missing_1977_year_uses_title_without_changing_source():
    p = dict(
        id="p",
        paper_title="1977年上海卷数学（文）",
        exam_year=None,
        source_external_id="a",
    )
    record = c.classify(p, {1: "q"})
    assert record["year"] == 1977 and record["season"] == "冬季统一考试"
    assert not record["eligible"] and p["exam_year"] is None


def test_repeated_question_in_one_paper_keeps_both_occurrences(monkeypatch, tmp_path):
    monkeypatch.setattr(ev, "CASES", ())
    occurrences = [
        dict(
            id=str(i),
            paper_id="p",
            question_id="q",
            source_order=i,
            question_no=str(i),
            candidate_id=None,
            linked_by_job_id=None,
        )
        for i in (1, 2)
    ]
    monkeypatch.setattr(c, "rows", lambda k: occurrences if k == "occurrences" else [])
    facts = {
        "q": dict(
            id="q",
            number=1,
            identity="key",
            eligible_source=True,
            papers=["p"],
            grade="高三",
            stage=None,
            material="none",
            image=False,
            parts=False,
            topics=[],
        )
    }
    stats = c.organize(
        facts,
        {"p": dict(id="p", exam_type="一模", exam_year=2025)},
        {"q": dict(question_number=1, merged_into_id=None)},
        dict(merge={}, d2={}, ids={}, historical_groups=0),
        {"q": "合成题"},
        tmp_path,
    )
    group = stats["10隔离"]["sets"]["发现"]
    assert (
        group["groups"],
        group["questions"],
        group["papers"],
        group["occurrences"],
    ) == (1, 1, 1, 2)
    assert group["types"] == {"一模": 2}


@pytest.mark.parametrize(
    "a,b",
    [
        (r"求 $x=\underline{\quad\quad\quad}$．", r"求$x=\underline{\qquad}$。"),
        (r"求$y=\underline{\hspace{2cm}}$。", "求 y=____."),
        (r"若$a>0$，则$a=(\quad)$。", "若a>0,则a=（　　）．"),
        (r"$\left(\frac{1}{x}+3x^{2}\right)^{6}$。", r"$(\dfrac{1}{x}+3x^2)^6$."),
        (
            "问：甲。乙．丙，丁、戊；己！？【“好”】‘是’",
            "问:甲.\n乙.丙,丁,戊;己!?[\"好\"]'是'",
        ),
        (r"$\displaystyle x\, + y\;\! =\textstyle a_{1}\ $", "x+y=a_1"),
        (r"$\sqrt{5}\quad + a_{i}$", r"\sqrt5+a_i"),
    ],
)
def test_research_key_layout_and_legacy_options(a, b):
    left = dict(question(), stem_text=a, options_json=["$1$", " 2 "])
    right = dict(question(), stem_text=b)
    assert ev.visible_key(left, ()) == ev.visible_key(right, ())
    assert ev.visible_key(left, ()) != ev.visible_key(
        dict(right, options_json=["2", "1"]), ()
    )
    assert ev.visible_key(left, ((None, "a"),)) != ev.visible_key(right, ((None, "b"),))
    assert ev.near_pairs({"a": a, "b": b}, {"a": "a", "b": "b"}) == [("a", "b", 1.0)]


@pytest.mark.parametrize(
    "a,b",
    [
        (r"x_{12}", r"x_12"),
        (r"x_{1}", "x1"),
        (r"\underline{x}", "___"),
        (r"\leftarrow", "arrow"),
        (r"\sin x", r"\sinx"),
        ("a-b", "a+b"),
        (r"x_{i+1}", r"x_i+1"),
    ],
)
def test_semantic_symbols_remain_distinct(a, b):
    assert ev.normalize(a) != ev.normalize(b)


def test_exact_prefix_matches_exhaustive_threshold_with_rare_differences():
    # 120 个互异片段，两侧各 12 个独有片段，旧 12 个锚点没有交集。
    common = "".join(chr(0x4E00 + i) for i in range(112))
    text = {
        str(i): common + "".join(chr(0x5300 + 20 * i + j) for j in range(12))
        for i in range(4)
    }
    text.update(
        {
            "short1": "求：值",
            "short2": "求:值",
            "below": text["0"] + "长" * 40,
            "smaller": common,
        }
    )
    canonical = {i: ev.normalize(v) for i, v in text.items()}
    bags = {i: ev.grams(t) for i, t in canonical.items()}
    expected = {
        (a, b)
        for a, b in combinations(sorted(text), 2)
        if 20 * len(bags[a] & bags[b]) >= 9 * (len(bags[a]) + len(bags[b]))
    }
    pairs = list(ev.exact_pairs(canonical, {i: i for i in text}))
    assert ("0", "1", 0.9) in pairs and ("short1", "short2", 1.0) in pairs
    assert {(a, b) for a, b, _ in pairs} == expected
    assert len(pairs) == len(expected)


def test_edition_pairing_ignores_permuted_order():
    facts = {i: dict(identity=k) for i, k in zip("abcdef", "123425", strict=True)}
    pairs, missing = ev.edition_matches(
        {1: "a", 2: "b", 3: "c"}, {1: "d", 2: "a", 3: "e"}, facts
    )
    assert pairs == [(1, 2, "a", "a"), (2, 3, "b", "e")]
    assert missing == {"c", "d"}
    groups = ev.strong_groups(facts, [(a, b, "已核") for _, _, a, b in pairs])
    assert groups["a"] != groups["d"] and groups["b"] == groups["e"]


@pytest.mark.parametrize(
    "year,season", [(2021, "春"), (2022, "秋"), (2023, "春"), (2026, "秋")]
)
def test_current_era_and_unverified_transcription(year, season):
    p = dict(
        id="p",
        paper_title=f"{year}年上海{season}季高考数学试题（网络收集版）",
        exam_year=year,
        source_external_id="e",
    )
    orders = {i: str(i) for i in range(1, 22)}
    record = c.classify(p, orders)
    assert ("双新" in record["era"]) == (year >= 2023)
    assert not record["eligible"] and "待核" in record["status"]
    verified = c.classify(dict(p, official_text_verified=True), orders)
    assert verified["eligible"] == (year >= 2023)
    pair = [dict(record, id=s, season=s, eligible=True, dev=0) for s in ("春", "秋")]
    assert ev.select_year(pair, set()) is None
    assert ev.select_year([dict(r, status="逐题已核") for r in pair], set()) == (
        year if year >= 2023 else None
    )


def test_original_precedes_reverse_and_preserves_source_checks():
    q = question()
    payload = dict(c.card_input(q, []), schema_version=1, course_scope="hs_required")
    h = c.digest(payload)
    a = dict(
        id="a",
        owner="x",
        question_id="x",
        source="model",
        question_version=4,
        course_scope="hs_required",
        input_snapshot=payload,
        status="succeeded",
        input_hash=h,
        run_hash=h,
        original_hash=h,
        run_id="m",
        version_key="v",
    )
    card = dict(
        original_hash=h,
        result=dict(applied_fields=["solution_text"]),
        input_snapshot={"solution_text": None},
    )
    assert c.check_assessment(q, "knowledge", a, [], card)["original"] == "一致"
    assert (
        c.check_assessment(q, "knowledge", dict(a, original_hash="missing"), [], card)[
            "original"
        ]
        == "待核"
    )
    assert (
        c.check_assessment(q, "knowledge", dict(a, run_hash="changed"), [], card)[
            "state"
        ]
        == "待核"
    )
    old = c.digest(dict(payload, solution_text=None))
    assert (
        c.check_assessment(
            q,
            "knowledge",
            dict(a, original_hash=old),
            [],
            dict(card, original_hash=old),
        )["original"]
        == "一致"
    )


@pytest.fixture
def frozen(tmp_path, monkeypatch):
    monkeypatch.setattr(c, "OUT", tmp_path)
    base = tmp_path / "冻结"
    base.mkdir()
    q = dict(
        question(),
        question_number=1,
        stage=None,
        grade="高三",
        figures=[],
        current_knowledge_assessment_id=None,
        current_difficulty_assessment_id=None,
        knowledge_review_status=None,
        difficulty_review_status=None,
        difficulty_applicability=None,
    )
    lineage = [dict(id=str(n), question_number=n, merged_into_id="x") for n in ev.CASES]
    lineage[0]["merged_into_id"] = lineage[1]["id"]
    lineage.append(dict(id="x", question_number=1, merged_into_id=None))
    tables = dict(
        questions=[q],
        lineage=lineage,
        papers=[dict(id="p", exam_year=2024, exam_type="一模")],
        occurrences=[
            dict(
                q,
                id="o",
                question_id="x",
                paper_id="p",
                source_order=1,
                question_no="1",
                candidate_id="c",
                linked_by_job_id="j",
            )
        ],
    )
    for name in c.SNAPSHOT_TABLES:
        with gzip.open(base / (name + ".jsonl.gz"), "xt", encoding="utf8") as f:
            for row in tables.get(name, []):
                f.write(c.encode(row) + "\n")
    c.save(base / "high_school_math_v1.json", {"entries": []})
    c.save(base / "sh_hs_math_v1.json", {"nodes": []})
    c.save(
        base / "snapshot.json",
        {"files": {p.name: {"sha256": c.sha(p)} for p in base.iterdir()}},
    )
    c.save(base / "history.json", dict(merge={}, d2={}, ids={}, historical_groups=0))
    c.seal(base)
    return base


@pytest.mark.parametrize(
    "filename",
    [
        "snapshot.json",
        "history.json",
        "questions.jsonl.gz",
        "seal.json",
        "sh_hs_math_v1.json",
    ],
)
def test_seal_tamper_and_exclusive_create(frozen, filename):
    path = frozen / filename
    before = path.read_bytes()
    with pytest.raises(FileExistsError):
        c.seal(frozen)
    with pytest.raises(FileExistsError):
        c.save(path, {"changed": True})
    assert path.read_bytes() == before
    path.chmod(0o600)
    if filename == "seal.json":
        doc = json.loads(before)
        doc["files"]["history.json"] = "0" * 64
        path.write_text(json.dumps(doc))
    else:
        path.write_bytes(before + b" ")
    with pytest.raises(ValueError):
        c.replay(frozen.parent / "failed")
    assert not (frozen.parent / "failed").exists()


def test_process_replay_is_identical(frozen):
    c.run_twice()
    proof = json.loads((frozen.parent / "重放一致性.json").read_text())
    a, b = proof["runs"]
    assert a["pid"] != b["pid"] and (a["seed"], b["seed"]) == ("1", "2")
    assert a["outputs"] == b["outputs"] and len(a["outputs"]) == 22
    for key in a["outputs"]:
        assert (frozen.parent / "重放1" / key).read_bytes() == (
            frozen.parent / "重放2" / key
        ).read_bytes()


def test_matrix_row_break_is_not_tex_spacing():
    assert ev.normalize(r"\begin{pmatrix}0&1\\1&1\end{pmatrix}") == ev.normalize(
        r"\begin{pmatrix} 0 & 1 \\ 1 & 1 \end{pmatrix}"
    )
    assert ev.normalize(r"a\\ f(x)") == ev.normalize(r"a\\f(x)")
    assert ev.normalize(r"a\\ f(x)") != ev.normalize(r"a\ f(x)")


@pytest.mark.parametrize(
    "symbol,names",
    [
        ("≥", "ge geq geqslant"),
        ("≤", "le leq leqslant"),
        ("≠", "ne neq"),
        ("≈", "approx"),
        ("≡", "equiv"),
        ("∥", "parallel"),
        ("⊥", "perp"),
        ("×", "times"),
        ("·", "cdot"),
        ("±", "pm"),
        ("∞", "infty"),
        ("∅", "emptyset varnothing"),
        ("∈", "in"),
        ("∉", "notin"),
        ("⊂", "subset"),
        ("⊆", "subseteq"),
        ("⊃", "supset"),
        ("⊇", "supseteq"),
        ("∪", "cup"),
        ("∩", "cap"),
        ("∀", "forall"),
        ("∃", "exists"),
        ("→", "to rightarrow"),
        ("⇒", "Rightarrow"),
        ("⇔", "Leftrightarrow iff"),
        ("…", "cdots ldots dots"),
        ("|", "mid vert lvert rvert"),
        ("‖", "Vert |"),
    ],
)
def test_math_aliases_in_stem_and_ordered_options(symbol, names):
    literal = dict(question(), stem_text=f"若 a{symbol}b", options_json=[symbol, "2"])
    for name in names.split():
        command = "\\" + name
        variant = dict(
            question(), stem_text=f"若 $a {command} b$", options_json=[command, "2"]
        )
        assert ev.visible_key(variant, ()) == ev.visible_key(literal, ())
        assert ev.visible_key(variant, ()) != ev.visible_key(
            dict(literal, options_json=["2", symbol]), ()
        )


def test_complex_unit_and_set_builder_aliases():
    for forms in [
        [
            r"求复数 $5+2\mathrm{i}$ 的模",
            "求复数5+2i的模",
            r"求复数 $5+2\mathit{i}$ 的模",
        ],
        [
            r"取 $\{ x\mid x\ge 3\}$",
            r"取 $\left\{x\vert x\geq 3\right\}$",
            r"取 $\bigl\{x｜x≥3\bigr\}$",
            r"取 \{x|x\geqslant 3\}",
        ],
    ]:
        facts = {
            n: {"identity": ev.visible_key(dict(question(), stem_text=s), ())}
            for n, s in enumerate(forms)
        }
        assert len(set(ev.strong_groups(facts, []).values())) == 1


@pytest.mark.parametrize(
    "first,second",
    [
        (r"\Bigl(\tfrac{1}{2}\Bigr)", r"(\frac{1}{2})"),
        (r"\dbinom{n}{2}+\tbinom{n}{k}", r"\binom{n}{2}+\binom{n}{k}"),
        (r"\operatorname{arccos} x+\mathrm{e}^x\textrm{d}x", r"\arccos x+e^xdx"),
        (r"\text{若}x\not\in A", "若x∉A"),
        (r"\lim\limits_{x\to\infty}", r"\lim_{x→∞}"),
        (r"\Gamma+\pi+\Delta", "Γ+π+Δ"),
    ],
)
def test_typography_aliases(first, second):
    assert ev.normalize(first) == ev.normalize(second)


@pytest.mark.parametrize(
    "a,b",
    [
        (r"\mathbf{v}", "v"),
        (r"\mathbb{R}", "R"),
        (r"\operatorname{f}", "f"),
        (r"\mathrm{AB}", "AB"),
        (r"\vec{x}", r"\overrightarrow{x}"),
        (r"\bar{x}", r"\overline{x}"),
    ],
)
def test_uncertain_formatting_only_quarantines(a, b):
    assert ev.normalize(a) != ev.normalize(b)
    assert ev.near_pairs({"a": a, "b": b}, {"a": "a", "b": "b"}) == [("a", "b", 1.0)]


@pytest.mark.parametrize(
    "a,b",
    [
        (r"\subset", r"\subseteq"),
        (r"\vert", r"\Vert"),
        (r"\in", r"\infty"),
        (r"\to", r"\Rightarrow"),
        (r"\geq", r"\leq"),
        (r"\geqslantx", "≥x"),
        (r"\mathbb{N}", r"\mathbb{R}"),
        (r"\arccos x", r"\cos x"),
        (r"\sin\mathrm{x}", r"\sinx"),
        (r"\cap", r"\cup"),
    ],
)
def test_math_aliases_preserve_distinctions(a, b):
    assert ev.normalize(a) != ev.normalize(b)


def test_skeleton_complete_scan_and_exact_inclusive_threshold():
    texts = {
        "a": r"\mathbf{abc}defg123",
        "b": r"\mathrm{abc}defg456",
        "c": "abcdef3456",
        "d": "abc",
        "e": "abcdefg123",
        "f": "a1b2c3d4e5",
    }
    anchors = {"a", "c"}
    expected = []
    for i in anchors:
        for j in texts:
            left, right = ev.skeleton(texts[i]), ev.skeleton(texts[j])
            row = [0] * (len(right) + 1)
            for x in left:
                prev, row = row, [0]
                for k, y in enumerate(right):
                    row.append(prev[k] + 1 if x == y else max(row[-1], prev[k + 1]))
            score = 2 * row[-1] / (len(left) + len(right))
            if score >= 0.7:
                expected.append((i, j, round(score, 6)))
    assert ("a", "b", 0.7) in expected
    assert ev.skeleton_pairs(texts, anchors) == sorted(expected)
    with pytest.raises(ValueError, match="空骨架"):
        ev.skeleton_pairs({"x": r"\sqrt{}"}, {"x"})


def test_minutes_not_strongly_merged_with_minimum_operator():
    assert ev.normalize(r"t(\mathrm{min})") == ev.normalize(r"t(\text{min})")
    assert ev.normalize(r"\mathrm{min}") != ev.normalize(r"\min")
    assert ev.near_pairs({"a": r"\text{min}", "b": r"\min"}, {"a": "a", "b": "b"}) == [
        ("a", "b", 1.0)
    ]


@pytest.mark.parametrize(
    "a,b",
    [
        (r"\frac14", r"\frac{1}{4}"),
        (r"\dfrac1{x}", r"\frac{1}{x}"),
        (r"\vec x", r"\vec{x}"),
        (r"\sqrt x", r"\sqrt{x}"),
    ],
)
def test_optional_brace_pairs_are_weak_only(a, b):
    assert ev.normalize(a) != ev.normalize(b)
    assert ev.near_pairs({"a": a, "b": b}, {"a": "a", "b": "b"}) == [("a", "b", 1.0)]
    assert ev.relaxed_key(r"\vec{x}") != ev.relaxed_key(r"\vecx")
    assert ev.relaxed_key(r"\frac{12}{3}") != ev.relaxed_key(r"\frac{1}{23}")


def test_both_skeleton_channels_quarantine_without_changing_identity():
    texts = {
        "a": r"\begin{pmatrix}1&2\end{pmatrix}",
        "b": r"\begin{pmatrix}5&6\end{pmatrix}",
        "c": "12",
    }
    hits = {(i, j) for i, j, _ in ev.skeleton_pairs(texts, {"a"})}
    assert hits == {("a", "a"), ("a", "b"), ("a", "c")}
    assert len({ev.normalize(text) for text in texts.values()}) == 3
