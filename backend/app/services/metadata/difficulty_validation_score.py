"""标完后在 backend 执行 python -m app.services.metadata.difficulty_validation_score 人工v2.json 人工v1.json --output 新文件.json。

验证集和训练集分别汇总，A 为旧规则，N 为修订版。每个字段的混淆矩阵以人工为行、
模型为列，由低到高排列。两轮按题次合计，另列全部八次评定均有结论的共同题集。
"""

import argparse
from itertools import product
import json
from pathlib import Path
from typing import Literal

from app.services.metadata import difficulty_gold, difficulty_gold_score as gold
from app.services.metadata.difficulty_validation import REPORTS, validation_ids
from app.services.metadata.matrix import (
    MATRIX_KEYS,
    MATRIX_VERSION,
    MATRIX_VERSION_V2_1,
    matrix_label,
)

ARMS = tuple(product(("off", "high"), ("A", "N")))
STAGES = {f"{effort}/{scheme}{r}" for effort, scheme in ARMS for r in (1, 2)}


class ValidationExport(gold._Export):
    version: Literal["difficulty_gold_v2"]


def _validate_predictions(predictions, ids):
    keys = {uid + "/whole" for uid in ids}
    if set(predictions) != STAGES or any(
        set(rows) != keys for rows in predictions.values()
    ):
        raise ValueError("评定轮次或题目与冻结清单不符")
    for rows in predictions.values():
        for row in rows.values():
            if row is None:
                continue
            dims = row["dims"]
            if (
                set(dims) != set(MATRIX_KEYS)
                or any(dims[k] not in gold.ORDERS[k] for k in MATRIX_KEYS)
                or matrix_label(**dims) != row["grade"]
            ):
                raise ValueError("预测三维不合法或与总档不符")


def _measure(targets, rounds, size):
    matrix = [[0] * size for _ in range(size)]
    diffs = []
    for turn in rounds:
        for key, level in targets.items():
            delta = turn[key]
            diffs.append(delta)
            if delta is not None:
                matrix[level][level + delta] += 1
    return {**gold._metrics(diffs), "matrix": matrix}


def _group(items, predictions):
    result = {f"{effort}/{scheme}": {} for effort, scheme in ARMS}
    for field, order in gold.ORDERS.items():
        targets = {}
        for item in items:
            level = item.grade if field == "grade" else getattr(item.dims, field)
            if level is not None:
                if level not in order:
                    raise ValueError(f"人工 {field} 等级非法")
                targets[item.id + "/whole"] = order.index(level)
        differences = {
            stage: gold._differences(
                {k: v for k, v in rows.items() if v is not None}, {field: targets}
            )[field]
            for stage, rows in predictions.items()
        }
        common = {
            k: v
            for k, v in targets.items()
            if all(d[k] is not None for d in differences.values())
        }
        for arm, output in result.items():
            rounds = [differences[arm + str(i)] for i in (1, 2)]
            output[field] = {
                part: _measure(labels, pair, len(order))
                for part, labels, pair in [
                    ("round1", targets, rounds[:1]),
                    ("round2", targets, rounds[1:]),
                    ("combined", targets, rounds),
                    ("common", common, rounds),
                ]
            }
    return result


def compare(payload, predictions, sources, ids, *, training=False):
    schema = gold._Export if training else ValidationExport
    items = schema.model_validate(payload).items
    if len(items) != len(ids) or {r.id for r in items} != set(ids):
        raise ValueError("人工标注与冻结题单不一致")
    if any(r.grade is None for r in items):
        raise ValueError("请先完成所有题目的四档标注")
    if set(sources) != set(ids) or set(sources.values()) != {"高考", "模考"}:
        raise ValueError("来源分层不完整")
    _validate_predictions(predictions, ids)
    return {
        layer: _group(
            [r for r in items if layer == "全部" or sources[r.id] == layer], predictions
        )
        for layer in ("全部", "高考", "模考")
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("validation", type=Path)
    parser.add_argument("training", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    predictions = json.loads((REPORTS / "逐题结果.json").read_bytes())
    reports = {
        "顺序": gold.ORDERS,
        "方案": {"A": MATRIX_VERSION, "N": MATRIX_VERSION_V2_1},
    }
    for key, title, file, manifest, sample in [
        (
            "validation",
            "验证集",
            args.validation,
            validation_ids(),
            REPORTS / "sample.json",
        ),
        (
            "training",
            "训练集",
            args.training,
            difficulty_gold.load_manifest(),
            difficulty_gold.SAMPLE,
        ),
    ]:
        sources = {
            q["id"].removesuffix("/whole"): q["layer"]
            for q in json.loads(sample.read_bytes())
            if q["id"].removesuffix("/whole") in manifest
        }
        reports[title] = compare(
            json.loads(file.read_bytes()),
            predictions[key],
            sources,
            manifest,
            training=key == "training",
        )
    with args.output.open("x", encoding="utf-8") as f:
        json.dump(reports, f, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    main()
