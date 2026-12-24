"""把题干内联的组卷网 figure_id（如 ![](q0018-f0002)）回填为候选受控图片路径。默认只读。

映射只取候选 split_evidence.figure_refs 中 figure_id 到 artifact_id 的唯一对应，且该 artifact 必须是本条候选的题干图；
任何一处无法唯一映射的条目整条跳过并列出，不做部分替换。已发布题目只在其题干与来源候选完全一致时随候选同步更新，
人工改过的题目跳过。组卷快照是冻结内容，不改。
"""

import argparse
import json
import os
from pathlib import Path
import sys

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database import SyncSessionLocal
from app.models import AuditEvent, ImportJob, PaperQuestion, Question, QuestionCandidate
from app.services.audit import build_changes
from app.services.questions.source_review import content_hash_of
from app.services.zjw.question_figures import INLINE_FIGURE_RE, bind_inline_figure_paths

_ACTION = "question.inline_figure_path_backfill"
_FIGURE_ID_TARGET = r"q[0-9]{4}-f[0-9]{4}"


def candidate_paths(candidate) -> dict[str, str] | None:
    """返回 figure_id -> 受控路径；任一内联 figure_id 无法唯一映射到本条题干图时返回 None。"""
    refs = (candidate.split_evidence or {}).get("figure_refs") or []
    stem_paths = {
        str(item["artifact_id"]): item["path"] for item in candidate.figures or []
        if isinstance(item, dict) and item.get("role") == "stem" and item.get("artifact_id") and item.get("path")
    }
    by_id: dict[str, set[str]] = {}
    for ref in refs:
        if isinstance(ref, dict) and isinstance(ref.get("figure_id"), str) and ref.get("artifact_id"):
            by_id.setdefault(ref["figure_id"], set()).add(str(ref["artifact_id"]))
    paths = {}
    for match in INLINE_FIGURE_RE.finditer(candidate.stem_text or ""):
        target = match[2]
        if target.startswith("/api/"):
            continue
        artifacts = by_id.get(target, set())
        if len(artifacts) != 1 or next(iter(artifacts)) not in stem_paths:
            return None
        paths[target] = stem_paths[next(iter(artifacts))]
    return paths


def _save_backup(path: Path, rows: list[dict]) -> None:
    # 备份先于数据库写入，事务回滚后保留备份，重试须选择新路径。
    with open(path, "x", encoding="utf-8", opener=lambda name, flags: os.open(name, flags, 0o600)) as stream:
        json.dump(rows, stream, ensure_ascii=False, default=str, indent=2)
        stream.flush()
        os.fsync(stream.fileno())


def backfill(
    db: Session, *, apply: bool = False, expected_count: int | None = None, backup: Path | None = None,
    english_only: bool = False,
) -> dict:
    """由调用者管理事务。expected_count 为预期更新的候选条数，与试运行报告的 pending 一致才写入。"""
    if apply and (expected_count is None or expected_count <= 0 or backup is None):
        raise ValueError("写入必须指定正数 --expected-count 和新备份路径 --backup")
    query = select(QuestionCandidate).where(
        QuestionCandidate.stem_text.op("~")(r"!\[[^\]]*\]\(<?" + _FIGURE_ID_TARGET)
    ).order_by(QuestionCandidate.id)
    if english_only:
        # 目前只有英语题组的展示面按原位渲染内联配图；数学题回填后显示不变，暂不改动。
        query = query.join(ImportJob, ImportJob.id == QuestionCandidate.import_job_id).where(
            ImportJob.stage_inputs["subject"].astext == "english")
    if apply:
        query = query.with_for_update()
    candidates = db.scalars(query).all()
    pending, unmapped, question_skipped = [], [], []
    for candidate in candidates:
        paths = candidate_paths(candidate)
        if paths is None:
            unmapped.append({"candidate_id": str(candidate.id), "status": candidate.status.value})
            continue
        new_stem = bind_inline_figure_paths(candidate.stem_text, paths)
        links = db.scalars(select(PaperQuestion.question_id).where(PaperQuestion.candidate_id == candidate.id)).all()
        questions = [db.get(Question, qid, with_for_update=apply) for qid in set(links)]
        synced = [q for q in questions if q is not None and q.stem_text == candidate.stem_text]
        question_skipped.extend(
            {"candidate_id": str(candidate.id), "question_id": str(q.id)}
            for q in questions if q is not None and q not in synced
        )
        pending.append((candidate, new_stem, synced))

    report = {
        "dry_run": not apply,
        "matched": len(candidates),
        "pending": len(pending),
        "pending_by_status": {},
        "questions_to_sync": sum(len(item[2]) for item in pending),
        "unmapped": unmapped,
        "questions_skipped_human_edited": question_skipped,
        "backup": None,
    }
    for candidate, _, _ in pending:
        key = candidate.status.value
        report["pending_by_status"][key] = report["pending_by_status"].get(key, 0) + 1
    if not apply:
        return report
    if expected_count != len(pending):
        raise ValueError(f"待更新候选 {len(pending)} 条与预期 {expected_count} 不符")
    _save_backup(backup, [
        {"candidate_id": str(c.id), "stem_text": c.stem_text, "question_ids": [str(q.id) for q in qs]}
        for c, _, qs in pending
    ])
    for candidate, new_stem, synced in pending:
        old = candidate.stem_text
        candidate.stem_text = new_stem
        evidence = dict(candidate.split_evidence or {})
        evidence["content_hash"] = content_hash_of(candidate)
        candidate.split_evidence = evidence
        db.add(AuditEvent(
            entity_type="question_candidate", entity_id=candidate.id, candidate_id=candidate.id,
            import_job_id=candidate.import_job_id, action=_ACTION, actor_role="operator",
            changes=build_changes({"stem_text": old}, {"stem_text": new_stem}),
        ))
        for question in synced:
            question.stem_text = new_stem
            db.add(AuditEvent(
                entity_type="question", entity_id=question.id, question_id=question.id, candidate_id=candidate.id,
                action=_ACTION, actor_role="operator",
                changes=build_changes({"stem_text": old}, {"stem_text": new_stem}),
            ))
    db.flush()
    report["backup"] = str(backup)
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--expected-count", type=int, help="试运行报告中的 pending 条数")
    parser.add_argument("--backup", type=Path, help="备份受影响行的全新 JSON 文件路径")
    parser.add_argument("--english-only", action="store_true", help="只处理英语导入任务的候选及其已发布题目")
    args = parser.parse_args()
    with SyncSessionLocal.begin() as db:
        if not args.apply:
            db.connection(execution_options={"postgresql_readonly": True})
        report = backfill(db, apply=args.apply, expected_count=args.expected_count, backup=args.backup,
                          english_only=args.english_only)
    sys.stdout.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")


if __name__ == "__main__":
    main()
