"""正式查重边界，离线关系不构成归并凭证。"""

from hashlib import sha256
import json
from uuid import uuid4

import pytest

from app.services.questions.merge_identity import (
    answer_key, choice_option_letter, compatibility_issue, effective_formula_key,
    extended_compatibility_issue, formal_display_key, formal_identity, formula_key,
)
from scripts.merge_questions import (
    RULE, aliases_match, approved_stages, complete_winner, digest, group_digests, group_issue,
)
from scripts.scan_question_relations import template

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(("left", "right"), [
    (r"已知：$x^{2}\leqslant 1$。求值______。", r"已知: $x^2≤1$.求值___"),
    (r"$\dfrac{1}{2}\ge\sqrt{a}$", r"$\frac12≥\sqrt a$"),
    (r"$x_{1}\in A\cap B$", r"$x_1∈A∩B$"),
    (r"$\lvert x\rvert\ne 0$", r"$|x|≠0$"),
    (r"集合 $A=\left\{x\middle| x>0,\ x\in\mathbb{R}\right\}$。", r"集合 $A=\{x\mid x>0, x∈\mathbb{R}\}$."),
    (r"双曲线 $\Gamma\colon x^2-y^2=1$，且 $\angle BAD=\theta$。", r"双曲线 $Γ: x^2-y^2=1$，且 $∠BAD=θ$。"),
    (r"求 $\lim\limits_{n\to\infty}\frac{1}{n}$ = \underline{\hspace{2em}}。", r"求 $\lim_{n→∞}\frac1n$ = ______"),
    (r"相距 20 海里，且 $a_1=3$，$d=2$。", r"相距 $20$ 海里，且 $a_1=3,d=2$."),
    (r"其中 $f(x)=\begin{cases}\ln x, x>0\\ -1, x\le 0\end{cases}$，点 $(1,2,3)$。", r"其中 $f(x)=\begin{cases} \ln x, x>0 \\ -1, x\leq 0 \end{cases}$，点 $(1，2，3)$。"),
    ("已知 $c=5$。\n\n（1）求 $a$______ 。", "已知 $c=5$.\n(1)求 $a$___"),
])
def test_provable_layout(left, right):
    assert formal_display_key(left) == formal_display_key(right)


@pytest.mark.parametrize(("left", "right"), [
    (r"$x\subset A$", r"$x\subseteq A$"),
    (r"$\sqrt{12}$", r"$\sqrt12$"),
    (r"$\frac{12}{3}$", r"$\frac1{23}$"),
    (r"$x^{12}$", r"$x^12$"),
    (r"$\mathbf{a}$", "$a$"),
    (r"$\mathbb{R}$", "$R$"),
    (r"$\sin x$", r"$\sinx$"),
    (r"$x$ $y$", "$xy$"),
    (r"$\Vert x\Vert$", r"$\vert x\vert$"),
    (r"$1\,2$", "$12$"),
    ("$1 2$", "$12$"),
    (r"$1\displaystyle\,2$", "$12$"),
    ("1 2", "$12$"),
    (r"$\phi+\varphi$", r"$\phi+\phi$"),
    (r"$\epsilon+\varepsilon$", r"$\epsilon+\epsilon$"),
    ("$x<0$", "$x≤0$"),
    (r"$\begin{matrix}1\\2\end{matrix}$", r"$\begin{matrix}12\end{matrix}$"),
    ("$x+y$", "$a+b$"),
    ("$x+2$", "$x+3$"),
])
def test_not_equivalent(left, right):
    assert formal_display_key(left) != formal_display_key(right)


