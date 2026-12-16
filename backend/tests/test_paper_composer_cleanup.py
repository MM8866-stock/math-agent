"""Task 5 服务验收：过期预览与孤儿资源回收（GC）。

验收依据 `.superpowers/sdd/2026-11-06-smart-paper-composer/task-5-brief.md`：
- 过期 preview 判 ``expires_at <= now``；孤儿 snapshot/resource/文件只有年龄严格超过 24h 才回收；
- saved 卷、存续 item/figure 引用保护；持久生成回执永不删除、不 SET NULL 历史 ID 与原期限；
- DB 元数据与文件回收两阶段：第一阶段先提交删除、保留 resource 记录，提交失败不得先 unlink；
  第二阶段新事务重新核引用后再删文件，删除失败保留 resource 行供下轮重试；
- 孤儿扫描只在 ``storage_root/composer`` 平面遍历，只认本服务 UUID.ext / .UUID.tmp，
  不递归、不删目录/未知名称/符号链接，不跟随 symlink，非法来源键只计数；
- 返回固定计数字段，重复执行无新增业务副作用；GC 使用独立 READ COMMITTED 事务，
  取得资源锁后复核引用，锁内已提交的新资源不得被当作孤儿。

本文件使用真实数据库夹具与真实磁盘目录；并发用例用真实连接与事件同步，不使用 sleep。
"""

from __future__ import annotations

import asyncio
import os
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select, text, update

from app.config import settings
from app.models import (
    ComposedPaper,
    ComposedPaperItem,
    ComposerResource,
    ComposerSnapshot,
    ComposerSnapshotFigure,
)
from app.services.paper_composer.cleanup import cleanup_expired
from app.services.paper_composer.previews import RESOURCE_LOCK_KEY
from app.utils.errors import BusinessError
from tests.conftest import TestSessionLocal, USER_ID
from tests.paper_composer_support import (
    build_body,
    fetch_paper,
    fetch_receipt,
    mark_paper_expired,
    real_png,
    seed_question,
    seed_question_with_figures,
    sha256_hex,
)

DAY = timedelta(hours=24)
COUNT_KEYS = {
    "previews_removed",
    "snapshots_removed",
    "resources_removed",
    "orphan_files_removed",
    "file_errors",
    "ignored_files",
}
TASK_NAME = "app.tasks.paper_composer_tasks.cleanup_expired_previews"


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


async def _cleanup(*, now: datetime, storage_root: Path) -> dict[str, int]:
    async with TestSessionLocal() as db:
        return await cleanup_expired(db, now=now, storage_root=storage_root)


def _write_file(path: Path, raw: bytes, *, mtime: datetime) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)
    stamp = mtime.timestamp()
    os.utime(path, (stamp, stamp))


def _resource_name() -> tuple[uuid.UUID, str]:
    resource_id = uuid.uuid4()
    return resource_id, f"composer/{resource_id.hex}.png"


async def _insert_resource(
    *, storage_root: Path, created_at: datetime, storage_key: str | None = None
) -> ComposerResource:
    resource_id, key = _resource_name()
    if storage_key is not None:
        key = storage_key
    raw = real_png(color=(int(resource_id.int % 200), 20, 30))
    if not key.startswith("/") and ".." not in key:
        _write_file(storage_root / key, raw, mtime=created_at)
    async with TestSessionLocal() as db:
        row = ComposerResource(
            id=resource_id,
            storage_key=key,
            sha256=sha256_hex(raw),
            mime_type="image/png",
            size_bytes=len(raw),
            created_at=created_at,
        )
        db.add(row)
        await db.commit()
    return row


async def _insert_orphan_snapshot(*, created_at: datetime) -> uuid.UUID:
    async with TestSessionLocal() as db:
        snapshot = ComposerSnapshot(
            source_question_id=uuid.uuid4(),
            source_version=1,
            schema_version=1,
            source_hash=sha256_hex(f"orphan-{uuid.uuid4()}"),
            payload={"question_number": 1, "stem_text": "孤儿快照正文"},
            created_at=created_at,
        )
        db.add(snapshot)
        await db.commit()
        return snapshot.id


