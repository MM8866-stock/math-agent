"""S5-C 离线复算。在 backend 运行 python -m app.services.knowledge_research.s5c [逐题CSV]。

仅使用同源簇和 S5-B 四列计数。原报告确认 276 问全部是常规问，不能将此
前提推广到其他批次。随仓库提供的 s5c_counts.csv 将原簇按字典序重编号，
保留 discovery.interval 的重抽样顺序，不含题面、题号或解答卡。
原文件为 S5C_封存集200题逐题评测明细.csv，哈希见 artifacts.csv。
在 backend 运行 python -m pytest -x tests/test_knowledge_research_s5c.py
还可用合成样本从题面、步骤卡开始运行评测，不读取封存题。
"""

import argparse
import csv
import json
import sys
from pathlib import Path

from .catalog import DATA
from .discovery import interval

COUNTS = DATA / "s5c_counts.csv"
COLUMNS = ("S5-B 覆盖问数", "S5-B 总问数", "S5-B 首推命中数", "S5-B 有推荐问数")


def summarize(rows) -> dict:
    """每个指标在自己的适用小问上簇内平均，再对独立簇等权。"""
    coverage, precision = [], []
    for line, row in enumerate(rows, 2):
        try:
            cluster = row["同源簇"]
            covered, total, hits, recommended = (int(row[key]) for key in COLUMNS)
        except (KeyError, ValueError, TypeError) as exc:
            raise ValueError(f"第 {line} 行缺列或计数无效") from exc
        if (
            not cluster
            or not cluster.strip()
            or not 1 <= total <= 276
            or not 0 <= hits <= covered <= recommended <= total
        ):
            raise ValueError(f"第 {line} 行簇或计数不合法")
        # 每问只贡献一个 0/1，同一簇跨行时仍由 interval 合并。
        coverage.extend((cluster, i < covered) for i in range(total))
        precision.extend((cluster, i < hits) for i in range(recommended))
    return {"coverage": interval(coverage), "precision": interval(precision)}


def recompute(path: Path = COUNTS) -> dict:
    with path.open(encoding="utf-8-sig", newline="") as file:
        reader = csv.DictReader(file)
        fields = reader.fieldnames or []
        if any(fields.count(key) != 1 for key in ("同源簇", *COLUMNS)):
            raise ValueError("S5-C 必需列缺失或重复")
        rows = list(reader)
    if len(rows) != 200 or len({row["同源簇"] for row in rows}) != 200:
        raise ValueError("S5-C 应有 200 题、200 个独立簇")
    result = summarize(rows)
    if result["coverage"]["n"] != 276:
        raise ValueError("S5-C 小问总数应为 276")
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csv", type=Path, nargs="?", default=COUNTS)
    args = parser.parse_args()
    sys.stdout.write(
        json.dumps(recompute(args.csv), ensure_ascii=False, indent=2) + "\n"
    )