def test_complete_question_includes_order_labels_and_actual_image():
    row = dict(subject="math", question_type="choice", stem_text="下列说法正确的是（ ）", options_json=["$x≥1$", "B"])
    opts = [{"label": "A", "text": r"$x\geq 1$"}, {"label": "B", "text": "B"}]
    other = dict(row, options_json={"options": opts})
    key = formal_identity(row, ())
    assert key is not None and key == formal_identity(other, ())
    assert key != formal_identity(dict(other, options_json=opts[::-1]), ())
    assert key != formal_identity(dict(row, options_json=["$x≥2$", "B"]), ())
    assert formal_identity(row, (("A", "hash"),)) is None
    assert formal_identity(dict(row, options_json=["A"]), ()) is None
    assert formal_identity(dict(row, options_json=[opts[0], opts[0]]), ()) is None
    assert formal_identity(dict(row, stem_text="如图"), ()) is None
    image = dict(row, options_json=[opts[0], {"label": "B", "text": ""}])
    assert formal_identity(image, ()) is None
    assert formal_identity(image, (("A", "hash"),)) is None
    assert formal_identity(image, (("B", "hash"),))
    assert formal_identity(image, (("B", "hash"),)) != formal_identity(image, (("B", "other"),))


def test_formula_and_answer_compatibility():
    assert answer_key("36") == answer_key("$36$")
    assert answer_key("A") == answer_key("$A$。")
    assert answer_key(r"\left\{\frac12\right\}") == answer_key(r"$\{\frac12\}$")
    assert answer_key(r"\sqrt2") == answer_key(r"$\sqrt{2}$。")
    assert answer_key("x=2") != answer_key("2")
    # 数学模式填空线占位符不得含退格控制字符 \x08，且紧邻字母时不拼成 \blankx。
    blank_key = formal_display_key(r"求 $x=\underline{\hspace{2em}}$")
    assert "\x08" not in repr(blank_key)
    assert formal_display_key(r"$\underline{\hspace{2em}}x$") == formal_display_key(r"$\underline{\hspace{2em}} x$")
    # \frac 单字符双参数分隔空格与花括号写法等价，而普通混合样式间数字空格严格隔离。
    assert formal_display_key(r"$\frac1 2$") == formal_display_key(r"$\frac{1}{2}$")
    assert formal_display_key(r"$\frac{1 2}{3}$") != formal_display_key(r"$\frac{12}{3}$")
    assert formal_display_key(r"$1 \displaystyle 2$") != formal_display_key(r"$12$")
    assert formula_key({"items": [r"$a\le 1$"]}) == formula_key({"items": ["a≤1"]})
    assert formula_key({"items": ["a", "b"]}) != formula_key({"items": ["b", "a"]})
    assert formula_key({"items": ["a"]}) != formula_key({"items": ["a"], "note": "extra"})
    assert compatibility_issue([dict(answer_text=v, formulas=None) for v in ("A", None, "B")]) == "answer_conflict"


def test_choice_answer_hard_conflict_covers_prefixes_notes_and_contingent():
    from app.services.questions.merge_identity import choice_option_letter, has_hard_answer_conflict

    opts = {"options": ["A. $y=x$", "B. $y=x^2$", "C. $y=x^3$", "D. $y=2^x$"]}
    assert choice_option_letter("选A", opts) == "A"
    assert choice_option_letter("答案：B", opts) == "B"
    assert has_hard_answer_conflict(
        [{"question_type": "choice", "answer_text": "选A"}, {"question_type": "choice", "answer_text": "B"}],
        question_type="choice",
        options_json=opts,
    )
    assert has_hard_answer_conflict(
        [
            {"question_type": "choice", "answer_text": "答案：B"},
            {"question_type": "choice", "answer_text": "A（因为排除其他选项）"},
        ],
        question_type="choice",
        options_json=opts,
    )
    assert not has_hard_answer_conflict(
        [
            {"question_type": "choice", "answer_text": "C（排除 A、B、D）"},
            {"question_type": "choice", "answer_text": "选C"},
        ],
        question_type="choice",
        options_json=opts,
    )
    assert not has_hard_answer_conflict(
        [
            {"question_type": "choice", "answer_text": "C（不选A）"},
            {"question_type": "choice", "answer_text": "C"},
        ],
        question_type="choice",
        options_json=opts,
    )
    assert not has_hard_answer_conflict(
        [
            {"question_type": "choice", "answer_text": "C（若 A 成立则矛盾，故排除 A）"},
            {"question_type": "choice", "answer_text": "C"},
        ],
        question_type="choice",
        options_json=opts,
    )
    # 实库前提分叉答案（8171 / 12826 口径）必须在确定性硬防线直接拦截。
    assert has_hard_answer_conflict(
        [
            {"question_type": "choice", "answer_text": "按题中两个点互异，选 D；若允许 P=Q，则选 B。"},
            {"question_type": "choice", "answer_text": "D。（1）不成立，（2）成立。"},
        ],
        question_type="choice",
        options_json=opts,
    )
    assert has_hard_answer_conflict(
        [
            {"question_type": "choice", "answer_text": "D（按所录无非零前提）；若原题另有限定 $abc\\ne0$，则为 B。"},
            {"question_type": "choice", "answer_text": "D（既非充分也非必要）"},
        ],
        question_type="choice",
        options_json=opts,
    )