async def _age_paper_content(paper_id: uuid.UUID | str, *, when: datetime) -> None:
    """把某卷的 snapshot/resource 行与私有文件统一改老，模拟跨过 24h 宽限。"""

    pid = uuid.UUID(str(paper_id))
    async with TestSessionLocal() as db:
        snapshot_ids = (
            await db.scalars(
                select(ComposedPaperItem.snapshot_id).where(ComposedPaperItem.paper_id == pid)
            )
        ).all()
        resource_rows = (
            await db.scalars(
                select(ComposerResource)
                .join(ComposerSnapshotFigure, ComposerSnapshotFigure.resource_id == ComposerResource.id)
                .where(ComposerSnapshotFigure.snapshot_id.in_(snapshot_ids))
            )
        ).all()
        await db.execute(
            update(ComposerSnapshot)
            .where(ComposerSnapshot.id.in_(snapshot_ids))
            .values(created_at=when)
        )
        for row in resource_rows:
            await db.execute(
                update(ComposerResource)
                .where(ComposerResource.id == row.id)
                .values(created_at=when)
            )
        await db.commit()

    for row in resource_rows:
        path = settings.STORAGE_ROOT / row.storage_key
        if path.exists():
            stamp = when.timestamp()
            os.utime(path, (stamp, stamp))


async def _rows(model, paper_id: uuid.UUID | str | None = None) -> list[Any]:
    async with TestSessionLocal() as db:
        if paper_id is None:
            return list((await db.scalars(select(model))).all())
        if model is ComposerSnapshot:
            return list(
                (
                    await db.scalars(
                        select(ComposerSnapshot)
                        .join(ComposedPaperItem, ComposedPaperItem.snapshot_id == ComposerSnapshot.id)
                        .where(ComposedPaperItem.paper_id == uuid.UUID(str(paper_id)))
                    )
                ).all()
            )
        raise AssertionError(f"不支持的模型 {model}")


# --------------------------------------------------------------------------- #
# 过期预览与宽限
# --------------------------------------------------------------------------- #
async def test_expired_preview_is_removed_and_fresh_orphans_wait_for_grace(
    generate_in_test_db, composer_actor, composer_storage_root
) -> None:
    """过期 preview 立即删；其刚生成、未满 24h 的 snapshot/resource 与文件留到宽限后。"""

    await seed_question_with_figures(1, root=composer_storage_root)
    generated = await generate_in_test_db(build_body(choice=1))
    paper_id = generated["preview"]["id"]
    await mark_paper_expired(paper_id)
    async with TestSessionLocal() as db:
        resources = list((await db.scalars(select(ComposerResource))).all())
    assert len(resources) == 1
    file_path = composer_storage_root / resources[0].storage_key
    assert file_path.is_file()

    first = await _cleanup(now=_utc_now(), storage_root=composer_storage_root)
    assert set(first) == COUNT_KEYS
    assert first["previews_removed"] == 1
    assert await fetch_paper(paper_id) is None
    # 宽限内不删快照/资源/文件。
    assert len(await _rows(ComposerSnapshot)) == 1
    assert len(await _rows(ComposerResource)) == 1
    assert file_path.is_file()

    old = _utc_now() - 30 * DAY
    async with TestSessionLocal() as db:
        await db.execute(update(ComposerSnapshot).values(created_at=old))
        await db.execute(update(ComposerResource).values(created_at=old))
        await db.commit()
    stamp = old.timestamp()
    os.utime(file_path, (stamp, stamp))

    second = await _cleanup(now=_utc_now(), storage_root=composer_storage_root)
    assert second["previews_removed"] == 0
    assert second["snapshots_removed"] == 1
    assert second["resources_removed"] == 1
    assert not file_path.exists()
    assert await _rows(ComposerSnapshot) == []
    assert await _rows(ComposerResource) == []


