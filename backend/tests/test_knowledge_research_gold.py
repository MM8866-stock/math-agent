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
    assert "首选准确率" not in result and "前三准确率" not in result
    family = result["题族多标签"]
    assert family["评估数"] == 5
    assert family["逐题"]["d"]["recall"] == 1
    assert family["逐题"]["d"]["precision"] == 1 / 4
    assert family["逐题"]["a"]["jaccard"] == 1 / 2
    assert family["微平均"] == dict(
        precision=1 / 3, recall=3 / 5, f1=3 / 7, jaccard=3 / 11, tp=3, fp=6, fn=2
    )
    assert family["宏平均（按题）"]["precision"] == pytest.approx(19 / 60)
    assert family["宏平均（按题）"]["recall"] == 1 / 2
    assert family["宏平均（按题）"]["jaccard"] == pytest.approx(13 / 60)
    assert family["逐标签"]["A"]["f1"] == 2 / 3
    assert family["逐标签"]["B"]["f1"] == 2 / 5
    assert result["细分缺结果"] == 6
    assert result["拒判率"]["比例"] == 1 / 5
    assert result["S7单调性主考误套率"]["比例"] == 1 / 2
    assert result["S7初筛漏召回率"]["比例"] == 1 / 2
    assert result["S5A已有命中与教师归属有交集"]["比例"] == 1
    assert result["难度缺结果"] == 3
    assert result["难度完全一致率"]["比例"] == 1 / 3
    assert result["难度相差一档以内"]["比例"] == 2 / 3
    again = result["AI重复题族集合一致率"]
    assert again["比例"] == 1 / 2
    assert again["Jaccard均值"] == pytest.approx(2 / 3)
    assert again["逐标签Cohen_kappa"] == {"A": 1, "B": 0, "C": 0}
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
        '{"x":{"types":["none","M03"]}}',
        '{"x":{"types":["M03","M03"]}}',
        '{"x":{"types":["M15"]}}',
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


def test_v2_retains_v1_and_replays_repeat_by_stratum():
    from app.services.knowledge_research.gold.expansion import V2, repeat_sample

    original = {r["题目ID"]: r for r in rows(MANIFEST)}
    full = list(rows(V2))
    assert len(full) == len({x["题目ID"] for x in full}) == 180
    assert len({x["同源簇"] for x in full}) == 180
    added = []
    for x in full:
        if old := original.get(x["题目ID"]):
            assert {k: x[k] for k in old} == old
            assert not x["抽样细分"]
        else:
            assert x["选入依据"] and x["抽样细分"]
            added.append(x)
    assert len(added) == 90
    assert sum(int(x["复标"]) for x in full) == 50
    required = {"M06"} | {f"M{i:02}" for i in range(8, 15)}
    counts = Counter(t for x in added for t in x["抽样细分"].split("、"))
    assert counts["M10"] == 3
    assert all(counts[t] >= 6 for t in required - {"M10"})
    assert (
        sum(bool(required.intersection(x["抽样细分"].split("、"))) for x in added) >= 48
    )
    assert sum(int(x["含图"]) for x in added) >= 15
    assert {"春考", "秋考", "一模", "二模", "校考"} <= {x["卷类"] for x in added}
    expected = {x["题目ID"] for x in added if x["复标"] == "1"}
    replay = [
        dict(x, 复标=0, 含图=int(x["含图"]), 易混淆=int(x["易混淆"]))
        for x in reversed(added)
    ]
    repeat_sample(replay)
    assert len(expected) == 20
    assert {x["题目ID"] for x in replay if x["复标"]} == expected
    covered = {t for x in replay if x["复标"] for t in x["抽样细分"].split("、")}
    assert {f"M{i:02}" for i in range(1, 15)} <= covered