def _row(number=1, **kwargs):
    fields = dict.fromkeys(("manual", "edited", "ready", "assessed", "difficulty", "knowledge", "linked",
                            "has_answer", "has_solution", "has_analysis", "has_key_point", "has_notes", "original",
                            "original_solution", "solution_images", "composer_eligible"), False)
    fields.update(id=uuid4(), subject="math", question_type="subjective", question_number=number, answer_text=None, formulas=None,
                  level=None, difficulty_label=None)
    fields.update(kwargs)
    return fields


def test_aliases_protection_and_conflicts_apply_to_whole_group():
    primary, other = _row(answer_text="A"), _row(2)
    alias = _row(3, answer_text="B")
    aliases = {other["id"]: [alias]}
    group = [primary, other]
    assert group_issue(group, aliases, set(), set()) == "answer_conflict"
    alias.update(answer_text=None, formulas={"items": ["x=1"]})
    assert group_issue(group, aliases, set(), set()) == "formula_conflict"
    alias.update(formulas=None)
    assert group_issue(group, aliases, {alias["id"]}, set()) == "busy"
    assert group_issue(group, aliases, set(), {str(primary["id"])}) == "in_flight_offline"
    assert group_issue(group, aliases, set(), set()) is None
    primary["manual"] = other["edited"] = True
    assert group_issue(group, aliases, set(), set()) == "manual_conflict"


def test_no_splicing_or_losing_existing_work():
    a, b = _row(1, ready=True, has_answer=True), _row(2, linked=True, has_solution=True)
    assert complete_winner([a, b]) is None
    c = _row(3, linked=True, has_solution=True, has_answer=True, ready=True)
    assert complete_winner([a, b, c]) is c
    a["manual"] = True
    assert complete_winner([a, b, c]) is None


def test_templates_candidate_only_preserve_repetition_and_tex_commands():
    assert template("求x+x", numeric=False) == template("求y+y", numeric=False)
    assert template("求x+x", numeric=False) != template("求x+y", numeric=False)
    assert template("求x+1", numeric=False) != template("求y+2", numeric=False)
    assert template(r"\sin x", numeric=False) != template(r"\cos x", numeric=False)
    assert template("求2+2", numeric=True) != template("求2+3", numeric=True)


@pytest.mark.parametrize("stem", ["___。", "如 图，求面积", "计算 $x+1", r"计算 $\sqrt{2$", r"求 $\displaystyle$", "求 $x^$"])
def test_incomplete_material_is_not_a_duplicate(stem):
    row = dict(subject="math", question_type="subjective", stem_text=stem, options_json=None)
    assert formal_identity(row, ()) is None


def test_old_alias_must_still_be_the_same_question():
    old = _row(stem_text="求 $x>0$ 的解集", options_json=None, figures=None)
    key = formal_identity(old, ())
    assert aliases_match(key, [old], {})
    assert not aliases_match(key, [dict(old, stem_text="求 $x<0$ 的解集")], {})
    assert not aliases_match(key, [dict(old, figures=[{"role": "stem"}])], {})


