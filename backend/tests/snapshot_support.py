"""重型集成测试的真实库表与临时存储基线快照工具（SSOT）。

首次调用时仍完整执行真实生产前置流水线（PDF 渲染、MinerU 解析、区域定位、确认与识别），
捕获结果后的全部业务表行与临时存储字节；同一 pytest 进程内的后续用例直接回放到干净测试库与
独立 ``tmp_path`` 目录，消除上百次重复 PyMuPDF/Pillow 渲染与前置流水线开销，同时保证数据结构、
外键约束与真实流水线零漂移。
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import select, update

from app.database import Base
from app.models import ImportJob, Paper, Question, QuestionCandidate

# 与迁移基线种子表（由 conftest 清理层维护）和版本表保持隔离，不覆盖测试显式构造的控制行。
SKIP_SNAPSHOT_TABLES = frozenset(
    {
        "alembic_version",
        "model_purpose_controls",
        "process_policies",
    }
)


@dataclass(frozen=True)
class DbStorageSnapshot:
    """一次真实前置流水线执行完成后的可重放数据库 + 存储快照。"""

    encryption_key: str
    files: dict[str, bytes]
    table_rows: list[tuple[Any, list[dict[str, Any]]]]
    deferred_updates: list[tuple[Any, Any, dict[str, Any]]]
    metadata: dict[str, Any]


def capture_db_and_storage_snapshot(
    session,
    storage_root: Path,
    *,
    encryption_key: str,
    metadata: dict[str, Any] | None = None,
) -> DbStorageSnapshot:
    """从当前事务可见的测试库与 storage_root 捕获完整可重放快照。"""
    files = {
        str(path.relative_to(storage_root)): path.read_bytes()
        for path in sorted(storage_root.rglob("*"))
        if path.is_file()
    }
    table_rows: list[tuple[Any, list[dict[str, Any]]]] = []
    deferred_updates: list[tuple[Any, Any, dict[str, Any]]] = []

    for table in Base.metadata.sorted_tables:
        if table.name in SKIP_SNAPSHOT_TABLES:
            continue
        cols = [col for col in table.columns if col.computed is None and col.identity is None]
        rows = [dict(row) for row in session.execute(select(*cols)).mappings().all()]
        if not rows:
            continue

        # 解开跨表循环外键与同表自引用外键，待全表插入完成后再原子回填。
        if table.name == Paper.__tablename__:
            for row in rows:
                patch = {}
                for field in ("created_by_job_id", "current_result_job_id"):
                    if row.get(field) is not None:
                        patch[field] = row[field]
                        row[field] = None
                if patch:
                    deferred_updates.append((Paper, row["id"], patch))
        elif table.name == ImportJob.__tablename__:
            for row in rows:
                if row.get("parent_job_id") is not None:
                    deferred_updates.append((ImportJob, row["id"], {"parent_job_id": row["parent_job_id"]}))
                    row["parent_job_id"] = None
        elif table.name == Question.__tablename__:
            for row in rows:
                patch = {}
                for field in ("current_difficulty_assessment_id", "current_knowledge_assessment_id"):
                    if row.get(field) is not None:
                        patch[field] = row[field]
                        row[field] = None
                if patch:
                    deferred_updates.append((Question, row["id"], patch))
        elif table.name == QuestionCandidate.__tablename__:
            for row in rows:
                patch = {}
                for field in ("parent_candidate_id", "superseded_by_id"):
                    if field in row and row.get(field) is not None:
                        patch[field] = row[field]
                        row[field] = None
                if patch:
                    deferred_updates.append((QuestionCandidate, row["id"], patch))

        table_rows.append((table, rows))

    return DbStorageSnapshot(
        encryption_key=encryption_key,
        files=files,
        table_rows=table_rows,
        deferred_updates=deferred_updates,
        metadata=deepcopy(metadata or {}),
    )


def restore_db_and_storage_snapshot(
    session,
    storage_root: Path,
    snapshot: DbStorageSnapshot,
) -> dict[str, Any]:
    """在空白业务库与独立临时 storage_root 上单事务重放快照，返回 metadata 深拷贝。"""
    for rel_path, payload in snapshot.files.items():
        target = storage_root / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(payload)

    for table, rows in snapshot.table_rows:
        session.execute(table.insert(), deepcopy(rows))

    for model, row_id, patch in snapshot.deferred_updates:
        session.execute(update(model).where(model.id == row_id).values(**deepcopy(patch)))

    session.commit()
    return deepcopy(snapshot.metadata)
