"""单调性离线评分，在 backend 目录运行

python -m app.services.knowledge_research.gold.score 初标.json predictions.json --repeat 复标.csv
--version v2 使用扩充清单与 v3.2 题族，默认 v1 清单与 v1 题族。
--dictionary-version 可单独指定题族版本（如评分备份中的 v1 预测）。
--ai-repeat 可另外传同格式第二轮预测。预测 JSON 以 UUID/小问 为键，
families 和 types 是题族及细分题型的 ID 集合，格式为数组，[] 表示拒判，
缺字段或 null 表示未评。family_source 标明来源。s5a 与 s7 供历史对照。
difficulty 取四档中文名或 null。评分不读取数据库，也不调用模型。
"""

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import sys
from typing import get_args

from ..catalog import Version, load_s5b
from . import DICTIONARY_BY_SAMPLE
from .expansion import V2
from .sample import GRADES, GROUPS, MANIFEST, rows

TYPES = {"none", "other"} | {f"M{i:02}" for i in range(1, 15)}
SCORES = ("precision", "recall", "f1", "jaccard")


def read_json(path):
    def unique(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError(f"{path.name} 存在重复键")
        return obj

    return json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique)


def choices(value, valid):
    return (
        isinstance(value, list)
        and all(isinstance(x, str) and x in valid for x in value)
        and len(value) == len(set(value))
    )


def type_choices(value):
    return choices(value, TYPES) and (
        len(value) <= 1 or not {"none", "other"}.intersection(value)
    )


def labels(path, expected, catalog):
    if path.suffix.lower() == ".csv":
        records = list(rows(path))
        for record in records:
            for k in (
                "families",
                "types",
                "need",
                "newNote",
                "other",
                "issueNote",
                "uncertain",
            ):
                record[k] = json.loads(record[k])
    else:
        records = read_json(path)
    if not isinstance(records, list):
        raise ValueError("标注应为数组")
    data = {}
    for r in records:
        key = r["id"]
        if key in data or key not in expected:
            raise ValueError(f"标注重复或不在本轮清单中 {key}")
        first = r.get("first")
        if not (
            choices(r["families"], catalog)
            and (first in ("", None) or first in r["families"])
            and (
                type_choices(r["types"])
                or (r["uncertain"] is True and choices(r["types"], TYPES))
            )
            and r["grade"] in ("", *GRADES)
            and all(isinstance(r[k], bool) for k in ("need", "uncertain"))
            and all(
                isinstance(r[k], str)
                for k in ("issue", "issueNote", "newNote", "other")
            )
        ):
            raise ValueError(f"无效标注 {key}")
        data[key] = r
    if set(data) != set(expected):
        raise ValueError(
            "标注文件与清单不匹配，请传入本轮完整导出文件，允许含未完成记录"
        )
    return data


def predictions(path, expected, catalog):
    data = read_json(path)
    if not isinstance(data, dict) or data.keys() - set(expected):
        raise ValueError("预测文件与清单不匹配")
    for key, p in data.items():
        if (
            not isinstance(p, dict)
            or p.get("difficulty") not in (None, *GRADES)
            or any(
                p.get(k) is not None and not isinstance(p[k], str)
                for k in ("family_source", "difficulty_source")
            )
            or any(
                p.get(k) is not None and not choices(p[k], catalog)
                for k in ("families", "s5a")
            )
            or (p.get("types") is not None and not type_choices(p["types"]))
            or p.get("s7")
            not in (
                None,
                "未召回",
                "未决",
                "辅助",
                "无关",
                "反求参数",
                "判定",
                "解不等式",
                "其他主考",
            )
        ):
            raise ValueError(f"无效预测 {key}")
    return data


def disposition(r):
    if r["issue"]:
        return "问题题" if r["issueNote"].strip() else "未完成"
    if (
        not (r["families"] or r["need"])
        or not r["grade"]
        or not r["types"]
        or (r["need"] and not r["newNote"].strip())
        or ("other" in r["types"] and not r["other"].strip())
    ):
        return "未完成"
    return "不确定" if r["uncertain"] else "有效"


def rate(values):
    results = list(values)
    total = len(results)
    hits = sum(results)
    return {"分子": hits, "分母": total, "比例": hits / total if total else None}


def agreement(pairs):
    pairs = list(pairs)
    result = rate(x == y for x, y in pairs)
    a = Counter(x for x, _ in pairs)
    b = Counter(y for _, y in pairs)
    n = len(pairs)
    expected = sum(count * b[k] for k, count in a.items())
    # 直接使用计数，避免全为一个类别时的浮点误差。
    denom = n * n - expected
    result["Cohen_kappa"] = (result["分子"] * n - expected) / denom if denom else None
    return result


def set_scores(tp, fp, fn):
    if tp + fp + fn == 0:
        return dict.fromkeys(SCORES, 1.0)
    return {
        "precision": tp / (tp + fp) if tp + fp else 0.0,
        "recall": tp / (tp + fn) if tp + fn else 0.0,
        "f1": 2 * tp / (2 * tp + fp + fn),
        "jaccard": tp / (tp + fp + fn),
    }


