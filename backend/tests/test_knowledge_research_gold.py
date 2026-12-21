"""合成标注及冻结清单校验，无需题库连接、真实题面或浏览器。"""

import csv
import json
import sys
from collections import Counter

import pytest

from app.services.knowledge_research.gold.sample import MANIFEST, rows
from app.services.knowledge_research.gold.score import (
    agreement,
    labels,
    main,
    metrics,
    predictions,
    report,
)

pytestmark = pytest.mark.unit


def marked(key, **changes):
    return (
        dict(
            id=key,
            families=["A"],
            first="A",
            types=["M07"],
            grade="中等",
            need=False,
            newNote="",
            other="",
            issue="",
            issueNote="",
            uncertain=False,
        )
        | changes
    )


def test_multi_label_rejection_missing_new_and_exclusions():
    gold = {k: marked(k) for k in "abcdefghi"}
    gold["a"].update(families=["A", "B"])
    gold["d"].update(types=["none"])
    gold["e"].update(first="", families=[], need=True, newNote="新类别")
    gold["g"].update(uncertain=True)
    gold["h"].update(issue="转录错误", issueNote="缺图")
    gold["i"].update(types=["other"])
    ai = {
        "a": dict(families=["B"], difficulty="中等", s7="判定", s5a=["B"]),
        "b": dict(families=["B", "C", "A"], difficulty="简单", s7="未召回"),
        "c": dict(families=[], difficulty="极难"),
        "d": dict(families=["C", "B", "D", "A"], s7="判定"),
        "e": dict(families=["B"]),
        "f": dict(whole_difficulty="中等"),
    }
    result = metrics(
        list(gold), gold, ai, {}, {"a": {"families": ["B"]}, "b": {"families": ["A"]}}
    )
    assert result["标注状态"] == {"有效": 6, "不确定": 1, "问题题": 1, "未完成": 1}
    assert result["题族缺结果"] == result["仅需新题族"] == 1
    assert result["首选准确率"]["比例"] == 1 / 4
    assert result["严格首选一致率"]["比例"] == 0
    assert result["前三准确率"]["比例"] == 1 / 2
    assert result["拒判率"]["比例"] == 1 / 5
    assert result["漏召回率"]["比例"] == 1 / 2
    assert result["误套率"]["比例"] == 3 / 4
    assert result["S7单调性主考误套率"]["比例"] == 1 / 2
    assert result["S7初筛漏召回率"]["比例"] == 1 / 2
    assert result["S5A已有命中与教师归属有交集"]["比例"] == 1
    assert result["难度缺结果"] == 3
    assert result["难度完全一致率"]["比例"] == 1 / 3
    assert result["难度相差一档以内"]["比例"] == 2 / 3
    assert result["AI重复首选一致率"]["比例"] == 1 / 2
    assert result["复标难度一致率"]["比例"] is None


def test_agreement_and_strata_use_id_not_order():
    assert agreement([("a", "a")])["Cohen_kappa"] is None
    assert agreement([("a", "b"), ("b", "a")])["Cohen_kappa"] == -1
    manifest = {
        k: {
            "卷类": "一模",
            "含图": str(int(k == "a")),
            "AI未召回": "0",
            "易混淆": "0",
            "讲义同源": "0",
            "曾用于发现": "0",
            "复标": "1",
        }
        for k in "abcd"
    }
    gold = {
        k: marked(k, grade=g)
        for k, g in zip("abcd", ("简单", "简单", "中等", "中等"), strict=True)
    }
    second = {k: gold[k].copy() for k in "dcba"}
    second["c"]["grade"] = "简单"
    result = report(manifest, gold, {}, second, {})["分层"]
    assert result["一二模"]["复标难度一致率"] == {
        "分子": 3,
        "分母": 4,
        "比例": 0.75,
        "Cohen_kappa": 0.5,
    }
    assert result["含图"]["样本数"] == 1
    assert result["含图"]["复标难度一致率"]["比例"] == 1
    assert result["整体"]["拒判率"]["比例"] is None


def test_label_formats_and_invalid_files(tmp_path):
    record = marked("x", need=True, newNote='=a,"b"\n说明')
    csv_path = tmp_path / "export.csv"
    with csv_path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(record))
        w.writeheader()
        w.writerow(
            {
                k: v if k in {"id", "first", "grade", "issue"} else json.dumps(v)
                for k, v in record.items()
            }
        )
    path = tmp_path / "export.json"
    path.write_text(json.dumps([record]))
    assert labels(path, {"x"}, {"A"}) == labels(csv_path, {"x"}, {"A"}) == {"x": record}
    for invalid in (
        [],
        [record, record],
        [record | dict(first="B")],
        [record | dict(types=["none", "M01"])],
    ):
        path.write_text(json.dumps(invalid))
        with pytest.raises(ValueError):
            labels(path, {"x"}, {"A"})
    for text in (
        '{"x":{},"x":{}}',
        '{"x":{"families":["Z"]}}',
        '{"x":{"difficulty":"难"}}',
        '{"x":{"family_source":[]}}',
        '{"x":{"difficulty_source":{}}}',
    ):
        path.write_text(text)
        with pytest.raises(ValueError):
            predictions(path, {"x"}, {"A"})


def test_source_coverage_does_not_depend_on_annotation_progress():
    gold = {k: marked(k, grade="") for k in "abcd"}
    ai = {
        "a": dict(families=["A", "B", "C"], family_source="规则重放", s5a=[]),
        "b": dict(families=[], family_source="规则重放", s7="未召回"),
        "c": dict(whole_difficulty="简单", difficulty=None),
        "d": dict(difficulty="较难"),
    }
    result = metrics(list(gold), gold, ai, {}, {})
    assert result["预测覆盖（含未标注）"] == {
        "题族排名来源": {"规则重放": 2},
        "有候选": 1,
        "满三候选": 1,
        "S5A历史记录": 1,
        "S7历史记录": 1,
        "可比难度": 1,
    }
    assert result["拒判率"]["分母"] == result["难度完全一致率"]["分母"] == 0


def test_report_cannot_overwrite_teacher_export(tmp_path, monkeypatch, capsys):
    path = tmp_path / "初标.json"
    path.write_text("[]")
    output = tmp_path / "报告.json"
    output.symlink_to(path)
    monkeypatch.setattr(
        sys, "argv", ["score", str(path), "ai.json", "--output", str(output)]
    )
    with pytest.raises(SystemExit) as exc:
        main()
    assert exc.value.code == 2
    assert "不能覆盖" in capsys.readouterr().err
    assert path.read_text() == "[]"


def test_frozen_sample_and_retest_quotas():
    all_rows = list(rows(MANIFEST))
    assert (
        len(all_rows)
        == len({x["同源簇"] for x in all_rows})
        == len({x["题目ID"] for x in all_rows})
        == 90
    )
    for selected, n, images, misses, edges in [
        (all_rows, 90, 15, 10, 15),
        ([x for x in all_rows if x["复标"] == "1"], 30, 5, 3, 5),
    ]:
        assert len(selected) == n
        counts = Counter(x["卷类"] for x in selected)
        assert set(counts) == {"一模", "二模", "春考", "秋考", "校考"}
        assert counts["春考"] + counts["秋考"] >= n * 2 // 9
        assert counts["一模"] + counts["二模"] >= n // 3
        assert sum(int(x["含图"]) for x in selected) >= images
        assert sum(int(x["AI未召回"]) for x in selected) >= misses
        assert sum(int(x["易混淆"]) for x in selected) >= edges