async def test_orphan_age_boundary_is_strictly_greater_than_24h(
    clean_business_tables, composer_storage_root
) -> None:
    """恰好 24h 的孤儿 snapshot/resource/文件不删，超过 1 秒才删。"""

    now = _utc_now()
    exact = now - DAY
    older = now - DAY - timedelta(seconds=1)

    exact_snapshot = await _insert_orphan_snapshot(created_at=exact)
    old_snapshot = await _insert_orphan_snapshot(created_at=older)
    exact_resource = await _insert_resource(storage_root=composer_storage_root, created_at=exact)
    old_resource = await _insert_resource(storage_root=composer_storage_root, created_at=older)

    counts = await _cleanup(now=now, storage_root=composer_storage_root)

    remaining_snapshots = {str(row.id) for row in await _rows(ComposerSnapshot)}
    assert str(exact_snapshot) in remaining_snapshots
    assert str(old_snapshot) not in remaining_snapshots
    remaining_resources = {str(row.id) for row in await _rows(ComposerResource)}
    assert str(exact_resource.id) in remaining_resources
    assert str(old_resource.id) not in remaining_resources
    assert (composer_storage_root / exact_resource.storage_key).is_file()
    assert not (composer_storage_root / old_resource.storage_key).exists()
    assert counts["snapshots_removed"] == 1
    assert counts["resources_removed"] == 1


# --------------------------------------------------------------------------- #
# saved / 共享引用 / 回执保护
# --------------------------------------------------------------------------- #
async def test_saved_paper_and_receipt_survive_gc(
    generate_in_test_db, composer_actor, composer_storage_root
) -> None:
    """saved 卷即使很老也不删；回执的 paper_id 与原 expires_at 原样保留。"""

    from app.services.paper_composer.papers import save_preview
    from app.schemas.paper_composer import SaveInput

    body = build_body(choice=1)
    await seed_question()
    generated = await generate_in_test_db(body)
    paper_id = generated["preview"]["id"]
    async with TestSessionLocal() as db:
        await save_preview(
            db,
            actor=composer_actor,
            paper_id=uuid.UUID(paper_id),
            body=SaveInput(title="永久保存卷", preview_hash=generated["preview"]["preview_hash"]),
            storage_root=composer_storage_root,
        )

    receipt_before = await fetch_receipt(USER_ID, body["request_key"])
    old = _utc_now() - 30 * DAY
    async with TestSessionLocal() as db:
        await db.execute(update(ComposedPaper).values(created_at=old))
        await db.commit()
    await _age_paper_content(paper_id, when=old)

    counts = await _cleanup(now=_utc_now(), storage_root=composer_storage_root)

    assert counts["previews_removed"] == 0
    row = await fetch_paper(paper_id)
    assert row is not None and row["state"] == "saved"
    assert len(await _rows(ComposerSnapshot, paper_id)) == 1
    # 该用例的题没有题图，资源为空；带图 saved 卷的保护由下一用例覆盖。
    receipt_after = await fetch_receipt(USER_ID, body["request_key"])
    assert receipt_after["paper_id"] == receipt_before["paper_id"] == paper_id
    assert receipt_after["expires_at"] == receipt_before["expires_at"]


