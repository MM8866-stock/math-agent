"""复用第一轮人工作答口径和已确认锚题。预测、来源及抽样分层均不进入标注页。

在 backend 运行 python -m app.services.metadata.difficulty_validation --main 主工作树路径。
"""

import argparse
from collections import Counter
import json
from pathlib import Path
from uuid import UUID

from app.services.knowledge_research.corpus import ROOT
from app.services.metadata import difficulty_gold
from app.services.metadata.anchors import load_anchors
from app.services.metadata.catalog import SEED_DIR

REPORTS = ROOT / ".runtime/reports/难度一致性_20261225"
PAGE = ROOT / ".runtime/difficulty/难度金标_v2.html"
MANIFEST = SEED_DIR / "difficulty_gold_v2.json"


def validation_ids() -> list[str]:
    ids = json.loads(MANIFEST.read_bytes())
    if (
        not isinstance(ids, list)
        or len(ids) != 40
        or any(not isinstance(q, str) or str(UUID(q)) != q for q in ids)
        or len(set(ids)) != 40
    ):
        raise ValueError("验证集应为 40 个不同的题目 UUID")
    excluded = set(difficulty_gold.load_manifest())
    excluded.update(str(a.question_id) for a in load_anchors(confirmed=True))
    if excluded.intersection(ids):
        raise ValueError("验证集与训练集或锚题重叠")
    return ids


def validation_rows(sample: Path) -> list[dict]:
    ids = validation_ids()
    entries = json.loads(sample.read_bytes())
    if Counter(q["layer"] for q in entries) != {"高考": 20, "模考": 20}:
        raise ValueError("验证集必须高考、模考各 20 题")
    by_id = {q["id"]: q for q in entries}
    if set(by_id) != {uid + "/whole" for uid in ids}:
        raise ValueError("实验样本与冻结验证集不符")
    return [difficulty_gold.blind_row(by_id[uid + "/whole"]) for uid in ids]


def render_validation(rows: list[dict], main: Path) -> str:
    # 仅替换壳中的版本号，题目、标尺及第三方资源保持原文。
    html = difficulty_gold.render_page(rows, main)
    head, sep, rest = html.partition('<script id="rows-data"')
    resources, script, app = rest.partition('<script id="app-script">')
    if not sep or not script or 'const VERSION = "difficulty_gold_v1"' not in app:
        raise ValueError("盲标模板结构已变化")
    return (
        head.replace("难度金标 · v1", "难度金标 · v2")
        + sep
        + resources
        + script
        + app.replace("difficulty_gold_v1", "difficulty_gold_v2").replace(
            "difficulty-gold-v1-", "difficulty-gold-v2-"
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--main", type=Path, required=True)
    args = parser.parse_args()
    page = render_validation(validation_rows(REPORTS / "sample.json"), args.main)
    PAGE.parent.mkdir(parents=True, exist_ok=True)
    PAGE.write_text(page, encoding="utf-8")
