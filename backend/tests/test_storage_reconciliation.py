"""存储对账：新版 mineru-region-v1 产物（.png/.json）的回收与安全边界。

不依赖 PostgreSQL：File 行放在进程内 SQLite 或文件型 SQLite，落盘文件放在 tmp_path，
其余外部依赖用最小替身。既有对账用例在 tests/test_import_storage_reconciliation.py。

回收跨两轮：第一轮只把候选隔离成 "<原名>.reclaiming"，隔离年龄超过宽限期的后续轮次
才会在新事务里复查引用后真正 unlink。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import os
import uuid

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool, StaticPool

from app.config import settings
from app.models import File
from app.services.imports.storage_reconciliation import (
    _reclaiming_name,
    _reclaiming_original,
    _storage_key_for_candidate,
    reconcile_import_storage,
)


_OLD_TIMESTAMP = datetime(2020, 1, 1, tzinfo=timezone.utc).timestamp()
_RECONCILE_NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)
_GRACE_SECONDS = 3600


def _new_ident() -> str:
    return str(uuid.uuid4())


@pytest.fixture
def sync_session_factory():
    """进程内 SQLite 会话工厂，只建 files 表，不连 PostgreSQL。"""

    engine = create_engine(
        "sqlite://",
        poolclass=StaticPool,
        connect_args={"check_same_thread": False},
    )
    File.__table__.create(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    try:
        yield factory
    finally:
        engine.dispose()


@pytest.fixture
def file_backed_session_factory(tmp_path):
    """文件型 SQLite（NullPool）：每个会话各持连接，跨会话提交时序真实可见。"""

    engine = create_engine(
        f"sqlite:///{tmp_path / 'files.sqlite'}",
        poolclass=NullPool,
    )
    File.__table__.create(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    try:
        yield factory
    finally:
        engine.dispose()


@pytest.fixture
def uploads(tmp_path, monkeypatch):
    """受控存储目录 storage/uploads。"""

    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    directory = settings.STORAGE_ROOT / "uploads"
    directory.mkdir(parents=True, mode=0o700)
    return directory


def _write_old(path, content: bytes = b"asset"):
    path.write_bytes(content)
    os.utime(path, (_OLD_TIMESTAMP, _OLD_TIMESTAMP), follow_symlinks=False)
    return path


def _add_file_row(
    session_factory,
    storage_key: str,
    content: bytes = b"asset",
) -> None:
    """独立会话提交一条 File 行（NullPool 下就是另一条连接、另一个事务）。"""

    with session_factory() as session:
        session.add(
            File(
                storage_key=storage_key,
                original_filename="asset",
                mime_type="application/octet-stream",
                size_bytes=len(content),
                sha256=hashlib.sha256(content).hexdigest(),
                file_type="question_crop_preview",
            )
        )
        session.commit()


def _assert_row_matches_bytes(session_factory, uploads, storage_key: str, expected: bytes):
    """File 行的 sha256 必须仍能在 key 对应名字下读到同样的字节（无悬空行）。"""

    with session_factory() as session:
        digest = session.scalar(select(File.sha256).where(File.storage_key == storage_key))
    assert digest is not None, f"File 行缺失：{storage_key}"
    assert digest == hashlib.sha256(expected).hexdigest(), storage_key
    name = storage_key.removeprefix("uploads/")
    path = uploads / name
    assert path.exists(), f"File 行悬空：{name} 的字节已不存在"
    actual = path.read_bytes()
    assert actual == expected, f"{name} 的字节被改写成 {actual!r}"
    assert hashlib.sha256(actual).hexdigest() == digest, f"{name} 与 File.sha256 不一致"


def _reconcile(
    session_factory,
    *,
    grace_seconds: int = _GRACE_SECONDS,
    now: datetime = _RECONCILE_NOW,
):
    with session_factory() as session:
        return reconcile_import_storage(
            session,
            now=now,
            grace_seconds=grace_seconds,
        )


_RECLAIM_NOW = _RECONCILE_NOW + timedelta(seconds=_GRACE_SECONDS + 1)


def _reclaim(session_factory, *, grace_seconds: int = _GRACE_SECONDS):
    """走两轮对账：第一轮隔离，第二轮（隔离年龄已超过宽限期）真正回收。"""

    isolation = _reconcile(session_factory, grace_seconds=grace_seconds)
    reclamation = _reconcile(
        session_factory,
        grace_seconds=grace_seconds,
        now=_RECONCILE_NOW + timedelta(seconds=grace_seconds + 1),
    )
    return isolation, reclamation


def test_candidate_keys_cover_mineru_region_png_and_json():
    """新版产物的 final/staging 键名都能还原成 File.storage_key。"""

    ident = _new_ident()
    assert _storage_key_for_candidate(f"{ident}.png") == f"uploads/{ident}.png"
    assert _storage_key_for_candidate(f".{ident}.png.staging") == f"uploads/{ident}.png"
    assert _storage_key_for_candidate(f"{ident}.json") == f"uploads/{ident}.json"
    assert _storage_key_for_candidate(f".{ident}.json.staging") == f"uploads/{ident}.json"
    # 既有键名不变，且 .split.json 不会被误当成 .json。
    assert _storage_key_for_candidate(f"{ident}.pdf") == f"uploads/{ident}.pdf"
    assert _storage_key_for_candidate(f"{ident}.html") == f"uploads/{ident}.html"
    assert _storage_key_for_candidate(f"{ident}.split.json") == f"uploads/{ident}.split.json"
    assert (
        _storage_key_for_candidate(f".{ident}.split.json.staging")
        == f"uploads/{ident}.split.json"
    )
    assert _storage_key_for_candidate(f".{ident}.pdf.staging") == f"uploads/{ident}.pdf"


def test_candidate_keys_reject_path_escapes_and_unknown_suffixes():
    """只接受受控目录下的 uuid 键名，路径穿越与未知后缀一律拒绝。"""

    ident = _new_ident()
    rejected = (
        f"../{ident}.png",
        f"..\\{ident}.json",
        f"/{ident}.json",
        f"/etc/{ident}.png",
        f"uploads/{ident}.png",
        f"sub/{ident}.png",
        f"{ident}.png/{ident}.json",
        f"sub\\{ident}.json",
        f"{ident}.exe",
        f"{ident}.txt",
        f"{ident}.bin",
        f"{ident}.PNG",
        f"{ident}.json.png",
        f"{ident}.png.exe",
        f"{ident}.json.tmp",
        f".{ident}.json.staging.bak",
        f".{ident}.staging",
        f".{ident}.png",
        "notes.json",
        "notes.png",
        f"{ident.upper()}.json",
        f"{ident.replace('-', '')}.json",
    )
    for name in rejected:
        assert _storage_key_for_candidate(name) is None, name


def test_reconciliation_reclaims_mineru_region_assets_when_unreferenced(
    sync_session_factory,
    uploads,
):
    """T-33：无 File 行引用的 .png/.json 落盘产物必须被回收（隔离一轮后回收）。"""

    first, second = _new_ident(), _new_ident()
    unreferenced = (
        f"{first}.png",
        f"{first}.json",
        f".{first}.png.staging",
        f".{first}.json.staging",
        f"{second}.png",
        f".{second}.json.staging",
    )
    for name in unreferenced:
        _write_old(uploads / name)

    isolation = _reconcile(sync_session_factory)

    # 第一轮只隔离：字节都还在，只是换了名字，且不报告删除。
    assert isolation.removed_names == ()
    assert sorted(item.name for item in uploads.iterdir()) == sorted(
        _reclaiming_name(name) for name in unreferenced
    )
    assert all(
        (uploads / _reclaiming_name(name)).read_bytes() == b"asset" for name in unreferenced
    )

    reclamation = _reconcile(sync_session_factory, now=_RECLAIM_NOW)

    assert set(reclamation.removed_names) == set(unreferenced)
    assert sorted(item.name for item in uploads.iterdir()) == []
    assert reclamation.ignored_count == 0


def test_reconciliation_keeps_referenced_mineru_region_assets(
    sync_session_factory,
    uploads,
):
    """仍被 File 行引用的 .png/.json（含 staging 指向的 final）不被回收。"""

    png_ident, json_ident, staging_ident = _new_ident(), _new_ident(), _new_ident()
    png = _write_old(uploads / f"{png_ident}.png")
    manifest = _write_old(uploads / f"{json_ident}.json")
    staging = _write_old(uploads / f".{staging_ident}.png.staging")
    orphan = _write_old(uploads / f"{_new_ident()}.json")
    for storage_key in (
        f"uploads/{png_ident}.png",
        f"uploads/{json_ident}.json",
        f"uploads/{staging_ident}.png",
    ):
        _add_file_row(sync_session_factory, storage_key)

    isolation, reclamation = _reclaim(sync_session_factory)

    assert isolation.removed_names == ()
    assert reclamation.removed_names == (orphan.name,)
    assert png.exists() and manifest.exists() and staging.exists()
    assert not orphan.exists()
    assert reclamation.protected_count == 3


def test_reconciliation_keeps_pdf_html_and_split_json_behavior(
    sync_session_factory,
    uploads,
):
    """既有 .pdf/.html/.split.json 的 staging 与 final 语义不变。"""

    pdf_ident, staging_ident, html_ident, split_ident, referenced_ident = (
        _new_ident(),
        _new_ident(),
        _new_ident(),
        _new_ident(),
        _new_ident(),
    )
    orphan_pdf = _write_old(uploads / f"{pdf_ident}.pdf")
    orphan_staging = _write_old(uploads / f".{staging_ident}.pdf.staging")
    orphan_html = _write_old(uploads / f"{html_ident}.html")
    orphan_split = _write_old(uploads / f"{split_ident}.split.json")
    referenced = _write_old(uploads / f"{referenced_ident}.split.json")
    _add_file_row(sync_session_factory, f"uploads/{referenced_ident}.split.json")

    isolation, reclamation = _reclaim(sync_session_factory)

    assert isolation.removed_names == ()
    assert set(reclamation.removed_names) == {
        orphan_pdf.name,
        orphan_staging.name,
        orphan_html.name,
        orphan_split.name,
    }
    assert referenced.exists()
    assert reclamation.protected_count == 1


def test_reconciliation_never_deletes_unrecognized_names_inside_uploads(
    sync_session_factory,
    uploads,
):
    """扩大后缀白名单不等于放开任意文件名：未知后缀/非 uuid 名仍被忽略。"""

    ident = _new_ident()
    unrecognized = (
        f"{ident}.exe",
        f"{ident}.bin",
        f"{ident}.txt",
        f"{ident}.png.bak",
        f"{ident}.json.tmp",
        f".{ident}.json.staging.bak",
        "notes.json",
        "notes.png",
    )
    for name in unrecognized:
        _write_old(uploads / name)
    orphan_png = _write_old(uploads / f"{_new_ident()}.png")

    isolation, reclamation = _reclaim(sync_session_factory)

    assert isolation.removed_names == ()
    assert reclamation.removed_names == (orphan_png.name,)
    for name in unrecognized:
        assert (uploads / name).exists(), name
    assert reclamation.ignored_count == len(unrecognized)


def test_reconciliation_never_touches_files_outside_controlled_uploads_directory(
    sync_session_factory,
    uploads,
    tmp_path,
):
    """受控存储目录之外的同名键名文件不在扫描范围。"""

    outside_directory = tmp_path / "outside"
    outside_directory.mkdir()
    outside = _write_old(outside_directory / f"{_new_ident()}.png")
    sibling = _write_old(settings.STORAGE_ROOT / f"{_new_ident()}.json")

    result = _reconcile(sync_session_factory)

    assert result.removed_names == ()
    assert outside.exists() and sibling.exists()


def test_reconciliation_defers_reclamation_until_quarantine_grace_elapses(
    sync_session_factory,
    uploads,
):
    """延迟删除：隔离当轮不删，隔离年龄超过宽限期的后续轮次才真正回收孤儿字节。"""

    ident = _new_ident()
    path = _write_old(uploads / f"{ident}.png")
    quarantine = uploads / _reclaiming_name(path.name)

    isolation = _reconcile(sync_session_factory)

    assert isolation.removed_names == ()
    assert not path.exists()
    assert quarantine.read_bytes() == b"asset"
    assert isolation.protected_count == 1

    # 隔离年龄还差 1 秒：仍然只保护，不 unlink。
    too_early = _reconcile(
        sync_session_factory,
        now=_RECONCILE_NOW + timedelta(seconds=_GRACE_SECONDS - 1),
    )
    assert too_early.removed_names == ()
    assert too_early.protected_count == 1
    assert quarantine.read_bytes() == b"asset"

    # 隔离年龄超过宽限期：下一轮在同一 grace 语义下回收，removed_names 仍是原名。
    reclamation = _reconcile(
        sync_session_factory,
        now=_RECONCILE_NOW + timedelta(seconds=_GRACE_SECONDS + 1),
    )
    assert reclamation.removed_names == (path.name,)
    assert not quarantine.exists()
    assert not path.exists()


def test_reconciliation_keeps_bytes_when_reference_commits_at_unlink_time(
    file_backed_session_factory,
    uploads,
    monkeypatch,
):
    """缺陷 1：最后一次引用查询之后、unlink 之前提交的 File 行不得删成悬空行。

    对账要动这份字节时就一定会调用 os.unlink（修复前删原名，修复后作为隔离的一步删
    源名），用例在那一刻用独立会话（NullPool 文件型 SQLite、另一个连接与事务）提交
    File 行，模拟真实写入路径"先发布字节、后提交数据库行"的长事务。
    """

    ident = _new_ident()
    content = b"published bytes"
    path = _write_old(uploads / f"{ident}.png", content)
    storage_key = f"uploads/{ident}.png"
    quarantine = uploads / _reclaiming_name(path.name)
    real_unlink = os.unlink
    committed_at: list[str] = []

    def unlink_then_commit(name, *args, **kwargs):
        key = _storage_key_for_candidate(_reclaiming_original(name) or name)
        if key == storage_key and not committed_at:
            # 提交发生在对账已经决定移除这份字节、但 unlink 还没执行的时候。
            committed_at.append(name)
            _add_file_row(file_backed_session_factory, storage_key, content)
        return real_unlink(name, *args, **kwargs)

    monkeypatch.setattr(os, "unlink", unlink_then_commit)

    result = _reconcile(file_backed_session_factory)

    assert committed_at, "对账没有走到 unlink，用例已失效"
    _assert_row_matches_bytes(file_backed_session_factory, uploads, storage_key, content)
    assert result.removed_names == ()
    assert not quarantine.exists()

    # 隔离年龄超过宽限期的下一轮同样不得把仍被引用的字节删掉。
    later = _reconcile(
        file_backed_session_factory,
        now=_RECONCILE_NOW + timedelta(seconds=_GRACE_SECONDS + 1),
    )
    assert later.removed_names == ()
    _assert_row_matches_bytes(file_backed_session_factory, uploads, storage_key, content)


def test_reconciliation_restores_bytes_when_reference_commits_after_isolation(
    file_backed_session_factory,
    uploads,
):
    """缺陷 1 的下一轮形态：隔离之后、下一轮之前提交的引用要把字节改回原名。"""

    ident = _new_ident()
    content = b"published bytes"
    path = _write_old(uploads / f"{ident}.png", content)
    storage_key = f"uploads/{ident}.png"
    quarantine = uploads / _reclaiming_name(path.name)

    isolation = _reconcile(file_backed_session_factory)

    assert isolation.removed_names == ()
    assert quarantine.read_bytes() == content

    # 长事务写入者在对账两次查询之后、下一轮之前才提交。
    _add_file_row(file_backed_session_factory, storage_key, content)

    # 隔离宽限期内就复查到引用：恢复正常（恢复不受宽限期限制），字节回到原名。
    within_grace = _reconcile(
        file_backed_session_factory,
        now=_RECONCILE_NOW + timedelta(seconds=_GRACE_SECONDS - 60),
    )

    assert within_grace.removed_names == ()
    assert within_grace.protected_count == 1
    assert not quarantine.exists()

    # 隔离年龄超过宽限期的后续轮次也不得删除仍被引用的字节。
    after_grace = _reconcile(
        file_backed_session_factory,
        now=_RECONCILE_NOW + timedelta(seconds=_GRACE_SECONDS + 1),
    )
    assert after_grace.removed_names == ()
    _assert_row_matches_bytes(file_backed_session_factory, uploads, storage_key, content)


def test_isolation_never_overwrites_existing_quarantine_bytes(
    sync_session_factory,
    uploads,
):
    """缺陷 2（隔离方向）：隔离名已有另一份字节时不得覆盖，两份字节都保持原样。

    现场：上一轮隔离出来的残留还在宽限期内，同名 key 又被写入者重新发布了一份内容
    不同的字节；隔离方向若用 os.rename 就会把残留那份字节覆盖掉。
    """

    ident = _new_ident()
    published = b"newly published bytes"
    quarantined = b"older quarantined bytes"
    original = _write_old(uploads / f"{ident}.png", published)
    leftover = uploads / _reclaiming_name(original.name)
    leftover.write_bytes(quarantined)
    fresh = _RECONCILE_NOW.timestamp() - 60
    os.utime(leftover, (fresh, fresh), follow_symlinks=False)

    result = _reconcile(sync_session_factory)

    expected = (
        (original, published),
        (leftover, quarantined),
    )
    for path, content in expected:
        assert path.exists(), path.name
        actual = path.read_bytes()
        assert actual == content, f"{path.name} 的字节被覆盖成 {actual!r}"
        assert hashlib.sha256(actual).hexdigest() == hashlib.sha256(content).hexdigest()
    assert result.removed_names == ()
    assert result.protected_count == 2


def test_restore_never_overwrites_existing_original_bytes(
    sync_session_factory,
    uploads,
):
    """缺陷 2（恢复方向）：原名已有另一份字节时不得覆盖，两份字节都保持原样。

    现场：File 行引用的是原名下那份字节，隔离残留里却是内容不同的旧字节；恢复方向
    若用 os.rename 就会把被引用的那份字节覆盖成旧字节，且不报告任何删除。
    """

    ident = _new_ident()
    published = b"published bytes"
    quarantined = b"older quarantined bytes"
    original = _write_old(uploads / f"{ident}.png", published)
    leftover = _write_old(uploads / _reclaiming_name(original.name), quarantined)
    storage_key = f"uploads/{ident}.png"
    _add_file_row(sync_session_factory, storage_key, published)

    result = _reconcile(sync_session_factory)

    assert result.removed_names == ()
    assert result.protected_count == 2
    _assert_row_matches_bytes(sync_session_factory, uploads, storage_key, published)
    assert leftover.exists(), leftover.name
    actual = leftover.read_bytes()
    assert actual == quarantined, f"{leftover.name} 的字节被覆盖成 {actual!r}"
    assert hashlib.sha256(actual).hexdigest() == hashlib.sha256(quarantined).hexdigest()


def test_reconciliation_removes_stale_quarantine_leftover_when_unreferenced(
    sync_session_factory,
    uploads,
):
    """崩溃残留的隔离文件下一轮仍无引用就删掉，且不会留下二次隔离名。"""

    ident = _new_ident()
    _write_old(uploads / f".{ident}.png.reclaiming")
    _write_old(uploads / f".{ident}.json.reclaiming")

    result = _reconcile(sync_session_factory)

    assert result.removed_names == (f"{ident}.json", f"{ident}.png")
    assert sorted(item.name for item in uploads.iterdir()) == []
    assert result.protected_count == 0
    assert result.ignored_count == 0


def test_reconciliation_restores_stale_quarantine_leftover_when_referenced(
    sync_session_factory,
    uploads,
):
    """崩溃残留的隔离文件仍被 File 行引用时必须改回原名，字节不删。"""

    json_ident, staging_ident = _new_ident(), _new_ident()
    json_leftover = _write_old(uploads / f".{json_ident}.json.reclaiming")
    staging_leftover = _write_old(uploads / f"..{staging_ident}.png.staging.reclaiming")
    _add_file_row(sync_session_factory, f"uploads/{json_ident}.json")
    _add_file_row(sync_session_factory, f"uploads/{staging_ident}.png")

    result = _reconcile(sync_session_factory)

    assert (uploads / f"{json_ident}.json").read_bytes() == b"asset"
    assert (uploads / f".{staging_ident}.png.staging").read_bytes() == b"asset"
    assert not json_leftover.exists() and not staging_leftover.exists()
    assert sorted(item.name for item in uploads.iterdir()) == [
        f".{staging_ident}.png.staging",
        f"{json_ident}.json",
    ]
    assert result.removed_names == ()
    assert result.protected_count == 2
    assert result.ignored_count == 0


def test_quarantine_leftovers_never_widen_the_deletable_surface(
    sync_session_factory,
    uploads,
):
    """还原不出白名单键名的隔离名一律忽略，真正的残留仍被处理。"""

    ident = _new_ident()
    unrecognized = (
        "notes.json.reclaiming",
        f"{ident}.exe.reclaiming",
        f"{ident}.reclaiming",
        f"..{ident}.png.reclaiming",
        f".{ident}.png.reclaiming.bak",
        f".{ident.upper()}.json.reclaiming",
    )
    for name in unrecognized:
        _write_old(uploads / name)
    leftover_ident = _new_ident()
    _write_old(uploads / f".{leftover_ident}.png.reclaiming")

    result = _reconcile(sync_session_factory)

    for name in unrecognized:
        assert (uploads / name).exists(), name
    assert not (uploads / f".{leftover_ident}.png.reclaiming").exists()
    assert result.removed_names == (f"{leftover_ident}.png",)
    assert result.ignored_count == len(unrecognized)


def test_reclaiming_names_round_trip_and_never_become_raw_candidates():
    """隔离名只承载原名，本身不是 final/staging 候选，不会被二次隔离。"""

    ident = _new_ident()
    assert _reclaiming_name(f"{ident}.png") == f".{ident}.png.reclaiming"
    assert _reclaiming_name(f".{ident}.png.staging") == f"..{ident}.png.staging.reclaiming"
    assert _reclaiming_original(f".{ident}.png.reclaiming") == f"{ident}.png"
    assert _reclaiming_original(f"..{ident}.png.staging.reclaiming") == f".{ident}.png.staging"
    for name in (
        f"{ident}.png",
        f".{ident}.png.staging",
        f"{ident}.reclaiming",
        f".{ident}.png.reclaiming.bak",
        f".{ident}.png.reclaimed",
    ):
        assert _reclaiming_original(name) is None, name
    for original in (f"{ident}.png", f"{ident}.json", f".{ident}.png.staging"):
        isolation = _reclaiming_name(original)
        assert _storage_key_for_candidate(isolation) is None, isolation
        assert _storage_key_for_candidate(_reclaiming_original(isolation)) is not None, isolation


def test_reconciliation_reclaims_unreferenced_symlink_without_touching_target(
    sync_session_factory,
    uploads,
    tmp_path,
):
    """隔离改名与 unlink 都只作用于符号链接本身，uploads 之外的链接目标不动。"""

    target = tmp_path / "outside.png"
    target.write_bytes(b"sentinel")
    link = uploads / f".{_new_ident()}.png.staging"
    link.symlink_to(target)
    os.utime(link, (_OLD_TIMESTAMP, _OLD_TIMESTAMP), follow_symlinks=False)
    quarantine = uploads / _reclaiming_name(link.name)

    isolation = _reconcile(sync_session_factory)
    # 隔离只搬动链接自身：隔离名仍是符号链接，且仍指向同一个目标。
    assert isolation.removed_names == ()
    assert not os.path.lexists(link)
    assert quarantine.is_symlink()
    assert os.readlink(quarantine) == str(target)
    assert target.read_bytes() == b"sentinel"

    reclamation = _reconcile(sync_session_factory, now=_RECLAIM_NOW)

    assert reclamation.removed_names == (link.name,)
    assert not os.path.lexists(link)
    assert not os.path.lexists(quarantine)
    assert target.read_bytes() == b"sentinel"


class _CrashDuringIsolation(RuntimeError):
    """模拟进程在隔离中途崩溃：原名还没删掉，进程就没了。"""


def _reconcile_until_unlinking_original_crashes(
    session_factory,
    monkeypatch,
    path,
) -> None:
    """跑一轮对账，并让原名的 unlink 失败，模拟进程在隔离中途崩溃。

    只拦截删原名的那次调用（相对 uploads 目录句柄、带 dir_fd 的 os.unlink），其它
    os.unlink 一律透传；返回前恢复真实 unlink，后续轮次与 tmp_path 清理都不受影响。
    """

    real_unlink = os.unlink

    def crash_when_unlinking_original(name, *args, **kwargs):
        if name == path.name and kwargs.get("dir_fd") is not None:
            raise _CrashDuringIsolation(name)
        return real_unlink(name, *args, **kwargs)

    monkeypatch.setattr(os, "unlink", crash_when_unlinking_original)
    try:
        with pytest.raises(_CrashDuringIsolation):
            _reconcile(session_factory)
    finally:
        monkeypatch.setattr(os, "unlink", real_unlink)


# 崩溃残留收敛的实测轮数（逐轮推进 now = 崩溃轮 + step * (grace + 1)）：隔离名先扫到 2
# 轮清空，原名先扫到 3 轮清空。上限取 4 轮留一轮余量，回归时用例会明确失败而不是空转。
_MAX_CONVERGENCE_ROUNDS = 4
_OBSERVED_CONVERGENCE_ROUNDS = 3


def _fix_uploads_scan_order(monkeypatch, first_name: str) -> None:
    """固定 uploads 目录句柄的扫描顺序：first_name 排在前面。

    生产代码用 os.listdir(uploads_fd) 扫描，文件系统返回顺序不确定；这里只重排目录句柄
    （int 参数）的结果，其它 os.listdir 调用原样透传，用例因此能分别覆盖「隔离名先扫到」
    与「原名先扫到」两条收敛路径。
    """

    real_listdir = os.listdir

    def ordered_listdir(path=None):
        names = real_listdir() if path is None else real_listdir(path)
        if not isinstance(path, int):
            return names
        return sorted(names, key=lambda name: (name != first_name, name))

    monkeypatch.setattr(os, "listdir", ordered_listdir)


def test_isolation_stamps_quarantine_time_before_unlinking_original(
    sync_session_factory,
    uploads,
    monkeypatch,
):
    """崩溃时序：隔离先盖本轮时间戳再删原名，崩溃只留下两个同 inode 的硬链接。

    旧顺序（link → unlink → utime）下原名的 unlink 一失败，隔离名还带着原名那份旧
    mtime，另一轮对账会把隔离年龄算成早已超过宽限期，字节被提前删除。
    """

    content = b"published bytes"
    path = _write_old(uploads / f"{_new_ident()}.png", content)
    quarantine = uploads / _reclaiming_name(path.name)

    _reconcile_until_unlinking_original_crashes(
        sync_session_factory,
        monkeypatch,
        path,
    )

    assert quarantine.exists(), f"隔离名缺失：{quarantine.name}"
    assert path.exists(), f"原名已消失：{path.name}"
    assert os.stat(quarantine).st_ino == os.stat(path).st_ino, "两个名字不指向同一份字节"
    assert quarantine.read_bytes() == content
    # 隔离名必须已经带上这一轮的时间戳，而不是沿用原名留下的旧 mtime。
    quarantined_mtime = os.stat(quarantine, follow_symlinks=False).st_mtime
    assert quarantined_mtime == pytest.approx(_RECONCILE_NOW.timestamp(), abs=2), (
        f"隔离名仍带着旧 mtime：{quarantined_mtime}"
    )


def test_crash_leftover_is_not_reclaimed_before_isolation_grace_elapses(
    sync_session_factory,
    uploads,
    monkeypatch,
):
    """提前删除不再发生：崩溃残留的隔离名按本轮时间戳计时，隔一整轮才会回收。

    修复前隔离名沿用的是旧 mtime，隔离当轮的下一轮（隔离年龄还不到宽限期）就已经把
    它当成年龄超限的残留 unlink 掉，并报成一次删除。
    """

    content = b"published bytes"
    path = _write_old(uploads / f"{_new_ident()}.png", content)
    quarantine = uploads / _reclaiming_name(path.name)

    _reconcile_until_unlinking_original_crashes(
        sync_session_factory,
        monkeypatch,
        path,
    )
    assert quarantine.read_bytes() == content

    # 隔离年龄只有宽限期的一半：隔离字节被算入 protected，一个字节都不删。
    within_grace = _reconcile(
        sync_session_factory,
        now=_RECONCILE_NOW + timedelta(seconds=_GRACE_SECONDS // 2),
    )

    assert within_grace.removed_names == ()
    assert quarantine.read_bytes() == content
    assert path.read_bytes() == content
    # 两个条目都受保护：隔离名还在宽限期内，原名的隔离目标则已被占用。
    assert within_grace.protected_count == 2

    # 隔离年龄超过宽限期：下一轮按原名报告回收，隔离名只是删除前的中间态。
    after_grace = _reconcile(
        sync_session_factory,
        now=_RECONCILE_NOW + timedelta(seconds=_GRACE_SECONDS + 1),
    )

    assert after_grace.removed_names == (path.name,)
    # 目录扫描顺序决定两个硬链接名里哪一个还留着；但恰好留下一份同 inode 的字节，
    # 不会把两个名字一起删掉（下一轮的收敛用例正是在这个现场继续推进）。
    surviving = [name for name in (path.name, quarantine.name) if (uploads / name).exists()]
    assert len(surviving) == 1, surviving
    assert (uploads / surviving[0]).read_bytes() == content


@pytest.mark.parametrize(
    ("scanned_first", "expected_rounds"),
    (
        pytest.param("quarantine", (("quarantine",), ()), id="quarantine-name-first"),
        pytest.param(
            "original",
            (("original",), ("quarantine",), ()),
            id="original-name-first",
        ),
    ),
)
def test_crash_leftover_converges_within_bounded_rounds(
    sync_session_factory,
    uploads,
    monkeypatch,
    scanned_first: str,
    expected_rounds: tuple[tuple[str, ...], ...],
):
    """P2：崩溃留下的「原名 + 隔离名」同 inode 冗余硬链接必须最终被回收干净。

    原用例只推进到隔离年龄刚过宽限期的那一轮，末尾用「隔离名或原名还在」兜底，无法区分
    「收敛」与「永久泄漏」。这里注入崩溃残留后固定两种扫描顺序（隔离名先／原名先），逐轮
    推进 now（每轮 + grace + 1），断言：隔离年龄不足宽限期的那一轮一个字节都不删；目录在
    有限轮次内清空；每一轮的残留形态与实测一致（隔离名先扫到 2 轮清空，原名先扫到 3 轮）。
    """

    content = b"published bytes"
    path = _write_old(uploads / f"{_new_ident()}.png", content)
    quarantine = uploads / _reclaiming_name(path.name)
    named = {"original": path.name, "quarantine": quarantine.name}

    def surviving_labels() -> tuple[str, ...]:
        """目录里只允许出现这两个名字，且每个名字下的字节都原样；返回还剩下的标签。"""

        names = {item.name for item in uploads.iterdir()}
        assert names <= set(named.values()), f"出现了预期之外的名字：{sorted(names)}"
        for name in names:
            actual = (uploads / name).read_bytes()
            assert actual == content, f"{name} 的字节被改写成 {actual!r}"
        return tuple(sorted(label for label, name in named.items() if name in names))

    _fix_uploads_scan_order(monkeypatch, named[scanned_first])
    _reconcile_until_unlinking_original_crashes(sync_session_factory, monkeypatch, path)

    # 崩溃现场：原名与隔离名指向同一 inode，字节只有一份。
    assert os.stat(quarantine).st_ino == os.stat(path).st_ino, "崩溃残留不是同 inode 的硬链接"
    assert surviving_labels() == ("original", "quarantine")

    # 隔离年龄还差 1 秒：两种扫描顺序下都不许删，隔离名必须仍在（不提前回收）。
    within_grace = _reconcile(
        sync_session_factory,
        now=_RECONCILE_NOW + timedelta(seconds=_GRACE_SECONDS - 1),
    )
    assert within_grace.removed_names == ()
    assert within_grace.protected_count == 2
    assert surviving_labels() == ("original", "quarantine")

    # 逐轮推进 now（每轮 + grace + 1）：目录必须在有限轮次内清空，不留永久泄漏。
    states: list[tuple[str, ...]] = []
    for step in range(1, _MAX_CONVERGENCE_ROUNDS + 1):
        round_result = _reconcile(
            sync_session_factory,
            now=_RECONCILE_NOW + timedelta(seconds=step * (_GRACE_SECONDS + 1)),
        )
        # 摘要只按原名报告，一轮不会把两个名字一起删掉（同 inode 的另一份不被连带删除）。
        assert set(round_result.removed_names) <= {path.name}, round_result
        assert len(round_result.removed_names) <= 1, round_result
        states.append(surviving_labels())
        if not states[-1]:
            break

    assert states[-1] == (), (
        f"扫描顺序（{scanned_first} 先）下崩溃残留 {_MAX_CONVERGENCE_ROUNDS} 轮内未清空，"
        f"疑似永久泄漏：{states}"
    )
    # 收敛轮数上限：实测最坏 3 轮（原名先扫到要多花一轮），循环上界另留一轮余量。
    assert len(states) <= _OBSERVED_CONVERGENCE_ROUNDS, f"收敛用了 {len(states)} 轮：{states}"
    assert states == list(expected_rounds), states


@pytest.mark.parametrize(
    "scanned_first",
    (
        pytest.param("quarantine", id="quarantine-name-first"),
        pytest.param("original", id="original-name-first"),
    ),
)
def test_crash_leftover_keeps_referenced_bytes_across_rounds(
    sync_session_factory,
    uploads,
    monkeypatch,
    scanned_first: str,
):
    """崩溃残留一旦被 File 行引用就不许删：同一条时间线上目录不收敛，字节仍在原名下。

    与收敛用例相对的边界：同样的崩溃残留、同样的轮次推进，只因数据库查到引用，两种扫描
    顺序下都不得报出删除，改名也不能覆盖已被占用的名字。
    """

    content = b"published bytes"
    path = _write_old(uploads / f"{_new_ident()}.png", content)
    quarantine = uploads / _reclaiming_name(path.name)
    storage_key = f"uploads/{path.name}"
    named = {"original": path.name, "quarantine": quarantine.name}

    _fix_uploads_scan_order(monkeypatch, named[scanned_first])
    _reconcile_until_unlinking_original_crashes(sync_session_factory, monkeypatch, path)
    _add_file_row(sync_session_factory, storage_key, content)

    for step in range(1, _MAX_CONVERGENCE_ROUNDS + 1):
        result = _reconcile(
            sync_session_factory,
            now=_RECONCILE_NOW + timedelta(seconds=step * (_GRACE_SECONDS + 1)),
        )

        assert result.removed_names == (), result
        # 字节必须仍能在原名下按 File.sha256 读到：改回原名或原样保留，都不许删。
        _assert_row_matches_bytes(sync_session_factory, uploads, storage_key, content)
        for item in uploads.iterdir():
            assert item.name in named.values(), f"出现预期之外的名字：{item.name}"
            assert item.read_bytes() == content, f"{item.name} 的字节被改写"
