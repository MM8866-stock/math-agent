"""在 backend 执行 python -m app.services.metadata.difficulty_gold_score 标注.json [--output 评分.json]。

按人工填写的字段独立比较。combined 以两轮题次为分母，common 仅保留全部
18 轮均有该字段的题再汇总两轮。比例为 0～1，分母为零时为 null。
"""

import argparse
import json
import sys
from itertools import product
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

from app.services.knowledge_research.corpus import ROOT
from app.services.metadata.catalog import LEVEL_ORDER
from app.services.metadata.matrix import MATRIX_KEYS, load_matrix_seed

REPORTS = ROOT / ".runtime/reports/难度一致性_20261224"
EFFORTS = ("off", "medium", "high")
SCHEMES = ("A", "B", "C")
ORDERS = {
    "grade": load_matrix_seed().source_manifest["labels"],
    **dict.fromkeys(MATRIX_KEYS, LEVEL_ORDER),
}


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)


class _Dimensions(_StrictModel):
    knowledge: str | None
    computation: str | None
    thinking: str | None


class _Item(_StrictModel):
    id: str
    grade: str | None
    dims: _Dimensions
    note: str


class _Export(_StrictModel):
    version: Literal["difficulty_gold_v1"]
    items: list[_Item]


def load_predictions(reports: Path = REPORTS) -> dict:
    """返回 强度 → A1…C2 → uuid/whole → {grade, dims}，不混入旧实验和合并调用。"""
    mixed = json.loads((reports / "思考强度/逐题结果.json").read_text(encoding="utf-8"))
    high = json.loads((reports / "high全量/逐题结果.json").read_text(encoding="utf-8"))
    sources = {"off": mixed["off"], "medium": mixed["medium"], "high": high}
    return {
        effort: {key: data[key] for key in ("A1", "A2", "B1", "B2", "C1", "C2")}
        for effort, data in sources.items()
    }


def _metrics(deltas: list[int | None]) -> dict:
    valid = [d for d in deltas if d is not None]
    n = len(valid)
    counts = {
        "exact": valid.count(0),
        "within_one": sum(abs(d) <= 1 for d in valid),
        "easier": sum(d < 0 for d in valid),
        "harder": sum(d > 0 for d in valid),
    }
    return {
        "labeled": len(deltas),
        "missing": len(deltas) - n,
        "n": n,
        **counts,
        **{f"{key}_rate": value / n if n else None for key, value in counts.items()},
    }


def _differences(rows: dict, labels: dict) -> dict:
    """差值为预测减人工，负值表示预测偏易。没有预测的题保留为缺测。"""
    differences = {}
    for field, targets in labels.items():
        differences[field] = {}
        for key, target in targets.items():
            row = rows.get(key, {})
            value = (
                row.get("grade") if field == "grade" else row.get("dims", {}).get(field)
            )
            if value is not None and value not in ORDERS[field]:
                raise ValueError(f"{key} 的 {field} 预测等级无效")
            differences[field][key] = (
                None if value is None else ORDERS[field].index(value) - target
            )
    return differences


def score(payload: dict, predictions: dict, manifest: list[str] | None = None) -> dict:
    if manifest is None:
        from app.services.metadata.difficulty_gold import load_manifest

        manifest = load_manifest()
    items = _Export.model_validate(payload).items
    if len(items) != len(manifest) or {item.id for item in items} != set(manifest):
        raise ValueError("标注题目必须与冻结题单完全一致，不能重复或缺失")

    labels = {}
    for field, order in ORDERS.items():
        labels[field] = {}
        for item in items:
            value = item.grade if field == "grade" else getattr(item.dims, field)
            if value is not None:
                if value not in order:
                    raise ValueError(f"{item.id} 的 {field} 等级无效")
                labels[field][item.id + "/whole"] = order.index(value)

    deltas = {
        (effort, scheme, number): _differences(
            predictions[effort][scheme + str(number)], labels
        )
        for effort, scheme, number in product(EFFORTS, SCHEMES, (1, 2))
    }
    common = {
        field: [
            key
            for key in targets
            if all(d[field][key] is not None for d in deltas.values())
        ]
        for field, targets in labels.items()
    }
    scores = {}
    for effort in EFFORTS:
        scores[effort] = {}
        for scheme in SCHEMES:
            rounds = [deltas[effort, scheme, number] for number in (1, 2)]
            scores[effort][scheme] = {
                name: {
                    field: _metrics([r[field][key] for r in selected for key in keys])
                    for field, keys in subset.items()
                }
                for name, selected, subset in (
                    ("round1", rounds[:1], labels),
                    ("round2", rounds[1:], labels),
                    ("combined", rounds, labels),
                    ("common", rounds, common),
                )
            }
    return {
        "questions": len(items),
        "labeled": {key: len(values) for key, values in labels.items()},
        "common_questions": {key: len(values) for key, values in common.items()},
        "scores": scores,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("annotations", type=Path)
    parser.add_argument("--reports", type=Path, default=REPORTS)
    parser.add_argument("--output", type=Path, help="另存完整评分 JSON，路径须不存在")
    args = parser.parse_args()
    try:
        payload = json.loads(args.annotations.read_text(encoding="utf-8"))
        result = score(payload, load_predictions(args.reports))
        if args.output:
            with args.output.open("x", encoding="utf-8") as file:
                json.dump(result, file, ensure_ascii=False, indent=2)
    except (OSError, ValueError, KeyError) as exc:
        parser.error(str(exc))

    sys.stdout.write(f"共 {result['questions']} 题，人工已标 {result['labeled']}\n")
    sys.stdout.write("强度\t方案\t两轮题次\t有效\t缺测\t一致\t一档内\t偏易\t偏难\n")
    for effort, schemes in result["scores"].items():
        for scheme, group in schemes.items():
            for field, stats in group["combined"].items():
                if not stats["labeled"] and field != "grade":
                    continue
                rates = [
                    stats[key + "_rate"]
                    for key in ("exact", "within_one", "easier", "harder")
                ]
                values = "\t".join(
                    "—" if rate is None else f"{rate:.1%}" for rate in rates
                )
                sys.stdout.write(
                    f"{effort}\t{scheme}\t{field}\t{stats['n']}\t{stats['missing']}\t{values}\n"
                )


if __name__ == "__main__":
    main()
