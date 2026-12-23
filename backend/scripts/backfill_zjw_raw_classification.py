"""从两份组卷网分类快照补齐空的原始列。默认只读，历史捕获时间按文件修改时间估算。"""

import argparse
from dataclasses import dataclass
from datetime import UTC, datetime
import json
import os
from pathlib import Path
import sys
from uuid import UUID

from sqlalchemy import bindparam, select
from sqlalchemy.orm import Session

from app.database import SyncSessionLocal
from app.models import AuditEvent, Paper
from app.services.audit import build_changes
from app.services.papers.metadata_inference import (
    ZjwRawClassification,
    infer_paper_exam_type,
    infer_paper_grade,
)
from app.services.zjw.url_rules import extract_source_external_id, require_detail_url

_CAPTURE_BASIS = "snapshot_file_mtime_utc_estimate"


@dataclass(frozen=True)
class _Snapshot:
    url: str
    title: str
    raw: ZjwRawClassification
    captured_at: datetime

    def columns(self) -> dict:
        return {
            "source_raw_grade": self.raw.grade,
            "source_raw_exam_type": self.raw.exam_type,
            "source_raw_province": self.raw.province,
            "source_info_date": self.raw.info_date,
            "source_raw_captured_at": self.captured_at,
        }


def _unique_keys(pairs: list[tuple]) -> dict:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("JSON 中含重复键")
    return result


def _load(paths: list[Path]) -> tuple[dict[UUID, _Snapshot], list[dict]]:
    if len(paths) != 2:
        raise ValueError("需要两份组卷网分类快照")
    snapshots = {}
    seen = set()
    errors = []
    for path in paths:
        with path.open(encoding="utf-8") as stream:
            captured_at = datetime.fromtimestamp(os.fstat(stream.fileno()).st_mtime, UTC)
            records = json.load(stream, object_pairs_hook=_unique_keys)
        if not isinstance(records, dict):
            raise ValueError("分类文件应以试卷 ID 为键")
        for key, record in records.items():
            paper_id = UUID(key)
            if paper_id in seen:
                raise ValueError(f"重复试卷 ID {paper_id}")
            seen.add(paper_id)
            if not isinstance(record, dict) or not isinstance(record.get("url"), str):
                raise ValueError(f"缺少详情页 URL {paper_id}")
            url = record["url"]
            if require_detail_url(url).normalized_url != url:
                raise ValueError(f"详情页 URL 未规范化 {paper_id}")
            if set(record) == {"url", "error"}:
                # 只输出已知错误代码，避免原始异常正文携带请求上下文。
                reason = record["error"]
                if reason not in ("ZjwQuestionFetchError:source_restricted", "SourcePaused:"):
                    reason = "抓取失败"
                errors.append({"id": key, "url": url, "error": reason})
                continue
            if set(record) != {"url", "title", "grade", "exam_type", "province", "date"} or not all(
                isinstance(value, str) and value.strip() for value in record.values()
            ):
                raise ValueError(f"分类快照不完整 {paper_id}")
            raw = ZjwRawClassification(
                grade=record["grade"], exam_type=record["exam_type"],
                province=record["province"], info_date=record["date"],
            )
            snapshots[paper_id] = _Snapshot(url, record["title"], raw, captured_at)
    return snapshots, errors


def _save_backup(path: Path, rows: list[dict]) -> None:
    # 备份先于数据库写入，事务回滚后保留备份，重试须选择新路径。
    with open(path, "x", encoding="utf-8", opener=lambda name, flags: os.open(name, flags, 0o600)) as stream:
        json.dump(rows, stream, ensure_ascii=False, default=str, indent=2)
        stream.flush()
        os.fsync(stream.fileno())


def backfill(
    db: Session,
    paths: list[Path],
    *,
    apply: bool = False,
    expected_count: int | None = None,
    backup: Path | None = None,
) -> dict:
    """由调用者管理事务。expected_count 校验有效输入数，重放时不覆盖任何已有快照。"""
    snapshots, errors = _load(paths)
    if apply and (expected_count is None or expected_count <= 0 or backup is None):
        raise ValueError("写入必须指定正数 --expected-count 和新备份路径 --backup")
    if expected_count is not None and expected_count != len(snapshots):
        raise ValueError(f"有效输入数 {len(snapshots)} 与预期 {expected_count} 不符")

    table = Paper.__table__
    query = select(table).where(table.c.id.in_(snapshots.keys())).order_by(table.c.id)
    if apply:
        query = query.with_for_update()
    rows = db.execute(query).mappings().all()
    if len(rows) != len(snapshots):
        missing = snapshots.keys() - {row["id"] for row in rows}
        raise ValueError(f"找不到试卷 {sorted(map(str, missing))}")

    pending = []
    updates = []
    events = []
    mismatches = []
    skipped = []
    for row in rows:
        paper_id = row["id"]
        snapshot = snapshots[paper_id]
        if (
            row["source_provider"] != "zjw"
            or row["canonical_url"] != snapshot.url
            or row["source_external_id"] != extract_source_external_id(snapshot.url)
        ):
            raise ValueError(f"组卷网来源身份不匹配 {paper_id}")
        expected = {
            "grade": infer_paper_grade(snapshot.title, raw_grade=snapshot.raw.grade),
            "exam_type": infer_paper_exam_type(snapshot.title, raw_exam_type=snapshot.raw.exam_type),
        }
        differences = build_changes({key: row[key] for key in expected}, expected)
        if differences:
            mismatches.append({"id": str(paper_id), "url": snapshot.url, "differences": differences})
        values = snapshot.columns()
        if any(row[name] is not None for name in values):
            skipped.append({
                "id": str(paper_id),
                "identical": all(row[name] == value for name, value in values.items()),
            })
            continue
        pending.append(dict(row))
        if apply:
            updates.append({"_paper_id": paper_id, **values})
            events.append(AuditEvent(
                entity_type="paper", entity_id=paper_id, paper_id=paper_id,
                action="paper.zjw_raw_backfill", actor_role="operator",
                changes=build_changes(dict.fromkeys(values), values),
                evidence={"captured_at_basis": _CAPTURE_BASIS},
            ))

    if updates and backup is not None:
        _save_backup(backup, pending)
        # Core 批量更新绕开 ORM 版本自增，显式保留 updated_at，避免触发列的 onupdate。
        statement = table.update().where(table.c.id == bindparam("_paper_id")).values(
            updated_at=table.c.updated_at,
        )
        result = db.connection().execute(statement, updates)
        if result.rowcount != len(updates):
            raise RuntimeError("回填行数与已锁定的待写行数不符")
        db.add_all(events)
        db.flush()

    return {
        "dry_run": not apply, "valid": len(snapshots), "errors": errors,
        "mismatches": mismatches, "skipped_existing": skipped,
        "pending": len(pending), "updated": len(updates),
        "backup": str(backup) if updates else None,
        "captured_at_basis": _CAPTURE_BASIS,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("paths", type=Path, nargs=2)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--expected-count", type=int, help="两份文件中有效分类的总数，不计抓取失败")
    parser.add_argument("--backup", type=Path, help="备份受影响行的全新 JSON 文件路径")
    args = parser.parse_args()
    with SyncSessionLocal.begin() as db:
        if not args.apply:
            db.connection(execution_options={"postgresql_readonly": True})
        report = backfill(db, **vars(args))
    sys.stdout.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")


if __name__ == "__main__":
    main()
