"""在 backend 目录运行 python -m app.services.knowledge_research.gold.consensus。

按冻结清单合成两批四方 v3.1 修正标注。只读既有记录，不重新调用模型。
"""

from collections import Counter
import csv
import json

from ..catalog import load_s5b
from . import OUT
from .expansion import V2
from .sample import GRADES, MANIFEST, rows
from .score import labels, type_choices


def votes(records, field):
    return Counter(code for r in records for code in set(r[field]))


def consensus(records):
    """每方每标签一票。互斥细分各得两票时原样预填，必须人工解冲突。"""
    if len(records) != 4 or len({r["id"] for r in records}) != 1:
        raise ValueError("每个小问须有四份预标")

    def selected(field):
        return sorted(k for k, n in votes(records, field).items() if n >= 2)

    families = selected("families")
    types = selected("types")
    grades = sorted((r["grade"] for r in records), key=GRADES.index)
    issues = [r for r in records if r["issue"]]
    need = sum(r["need"] for r in records) >= 3
    pending = []
    if not families and not need:
        pending.append("题族无共识")
    if not types or not type_choices(types):
        pending.append("细分冲突" if types else "细分无共识")
    if grades.count(grades[1]) < 3:
        pending.append("难度")
    if len(issues) == 2:
        pending.append("题目问题")
    if len(issues) >= 3:
        kinds = Counter(r["issue"] for r in issues)
        issue = next((k for k, n in kinds.items() if n >= 3), "其他问题")
    else:
        issue = ""

    def notes(key):
        return "；".join(sorted({r[key] for r in records if r[key]}))

    return {
        "id": records[0]["id"],
        "families": families,
        "first": "",
        "types": types,
        "other": notes("other") if "other" in types else "",
        "need": need,
        "newNote": notes("newNote") if need else "",
        "grade": grades[1],
        "issue": issue,
        "issueNote": notes("issueNote") if issue else "",
        "uncertain": bool(pending),
    }, pending


def sources():
    """按 ID 对齐，首批 antigravity2 对应第二批 antigravity。"""
    catalog = load_s5b(version="v3.1")[0]

    def ids(path):
        return [r["题目ID"] + "/" + r["小问"] for r in rows(path)]

    order = ids(V2)
    old = set(ids(MANIFEST))
    batches = (("v1", old), ("v2", set(order) - old))
    sources = {}
    for name in ("claude", "codex", "kiro", "antigravity"):
        combined = {}
        for version, expected in batches:
            source = (
                "antigravity2" if name == "antigravity" and version == "v1" else name
            )
            path = OUT / f"单调性_{version}_ai预标/out/{source}_v3_1.json"
            combined.update(labels(path, expected, catalog))
        sources[name] = combined
    return order, sources


def main():
    order, by_source = sources()
    result = []
    differences = []
    for key in order:
        records = [data[key] for data in by_source.values()]
        record, pending = consensus(records)
        result.append(record)
        row = [key]
        for field in ("families", "types"):
            counts = votes(records, field)
            row.extend(
                [
                    "、".join(f"{k}({counts[k]})" for k in record[field]),
                    "、".join(sorted(k for k, n in counts.items() if n == 1)),
                ]
            )
        row.extend(
            [
                "、".join(pending),
                *(
                    json.dumps(
                        [r["families"], r["types"], r["grade"], r["issue"], r["need"]],
                        ensure_ascii=False,
                    )
                    for r in records
                ),
            ]
        )
        if (
            pending
            or any(
                len({frozenset(r[f]) for r in records}) > 1
                for f in ("families", "types")
            )
            or any(len({r[f] for r in records}) > 1 for f in ("grade", "issue", "need"))
        ):
            differences.append(row)
    folder = OUT / "单调性_v2"
    page = folder / "共识预标_180题_多归属.page.json"
    page.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    labels(page, order, load_s5b(version="v3.2")[0])
    with (folder / "四方分歧清单_多归属.csv").open(
        "w", encoding="utf-8-sig", newline=""
    ) as file:
        writer = csv.writer(file)
        writer.writerow(
            [
                "小问ID",
                "题族(票数)",
                "一票题族候选",
                "细分(票数)",
                "一票细分候选",
                "待核",
                *by_source,
            ]
        )
        writer.writerows(differences)


if __name__ == "__main__":
    main()
