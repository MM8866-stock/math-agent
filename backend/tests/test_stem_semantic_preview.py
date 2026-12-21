"""只读语义查重的数学边界、反例及回执完整性。"""

import json
from types import SimpleNamespace
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.services.questions.merge_identity import formal_display_key
from app.services.questions.preview_identity import candidate_display_key, preview_display_key
from scripts.merge_questions import stem_groups
from scripts.review_stem_candidates import Decision, ReviewCase, build_cases, evaluate

pytestmark = pytest.mark.unit


def _key(value):
    return candidate_display_key(preview_display_key(formal_display_key(value)))


@pytest.mark.parametrize(("left", "right"), [
    (r"$\sqrt{8}$", r"$2\sqrt{2}$"),
    (r"$-\sqrt{18}/3$", r"$-\sqrt2$"),
    (r"$\sqrt{144}$", "$12$"),
    (r"$\log_2 8$", "$3$"),
    (r"$\log_4 3$", r"$\log_{4}3$"),
    (r"$\log_{16}{256}$", "$2$"),
    ("$2x+1=5$", "$x=2$"),
    ("$5=2x+1$", "$x=2$"),
    ("求满足 $-2x+1<5$ 的实数", "求满足 $x>-2$ 的实数"),
    ("$a>b$", "$b<a$"),
    ("$-1<x≤2$", r"$x\in(-1,2]$"),
    (r"$x\in[-1,2)$", "$2>x≥-1$"),
    ("$x∈[-0.25,2.5]$", "$-0.25≤x≤2.5$"),
])
def test_exact_math_is_only_a_review_candidate(left, right):
    assert _key(left) == _key(right)
    assert preview_display_key(formal_display_key(left)) != preview_display_key(formal_display_key(right))


@pytest.mark.parametrize(("left", "right"), [
    (r"$\sqrt12$", r"$\sqrt{12}$"), (r"$\sqrt{x^2}$", "$x$"),
    (r"$\sqrt{-4}$", "$2$"), (r"$\sqrt2/0$", "$0$"),
    (r"$\log_1 1$", "$0$"), (r"$\log_2 0$", "$0$"), (r"$\log_2 9$", "$3$"),
    (r"$\log_{23}4$", r"$\log_2 34$"),
    ("$0x=0$", "$x=0$"), ("$x^2=x$", "$x=1$"), ("$xy=2$", "$x=2$"),
    ("$x+1=2$", "$y=1$"), ("$-2x<4$", "$x<-2$"), ("$x+1=2$", "$x+1=3$"),
    ("$x∈(-1,2]$", "$-1≤x≤2$"), ("$x∈(-1,2]$", "$-1<y≤2$"),
    ("$x∈(-1,2]$", "$2≥x≥-1$"), ("$0<x>2$", "$0<x<2$"),
    ("$1 2$", "$12$"), ("$1/2$米", "$0.5$厘米"),
    ("已知 $x=2$，求最大值", "已知 $2x=4$，求最小值"),
    ("对任意 $x$ 成立", "存在 $x$ 成立"), ("$x=1"+"0"*100+"$", "$x=1$"),
])
def test_candidate_rejects_invalid_domain_changed_question_and_unsupported_math(left, right):
    assert _key(left) != _key(right)


def _fixture():
    opts = ["$1$", "$2$"]
    fields = dict(question_type="choice", options_json=opts, answer_text="ignored", solution_text="ignored")
    rows = [dict(fields, id=uuid4(), question_number=n, stem_text=stem) for n, stem in enumerate([
        "已知 $2x=4$，则", "已知 $x=2$，则", "已知 $x=2$，则",
    ])]
    result = stem_groups(rows, {})
    assert len(result.matches) == 1 and len(result.review) == 1
    return build_cases(result.review, {q["id"]: SimpleNamespace(**q) for q in rows}, {})


def test_only_complete_disjoint_current_receipts_count():
    cases = _fixture()
    case = cases[0]
    assert len(case.parts) == 2 and sum(len(p.members) for p in case.parts) == 3
    assert 'ignored' not in case.model_dump_json()
    assert ReviewCase.model_validate_json(case.model_dump_json()) == case
    same = Decision(case_id=case.case_id, verdict="same", reason="方程同解，选项顺序相同")
    assert evaluate(cases, [same])["additional_excess"] == 1
    for verdict in ("different", "uncertain"):
        assert evaluate(cases, [same.model_copy(update={"verdict": verdict})])["additional_excess"] == 0
    for decisions in ([], [same, same], [same.model_copy(update={"case_id": "unknown"})]):
        with pytest.raises(ValueError):
            evaluate(cases, decisions)
    with pytest.raises(ValueError):
        evaluate(cases * 2, [same])
    for field in ("stem", "options", "members"):
        data = json.loads(case.model_dump_json())
        data["parts"][0][field] = [str(uuid4())] if field == "members" else "改变"
        with pytest.raises(ValidationError):
            ReviewCase.model_validate_json(json.dumps(data))
    for update in (dict(verdict="approved"), dict(reason="  "), dict(unexpected=True)):
        with pytest.raises(ValidationError):
            Decision.model_validate(same.model_dump() | update)


def test_receipts_bind_option_boundaries_and_original_batch(tmp_path):
    from hashlib import sha256

    from scripts.review_stem_candidates import load_cases, ordered_options

    assert ordered_options(["甲\nB. 乙", "丙"]) != ordered_options(["甲", "乙\nB. 丙"])
    cases = _fixture()
    path = tmp_path / "semantic_cases.jsonl"
    path.write_text(cases[0].model_dump_json() + "\n")
    summary = dict(apply=False, stems_only=True, review_groups=1, cases_sha256=sha256(path.read_bytes()).hexdigest())
    manifest = tmp_path / "summary.json"
    manifest.write_text(json.dumps(summary))
    assert load_cases(path) == cases
    path.write_bytes(b"")
    with pytest.raises(ValueError, match="快照"):
        load_cases(path)
    summary["cases_sha256"] = sha256(b"").hexdigest()
    manifest.write_text(json.dumps(summary))
    with pytest.raises(ValueError, match="组数"):
        load_cases(path)
    manifest.write_text(json.dumps(summary | {"review_groups": 0}))
    assert load_cases(path) == []


@pytest.mark.parametrize(("left", "right"), [
    ("已知 $a=8$，试求 $a-2$ 的值。", "若 $a=8$，求 $a-2$。"),
    ("若 $t>1$，试求 $t$ 的范围", "已知 $t>1$，求 $t$ 的范围"),
    ("盒内有10张卡，取出3张，还有几张？", "盒内有10张卡，取出3张，还剩几张卡？"),
])
def test_common_wording_only_proposes_review(left, right):
    assert _key(left) == _key(right)
    assert formal_display_key(left) != formal_display_key(right)


@pytest.mark.parametrize(("left", "right"), [
    ("若 $x>1$，求 $x$ 的最小值", "已知 $x>1$，求 $x$ 的最大值"),
    ("已知 $x>1$，试求 $x$ 的值", "若 $x<1$，求 $x$"),
    ("若 $t=1$，求 $t$ 的值", "若 $t=1$，求 $t$ 的取值范围"),
    ("盒中有6个球，取出1个，还有几个？", "盒中有6个球，取出1个，还剩几个红球？"),
    ("有10张卡，取出3张，还有几张？", "有10张卡，取出3张，还剩几套卡？"),
])
def test_quantities_targets_and_units_survive_wording_normalization(left, right):
    assert _key(left) != _key(right)
