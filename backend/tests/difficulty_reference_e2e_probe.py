"""E2E 本地 CLI：只操作固定 seed namespace 的参考批次与来源题。

所有子命令先过 ENV/开关/本地 questionbank_e2e/storage 真实路径与连接后
current_database 守卫；输出 JSON 只含固定 ID、快照、资源摘要与计数，
不打印连接串、JWT 或其他凭据。不是产品 API，也不操作生产库。
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

from sqlalchemy import create_engine, delete, func, select, text, update
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from tests.difficulty_reference_e2e_seed import (
    E2E_DATABASE_NAME,
    ELIGIBLE_IDS,
    EXCLUDED_QUALITY_ID,
    EXCLUDED_STAGE_ID,
    EXCLUDED_SUBJECT_ID,
    inspect_seeded_reference_pool,
    reference_source_digest,
    require_seed_environment,
    restore_seeded_reference_sources,
    seeded_specs,
)

DEFAULT_GRACE_DAYS = 400
_READ_CHUNK = 1024 * 1024


def _configured_engine() -> Engine:
    value = os.environ.get("DATABASE_URL_SYNC", "").strip()
    if not value:
        raise RuntimeError("DATABASE_URL_SYNC must be configured for the E2E probe")
    return create_engine(make_url(value), poolclass=NullPool)


def _storage_root(explicit: str | None) -> Path:
    if explicit:
        return Path(explicit)
    from app.config import settings

    return Path(settings.STORAGE_ROOT)


def _guard(engine: Engine, storage_root: Path) -> None:
    require_seed_environment(engine, storage_root)


def _seed_ids() -> tuple[UUID, ...]:
    return tuple(spec.question_id for spec in seeded_specs("full"))


def _assert_connected(connection) -> None:
    connected = connection.execute(text("SELECT current_database()")).scalar_one()
    if connected != E2E_DATABASE_NAME:
        raise RuntimeError("Refusing to probe a database other than questionbank_e2e")


def _resource_path(storage_root: Path, storage_key: str) -> Path:
    base = storage_root.resolve()
    path = (base / storage_key).resolve()
    if path != base and base not in path.parents:
        raise RuntimeError("resource storage_key escapes the E2E storage root")
    return path


def _disk_sha256(storage_root: Path, storage_key: str) -> tuple[bool, str | None]:
    path = _resource_path(storage_root, storage_key)
    if not path.is_file():
        return False, None
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(_READ_CHUNK):
            digest.update(chunk)
    return True, digest.hexdigest()


def _table_counts(engine: Engine) -> dict[str, int]:
    with engine.begin() as connection:
        _assert_connected(connection)
        with Session(bind=connection) as session:
            return _table_counts_for_session(session)


def _set_payload(session: Session, set_id: UUID, storage_root: Path) -> dict[str, object]:
    from app.models.composer_snapshot import ComposerResource, ComposerSnapshot, ComposerSnapshotFigure
    from app.models.difficulty_reference import (
        DifficultyReferenceEntry,
        DifficultyReferenceLabel,
        DifficultyReferenceSet,
    )
    from app.services.metadata.snapshot import canonical_hash

    reference = session.get(DifficultyReferenceSet, set_id)
    if reference is None:
        raise RuntimeError(f"reference set {set_id} is missing")
    entries = session.scalars(
        select(DifficultyReferenceEntry)
        .where(DifficultyReferenceEntry.set_id == set_id)
        .order_by(DifficultyReferenceEntry.position)
    ).all()
    rows: list[dict[str, object]] = []
    for entry in entries:
        snapshot = session.get(ComposerSnapshot, entry.snapshot_id)
        if snapshot is None:
            raise RuntimeError(f"snapshot {entry.snapshot_id} is missing")
        figures = session.execute(
            select(ComposerSnapshotFigure, ComposerResource)
            .join(ComposerResource, ComposerResource.id == ComposerSnapshotFigure.resource_id)
            .where(ComposerSnapshotFigure.snapshot_id == entry.snapshot_id)
            .order_by(ComposerSnapshotFigure.position)
        ).all()
        labels = session.scalars(
            select(DifficultyReferenceLabel)
            .where(DifficultyReferenceLabel.entry_id == entry.id)
            .order_by(DifficultyReferenceLabel.version)
        ).all()
        resources: list[dict[str, object]] = []
        for figure, resource in figures:
            exists, disk_sha = _disk_sha256(storage_root, resource.storage_key)
            resources.append({
                "resource_id": str(resource.id),
                "position": figure.position,
                "role": figure.role,
                "option_label": figure.option_label,
                "sha256": resource.sha256,
                "disk_sha256": disk_sha,
                "disk_exists": exists,
                "disk_matches": exists and disk_sha == resource.sha256,
                "storage_key": resource.storage_key,
                "mime_type": resource.mime_type,
                "size_bytes": resource.size_bytes,
            })
        rows.append({
            "entry": {
                "id": str(entry.id),
                "position": entry.position,
                "source_question_id": str(entry.source_question_id),
                "snapshot_id": str(entry.snapshot_id),
                "content_fingerprint": entry.content_fingerprint,
                "label_version": entry.label_version,
            },
            "snapshot": {
                "id": str(snapshot.id),
                "source_question_id": str(snapshot.source_question_id),
                "source_version": snapshot.source_version,
                "schema_version": snapshot.schema_version,
                "source_hash": snapshot.source_hash,
                "canonical_payload_hash": canonical_hash(snapshot.payload),
                "payload": snapshot.payload,
                "created_at": snapshot.created_at.isoformat(),
            },
            "resources": resources,
            "labels": [{
                "version": label.version,
                "grade": label.grade,
                "disposition": label.disposition,
                "contaminated": label.contaminated,
                "content_error": label.content_error,
                "solution_conflict": label.solution_conflict,
                "exclusion_reasons": label.exclusion_reasons,
                "input_hash": label.input_hash,
                "created_at": label.created_at.isoformat(),
            } for label in labels],
        })
    return {
        "set": {
            "id": str(reference.id),
            "owner_id": str(reference.owner_id),
            "course_scope": reference.course_scope,
            "purpose": reference.purpose,
            "sampling_version": reference.sampling_version,
            "content_hash": reference.content_hash,
            "requested_count": reference.requested_count,
            "available_count": reference.available_count,
            "actual_count": reference.actual_count,
            "shortfall_count": reference.shortfall_count,
            "created_at": reference.created_at.isoformat(),
        },
        "entries": rows,
        "counts": _table_counts_for_session(session),
    }


def _table_counts_for_session(session: Session) -> dict[str, int]:
    from app.models.composed_paper import ComposedPaperItem
    from app.models.composer_snapshot import ComposerResource, ComposerSnapshot
    from app.models.diagnostic_budget import DiagnosticBudgetCounter
    from app.models.difficulty_reference import (
        DifficultyReferenceEntry,
        DifficultyReferenceLabel,
        DifficultyReferenceRequest,
        DifficultyReferenceSet,
    )
    from app.models.model_call_attempt import ModelCallAttempt
    from app.models.model_call_outcome import ModelCallOutcome
    from app.models.paper import Paper
    from app.models.paper_question import PaperQuestion
    from app.models.production_split_budget import ProductionSplitBudgetCounter
    from app.models.question import Question

    tables = {
        "questions": Question,
        "papers": Paper,
        "paper_questions": PaperQuestion,
        "composed_paper_items": ComposedPaperItem,
        "composer_snapshots": ComposerSnapshot,
        "composer_resources": ComposerResource,
        "reference_requests": DifficultyReferenceRequest,
        "reference_sets": DifficultyReferenceSet,
        "reference_entries": DifficultyReferenceEntry,
        "reference_labels": DifficultyReferenceLabel,
        "model_call_attempts": ModelCallAttempt,
        "model_call_outcomes": ModelCallOutcome,
        "diagnostic_budget_counters": DiagnosticBudgetCounter,
        "production_split_budget_counters": ProductionSplitBudgetCounter,
    }
    return {
        name: session.scalar(select(func.count()).select_from(model))
        for name, model in tables.items()
    }


def _inspect(engine: Engine, storage_root: Path, set_id: UUID) -> dict[str, object]:
    _guard(engine, storage_root)
    with engine.begin() as connection:
        _assert_connected(connection)
        with Session(bind=connection) as session:
            return _set_payload(session, set_id, storage_root)


def _pool_inspect(engine: Engine, storage_root: Path) -> dict[str, object]:
    _guard(engine, storage_root)
    pool = inspect_seeded_reference_pool(engine, storage_root)
    from app.services.metadata.snapshot import canonical_hash

    source_fields: list[dict[str, object]] = []
    missing: list[str] = []
    for question_id in _seed_ids():
        try:
            source_fields.append(reference_source_digest(engine, storage_root, question_id))
        except RuntimeError as exc:
            if "is missing" not in str(exc):
                raise
            missing.append(str(question_id))
            source_fields.append({"question_id": str(question_id), "missing": True})
    return {
        "pool": pool,
        "source_fields": source_fields,
        "source_fields_digest": canonical_hash(source_fields),
        "missing_source_ids": missing,
        "counts": _table_counts(engine),
    }


def _set_pool(engine: Engine, storage_root: Path, mode: str) -> dict[str, str]:
    _guard(engine, storage_root)
    if mode not in {"full", "shortfall", "empty"}:
        raise ValueError("mode must be full, shortfall or empty")
    excluded = {EXCLUDED_STAGE_ID, EXCLUDED_SUBJECT_ID, EXCLUDED_QUALITY_ID}
    eligible = tuple(
        spec for spec in seeded_specs("full") if spec.question_id not in excluded
    )
    keep = len(eligible) if mode == "full" else 7 if mode == "shortfall" else 0
    kept = eligible[:keep]
    unique = len({spec.fingerprint for spec in kept})
    from app.models.question import Question, QuestionQuality

    with engine.begin() as connection:
        _assert_connected(connection)
        with Session(bind=connection) as session:
            session.execute(
                update(Question)
                .where(Question.id.in_([spec.question_id for spec in eligible]))
                .values(quality_status=QuestionQuality.provisional)
            )
            if kept:
                session.execute(
                    update(Question)
                    .where(Question.id.in_([spec.question_id for spec in kept]))
                    .values(quality_status=QuestionQuality.active)
                )
    return {
        "pool_mode": mode,
        "kept_rows": str(keep),
        "kept_unique_candidates": str(unique),
        "expected_actual": str(min(20, unique)),
        "eligible_rows": str(len(eligible)),
    }


def _modify_sources(engine: Engine, storage_root: Path, set_id: UUID, action: str) -> dict[str, str]:
    _guard(engine, storage_root)
    if action not in {"modify", "delete-pure-image"}:
        raise ValueError("action must be modify or delete-pure-image")
    from app.models.difficulty_reference import DifficultyReferenceEntry
    from app.models.paper_question import PaperQuestion
    from app.models.question import Question

    with engine.begin() as connection:
        _assert_connected(connection)
        with Session(bind=connection) as session:
            entries = session.scalars(
                select(DifficultyReferenceEntry)
                .where(DifficultyReferenceEntry.set_id == set_id)
                .order_by(DifficultyReferenceEntry.position)
            ).all()
            if not entries:
                raise RuntimeError(f"reference set {set_id} has no entries")
            allowed = set(_seed_ids())
            if any(entry.source_question_id not in allowed for entry in entries):
                raise RuntimeError("reference set contains a non-seed source question")
            if action == "modify":
                entry = entries[0]
                question = session.get(Question, entry.source_question_id)
                if question is None:
                    raise RuntimeError("source question is already missing")
                question.stem_text = f"{question.stem_text}（E2E 源题已改）"
                payload = {"action": action, "source_question_id": str(question.id)}
            else:
                pure_image = next(
                    (entry for entry in entries if entry.source_question_id == ELIGIBLE_IDS[5]),
                    None,
                )
                if pure_image is None:
                    raise RuntimeError("pure-image source question is not in this set")
                question = session.get(Question, pure_image.source_question_id)
                if question is None:
                    raise RuntimeError("pure-image source question is already missing")
                session.execute(
                    delete(PaperQuestion).where(PaperQuestion.question_id == question.id)
                )
                session.delete(question)
                payload = {
                    "action": action,
                    "source_question_id": str(pure_image.source_question_id),
                }
            # Session(bind=connection) 关闭不会提交；必须显式 flush，让外层
            # engine.begin() 在退出时提交真实修改/删除。
            session.flush()
    return payload


def _aging_flags(created_at: datetime, mtime: datetime, threshold: datetime) -> dict[str, bool]:
    """GC 老化断言拆开报告 DB created_at 与文件 mtime，避免互相冒充。"""

    return {
        "created_at_older_than_24h": created_at < threshold,
        "mtime_older_than_24h": mtime < threshold,
    }


def _fingerprint(set_id: UUID, entries, snapshots, resources, labels) -> dict[str, object]:
    from app.services.metadata.snapshot import canonical_hash

    return {
        "set_id": str(set_id),
        "entries": sorted(
            (
                {
                    "id": str(entry.id),
                    "position": entry.position,
                    "source_question_id": str(entry.source_question_id),
                    "snapshot_id": str(entry.snapshot_id),
                    "content_fingerprint": entry.content_fingerprint,
                    "label_version": entry.label_version,
                }
                for entry in entries
            ),
            key=lambda row: row["id"],
        ),
        "snapshots": sorted(
            (
                {
                    "id": str(snapshot.id),
                    "source_hash": snapshot.source_hash,
                    "canonical_payload_hash": canonical_hash(snapshot.payload),
                }
                for snapshot in snapshots
            ),
            key=lambda row: row["id"],
        ),
        "resources": sorted(
            (
                {
                    "resource_id": str(resource.id),
                    "storage_key": resource.storage_key,
                    "sha256": resource.sha256,
                    "size_bytes": resource.size_bytes,
                }
                for resource in resources
            ),
            key=lambda row: row["resource_id"],
        ),
        "labels": sorted(
            (
                {
                    "id": str(label.id),
                    "entry_id": str(label.entry_id),
                    "version": label.version,
                    "grade": label.grade,
                    "disposition": label.disposition,
                    "input_hash": label.input_hash,
                }
                for label in labels
            ),
            key=lambda row: row["id"],
        ),
    }


def _gc(engine: Engine, storage_root: Path, set_id: UUID, grace_days: int) -> dict[str, object]:
    _guard(engine, storage_root)
    from app.models.composed_paper import ComposedPaperItem
    from app.models.composer_snapshot import ComposerResource, ComposerSnapshot, ComposerSnapshotFigure
    from app.models.difficulty_reference import DifficultyReferenceEntry, DifficultyReferenceLabel

    now = datetime.now(UTC)
    old = now - timedelta(days=grace_days)
    threshold = now - timedelta(hours=24)

    async def _run() -> dict[str, object]:
        from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

        from app.services.paper_composer.cleanup import cleanup_expired

        async_engine = create_async_engine(
            engine.url.set(drivername="postgresql+asyncpg"), poolclass=NullPool,
        )
        try:
            factory = async_sessionmaker(async_engine, expire_on_commit=False)
            async with factory() as db:
                entries = (await db.scalars(
                    select(DifficultyReferenceEntry)
                    .where(DifficultyReferenceEntry.set_id == set_id)
                    .order_by(DifficultyReferenceEntry.position)
                )).all()
                if not entries:
                    raise RuntimeError(f"reference set {set_id} has no entries")
                allowed = set(_seed_ids())
                if any(entry.source_question_id not in allowed for entry in entries):
                    raise RuntimeError("reference set contains a non-seed source question")
                snapshot_ids = [entry.snapshot_id for entry in entries]
                only_reference = (await db.scalar(
                    select(func.count()).select_from(ComposedPaperItem)
                    .where(ComposedPaperItem.snapshot_id.in_(snapshot_ids))
                )) == 0
                if not only_reference:
                    raise RuntimeError("set snapshots are also referenced by composed paper items")
                snapshots = (await db.scalars(
                    select(ComposerSnapshot).where(ComposerSnapshot.id.in_(snapshot_ids))
                )).all()
                resources = (await db.scalars(
                    select(ComposerResource)
                    .join(ComposerSnapshotFigure, ComposerSnapshotFigure.resource_id == ComposerResource.id)
                    .where(ComposerSnapshotFigure.snapshot_id.in_(snapshot_ids))
                )).all()
                labels = (await db.scalars(
                    select(DifficultyReferenceLabel)
                    .where(DifficultyReferenceLabel.set_id == set_id)
                    .order_by(DifficultyReferenceLabel.id)
                )).all()
                before = _fingerprint(set_id, entries, snapshots, resources, labels)
                for snapshot in snapshots:
                    snapshot.created_at = old
                for resource in resources:
                    resource.created_at = old
                await db.flush()
                aged_snapshots = [
                    {
                        "snapshot_id": str(snapshot.id),
                        "created_at": snapshot.created_at.isoformat(),
                        "older_than_24h": snapshot.created_at < threshold,
                    }
                    for snapshot in snapshots
                ]
                if not all(row["older_than_24h"] for row in aged_snapshots):
                    raise RuntimeError("snapshot created_at was not aged beyond 24h")
                aged_resources = []
                for resource in resources:
                    path = _resource_path(storage_root, resource.storage_key)
                    if not path.is_file():
                        raise RuntimeError(f"resource file is missing: {resource.storage_key}")
                    os.utime(path, (old.timestamp(), old.timestamp()))
                    mtime = datetime.fromtimestamp(path.stat().st_mtime, UTC)
                    created_at = resource.created_at
                    aged_resources.append({
                        "resource_id": str(resource.id),
                        "storage_key": resource.storage_key,
                        "created_at": created_at.isoformat(),
                        "mtime": mtime.isoformat(),
                        **_aging_flags(created_at, mtime, threshold),
                    })
                if not all(row["created_at_older_than_24h"] for row in aged_resources):
                    raise RuntimeError("resource created_at was not aged beyond 24h")
                if not all(row["mtime_older_than_24h"] for row in aged_resources):
                    raise RuntimeError("resource mtime was not aged beyond 24h")
                await db.commit()
            # cleanup_expired 要求独立、未使用的事务；老化事务必须先提交并关闭。
            async with factory() as db:
                counts = await cleanup_expired(db, now=now, storage_root=storage_root)
                await db.commit()
            async with factory() as db:
                entries_after = (await db.scalars(
                    select(DifficultyReferenceEntry)
                    .where(DifficultyReferenceEntry.set_id == set_id)
                    .order_by(DifficultyReferenceEntry.position)
                )).all()
                snapshots_after = (await db.scalars(
                    select(ComposerSnapshot).where(ComposerSnapshot.id.in_(snapshot_ids))
                )).all()
                resources_after = (await db.scalars(
                    select(ComposerResource)
                    .join(ComposerSnapshotFigure, ComposerSnapshotFigure.resource_id == ComposerResource.id)
                    .where(ComposerSnapshotFigure.snapshot_id.in_(snapshot_ids))
                )).all()
                labels_after = (await db.scalars(
                    select(DifficultyReferenceLabel)
                    .where(DifficultyReferenceLabel.set_id == set_id)
                    .order_by(DifficultyReferenceLabel.id)
                )).all()
                after = _fingerprint(
                    set_id, entries_after, snapshots_after, resources_after, labels_after,
                )
            return {
                "set_id": str(set_id),
                "grace_days": grace_days,
                "only_reference": only_reference,
                "preserved": before == after,
                "before": before,
                "after": after,
                "aged_snapshots": aged_snapshots,
                "aged_resources": aged_resources,
                "counts": counts,
            }
        finally:
            await async_engine.dispose()

    return asyncio.run(_run())


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="difficulty_reference_e2e_probe")
    sub = parser.add_subparsers(dest="command", required=True)
    pool_parser = sub.add_parser("pool-inspect", help="创建前候选池/源字段/模型预算基线")
    pool_parser.add_argument("--storage-root")
    inspect_parser = sub.add_parser("inspect", help="输出 set 的完整快照/标签/资源摘要")
    inspect_parser.add_argument("--set-id", type=UUID, required=True)
    inspect_parser.add_argument("--storage-root")
    set_pool_parser = sub.add_parser("set-pool", help="只改固定 seed ID 资格")
    set_pool_parser.add_argument("--mode", choices=("full", "shortfall", "empty"), required=True)
    set_pool_parser.add_argument("--storage-root")
    modify_parser = sub.add_parser("modify-sources", help="只改/删本 seed 已选来源题")
    modify_parser.add_argument("--set-id", type=UUID, required=True)
    modify_parser.add_argument("--action", choices=("modify", "delete-pure-image"), required=True)
    modify_parser.add_argument("--storage-root")
    restore_parser = sub.add_parser("restore-sources", help="幂等恢复固定 seed 源题/元数据/full 池")
    restore_parser.add_argument("--storage-root")
    gc_parser = sub.add_parser("gc", help="老化本批快照/PNG 后调用真实清理")
    gc_parser.add_argument("--set-id", type=UUID, required=True)
    gc_parser.add_argument("--grace-days", type=int, default=DEFAULT_GRACE_DAYS)
    gc_parser.add_argument("--storage-root")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    storage_root = _storage_root(args.storage_root)
    engine = _configured_engine()
    try:
        if args.command == "restore-sources":
            payload = restore_seeded_reference_sources(engine, storage_root)
        elif args.command == "pool-inspect":
            payload = _pool_inspect(engine, storage_root)
        elif args.command == "inspect":
            payload = _inspect(engine, storage_root, args.set_id)
        elif args.command == "set-pool":
            payload = _set_pool(engine, storage_root, args.mode)
        elif args.command == "modify-sources":
            payload = _modify_sources(engine, storage_root, args.set_id, args.action)
        else:
            payload = _gc(engine, storage_root, args.set_id, args.grace_days)
    finally:
        engine.dispose()
    print(json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