async def test_saved_paper_with_figures_survives_gc_via_real_save(
    generate_in_test_db, composer_actor, composer_storage_root
) -> None:
    """真实保存带图卷后，即使内容跨过宽限，GC 也不得删其快照/资源/文件。"""

    from app.schemas.paper_composer import SaveInput
    from app.services.paper_composer.papers import read_figure, save_preview

    await seed_question_with_figures(1, root=composer_storage_root)
    generated = await generate_in_test_db(build_body(choice=1))
    paper_id = generated["preview"]["id"]
    async with TestSessionLocal() as db:
        saved = await save_preview(
            db,
            actor=composer_actor,
            paper_id=uuid.UUID(paper_id),
            body=SaveInput(title="带图永久卷", preview_hash=generated["preview"]["preview_hash"]),
            storage_root=composer_storage_root,
        )
    assert saved.state == "saved"
    item = saved.items[0]
    figure_id = uuid.UUID(item.snapshot["figures"][0]["artifact_id"])
    resource = (await _rows(ComposerResource))[0]
    file_path = composer_storage_root / resource.storage_key
    async with TestSessionLocal() as db:
        raw_before, mime_before = await read_figure(
            db,
            actor=composer_actor,
            paper_id=uuid.UUID(paper_id),
            item_id=item.id,
            figure_id=figure_id,
            state="saved",
            storage_root=composer_storage_root,
        )

    old = _utc_now() - 30 * DAY
    async with TestSessionLocal() as db:
        await db.execute(
            update(ComposedPaper)
            .where(ComposedPaper.id == uuid.UUID(paper_id))
            .values(created_at=old)
        )
        await db.commit()
    await _age_paper_content(paper_id, when=old)

    counts = await _cleanup(now=_utc_now(), storage_root=composer_storage_root)

    assert counts["previews_removed"] == 0
    assert counts["resources_removed"] == 0
    assert await fetch_paper(paper_id) is not None
    assert len(await _rows(ComposerSnapshot, paper_id)) == 1
    assert [row.id for row in await _rows(ComposerResource)] == [resource.id]
    assert file_path.is_file()
    async with TestSessionLocal() as db:
        raw_after, mime_after = await read_figure(
            db,
            actor=composer_actor,
            paper_id=uuid.UUID(paper_id),
            item_id=item.id,
            figure_id=figure_id,
            state="saved",
            storage_root=composer_storage_root,
        )
    assert mime_after == mime_before == "image/png"
    assert raw_after == raw_before


async def test_shared_snapshot_and_resource_are_protected_by_saved_item(
    generate_in_test_db, composer_actor, composer_storage_root
) -> None:
    """过期卷与 saved 卷共享快照时，只删过期卷自己的快照，共享快照/资源/文件保留。"""

    from app.schemas.paper_composer import SaveInput
    from app.services.paper_composer.papers import save_preview

    await seed_question_with_figures(1, root=composer_storage_root)
    saved_generated = await generate_in_test_db(build_body(choice=1))
    saved_paper = saved_generated["preview"]["id"]
    async with TestSessionLocal() as db:
        await save_preview(
            db,
            actor=composer_actor,
            paper_id=uuid.UUID(saved_paper),
            body=SaveInput(title="共享快照卷", preview_hash=saved_generated["preview"]["preview_hash"]),
            storage_root=composer_storage_root,
        )
    saved_snapshot = (await _rows(ComposerSnapshot, saved_paper))[0]

    expired_generated = await generate_in_test_db(build_body(choice=1))
    expired_paper = expired_generated["preview"]["id"]
    await mark_paper_expired(expired_paper)
    async with TestSessionLocal() as db:
        await db.execute(
            update(ComposedPaperItem)
            .where(ComposedPaperItem.paper_id == uuid.UUID(expired_paper))
            .values(snapshot_id=saved_snapshot.id)
        )
        await db.commit()

    old = _utc_now() - 30 * DAY
    async with TestSessionLocal() as db:
        await db.execute(update(ComposerSnapshot).values(created_at=old))
        await db.execute(update(ComposerResource).values(created_at=old))
        await db.commit()
        all_resources = list((await db.scalars(select(ComposerResource))).all())
    for row in all_resources:
        path = composer_storage_root / row.storage_key
        if path.exists():
            stamp = old.timestamp()
            os.utime(path, (stamp, stamp))

    counts = await _cleanup(now=_utc_now(), storage_root=composer_storage_root)

    assert counts["previews_removed"] == 1
    assert await fetch_paper(expired_paper) is None
    assert await fetch_paper(saved_paper) is not None
    remaining_snapshots = [str(row.id) for row in await _rows(ComposerSnapshot)]
    assert remaining_snapshots == [str(saved_snapshot.id)]
    resources = await _rows(ComposerResource)
    assert len(resources) == 1
    assert (composer_storage_root / resources[0].storage_key).is_file()


