"""Task 2 reference-only GC 验收：只被参考批次引用的快照/资源/PNG 必须存活。

只在显式运行 pytest 时连接本机 ``questionbank_test``，使用独立 ``tmp_path`` 存储根；
不触碰应用库、远端库、模型、worker 或服务。模块内 autouse fixture 让每个用例独占
业务表（模块入口和每例结束时截断），避免与 Task1 纯函数测试或其他 cleanup 用例共享数据库状态。

本文件在 Task 2 模型/0050 与 cleanup 双引用判据落地前应为红；红必须是 GC 行为
（清理误删/外键冲突），不能只是 import 或建表失败。
"""

from __future__ import annotations

import hashlib
import os
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError

from app.config import settings
from app.models import (
    ComposerResource,
    ComposerSnapshot,
    ComposerSnapshotFigure,
    DifficultyReferenceEntry,
    DifficultyReferenceLabel,
    DifficultyReferenceRequest,
    DifficultyReferenceSet,
)
from app.services.paper_composer.cleanup import cleanup_expired
from tests.committed_support import committed_case as _committed_case, committed_module_baseline  # noqa: F401
from tests.conftest import TestSessionLocal, USER_ID, engine
from tests.difficulty_reference_support import (
    plain_source_payload,
    seed_frozen_reference,
    seed_frozen_reference_with_png,
)

DAY = timedelta(hours=24)


@pytest.fixture(autouse=True)
def isolated_reference_gc(committed_case):
    """每个 GC 用例都从隔离的 questionbank_test 基线开始，并拒绝非测试库。

    ``committed_case`` 负责每例结束时清理；这里再对 conftest 真实使用的
    测试 engine 校验身份。注意 ``settings.DATABASE_URL_ASYNC`` 是源库
    ``questionbank``，conftest 另行派生 ``questionbank_test``，因此必须看 engine，
    不能看 settings 原值。
    """

    url = engine.url
    assert url.database == "questionbank_test", (
        f"GC 用例只允许 questionbank_test，实际 database={url.database!r}"
    )
    assert url.host in {"localhost", "127.0.0.1", "::1"}, (
        f"GC 用例只允许本机数据库，实际 host={url.host!r}"
    )
    yield


@pytest.fixture
def gc_storage_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """独立存储根；GC 显式传入该路径，避免写到共享 STORAGE_ROOT。"""

    root = tmp_path / "storage"
    (root / "composer").mkdir(parents=True)
    monkeypatch.setattr(settings, "STORAGE_ROOT", root)
    return root


async def _age_snapshot(snapshot_id: uuid.UUID, *, when: datetime) -> None:
    async with TestSessionLocal() as db:
        await db.execute(
            update(ComposerSnapshot)
            .where(ComposerSnapshot.id == snapshot_id)
            .values(created_at=when)
        )
        await db.commit()


async def _age_resource(resource_id: uuid.UUID, *, when: datetime) -> None:
    async with TestSessionLocal() as db:
        await db.execute(
            update(ComposerResource)
            .where(ComposerResource.id == resource_id)
            .values(created_at=when)
        )
        await db.commit()


async def _cleanup(storage_root: Path) -> dict[str, int]:
    async with TestSessionLocal() as db:
        return await cleanup_expired(
            db, now=datetime.now(timezone.utc), storage_root=storage_root
        )


async def test_gc_keeps_old_snapshot_referenced_only_by_reference_set(
    gc_storage_root: Path,
) -> None:
    old = datetime.now(timezone.utc) - 3 * DAY
    async with TestSessionLocal() as db:
        reference, entry = await seed_frozen_reference(
            db, owner_id=USER_ID, payload=plain_source_payload()
        )
        snapshot_id = entry.snapshot_id
        set_id = reference.id
        entry_id = entry.id
        await db.commit()
    await _age_snapshot(snapshot_id, when=old)

    counts = await _cleanup(gc_storage_root)

    async with TestSessionLocal() as db:
        assert (
            await db.scalar(
                select(ComposerSnapshot.id).where(ComposerSnapshot.id == snapshot_id)
            )
            == snapshot_id
        )
        assert await db.get(DifficultyReferenceSet, set_id) is not None
        assert await db.get(DifficultyReferenceEntry, entry_id) is not None
    assert counts["snapshots_removed"] == 0


