"""固定回归样本：黄金摘要、对比判定，以及清单与黄金文件的一致性。"""

from copy import deepcopy
import hashlib
import json
from pathlib import Path

import pytest

from app.services.imports.regression_compare import canonical, capture, compare, dumps, summarize

SAMPLES = Path(__file__).parent / "regression_samples"
REPO = Path(__file__).resolve().parents[2]


def row(order, **overrides):
    base = {"source_order": order, "question_type": "choice", "options_json": ["A", "B", "C", "D"], "figures": [],
            "stem_text": f"已知 x={order}，求值", "answer_text": "B", "solution_text": "因为……所以 B"}
    return {**base, **overrides}


def test_summary_ignores_whitespace_and_keeps_only_a_digest_not_the_text():
    first = summarize(row(1, stem_text="已知 x = 1，\n求值"))
    second = summarize(row(1, stem_text="已知x=1，求值"))
    assert first["stem_text"] == second["stem_text"]
    assert set(first["stem_text"]) == {"length", "head", "sha256", "canonical_sha256"}
    assert "求值" in first["stem_text"]["head"] and len(first["stem_text"]["head"]) <= 30


def test_identical_result_passes_with_every_question_identical():
    rows = [row(1), row(2)]
    result = compare(capture(rows), deepcopy(rows))
    assert result.passed and result.identical == 2 and result.changes == []


def test_missing_and_extra_questions_are_regressions():
    gold = capture([row(1), row(2), row(3)])
    result = compare(gold, [row(1), row(3), row(4)])
    assert not result.passed
    assert "第 2 题缺失" in result.regressions and any("第 4 题是黄金结果里没有的多余题" in item for item in result.regressions)


@pytest.mark.parametrize("override, expected", [
    ({"question_type": "fill_blank"}, "题型 choice → fill_blank"),
    ({"options_json": ["A", "B"]}, "options 数量 4 → 2"),
    ({"figures": [{"id": 1}]}, "figures 数量 0 → 1"),
    ({"answer_text": ""}, "answer_text 原有内容现为空"),
    ({"solution_text": None}, "solution_text 原有内容现为空"),
])
def test_structural_loss_is_a_regression(override, expected):
    result = compare(capture([row(1)]), [row(1, **override)])
    assert not result.passed and any(expected in item for item in result.regressions)


@pytest.mark.parametrize("before, after", [
    (r"求 $\left(x+1\right)$ 的值。", r"求 $(x + 1)$ 的值."),
    (r"已知 $a\geq 1$，$b\neq 0$", r"已知 $a\ge 1$，$b\ne 0$"),
    (r"解得 x=______", r"解得 x=$\underline{\qquad\qquad}$"),
    (r"$x\,y$", r"$x y$"),
])
def test_layout_only_differences_share_a_canonical_form(before, after):
    assert canonical(before) == canonical(after)


@pytest.mark.parametrize("before, after", [
    (r"$\mathbf{R}$", r"$\mathbb{R}$"),
    (r"$x\ge 0$", r"$x\le 0$"),
    ("x=1", "x=2"),
])
def test_content_differences_survive_canonicalization(before, after):
    assert canonical(before) != canonical(after)


def test_layout_only_difference_is_counted_separately_and_content_difference_is_reported():
    gold = capture([row(1), row(2, stem_text=r"求 $\left(x\right)$ 的值"), row(3)])
    result = compare(gold, [
        row(1),
        row(2, stem_text=r"求 $(x)$ 的值"),
        row(3, stem_text="已知 x=9，求值"),
    ])
    assert result.passed and (result.identical, result.format_only) == (1, 1)
    assert len(result.changes) == 1 and "第 3 题" in result.changes[0]


def test_old_gold_without_canonical_digest_does_not_loosen_the_comparison():
    gold = capture([row(1, stem_text=r"求 $\left(x\right)$ 的值")])
    for field in ("stem_text", "answer_text", "solution_text"):
        del gold[0][field]["canonical_sha256"]
    result = compare(gold, [row(1, stem_text=r"求 $(x)$ 的值")])
    assert len(result.changes) == 1 and result.format_only == 0


def test_changed_text_is_reported_but_does_not_fail_the_comparison():
    result = compare(capture([row(1)]), [row(1, stem_text="已知 x=9，求值")])
    assert result.passed and len(result.changes) == 1 and "stem_text 内容不同" in result.changes[0]


def test_unverified_gold_text_is_not_compared_but_structure_still_is():
    gold = capture([row(1, verified=False)])
    assert compare(gold, [row(1, stem_text="完全不同")]).changes == []
    assert not compare(gold, [row(1, figures=[{"id": 1}])]).passed


def test_manifest_matches_gold_files_and_pdf_originals():
    manifest = json.loads((SAMPLES / "manifest.json").read_text(encoding="utf-8"))
    assert len({item["id"] for item in manifest}) == len(manifest)
    for sample in manifest:
        gold = json.loads((SAMPLES / "gold" / f"{sample['id']}.json").read_text(encoding="utf-8"))
        assert len(gold) == sample["expected_questions"], sample["id"]
        assert [item["source_order"] for item in gold] == list(range(1, len(gold) + 1)), sample["id"]
        assert (SAMPLES / "gold" / f"{sample['id']}.json").read_text(encoding="utf-8") == dumps(gold)
        if sample["kind"] == "pdf" and (REPO / sample["path"]).exists():
            assert hashlib.sha256((REPO / sample["path"]).read_bytes()).hexdigest() == sample["sha256"], sample["id"]
        if sample["kind"] == "zjw":
            assert sample["url"].startswith("https://zujuan.xkw.com/")