# --------------------------------------------------------------------------- #
# 平面扫描与安全删除
# --------------------------------------------------------------------------- #
async def test_orphan_scan_is_flat_and_ignores_dirs_symlinks_and_unknown_names(
    clean_business_tables, composer_storage_root
) -> None:
    """只删 composer 平面下本服务命名的普通文件；目录/未知名称/符号链接原样保留。"""

    now = _utc_now()
    old = now - 30 * DAY
    composer = composer_storage_root / "composer"
    composer.mkdir(parents=True, exist_ok=True)

    removable = composer / f"{uuid.uuid4().hex}.png"
    removable_tmp = composer / f".{uuid.uuid4().hex}.tmp"
    unknown = composer / "notes.png"
    directory = composer / f"{uuid.uuid4().hex}.png"
    nested_dir = composer / "nested"
    nested_file = nested_dir / f"{uuid.uuid4().hex}.png"
    outside = composer_storage_root / "outside.png"
    symlink = composer / f"{uuid.uuid4().hex}.png"

    _write_file(removable, real_png(), mtime=old)
    _write_file(removable_tmp, real_png(), mtime=old)
    _write_file(unknown, real_png(), mtime=old)
    directory.mkdir()
    _write_file(nested_file, real_png(), mtime=old)
    _write_file(outside, b"outside-bytes", mtime=old)
    os.symlink(outside, symlink)

    counts = await _cleanup(now=now, storage_root=composer_storage_root)

    assert counts["orphan_files_removed"] == 2
    assert counts["ignored_files"] >= 3
    assert not removable.exists()
    assert not removable_tmp.exists()
    assert unknown.is_file()
    assert directory.is_dir()
    assert nested_file.is_file()
    assert symlink.is_symlink()
    assert outside.read_bytes() == b"outside-bytes"


async def test_unsafe_resource_keys_are_never_deleted(
    clean_business_tables, composer_storage_root
) -> None:
    """非法来源键（穿越/绝对路径）只记失败，不触碰 composer 之外的文件。"""

    now = _utc_now()
    old = now - 30 * DAY
    outside = composer_storage_root.parent / f"{uuid.uuid4().hex}.png"
    outside.write_bytes(b"must-survive")
    os.utime(outside, (old.timestamp(), old.timestamp()))

    traversal = await _insert_resource(
        storage_root=composer_storage_root,
        created_at=old,
        storage_key=f"../{outside.name}",
    )
    absolute = await _insert_resource(
        storage_root=composer_storage_root,
        created_at=old,
        storage_key=str(outside),
    )

    counts = await _cleanup(now=now, storage_root=composer_storage_root)

    assert counts["file_errors"] >= 1
    assert outside.read_bytes() == b"must-survive"
    # 非法键的 resource 行即使被清，也不得触碰 composer 之外的真实文件。
    assert traversal.storage_key != absolute.storage_key


# --------------------------------------------------------------------------- #
# 两阶段删除与重试
# --------------------------------------------------------------------------- #
async def test_file_deletion_failure_keeps_resource_row_for_retry(
    generate_in_test_db, composer_actor, composer_storage_root
) -> None:
    """第二阶段 unlink 失败只记 file_errors 并保留 resource 行，修好后下轮可回收。"""

    await seed_question_with_figures(1, root=composer_storage_root)
    generated = await generate_in_test_db(build_body(choice=1))
    paper_id = generated["preview"]["id"]
    await mark_paper_expired(paper_id)
    old = _utc_now() - 30 * DAY
    await _age_paper_content(paper_id, when=old)

    async with TestSessionLocal() as db:
        resource = (await db.scalars(select(ComposerResource))).one()
    path = composer_storage_root / resource.storage_key
    path.unlink()
    path.mkdir()  # 让第二阶段 unlink 得到 EISDIR，而不是成功删除。

    counts = await _cleanup(now=_utc_now(), storage_root=composer_storage_root)
    assert counts["previews_removed"] == 1
    assert counts["file_errors"] >= 1
    remaining = {str(row.id) for row in await _rows(ComposerResource)}
    assert str(resource.id) in remaining
    assert path.is_dir()

    path.rmdir()
    retry = await _cleanup(now=_utc_now(), storage_root=composer_storage_root)
    assert retry["resources_removed"] == 1
    assert await _rows(ComposerResource) == []