async def test_gc_keeps_referenced_snapshot_resource_association_and_png_bytes(
    gc_storage_root: Path,
) -> None:
    old = datetime.now(timezone.utc) - 3 * DAY
    async with TestSessionLocal() as db:
        reference, entry, resource = await seed_frozen_reference_with_png(
            db,
            owner_id=USER_ID,
            payload=plain_source_payload(),
            storage_root=gc_storage_root,
        )
        snapshot_id = entry.snapshot_id
        set_id = reference.id
        entry_id = entry.id
        resource_id = resource.id
        storage_key = resource.storage_key
        expected_sha256 = resource.sha256
        await db.commit()
    await _age_snapshot(snapshot_id, when=old)
    await _age_resource(resource_id, when=old)
    # 磁盘文件也置为 3 天前，排除 cleanup 对 24h 内新文件的宽限掩盖资源判据错误。
    stored = gc_storage_root / storage_key
    assert stored.is_file()
    aged = old.timestamp()
    os.utime(stored, (aged, aged))
    assert stored.stat().st_mtime < (datetime.now(timezone.utc) - DAY).timestamp()

    counts = await _cleanup(gc_storage_root)

    async with TestSessionLocal() as db:
        assert await db.get(ComposerSnapshot, snapshot_id) is not None
        assert await db.get(DifficultyReferenceSet, set_id) is not None
        assert await db.get(DifficultyReferenceEntry, entry_id) is not None
        assert await db.get(ComposerResource, resource_id) is not None
        assert (
            await db.scalar(
                select(ComposerSnapshotFigure.id).where(
                    ComposerSnapshotFigure.snapshot_id == snapshot_id
                )
            )
            is not None
        )
    assert stored.is_file()
    assert hashlib.sha256(stored.read_bytes()).hexdigest() == expected_sha256
    assert counts["snapshots_removed"] == 0
    assert counts["resources_removed"] == 0
    assert counts["orphan_files_removed"] == 0


async def test_gc_still_removes_old_unreferenced_snapshot(gc_storage_root: Path) -> None:
    """反向基线：修复后仍要回收真正无人引用的旧快照，避免过度保护。"""

    old = datetime.now(timezone.utc) - 3 * DAY
    async with TestSessionLocal() as db:
        snapshot = ComposerSnapshot(
            source_question_id=uuid.uuid4(),
            source_version=1,
            schema_version=1,
            source_hash=hashlib.sha256(b"unreferenced").hexdigest(),
            payload={"question_number": 1, "stem_text": "无人引用的旧快照"},
            created_at=old,
        )
        db.add(snapshot)
        await db.commit()
        snapshot_id = snapshot.id

    counts = await _cleanup(gc_storage_root)

    async with TestSessionLocal() as db:
        assert await db.get(ComposerSnapshot, snapshot_id) is None
    assert counts["snapshots_removed"] == 1


async def test_reference_entry_snapshot_fk_is_restrict() -> None:
    async with TestSessionLocal() as db:
        _reference, entry = await seed_frozen_reference(
            db, owner_id=USER_ID, payload=plain_source_payload()
        )
        snapshot_id = entry.snapshot_id
        await db.commit()

    async with TestSessionLocal() as db:
        with pytest.raises(IntegrityError):
            await db.execute(
                delete(ComposerSnapshot).where(ComposerSnapshot.id == snapshot_id)
            )
            await db.flush()
        await db.rollback()