def test_no_loss_of_composer_eligibility():
    eligible = _row(2, composer_eligible=True)
    unknown = _row(1)
    assert complete_winner([unknown, eligible]) is eligible
    unknown.update(ready=True)
    assert complete_winner([unknown, eligible]) is None


def test_rehearsal_is_bound_to_each_whole_group_and_protection_list(tmp_path):
    a, b, new = [_row(n, version=1) for n in range(1, 4)]
    rows = {row["id"]: row for row in (a, b, new)}
    stages = [[(a, b)], []]
    groups = group_digests(rows, stages)
    approved = tmp_path / "plan.json"
    database = "isolated_test"
    data = dict(trace="t", database=database, rule=RULE, protected=digest([]), groups=groups)
    approved.write_text(json.dumps(data))
    expected = sha256(approved.read_bytes()).hexdigest()
    (tmp_path / "summary.json").write_text(json.dumps(dict(trace="t", database=database, apply=False, plan_sha256=expected)))
    assert approved_stages(approved, database, set(), stages, groups) == (stages, expected)
    with pytest.raises(RuntimeError):
        approved_stages(approved, database, {str(a["id"])}, stages, groups)
    enlarged = [stages[0], [(new, b)]]
    with pytest.raises(RuntimeError):
        approved_stages(approved, database, set(), enlarged, group_digests(rows, enlarged))
    a["links"] = [("candidate", "changed")]
    with pytest.raises(RuntimeError):
        approved_stages(approved, database, set(), stages, group_digests(rows, stages))
    approved.write_text(json.dumps(data) + " ")
    with pytest.raises(RuntimeError):
        approved_stages(approved, database, set(), stages, groups)


def test_effective_formula_and_choice_option_compatibility():
    stem = r"已知函数 $f(x)=x^2+1$，且 $x\ge 0$。"
    row_with_redundant = dict(stem_text=stem, options_json=None, formulas={"items": [r"$f(x)=x^2+1$", r"x\geqslant 0"]}, answer_text="$1$")
    row_without = dict(stem_text=stem, options_json=None, formulas=[], answer_text="1")
    row_with_extra = dict(stem_text=stem, options_json=None, formulas={"items": [r"x\ne 2"]}, answer_text="1")
    assert effective_formula_key(row_with_redundant) == ()
    assert extended_compatibility_issue([row_with_redundant, row_without]) is None
    assert extended_compatibility_issue([row_with_extra, row_without]) == "formula_conflict"

    opts = {"options": [{"label": "A", "text": "2个"}, {"label": "B", "text": "3个"}]}
    assert choice_option_letter("B（3个）", opts) == "B"
    assert choice_option_letter("B，3个。", opts) == "B"
    assert choice_option_letter("B", opts) == "B"
    assert choice_option_letter("C（p假q真）", opts) is None
    assert extended_compatibility_issue(
        [
            dict(stem_text="选出正确项", options_json=opts, answer_text="B", formulas=None),
            dict(stem_text="选出正确项", options_json=opts, answer_text="B（3个）", formulas=None),
        ],
        question_type="choice",
        options_json=opts,
    ) is None
    assert extended_compatibility_issue(
        [
            dict(stem_text="选出正确项", options_json=opts, answer_text="A（2个）", formulas=None),
            dict(stem_text="选出正确项", options_json=opts, answer_text="B（3个）", formulas=None),
        ],
        question_type="choice",
        options_json=opts,
    ) == "answer_conflict"


def test_redundant_formulas_consume_one_complete_math_segment_each():
    row = dict(stem_text="已知 $x$，求 $x+y$ 的值", options_json={"options": ["$x$", "$y$"]})
    formulas = {"items": ["x", "$x$", "z", "x", "y", "y"]}
    assert effective_formula_key(dict(row, formulas=formulas)) == formula_key(["z", "x", "y"])
    assert effective_formula_key(dict(row, formulas=["x", "x", "x+y", "y"])) == ()
    assert extended_compatibility_issue([dict(row, formulas=["x"] * 3), row]) == "formula_conflict"


