"""固定回归样本：列出样本、从已确认的导入任务采集黄金结果、把新导入结果与黄金结果对比。

真实导入由人工显式触发（会调用外部站点与模型，产生费用），本脚本只读数据库、不发起导入。

用法（在 backend 目录）：
    .venv/bin/python scripts/regression_samples.py list
    .venv/bin/python scripts/regression_samples.py capture <样本ID> --job <任务ID>   # 采集黄金结果
    .venv/bin/python scripts/regression_samples.py compare <样本ID> --job <任务ID>   # 对比，有回归则退出码为 1
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import select  # noqa: E402

from app.database import SyncSessionLocal  # noqa: E402
from app.models import CandidateStatus, QuestionCandidate  # noqa: E402
from app.services.imports.regression_compare import capture, compare, dumps  # noqa: E402

ROOT = Path(__file__).resolve().parents[1] / "tests" / "regression_samples"
REPO = Path(__file__).resolve().parents[2]


def load_manifest() -> dict[str, dict]:
    """读取样本清单，按 id 索引。"""
    return {item["id"]: item for item in json.loads((ROOT / "manifest.json").read_text(encoding="utf-8"))}


def _sample(sample_id: str) -> dict:
    manifest = load_manifest()
    if sample_id not in manifest:
        raise SystemExit(f"未知样本 {sample_id}，可选：{', '.join(manifest)}")
    return manifest[sample_id]


def _rows(db, job_id: uuid.UUID) -> list[dict]:
    candidates = db.scalars(
        select(QuestionCandidate).where(
            QuestionCandidate.import_job_id == job_id, QuestionCandidate.status != CandidateStatus.superseded,
        ).order_by(QuestionCandidate.source_order)
    ).all()
    if not candidates:
        raise SystemExit("该任务没有候选题")
    return [{
        "source_order": c.source_order, "question_type": c.question_type, "options_json": c.options_json,
        "figures": c.figures, "stem_text": c.stem_text, "answer_text": c.answer_text, "solution_text": c.solution_text,
        "verified": c.status is CandidateStatus.approved,
    } for c in candidates]


def _list(_args) -> int:
    for item in load_manifest().values():
        source = item.get("url") or item.get("path")
        sys.stdout.write(f"{item['id']}  {item['kind']}/{item['edition']}  {item['expected_questions']} 题  {source}\n")
    return 0


def _check_source(sample: dict) -> None:
    """PDF 样本核对原件校验和，防止样本被替换后黄金结果失去意义。"""
    if sample["kind"] != "pdf":
        return
    path = REPO / sample["path"]
    if not path.exists():
        raise SystemExit(f"样本原件不存在：{sample['path']}")
    if hashlib.sha256(path.read_bytes()).hexdigest() != sample["sha256"]:
        raise SystemExit(f"样本原件校验和与清单不一致：{sample['path']}")


def _capture(args) -> int:
    sample = _sample(args.sample)
    _check_source(sample)
    with SyncSessionLocal() as db:
        gold = capture(_rows(db, args.job))
    if len(gold) != sample["expected_questions"]:
        raise SystemExit(f"题数 {len(gold)} 与清单期望 {sample['expected_questions']} 不一致，请先确认任务结果")
    (ROOT / "gold").mkdir(exist_ok=True)
    (ROOT / "gold" / f"{args.sample}.json").write_text(dumps(gold), encoding="utf-8")
    sys.stdout.write(f"已写入 gold/{args.sample}.json，共 {len(gold)} 题\n")
    return 0


def _compare(args) -> int:
    sample = _sample(args.sample)
    gold = json.loads((ROOT / "gold" / f"{args.sample}.json").read_text(encoding="utf-8"))
    with SyncSessionLocal() as db:
        result = compare(gold, _rows(db, args.job))
    sys.stdout.write(f"{sample['id']}：{result.render()}\n")
    return 0 if result.passed else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="固定回归样本")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list").set_defaults(run=_list)
    for name, run in (("capture", _capture), ("compare", _compare)):
        command = sub.add_parser(name)
        command.add_argument("sample")
        command.add_argument("--job", type=uuid.UUID, required=True)
        command.set_defaults(run=run)
    args = parser.parse_args()
    return args.run(args)


if __name__ == "__main__":
    raise SystemExit(main())