def label_scores(tp, fp, fn):
    return set_scores(tp, fp, fn) | {"tp": tp, "fp": fp, "fn": fn}


def means(results):
    results = list(results)
    return {
        score: sum(row[score] for row in results) / len(results) if results else None
        for score in SCORES
    }


def multilabel(ids, expected, predicted, field, vocabulary):
    per_item = {}
    correct = Counter()
    extra = Counter()
    missed = Counter()
    for key in ids:
        truth = set(expected[key][field])
        guess = set(predicted[key][field])
        tp, fp, fn = truth & guess, guess - truth, truth - guess
        correct.update(tp)
        extra.update(fp)
        missed.update(fn)
        per_item[key] = label_scores(len(tp), len(fp), len(fn))

    observed = correct.keys() | extra.keys() | missed.keys()
    per_label = {}
    for code in sorted(set(vocabulary) | observed):
        tp, fp, fn = correct[code], extra[code], missed[code]
        scores = (
            label_scores(tp, fp, fn)
            if code in observed
            else (dict.fromkeys(SCORES) | {"tp": 0, "fp": 0, "fn": 0})
        )
        per_label[code] = scores | {"support": tp + fn}
    return {
        "评估数": len(per_item),
        "逐题": per_item,
        "微平均": label_scores(correct.total(), extra.total(), missed.total())
        if per_item
        else dict.fromkeys(SCORES) | {"tp": 0, "fp": 0, "fn": 0},
        "宏平均（按题）": means(per_item.values()),
        "宏平均（按标签）": means(per_label[code] for code in sorted(observed)),
        "逐标签": per_label,
    }


def multilabel_agreement(pairs, vocabulary):
    sets = [(frozenset(x), frozenset(y)) for x, y in pairs]
    observed = set().union(*(x | y for x, y in sets))
    return agreement(sets) | {
        "Jaccard均值": (
            sum(len(x & y) / len(x | y) if x or y else 1.0 for x, y in sets) / len(sets)
            if sets
            else None
        ),
        "逐标签Cohen_kappa": {
            code: agreement((code in x, code in y) for x, y in sets)["Cohen_kappa"]
            if code in observed
            else None
            for code in sorted(set(vocabulary) | observed)
        },
    }


def metrics(ids, gold, ai, repeat, again, catalog=()):
    status = Counter(disposition(gold[k]) for k in ids)
    valid = [k for k in ids if disposition(gold[k]) == "有效"]

    def evaluated(keys, subject, field):
        return [k for k in keys if subject.get(k, {}).get(field) is not None]

    family_ids = evaluated(valid, ai, "families")
    type_ids = evaluated(valid, ai, "types")

    def repeated(field, vocabulary):
        return multilabel_agreement(
            (
                (ai[k][field], again[k][field])
                for k in evaluated(evaluated(ids, ai, field), again, field)
            ),
            vocabulary,
        )

    def distances(keys):
        return [
            abs(GRADES.index(gold[k]["grade"]) - GRADES.index(ai[k]["difficulty"]))
            for k in keys
            if ai.get(k, {}).get("difficulty")
        ]

    delta = distances(valid)
    pairs = [k for k in valid if k in repeat and disposition(repeat[k]) == "有效"]
    history = [
        k for k in valid if ai.get(k, {}).get("s5a") is not None and gold[k]["families"]
    ]
    pilot = [k for k in valid if ai.get(k, {}).get("s7") is not None]
    positive = [k for k in pilot if "none" not in gold[k]["types"]]
    called = [
        k for k in pilot if ai[k]["s7"] in {"反求参数", "判定", "解不等式", "其他主考"}
    ]
    by_source = defaultdict(list)
    for k in valid:
        if ai.get(k, {}).get("difficulty"):
            by_source[ai[k].get("difficulty_source") or "未注明"].append(k)
    return {
        "样本数": len(ids),
        "预测覆盖（含未标注）": {
            "题族排名来源": dict(
                Counter(
                    ai[k].get("family_source") or "未注明"
                    for k in ids
                    if ai.get(k, {}).get("families") is not None
                )
            ),
            "有候选": sum(bool(ai.get(k, {}).get("families")) for k in ids),
            "满三候选": sum(len(ai.get(k, {}).get("families") or []) >= 3 for k in ids),
            "S5A历史记录": sum(ai.get(k, {}).get("s5a") is not None for k in ids),
            "S7历史记录": sum(ai.get(k, {}).get("s7") is not None for k in ids),
            "可比难度": sum(bool(ai.get(k, {}).get("difficulty")) for k in ids),
        },
        "标注状态": dict(status),
        "题族缺结果": len(valid) - len(family_ids),
        "细分缺结果": len(valid) - len(type_ids),
        "仅需新题族": sum(not gold[k]["families"] for k in valid),
        "题族多标签": multilabel(family_ids, gold, ai, "families", catalog),
        "细分多标签": multilabel(type_ids, gold, ai, "types", TYPES),
        "拒判率": rate(not ai[k]["families"] for k in family_ids),
        "S5A已有命中与教师归属有交集": rate(
            bool(set(ai[k]["s5a"]).intersection(gold[k]["families"])) for k in history
        ),
        "S7单调性主考误套率": rate(k not in positive for k in called),
        "S7单调性主考漏召回率": rate(k not in called for k in positive),
        "S7初筛漏召回率": rate(ai[k]["s7"] == "未召回" for k in positive),
        "难度缺结果": len(valid) - len(delta),
        "难度完全一致率": rate(d == 0 for d in delta),
        "难度相差一档以内": rate(d <= 1 for d in delta),
        "难度分来源": {
            source: {
                "完全一致": rate(d == 0 for d in distances(keys)),
                "一档以内": rate(d <= 1 for d in distances(keys)),
            }
            for source, keys in by_source.items()
        },
        "复标交集数": sum(k in repeat for k in ids),
        "复标题族集合一致率": multilabel_agreement(
            ((gold[k]["families"], repeat[k]["families"]) for k in pairs), catalog
        ),
        "复标细分一致率": multilabel_agreement(
            ((gold[k]["types"], repeat[k]["types"]) for k in pairs), TYPES
        ),
        "复标难度一致率": agreement(
            (gold[k]["grade"], repeat[k]["grade"]) for k in pairs
        ),
        "AI重复题族集合一致率": repeated("families", catalog),
        "AI重复细分一致率": repeated("types", TYPES),
    }