@pytest.mark.parametrize(("stem", "formulas"), [
    ("已知 $x+y$", ["x"]),
    ("已知 $x$，$y$", ["x,y"]),
    ("有 12 个数", ["12"]),
    ("已知 $x$", {"items": ["x"], "source": "unknown"}),
    ("已知 $x$", ["x", None]),
    ("已知 $x$", ["$x"]),
    ("已知 $x$", [r"\frac{x"]),
])
def test_partial_or_opaque_formula_is_not_redundant(stem, formulas):
    assert effective_formula_key(dict(stem_text=stem, formulas=formulas)) == formula_key(formulas) != ()


def test_preview_checks_alias_answers_and_preserves_protected_records():
    choice = dict(question_type="choice", options_json=["2个", "3个"], stem_text="有几个解？")
    a, b = _row(answer_text="B", **choice), _row(2, **choice)
    alias = _row(3, answer_text="B（3个）", **choice)
    aliases = {b["id"]: [alias]}

    def preview(busy=(), protected=()):
        return group_issue([a, b], aliases, busy, protected, preview_import_rules=True)

    assert group_issue([a, b], aliases, set(), set()) == "answer_conflict"
    assert preview() is None
    assert preview({alias["id"]}) == "busy"
    assert preview(protected={str(alias["id"])}) == "in_flight_offline"
    alias["answer_text"] = "A"
    assert preview() == "answer_conflict"
    a["answer_text"] = None
    alias["answer_text"] = "按题意选 B，否则选 A。"
    assert group_issue([a, b], aliases, set(), set()) is None
    assert preview() == "answer_conflict"
    a["manual"] = b["edited"] = True
    assert preview() == "manual_conflict"


@pytest.mark.parametrize("switches", [
    ["--apply"], ["--approved-plan", "invalid.json"], ["--apply", "--approved-plan", "invalid.json"],
])
def test_import_preview_rejects_write_flags_before_connecting(monkeypatch, tmp_path, switches, capsys):
    from scripts import merge_questions as cli

    monkeypatch.setattr(cli.sys, "argv", [
        "merge_questions", "--database", "isolated_test", "--report-dir", str(tmp_path),
        "--preview-import-rules", *switches,
    ])
    monkeypatch.setattr(cli, "create_engine", lambda *_a, **_kw: pytest.fail("must reject before connecting"))
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 2
    assert "仅限只读" in capsys.readouterr().err
    assert not list(tmp_path.iterdir())


def test_import_preview_is_independent_of_choice_row_order():
    fields = dict(question_type="choice", stem_text="甲乙两数之比为（ ）")
    a = _row(1, options_json=["1:2", "3"], answer_text="A（1:2）", **fields)
    b = _row(2, options_json=["$1$:$2$", "3"], answer_text="A", **fields)
    assert formal_identity(a, ()) == formal_identity(b, ()) is not None
    for formulas in (None, ["x=1"]):
        a["formulas"] = formulas
        for group in ([a, b], [b, a]):
            assert group_issue(group, {}, set(), set(), preview_import_rules=True) == "answer_conflict"


def test_import_preview_reports_final_decisions_after_result_protection(monkeypatch):
    from unittest.mock import MagicMock

    from scripts import merge_questions as cli

    fields = dict(stem_text="求 $x+1$ 的值", options_json=None, figures=None, content_fingerprint="one", version=1)
    a = _row(1, formulas=["x+1"], ready=True, **fields)
    b = _row(2, linked=True, **fields)
    db = MagicMock()
    db.execute.return_value.mappings.return_value = [a, b]
    monkeypatch.setattr(cli, "aliases_for", lambda *_: {})
    monkeypatch.setattr(cli, "image_refs", lambda *_: {})
    monkeypatch.setattr(cli, "links_for", lambda *_: {row["id"]: [] for row in (a, b)})
    monkeypatch.setattr(cli, "explicit_high_school_math", lambda _: False)
    comparison = []
    _, stages, excluded, _ = cli.plan(db, preview_import_rules=True, comparison=comparison)
    assert stages == [[], []]
    assert excluded["complementary_results"] == [a["id"], b["id"]]
    assert comparison == [dict(question_numbers=[1, 2], before="formula_conflict", after="complementary_results")]
    a["linked"] = True
    comparison.clear()
    _, stages, _, _ = cli.plan(db, preview_import_rules=True, comparison=comparison)
    assert [(r["old_no"], r["final_no"]) for r in cli.mappings(stages)] == [(2, 1)]
    assert comparison == [dict(question_numbers=[1, 2], before="formula_conflict", after=None)]
    assert cli.plan(db)[1] == [[], []]