def test_v2_rejects_cluster_neighbors_and_merged_additions():
    from app.services.knowledge_research.gold.build import check_merges
    from app.services.knowledge_research.gold.expansion import check_clusters

    sample = [{"同源簇": "a", "题库号": "1"}, {"同源簇": "b", "题库号": "2"}]
    facts = {"alias": {"cluster": "a"}, "other": {"cluster": "b"}}
    with pytest.raises(ValueError, match="跨簇近重复"):
        check_clusters(sample, facts, [{"a": "alias", "b": "other"}])
    with pytest.raises(ValueError, match="同源簇重复"):
        check_clusters(sample[:1] * 2, facts, [])
    merged = {"old": {"merged_into_id": "new"}}
    check_merges(merged, {"old"})
    with pytest.raises(ValueError, match="题目已合并"):
        check_merges(merged, set())
    with pytest.raises(ValueError, match="归并后同源"):
        check_merges(merged | {"new": {"merged_into_id": None}}, {"old"})


def test_score_v2_uses_full_and_repeat_manifests(tmp_path, monkeypatch):
    from app.services.knowledge_research.gold.expansion import V2

    manifest = list(rows(V2))
    gold = tmp_path / "gold.json"
    repeat = tmp_path / "repeat.json"
    ai = tmp_path / "ai.json"
    output = tmp_path / "score.json"
    for path in (gold, repeat):
        records = [
            marked(
                x["题目ID"] + "/" + x["小问"], families=["FUNC-F08"], first="FUNC-F08"
            )
            for x in manifest
            if path == gold or x["复标"] == "1"
        ]
        path.write_text(json.dumps(records))
    ai.write_text("{}")
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "score",
            str(gold),
            str(ai),
            "--version",
            "v2",
            "--repeat",
            str(repeat),
            "--output",
            str(output),
        ],
    )
    main()
    result = json.loads(output.read_text())["分层"]
    assert result["整体"]["样本数"] == 180
    assert result["整体"]["复标交集数"] == 50
    assert result["整体"]["复标细分一致率"]["分子"] == 50
    assert result["未用于发现"]["样本数"] == sum(x["分区"] == "验证" for x in manifest)


def test_multilabel_types_macro_and_binary_agreement(tmp_path):
    gold = {
        "a": marked("a", types=["M01", "M02"], first=""),
        "b": marked("b", types=["none"], first=None),
        "c": marked("c", families=[], first="", need=True, newNote="新增"),
    }
    del gold["c"]["first"]
    path = tmp_path / "gold.json"
    path.write_text(json.dumps(list(gold.values())))
    assert labels(path, gold, {"A"}) == gold
    ai = {
        "a": dict(types=["M01", "M03"]),
        "b": dict(types=["none"]),
        "c": dict(families=[]),
    }
    repeat = {**gold, "a": marked("a", types=["M01", "M03"], families=["B"], first="B")}
    scores = metrics(list(gold), gold, ai, repeat, ai, catalog={"A", "B", "C"})
    types = scores["细分多标签"]
    assert types["逐题"]["a"]["jaccard"] == 1 / 3
    assert types["微平均"] == dict(
        tp=2, fp=1, fn=1, precision=2 / 3, recall=2 / 3, f1=2 / 3, jaccard=1 / 2
    )
    assert types["宏平均（按题）"]["f1"] == 0.75
    assert types["宏平均（按标签）"]["f1"] == 0.5
    assert types["逐标签"]["M01"]["f1"] == 1
    assert types["逐标签"]["M02"]["f1"] == 0
    assert types["逐标签"]["M14"]["f1"] is None
    assert scores["题族多标签"]["逐题"]["c"]["jaccard"] == 1
    assert scores["复标题族集合一致率"]["逐标签Cohen_kappa"] == {
        "A": 0.4,
        "B": 0,
        "C": None,
    }
    assert scores["复标细分一致率"]["Jaccard均值"] == pytest.approx(7 / 9)
    assert scores["复标细分一致率"]["逐标签Cohen_kappa"]["M02"] == 0
    assert scores["AI重复细分一致率"]["Jaccard均值"] == 1
    assert scores["细分缺结果"] == 1


def test_family_order_first_and_count_do_not_affect_scores():
    names = list("ABCDE")
    pred = {"x": {"families": names[::-1]}}
    result = []
    for first in ("", "A", "E", None):
        gold = {"x": marked("x", families=names, first=first)}
        result.append(metrics(["x"], gold, pred, {}, {})["题族多标签"])
    assert all(s == result[0] for s in result)
    assert result[0]["微平均"]["f1"] == 1
