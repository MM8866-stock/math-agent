"""导入存储中硬崩遗留文件的安全对账清理。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
import os
import re
import stat
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import File
from app.services.imports.files import _open_uploads_directory
from app.utils.tracing import trace_context


_UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
# 可回收后缀必须覆盖实际落盘的产物键名：split.json 来自切分检查点，html 来自
# ZJW 源文件，png/json 来自 mineru-region-v1 的裁剪预览与区域清单。
_SUFFIXES = r"pdf|html|split\.json|png|json"
_FINAL_PATTERN = re.compile(rf"^(?P<id>{_UUID})\.(?:{_SUFFIXES})$")
_STAGING_PATTERN = re.compile(rf"^\.(?P<id>{_UUID})\.(?P<ext>{_SUFFIXES})\.staging$")
_RECLAIMING_SUFFIX = ".reclaiming"
# 隔离名 = "." + 原名 + ".reclaiming"；staging 原名自带前导点，隔离名因此形如
# "..<uuid>.png.staging.reclaiming"。原名可唯一还原，但仍要过白名单校验，还原不出
# 合法候选名的隔离名按未知名忽略，不扩大可删除面。
_RECLAIMING_PATTERN = re.compile(rf"^\.(?P<original>.+){re.escape(_RECLAIMING_SUFFIX)}$")


class _MoveOutcome(Enum):
    """一次不覆盖改名的结果。"""

    MOVED = "moved"
    MISSING = "missing"
    TARGET_EXISTS = "target_exists"


@dataclass(frozen=True)
class StorageReconciliationResult:
    """一次安全对账的删除摘要。"""

    removed_names: tuple[str, ...]
    protected_count: int
    ignored_count: int


def reconcile_import_storage(
    db: Session,
    *,
    now: datetime | None = None,
    grace_seconds: int,
) -> StorageReconciliationResult:
    """删除超过宽限期且数据库未引用的导入 final/staging 文件。

    删除跨两轮完成：先把候选以不覆盖的方式隔离成 ".<原名>.reclaiming"，本轮不删；
    隔离按 link → utime → unlink 顺序执行：先建隔离名硬链接，再把隔离条目的 mtime
    记成这一轮的时间，最后才删原名。因此任何时刻崩溃最多留下"原名 + 隔离名"两个指
    向同一 inode 的硬链接（字节不丢，冗余硬链接由后续轮次按引用情况收敛），而只要
    原名已经消失，隔离名就一定带上了本轮时间戳，不会带着旧 mtime 被后续轮次提前
    删除。只有隔离年龄超过同一个 grace 的后续轮次才会在新事务里复核引用后 unlink
    隔离名；复核查到引用就把字节改回原名（恢复不删字节，不受宽限期限制），改名一律
    不覆盖已存在的目标：目标被占用时一个字节都不动，计入 protected 并保持原样。因
    此写入者在下一轮对账之前提交 File 行时，字节会被恢复而不是被删掉。
    """

    active_now = now or datetime.now(timezone.utc)
    referenced_keys = set(
        db.scalars(select(File.storage_key).where(File.storage_key.like("uploads/%")))
    )
    db.rollback()
    try:
        uploads_fd = _open_uploads_directory(create=False)
    except FileNotFoundError:
        return StorageReconciliationResult((), 0, 0)
    removed: list[str] = []
    protected_count = 0
    ignored_count = 0
    try:
        for name in os.listdir(uploads_fd):
            recovered = _reclaiming_original(name)
            # 删除摘要与残留恢复都按原名报告，隔离名只是删除前的中间态。
            target_name = recovered or name
            storage_key = _storage_key_for_candidate(target_name)
            if storage_key is None:
                ignored_count += 1
                continue
            # Orphans have no import row to restore. Their storage UUID is an
            # object-specific deterministic context, never the scanner task trace.
            candidate = _FINAL_PATTERN.fullmatch(target_name) or _STAGING_PATTERN.fullmatch(target_name)
            with trace_context(uuid.UUID(candidate.group("id")).hex):
                try:
                    file_stat = os.stat(name, dir_fd=uploads_fd, follow_symlinks=False)
                except FileNotFoundError:
                    continue
                if not (stat.S_ISREG(file_stat.st_mode) or stat.S_ISLNK(file_stat.st_mode)):
                    ignored_count += 1
                    continue
                if recovered is not None:
                    # 隔离名：仍被引用就改回原名。恢复不删字节，因此不受宽限期限制，写入者
                    # 在隔离之后提交的引用能在下一轮就换回字节。
                    if storage_key in referenced_keys or _is_currently_referenced(
                        db, storage_key
                    ):
                        # 原名已被另一份字节占用时不得覆盖，两份字节都保持原样。
                        _move_upload_entry(uploads_fd, name, target_name)
                        protected_count += 1
                        continue
                    # 无引用才删，且要等隔离年龄超过宽限期：mtime 是隔离时记下的那一轮时间，
                    # 所以本轮刚隔离出来的条目一定落在宽限期内，删除只能发生在更晚的某一轮。
                    if active_now.timestamp() - file_stat.st_mtime < grace_seconds:
                        protected_count += 1
                        continue
                    # 残余窗口：上面这次引用查询与下面的 unlink 之间还有一个系统调用级的间
                    # 隙。写入者恰好在这两者之间提交 File 行时，字节仍会被删成悬空行；对账
                    # 侧无法单独消除这个窗口，只能靠"隔离 + 隔一整轮 + 删除前复查"把它从
                    # "随时可能命中"压到"必须精确落在两次查询之间"。
                    try:
                        os.unlink(name, dir_fd=uploads_fd)
                    except FileNotFoundError:
                        continue
                    removed.append(target_name)
                    continue
                # 候选在宽限期内不动：mtime 未超过宽限期的字节不参与隔离与回收。
                if active_now.timestamp() - file_stat.st_mtime < grace_seconds:
                    protected_count += 1
                    continue
                if storage_key in referenced_keys or _is_currently_referenced(db, storage_key):
                    protected_count += 1
                    continue
                # 新候选：本轮只隔离，不删除。隔离内部先盖时间戳再删原名，所以隔离名一旦
                # 顶替了原名，它必定带着这一轮的时间戳。
                quarantine_name = _reclaiming_name(name)
                outcome = _isolate_upload_entry(
                    uploads_fd,
                    name,
                    quarantine_name,
                    file_stat,
                    active_now,
                )
                if outcome is _MoveOutcome.MISSING:
                    continue
                if outcome is _MoveOutcome.TARGET_EXISTS:
                    # 隔离名已被另一份字节占用：不得覆盖，两份字节都保持原样。
                    protected_count += 1
                    continue
                protected_count += 1
                if _is_currently_referenced(db, storage_key):
                    # 隔离之后才提交的引用：立刻把字节放回原名（同样不得覆盖）。
                    _move_upload_entry(uploads_fd, quarantine_name, name)
                    continue
        if removed:
            os.fsync(uploads_fd)
    finally:
        os.close(uploads_fd)
    return StorageReconciliationResult(
        removed_names=tuple(sorted(removed)),
        protected_count=protected_count,
        ignored_count=ignored_count,
    )


def _storage_key_for_candidate(name: str) -> str | None:
    if _FINAL_PATTERN.fullmatch(name):
        return f"uploads/{name}"
    staging = _STAGING_PATTERN.fullmatch(name)
    if staging:
        return f"uploads/{staging.group('id')}.{staging.group('ext')}"
    return None


def _is_currently_referenced(db: Session, storage_key: str) -> bool:
    referenced = db.scalar(select(File.id).where(File.storage_key == storage_key))
    db.rollback()
    return referenced is not None


def _reclaiming_name(name: str) -> str:
    """候选文件删除前的隔离名。"""

    return f".{name}{_RECLAIMING_SUFFIX}"


def _reclaiming_original(name: str) -> str | None:
    """隔离名里被隔离前的候选名；不是隔离名时返回 None。"""

    match = _RECLAIMING_PATTERN.fullmatch(name)
    return match.group("original") if match else None


def _move_upload_entry(uploads_fd: int, source: str, target: str) -> _MoveOutcome:
    """在同一个 uploads 目录句柄内做不覆盖改名。

    用 os.link 建立目标硬链接再删源名，而不是 os.rename：rename 会静默替换已存在的
    目标，把另一份字节覆盖掉，而 link 在目标已存在时抛 FileExistsError，一个字节都不
    动。follow_symlinks=False 让符号链接整体被链接（macOS 的 linkat 不跟随源符号链
    接），因此改的是链接自身而不是链接目标。崩溃可能留下"原名 + 隔离名"两个指向同一
    份字节的硬链接，下一轮对账会按引用情况把这种状态收敛掉。
    """

    try:
        os.link(
            source,
            target,
            src_dir_fd=uploads_fd,
            dst_dir_fd=uploads_fd,
            follow_symlinks=False,
        )
    except FileNotFoundError:
        return _MoveOutcome.MISSING
    except FileExistsError:
        return _MoveOutcome.TARGET_EXISTS
    try:
        os.unlink(source, dir_fd=uploads_fd)
    except FileNotFoundError:
        pass
    return _MoveOutcome.MOVED


def _isolate_upload_entry(
    uploads_fd: int,
    name: str,
    quarantine_name: str,
    file_stat: os.stat_result,
    isolated_at: datetime,
) -> _MoveOutcome:
    """把候选隔离成隔离名，顺序固定为 link → utime → unlink 原名。

    与 _move_upload_entry 一样用 os.link 建隔离名硬链接而不是 os.rename：目标已存在时
    抛 FileExistsError，一个字节都不动；follow_symlinks=False 让符号链接整体被链接
    （macOS 的 linkat 不跟随源符号链接），因此隔离的是链接自身。

    区别在于多出的那一步 utime：删原名之前先把隔离条目的 mtime 记成隔离时间，作为宽
    限期计时起点。按原名隔离时条目 mtime 可能已经很旧，直接沿用它会让隔离当轮就能删
    除，抢在长事务写入者提交之前。顺序若反过来（先删原名再记时间），就会留下"原名已
    消失、隔离名还是旧 mtime"的窗口：进程恰好在这两步之间崩溃，或另一轮对账恰好扫
    到这条隔离名时，隔离年龄会被算成早已超过宽限期，字节被提前删除，绕过"隔一整轮"
    的保护。现在的顺序下崩溃最多留下"原名 + 隔离名"两个指向同一 inode 的硬链接（字
    节不丢），而只要原名已经消失，隔离名必定带上了本轮时间戳；冗余硬链接由后续轮次
    按引用情况收敛。改写只作用于隔离名指向的 inode（符号链接只改链接自身）；若字节
    随后被恢复回原名，其 mtime 会比原始值新，只会让它更晚才可回收。
    """

    try:
        os.link(
            name,
            quarantine_name,
            src_dir_fd=uploads_fd,
            dst_dir_fd=uploads_fd,
            follow_symlinks=False,
        )
    except FileNotFoundError:
        return _MoveOutcome.MISSING
    except FileExistsError:
        return _MoveOutcome.TARGET_EXISTS
    try:
        os.utime(
            quarantine_name,
            (file_stat.st_atime, isolated_at.timestamp()),
            dir_fd=uploads_fd,
            follow_symlinks=False,
        )
    except FileNotFoundError:
        # 隔离名刚被别人清掉：此时再删原名就会回到"原名先消失"的旧顺序，一律不删。
        return _MoveOutcome.MISSING
    try:
        os.unlink(name, dir_fd=uploads_fd)
    except FileNotFoundError:
        pass
    return _MoveOutcome.MOVED