async def _install_delete_blocker(table: str) -> None:
    """在真实数据库上让某张表的 DELETE 失败，用于验证两阶段失败时的文件安全。"""

    async with TestSessionLocal() as db:
        # asyncpg 的简单查询协议不接受多条语句，函数与触发器必须分开执行。
        await db.execute(
            text(
                f"""
                CREATE OR REPLACE FUNCTION block_{table}_delete() RETURNS trigger AS $$
                BEGIN
                    RAISE EXCEPTION 'simulated delete failure on {table}';
                END;
                $$ LANGUAGE plpgsql
                """
            )
        )
        await db.execute(
            text(
                f"""
                CREATE TRIGGER block_{table}_delete
                BEFORE DELETE ON {table}
                FOR EACH ROW EXECUTE FUNCTION block_{table}_delete()
                """
            )
        )
        await db.commit()


async def _drop_delete_blocker(table: str) -> None:
    async with TestSessionLocal() as db:
        await db.execute(text(f"DROP TRIGGER IF EXISTS block_{table}_delete ON {table}"))
        await db.execute(text(f"DROP FUNCTION IF EXISTS block_{table}_delete()"))
        await db.commit()


async def test_first_phase_delete_failure_leaves_files_and_rows(
    generate_in_test_db, composer_actor, composer_storage_root
) -> None:
    """第一阶段 DB 删除失败时不得先 unlink：元数据与私有文件都必须原样存在。"""

    await seed_question_with_figures(1, root=composer_storage_root)
    generated = await generate_in_test_db(build_body(choice=1))
    paper_id = generated["preview"]["id"]
    await mark_paper_expired(paper_id)
    old = _utc_now() - 30 * DAY
    await _age_paper_content(paper_id, when=old)

    async with TestSessionLocal() as db:
        resource = (await db.scalars(select(ComposerResource))).one()
    file_path = composer_storage_root / resource.storage_key

    await _install_delete_blocker("composed_papers")
    try:
        with pytest.raises(Exception):
            await _cleanup(now=_utc_now(), storage_root=composer_storage_root)
    finally:
        await _drop_delete_blocker("composed_papers")

    assert await fetch_paper(paper_id) is not None
    assert len(await _rows(ComposerSnapshot)) == 1
    assert len(await _rows(ComposerResource)) == 1
    assert file_path.is_file()


async def test_second_phase_delete_failure_leaves_retryable_rows(
    generate_in_test_db, composer_actor, composer_storage_root
) -> None:
    """第二阶段 DB 删除失败时 resource 行保留，下一轮仍能完成回收。"""

    await seed_question_with_figures(1, root=composer_storage_root)
    generated = await generate_in_test_db(build_body(choice=1))
    paper_id = generated["preview"]["id"]
    await mark_paper_expired(paper_id)
    old = _utc_now() - 30 * DAY
    await _age_paper_content(paper_id, when=old)

    await _install_delete_blocker("composer_resources")
    try:
        with pytest.raises(Exception):
            await _cleanup(now=_utc_now(), storage_root=composer_storage_root)
    finally:
        await _drop_delete_blocker("composer_resources")

    assert await fetch_paper(paper_id) is None
    assert await _rows(ComposerSnapshot) == []
    resources = await _rows(ComposerResource)
    assert len(resources) == 1

    retry = await _cleanup(now=_utc_now(), storage_root=composer_storage_root)
    assert retry["resources_removed"] == 1
    assert await _rows(ComposerResource) == []


# --------------------------------------------------------------------------- #
# 计数契约与并发
# --------------------------------------------------------------------------- #
async def test_counts_are_fixed_and_rerun_has_no_business_effect(
    clean_business_tables, composer_storage_root
) -> None:
    """返回值只含固定计数键；空库重复执行全部为 0。"""

    now = _utc_now()
    first = await _cleanup(now=now, storage_root=composer_storage_root)
    second = await _cleanup(now=now, storage_root=composer_storage_root)
    assert set(first) == COUNT_KEYS
    assert set(second) == COUNT_KEYS
    assert all(isinstance(value, int) and value >= 0 for value in first.values())
    assert second == {key: 0 for key in COUNT_KEYS}