def test_stem_groups_include_ordered_options_and_ignore_answers_and_resources():
    from scripts.merge_questions import stem_groups

    a = _row(1, stem_text=r"求 $x\leq 1$ 的解集。", question_type="choice", options_json=[r"$x\leq 1$", "无解"],
             answer_text="A", solution_text="作图", formulas=["y=2"], figures=[{"role": "stem"}], manual=True)
    opts = [{"label": "A", "text": "$x≤1$"}, {"label": "B", "text": "无解"}]
    b = _row(2, stem_text="求 $x≤1$ 的解集", question_type="choice", options_json={"options": opts},
             answer_text="B", solution_text="代数", edited=True)
    c = dict(id=uuid4(), question_number=3, stem_text=b["stem_text"], question_type="subjective", options_json=None)
    d = dict(c, id=uuid4(), question_number=4, options_json=[])
    variants = [
        dict(stem_text="求 $x<1$ 的解集"), dict(stem_text="求 $x≤2$ 的解集"),
        dict(options_json=opts[::-1]), dict(options_json=["无解", "$x≤1$"]),
        dict(options_json=["$x<1$", "无解"]), dict(options_json=[opts[0], dict(opts[1], label="C")]),
    ]
    others = [dict(b | v, id=uuid4(), question_number=i) for i, v in enumerate(variants, 5)]
    result = stem_groups([a, b, c, d, *others], {})
    assert [[q["id"] for q in group] for group in result.matches] == [[a["id"], b["id"]], [c["id"], d["id"]]]
    assert not result.incomplete
    assert result.unique == len(variants)


@pytest.mark.parametrize("options", [None, [], ["1"], ["", "2"], ["$x", "2"],
                                     [{"label": "A", "text": "1"}, {"label": "A", "text": "2"}]])
def test_missing_or_invalid_choices_cannot_match_by_generic_stem(options):
    from scripts.merge_questions import stem_groups

    rows = [_row(n, stem_text="下列说法正确的是（）", question_type="choice", options_json=options)
            for n in (1, 2)]
    result = stem_groups(rows, {})
    assert not result.matches and result.unique == 0
    assert [q["reason"] for q in result.incomplete] == ["invalid_options", "invalid_options"]


def test_invalid_stem_still_excluded_with_valid_options():
    from scripts.merge_questions import stem_groups

    rows = [_row(n, stem_text=t, options_json=["1", "2"]) for n, t in enumerate([None, "___", "求 $x"])]
    result = stem_groups(rows, {})
    assert not result.matches and result.unique == 0
    assert [q["reason"] for q in result.incomplete] == ["invalid_stem"] * 3


def test_stem_groups_keep_images_bound_to_each_option(monkeypatch):
    from types import SimpleNamespace

    from scripts import merge_questions as cli

    def ref(label, sha):
        return SimpleNamespace(option_label=label, sha256=sha, checksum=sha, import_job_id="job")

    opts = [{"label": "A", "text": ""}, {"label": "B", "text": ""}]
    rows = [_row(n, question_type="choice", stem_text="下列图形正确的是（）", options_json=opts,
                 created_by_job_id="job") for n in range(1, 7)]
    a, b, c = ref("A", "a"), ref("B", "b"), ref("A", "c")
    files = [[a, c, b], [b, a, c], [c, a, b], [ref("A", "b"), ref("B", "a")], [a], [a, ref("B", "bad")]]
    refs = {q["id"]: images for q, images in zip(rows, files, strict=True)}
    monkeypatch.setattr(cli, "verify_files", lambda items: all(f.sha256 != "bad" for f in items))
    result = cli.stem_groups(rows, refs)
    assert [[q["question_number"] for q in group] for group in result.matches] == [[1, 2]]
    assert result.unique == 2
    assert [q["reason"] for q in result.incomplete] == ["invalid_options", "invalid_option_image"]