async def test_reference_label_parent_fk_rejects_cross_set_entry() -> None:
    async with TestSessionLocal() as db:
        first, first_entry = await seed_frozen_reference(
            db, owner_id=USER_ID, payload=plain_source_payload()
        )
        second, _second_entry = await seed_frozen_reference(
            db, owner_id=USER_ID, payload=plain_source_payload()
        )
        await db.commit()
        first_id = first.id
        first_entry_id = first_entry.id
        second_id = second.id

    async with TestSessionLocal() as db:
        db.add(
            DifficultyReferenceLabel(
                set_id=second_id,
                request_key=uuid.uuid4(),
                entry_id=first_entry_id,
                actor_id=USER_ID,
                version=2,
                phase="blind",
                grade="medium",
                reason="",
                contaminated=False,
                content_error=False,
                solution_conflict=False,
                exclusion_reasons=[],
                disposition="usable_development",
                input_hash="a" * 64,
                result_json={},
            )
        )
        with pytest.raises(IntegrityError):
            await db.flush()
        await db.rollback()
    assert first_id != second_id


async def test_reference_entry_fingerprint_uniqueness_matrix() -> None:
    payload = plain_source_payload()
    async with TestSessionLocal() as db:
        first, first_entry = await seed_frozen_reference(
            db, owner_id=USER_ID, payload=payload
        )
        _second, second_entry = await seed_frozen_reference(
            db, owner_id=USER_ID, payload=payload
        )
        await db.commit()
        first_id = first.id
        first_snapshot_id = first_entry.snapshot_id
        first_source_id = first_entry.source_question_id
        fingerprint = first_entry.content_fingerprint
        second_fingerprint = second_entry.content_fingerprint

    assert fingerprint is not None
    # 跨批同指纹允许：两个批次同内容快照各持一条相同指纹，均已提交成功；
    # 唯一约束按 set_id 分组，不会跨批次互斥。
    assert second_fingerprint == fingerprint

    # 同批重复指纹拒绝。
    async with TestSessionLocal() as db:
        db.add(
            DifficultyReferenceEntry(
                set_id=first_id,
                position=2,
                snapshot_id=first_snapshot_id,
                source_question_id=uuid.uuid4(),
                content_fingerprint=fingerprint,
                label_version=0,
            )
        )
        with pytest.raises(IntegrityError):
            await db.flush()
        await db.rollback()

    # 同批重复来源拒绝。
    async with TestSessionLocal() as db:
        db.add(
            DifficultyReferenceEntry(
                set_id=first_id,
                position=3,
                snapshot_id=first_snapshot_id,
                source_question_id=first_source_id,
                content_fingerprint=None,
                label_version=0,
            )
        )
        with pytest.raises(IntegrityError):
            await db.flush()
        await db.rollback()

    # 同批多个 NULL 指纹允许。
    async with TestSessionLocal() as db:
        for position in (4, 5):
            db.add(
                DifficultyReferenceEntry(
                    set_id=first_id,
                    position=position,
                    snapshot_id=first_snapshot_id,
                    source_question_id=uuid.uuid4(),
                    content_fingerprint=None,
                    label_version=0,
                )
            )
        await db.commit()


async def test_reference_empty_receipt_and_zero_count_set_constraints() -> None:
    async with TestSessionLocal() as db:
        db.add(
            DifficultyReferenceRequest(
                owner_id=USER_ID,
                request_key=uuid.uuid4(),
                input_hash="a" * 64,
                seed="b" * 64,
                result_status="empty",
                set_id=None,
                result_json={},
            )
        )
        await db.commit()

    async with TestSessionLocal() as db:
        db.add(
            DifficultyReferenceSet(
                owner_id=USER_ID,
                course_scope="hs_required",
                purpose="development",
                sampling_version="reference-v1",
                seed="b" * 64,
                content_hash="c" * 64,
                requested_count=20,
                available_count=20,
                actual_count=0,
                shortfall_count=20,
                private_coverage={},
                public_coverage=[],
            )
        )
        with pytest.raises(IntegrityError):
            await db.flush()
        await db.rollback()