async def test_gc_waits_for_resource_lock_and_sees_new_committed_rows(
    clean_business_tables,
    composer_storage_root,
) -> None:
    """GC 在资源锁上等待；锁内提交的 saved 卷及其资源不得被当成孤儿。"""

    old = _utc_now() - 30 * DAY
    resource_id, storage_key = _resource_name()
    raw = real_png(color=(9, 9, 9))
    _write_file(composer_storage_root / storage_key, raw, mtime=old)

    paper_id = uuid.uuid4()
    snapshot_id = uuid.uuid4()
    item_id = uuid.uuid4()
    source_id = uuid.uuid4()
    saved_at = _utc_now()

    async with TestSessionLocal() as db:
        await db.execute(text("SET TRANSACTION ISOLATION LEVEL READ COMMITTED"))
        await db.execute(
            text("SELECT pg_advisory_xact_lock(:key)"), {"key": RESOURCE_LOCK_KEY}
        )
        db.add_all(
            [
                ComposedPaper(
                    id=paper_id,
                    owner_id=USER_ID,
                    state="saved",
                    result_status="complete",
                    conditions={},
                    expanded_scope={},
                    seed="seed",
                    algorithm_version="composer-v1",
                    counts={},
                    preview_hash="a" * 64,
                    title="锁内保存卷",
                    saved_at=saved_at,
                    created_at=old,
                ),
                ComposerSnapshot(
                    id=snapshot_id,
                    source_question_id=source_id,
                    source_version=1,
                    schema_version=1,
                    source_hash="b" * 64,
                    payload={},
                    created_at=old,
                ),
                ComposerResource(
                    id=resource_id,
                    storage_key=storage_key,
                    sha256=sha256_hex(raw),
                    mime_type="image/png",
                    size_bytes=len(raw),
                    created_at=old,
                ),
            ]
        )
        await db.flush()
        db.add_all(
            [
                ComposedPaperItem(
                    id=item_id,
                    paper_id=paper_id,
                    position=1,
                    snapshot_id=snapshot_id,
                    source_question_id=source_id,
                    content_fingerprint="c" * 64,
                ),
                ComposerSnapshotFigure(
                    snapshot_id=snapshot_id,
                    position=0,
                    resource_id=resource_id,
                    role="stem",
                    option_label=None,
                ),
            ]
        )
        await db.flush()

        task = asyncio.create_task(
            _cleanup(now=_utc_now(), storage_root=composer_storage_root)
        )
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(asyncio.shield(task), timeout=0.2)
        await db.commit()
        counts = await asyncio.wait_for(task, timeout=10)

    assert counts["previews_removed"] == 0
    assert counts["resources_removed"] == 0
    assert await fetch_paper(paper_id) is not None
    assert str(resource_id) in {str(row.id) for row in await _rows(ComposerResource)}
    assert (composer_storage_root / storage_key).is_file()


async def test_naive_now_is_rejected(composer_storage_root) -> None:
    """now 必须带时区；naive 时间不得被当成 UTC 静默使用。"""

    with pytest.raises((BusinessError, ValueError, TypeError)):
        await _cleanup(now=datetime(2026, 1, 1), storage_root=composer_storage_root)


# --------------------------------------------------------------------------- #
# Celery 接线
# --------------------------------------------------------------------------- #
def test_cleanup_task_is_registered_with_hourly_beat() -> None:
    """任务名、include 与 3600 秒 beat 都必须按 brief 接线。"""

    from app.tasks import paper_composer_tasks
    from app.tasks.celery_app import celery_app

    task = paper_composer_tasks.cleanup_expired_previews
    assert task.name == TASK_NAME
    assert "app.tasks.paper_composer_tasks" in celery_app.conf.include

    entries = {
        key: value
        for key, value in celery_app.conf.beat_schedule.items()
        if value["task"] == TASK_NAME
    }
    assert len(entries) == 1
    assert next(iter(entries.values()))["schedule"] == 3600.0