@pytest.mark.parametrize("switches", [
    ["--apply", "--approved-plan", "plan.json"], ["--preview-import-rules"], ["--protect-ids", "ids.json"],
])
def test_stem_groups_reject_merge_options(monkeypatch, tmp_path, switches, capsys):
    from scripts import merge_questions as cli

    monkeypatch.setattr(cli.sys, "argv", [
        "merge_questions", "--database", "isolated_test", "--report-dir", str(tmp_path), "--stems-only", *switches,
    ])
    monkeypatch.setattr(cli, "create_engine", lambda *_a, **_kw: pytest.fail("must reject before connecting"))
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 2
    assert "--stems-only 仅用于只读查重" in capsys.readouterr().err
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize(("left", "right"), [
    (r"求 $x=\underline{\quad\quad}$。", "求 $x=$______"),
    (r"面积为 $\underline{\hspace{2em}}$ 平方米", "面积为______平方米"),
    (r"求 $f(x)\ (x>0)$ 的最小值", "求 $f(x)$（$x>0$）的最小值"),
    (r"曲线 $C\colon y=x^2$。", "曲线 $C$：$y=x^2$"),
])
def test_preview_recognizes_math_layout_without_changing_formal_identity(left, right):
    from app.services.questions.preview_identity import preview_display_key

    keys = [formal_display_key(t) for t in (left, right)]
    assert keys[0] != keys[1]
    assert preview_display_key(keys[0]) == preview_display_key(keys[1])


@pytest.mark.parametrize(("left", "right"), [
    ("$x=1$", "$x=2$"), ("$x>0$", "$x≥0$"), ("一定成立", "不一定成立"),
    ("$x$（$t>0$）", "$x$（$t<0$）"), ("$1 2$", "$12$"),
    ("$x^2$", "$x_2$"), ("$A$", "$a$"), ("$(-1,2]$", "$[-1,2]$"),
    (r"$\frac{12}3$", r"$\frac1{23}$"), (r"$\sqrt{12}$", r"$\sqrt12$"),
    ("$x=$___", "$x=$"), ("$x=$___米", "$x=$___厘米"), (r"$1\,2$", "$12$"),
    (r"$\mathbf{v}$", "$v$"), ("$x$ $y$", "$xy$"), ("$1/0$", "$0$"),
])
def test_preview_does_not_erase_mathematical_conditions(left, right):
    from app.services.questions.preview_identity import candidate_display_key, preview_display_key

    a, b = (preview_display_key(formal_display_key(t)) for t in (left, right))
    assert a != b
    assert candidate_display_key(a) != candidate_display_key(b)


def test_candidate_only_equivalence_never_links_distinct_options_or_changes_duplicate_counts():
    from scripts.merge_questions import stem_groups

    def question(n, stem, options):
        return _row(n, question_type="choice", stem_text=stem, options_json=options)

    a = question(1, r"曲线 $C\colon y=x^2$ 的斜率为（）", [r"$\frac12$", "$1$"])
    b = question(2, "曲线 $C$：$y=x^2$ 的斜率为（）", ["$0.5$", "$1$"])
    c = question(3, b["stem_text"], a["options_json"])
    d = question(4, b["stem_text"], ["$1$", "$0.5$"])
    e = question(5, a["stem_text"], a["options_json"])
    result = stem_groups([a, b, c, d, e], {})
    assert [[q["question_number"] for q in g] for g in result.baseline] == [[1, 5]]
    assert [[q["question_number"] for q in g] for g in result.matches] == [[1, 3, 5]]
    assert result.unique == 2
    assert [[[q["question_number"] for q in g] for g in parts] for parts in result.review] == [[[1, 3, 5], [2]]]


