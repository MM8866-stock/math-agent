"""迁移单调性 v1 的四份预标并更新扩充样本的题族清单。

在 backend 目录运行 python -B -m app.services.knowledge_research.gold.migrate。
splits_v3.csv 只记录这批冻结样本逐问核对的分派，不参与题干推荐或抽样。
"""

from collections import Counter, defaultdict
import csv
import json
from pathlib import Path

from ..catalog import DATA, load_s5b
from . import DICTIONARY_BY_SAMPLE, OUT
from .expansion import V2
from .sample import MANIFEST, rows
from .score import labels

SOURCES = ("kiro", "codex", "antigravity2", "共识预标")


def migration_plan(catalog):
    """分派以 UUID/小问 为键。每个手工判定必须落在映射表列明的分支中。"""
    mapping = {}
    for r in rows(DATA / "family_map_v3.csv"):
        if r["版本"] != "v1":
            continue
        old = r["旧ID"]
        targets = tuple(r["新ID"].split(","))
        if old in mapping or not set(targets) <= catalog.keys():
            raise ValueError(f"无效的 v1 映射 {old}")
        mapping[old] = targets
    index = {(r["题库号"], r["小问"]): r["题目ID"] + "/" + r["小问"] for r in rows(V2)}
    decisions = defaultdict(dict)
    for r in rows(Path(__file__).with_name("splits_v3.csv")):
        key = index[r["题库号"], r["小问"]]
        old = r["旧ID"]
        chosen = tuple(r["新ID"].split(",")) if r["新ID"] else ()
        if old in decisions[key] or not set(chosen) <= set(mapping[old]):
            raise ValueError(f"无效分派 #{r['题库号']} {old}")
        decisions[key][old] = chosen
    return mapping, decisions


def project(families, mapping, decisions):
    return list(
        dict.fromkeys(
            target for old in families for target in decisions.get(old) or mapping[old]
        )
    )


def migrate_record(record, mapping, decisions):
    old = record["families"]
    if not old:
        return record.copy(), "原无题族"
    split = [code for code in old if len(mapping[code]) > 1]
    ambiguous = any(not decisions.get(code) for code in split)
    # 首选也必须在候选中。若旧首选无法细分，暂按表序展示，整条标为不确定。
    first = record.get("first")
    result = record | {
        "families": project(old, mapping, decisions),
        "first": (decisions.get(first) or mapping[first])[0] if first else "",
        "uncertain": record["uncertain"] or ambiguous,
    }
    return result, "拆分待定" if ambiguous else "按条件分配" if split else "直接映射"


def search_aliases(family):
    terms = [
        *family["handout_aliases"],
        *family.get("method_tags", []),
        *family.get("framing_tags", []),
    ]
    for clue in family.get("tag_clues", []):
        terms.extend([clue["name"], *clue["aliases"]])
    return list(dict.fromkeys(terms))


def main():
    catalog = load_s5b(version="v3")[0]
    mapping, decisions = migration_plan(catalog)
    original = load_s5b()[0]
    if mapping.keys() != original.keys():
        raise ValueError("映射表未完整覆盖 v1")
    manifest = {r["题目ID"] + "/" + r["小问"]: r for r in rows(MANIFEST)}
    folder = OUT / "单调性_v1_ai预标/out"
    report = []
    for name in SOURCES:
        source = labels(folder / f"{name}.page.json", manifest, original)
        converted = []
        counts = Counter()
        pending = []
        for key, record in source.items():
            new, status = migrate_record(record, mapping, decisions[key])
            converted.append(new)
            counts[status] += 1
            if status == "拆分待定":
                counts["新增不确定"] += int(not record["uncertain"])
                pending.append(
                    "#" + manifest[key]["题库号"] + "/" + manifest[key]["小问"]
                )
        path = folder / f"{name}_v3.page.json"
        path.write_text(json.dumps(converted, ensure_ascii=False, indent=2))
        labels(path, manifest, catalog)
        report.append(
            [
                name,
                len(converted),
                counts["直接映射"],
                counts["按条件分配"],
                counts["原无题族"],
                counts["拆分待定"],
                counts["新增不确定"],
                sum(r["uncertain"] for r in converted),
                "、".join(pending),
            ]
        )
    with (folder / "题族v3迁移报告.csv").open(
        "w", encoding="utf-8-sig", newline=""
    ) as f:
        writer = csv.writer(f)
        writer.writerow(
            [
                "来源",
                "小问数",
                "直接映射",
                "按条件分配",
                "原无题族",
                "拆分待定",
                "因拆分新增不确定",
                "迁移后不确定总数",
                "待定小问（保留所有去向）",
            ]
        )
        writer.writerows(report)
    version = DICTIONARY_BY_SAMPLE["v2"]
    catalog = load_s5b(version=version)[0]
    kit = OUT / "单调性_v2_ai预标/kit/families.md"
    kit.write_text(
        f"# {version} 共 {len(catalog)} 个题族（code｜题族名｜专题｜讲义别名、属性和旧族线索）\n\n"
        "列出全部适用题族，实际考查的目标与方法同时归属。指定区间严格增减辨识和多项函数性质筛选中的单调性题，细分通常选 `other`。\n\n"
        + "".join(
            f"- `{code}`｜{f['canonical_name']}｜{f['topic']}｜{'、'.join(search_aliases(f))}\n"
            for code, f in catalog.items()
        )
    )


if __name__ == "__main__":
    main()
