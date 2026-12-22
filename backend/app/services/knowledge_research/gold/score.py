"""单调性离线评分，在 backend 目录运行

python -m app.services.knowledge_research.gold.score 初标.json predictions.json --repeat 复标.csv
--version v2 使用扩充清单与 v3.1 题族，默认 v1 清单与 v1 题族。
--dictionary-version 可单独指定题族版本（如评分备份中的 v1 预测）。
--ai-repeat 可另外传同格式第二轮预测。预测 JSON 以 UUID/小问 为键，
families 为按推荐顺序排列的题族 ID 数组，[] 表示拒判，缺字段表示未评。
family_source 标明排名来源。s5a 与 s7 分别供历史对照，s5a_v1 留存改版前的 ID。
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
        if not (
            choices(r["families"], catalog)
            and (r["first"] in r["families"] if r["families"] else r["first"] == "")
            and choices(r["types"], TYPES)
            and not (len(r["types"]) > 1 and {"none", "other"}.intersection(r["types"]))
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
        not (r["first"] or r["need"])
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


def metrics(ids, gold, ai, repeat, again):
    status = Counter(disposition(gold[k]) for k in ids)
    valid = [k for k in ids if disposition(gold[k]) == "有效"]
    evaluated = [k for k in valid if ai.get(k, {}).get("families") is not None]
    existing = [k for k in evaluated if gold[k]["families"]]
    issued = [k for k in evaluated if ai[k]["families"]]

    def match(k, n):
        return bool(set(ai[k]["families"][:n]).intersection(gold[k]["families"]))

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
        "题族缺结果": len(valid) - len(evaluated),
        "仅需新题族": sum(not gold[k]["families"] for k in valid),
        "首选准确率": rate(match(k, 1) for k in existing),
        "严格首选一致率": rate(
            ai[k]["families"][:1] == [gold[k]["first"]] for k in existing
        ),
        "前三准确率": rate(match(k, 3) for k in existing),
        "误套率": rate(not match(k, 1) for k in issued),
        "漏召回率": rate(not match(k, 3) for k in existing),
        "拒判率": rate(not ai[k]["families"] for k in evaluated),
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
        "复标首选一致率": agreement(
            (gold[k]["first"], repeat[k]["first"]) for k in pairs
        ),
        "复标题族集合一致率": agreement(
            (tuple(sorted(gold[k]["families"])), tuple(sorted(repeat[k]["families"])))
            for k in pairs
        ),
        "复标细分一致率": agreement(
            (tuple(sorted(gold[k]["types"])), tuple(sorted(repeat[k]["types"])))
            for k in pairs
        ),
        "复标难度一致率": agreement(
            (gold[k]["grade"], repeat[k]["grade"]) for k in pairs
        ),
        "AI重复首选一致率": agreement(
            (tuple(ai[k]["families"][:1]), tuple(again[k]["families"][:1]))
            for k in ids
            if ai.get(k, {}).get("families") is not None
            and again.get(k, {}).get("families") is not None
        ),
    }


def report(manifest, gold, ai, repeat, again):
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
            "问题题、不确定及未完成不作金标。缺预测单列，空数组为拒判。分母为零或期望一致率为一时相应结果为空。",
            "首选、前三以命中任一合理归属为准，严格首选只认教师首选。无现成归属不计入准确率和漏召回率。",
            "误套按有推荐但首项不被接受计，漏召回按前三均未命中计（含拒判）。拒判分母为有题族结果的有效小问。",
            "S5-A 为已存单问题族集合，换版时仅计入能明确分配的候选。S7 仅在留有记录的子集按单调性主考评估，另列初筛漏召回。",
            "复标用双方有效交集，纯新题族记为同一类别。AI 复测比较两次共同评测的首选（含拒判），均使用未加权 kappa。",
        ],
        "分层": {
            name: metrics(ids, gold, ai, repeat, again) for name, ids in groups.items()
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
            | report(manifest, gold, ai, repeat, again),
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