@pytest.mark.parametrize(("left", "right"), [
    (r"半径 $2\mathrm{cm}$", r"半径 $2\text{ cm}$"),
    (r"$\frac{12}{24}$", "$0.5$"),
    ("$-1/2$", r"$-\frac12$"),
    ("在 $R$ 上", "在R上"),
])
def test_relaxed_rendering_or_exact_fraction_only_suggests_review(left, right):
    from app.services.questions.preview_identity import candidate_display_key, preview_display_key

    a, b = (preview_display_key(formal_display_key(t)) for t in (left, right))
    assert a != b
    assert candidate_display_key(a) == candidate_display_key(b)


@pytest.mark.parametrize(("left", "right"), [
    (r"$x^\mathrm{ab}$", "$x^ab$"), (r"$\sqrt\mathrm{ab}$", r"$\sqrt ab$"),
    (r"$\frac\mathrm{ab}2$", r"$\frac ab2$"), (r"$1/2$", "$0.4999999999$"),
    ("$0.50$ 米", "$0.50$ 厘米"), (r"$x\in A$", r"$x\notin A$"),
])
def test_review_preserves_grouped_arguments_and_avoids_approximate_numeric_equality(left, right):
    from app.services.questions.preview_identity import candidate_display_key, preview_display_key

    a, b = [candidate_display_key(preview_display_key(formal_display_key(t))) for t in (left, right)]
    assert a != b


def test_preview_table_preserves_boundaries_order_and_empty_cells():
    from app.services.questions.preview_identity import candidate_display_key, preview_display_key

    def table(row):
        return "已知下表。\n\n| 甲 | 乙 | 丙 |\n|---|---|---|\n" + row + "\n求总数。"

    def key(value):
        return preview_display_key(formal_display_key(value))

    a = key(table("| 1 |  | $2$ |"))
    assert a == key(table("|$1$||2|"))
    for row in ["| 1 | 2 | |", "| 2 | | 1 |", "| 12 | | |", "| 1 | | 3 |", "| 1 | 2 |"]:
        assert a != key(table(row))
        assert candidate_display_key(a) != candidate_display_key(key(table(row)))
    assert key(table("| 1 |  | 2 |\n| 3 | | 4 |")) != key(table("| 3 | | 4 |\n| 1 | | 2 |"))
    assert key(table("| 1 |  | 2 |")) != key(table("| 1 |  | 2 |").replace("求总数", "求差"))


@pytest.mark.parametrize(("left", "right"), [
    (r"已知 $AB=3\text{ m}$，$BC=5\text{ m}$", r"已知 $AB=3\mathrm{m}, BC=5\mathrm{m}$"),
    (r"若 $a=\underline{\quad}$，$b=\underline{\quad}$", "若 $a=$___，$b=$___"),
    (r"数列 $1,2,\cdots,9$", "数列1，2，⋯，9"),
    ("表格\n| 甲 | 乙 |\n|---|---|\n| $1/2$ | 2 |", "表格\n|甲|乙|\n|---|---|\n|0.5|2|"),
])
def test_review_preserves_structure_while_matching_format_variants(left, right):
    from app.services.questions.preview_identity import candidate_display_key, preview_display_key

    a, b = [candidate_display_key(preview_display_key(formal_display_key(t))) for t in (left, right)]
    assert a == b


def test_unparsed_table_with_embedded_vertical_bars_keeps_original_data():
    from app.services.questions.preview_identity import preview_display_key

    for value in [r"$|x|$", r"甲\|乙", "甲|乙", "$x", "`x`"]:
        table = f"表格\n|甲|乙|\n|---|---|\n|{value}|2|"
        assert preview_display_key(formal_display_key(table)) == (table,)