def report(manifest, gold, ai, repeat, again, catalog=()):
    groups = defaultdict(list)
    for k, row in manifest.items():
        groups["整体"].append(k)
        kind = row["卷类"]
        groups[kind].append(k)
        if kind in GROUPS[0]:
            groups["高考"].append(k)
        if kind in GROUPS[1]:
            groups["一二模"].append(k)
        for label in ("含图", "AI未召回", "易混淆", "曾用于发现", "讲义同源", "复标"):
            if row[label] == "1":
                groups[label].append(k)
        if row.get("分区") == "高疑待核":
            groups["近重复核对后选入"].append(k)
        elif row["曾用于发现"] == "0":
            groups["未用于发现"].append(k)
            if row["讲义同源"] == "0":
                groups["未用于发现且无已知讲义同源"].append(k)
    return {
        "口径": [
            "问题题、不确定及未完成不作金标。缺字段和 null 为未评，空数组为拒判。兼容字段 first 不计分。",
            "题族和细分均比较无序集合。细分 none 和 other 是正常标签。仅需新题族的小问以空题族集合计分。",
            "双方空集时精确率、召回率、F1 和 Jaccard 为 1，单边空集时为 0。微平均汇总 TP、FP、FN，按题宏平均等权平均小问，按标签宏平均等权平均双方至少出现一次的标签。",
            "逐标签 support 为金标阳性数。双方均未出现的标签各项分数为空。拒判分母为有题族结果的有效小问。",
            "S5-A 为已存单问题族集合，换版时仅计入能明确分配的候选。S7 仅在留有记录的子集按单调性主考评估，另列初筛漏召回。",
            "复标用双方有效交集，AI 复测比较两次共同评测的集合（含拒判）。一致性同时给出 Jaccard 均值、集合完全一致率与逐标签二元 Cohen κ。无样本或期望一致率为 1 时 κ 为空。",
        ],
        "分层": {
            name: metrics(ids, gold, ai, repeat, again, catalog)
            for name, ids in groups.items()
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", choices=("v1", "v2"), default="v1")
    parser.add_argument("--dictionary-version", choices=get_args(Version))
    parser.add_argument("gold", type=Path)
    parser.add_argument("ai", type=Path)
    parser.add_argument("--repeat", type=Path)
    parser.add_argument("--ai-repeat", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    path = V2 if args.version == "v2" else MANIFEST
    inputs = (args.gold, args.ai, args.repeat, args.ai_repeat, MANIFEST, V2)
    if (
        args.output
        and args.output.exists()
        and any(path and args.output.samefile(path) for path in inputs)
    ):
        parser.error("评分报告不能覆盖标注、预测或抽样清单")
    manifest = {r["题目ID"] + "/" + r["小问"]: r for r in rows(path)}
    subset = {k for k, r in manifest.items() if r["复标"] == "1"}
    dictionary = args.dictionary_version or DICTIONARY_BY_SAMPLE[args.version]
    catalog = load_s5b(version=dictionary)[0]
    gold = labels(args.gold, manifest, catalog)
    ai = predictions(args.ai, manifest, catalog)
    repeat = labels(args.repeat, subset, catalog) if args.repeat else {}
    again = predictions(args.ai_repeat, manifest, catalog) if args.ai_repeat else {}
    result = (
        json.dumps(
            {"清单版本": args.version, "题族版本": dictionary}
            | report(manifest, gold, ai, repeat, again, catalog),
            ensure_ascii=False,
            indent=2,
        )
        + "\n"
    )
    if args.output:
        args.output.write_text(result, encoding="utf-8")
    else:
        sys.stdout.write(result)


if __name__ == "__main__":
    main()
