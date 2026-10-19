"""本机 POSIX worker 生命周期凭据；不使用超时或 Celery inspect 推断死亡。

worker_init 在 fork 前持有 flock，执行子进程继承同一个打开文件描述符。
仅最后一个持有者退出后锁才释放；禁止主动 LOCK_UN、删除或复用实例文件。
目录必须为本机磁盘，不能放 NFS/共享卷。其他主机/历史无 owner 的租约不处理。
AI 审核另在执行进程中为每次 run 注册独立凭据；树 owner 仍用于受控停止识别。
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import fcntl
import logging
import os
from pathlib import Path
import stat
import uuid

from sqlalchemy import or_, select, update
from sqlalchemy.orm.attributes import set_committed_value

from app.models import ImportJob, ImportJobStatus
from app.utils.tracing import normalize_trace_id, trace_context


def restore_import_trace(db, entity) -> str:
    """Restore a persisted import's authority without borrowing a scanner/message trace.

    Legacy rows use their own UUID, never a reconciliation task's ambient context.
    The conditional Core update neither invokes mapper versioning nor onupdate, and
    deliberately leaves commit/rollback to the caller's original transaction.
    """
    existing = normalize_trace_id(entity.trace_id)
    if existing is not None:
        return existing
    table = entity.__table__
    fallback = entity.id.hex
    previous = entity.trace_id
    condition = table.c.trace_id.is_(None) if previous is None else table.c.trace_id == previous
    with db.no_autoflush:
        restored = db.execute(
            update(table)
            .where(table.c.id == entity.id, condition)
            .values(trace_id=fallback, updated_at=table.c.updated_at)
            .returning(table.c.trace_id)
        ).scalar_one_or_none()
        if restored is None:
            restored = db.scalar(select(table.c.trace_id).where(table.c.id == entity.id))
    authority = normalize_trace_id(restored) or fallback
    # Do not mark trace as an ORM business update (notably ImportBatch.version).
    set_committed_value(entity, "trace_id", authority)
    return authority

logger = logging.getLogger(__name__)
DIRECTORY = Path(__file__).resolve().parents[4] / '.runtime' / 'worker-leases'
_AI_EXECUTORS = 'ai-review-executors'
_owner: str | None = None
_lifetime_fd: int | None = None


def register_instance(directory: Path = DIRECTORY) -> tuple[str, int]:
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    owner = str(uuid.uuid4())
    path = directory / owner
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        os.write(fd, str(os.getpid()).encode('ascii'))
        os.fsync(fd)
    except BaseException:
        os.close(fd)
        raise
    return owner, fd


def register_ai_review_executor(directory: Path | None = None) -> tuple[str, int]:
    """在实际 run 内调用，不能在 worker_init 或导入时让 supervisor 持有。

    返回 fd 只在 run 退出时 close；不解锁、不删除。若 run 另 fork 出仍活的
    执行者，其继承的 fd 继续保护租约，直到最后一个持有者退出。
    """
    return register_instance((DIRECTORY if directory is None else directory) / _AI_EXECUTORS)


def dead_ai_review_executors(directory: Path | None = None) -> list[str]:
    return dead_instances((DIRECTORY if directory is None else directory) / _AI_EXECUTORS)


def initialize_worker(**kwargs) -> None:
    """Only called by worker_init, never by API or beat imports."""
    global _owner, _lifetime_fd
    if _lifetime_fd is None:
        _owner, _lifetime_fd = register_instance()


def attempt_owner() -> str | None:
    # Direct scripts/API do not pretend to be managed workers.
    return _owner


def _read_registered_pid(fd: int) -> str | None:
    # A UUID filename alone is not a credential. Never read special files (a
    # corrupt FIFO would otherwise block worker startup or controlled stop).
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        return None
    recorded_pid = os.read(fd, 32).decode('ascii')
    return recorded_pid if recorded_pid.isdecimal() else None


def dead_instances(directory: Path = DIRECTORY) -> list[str]:
    dead = []
    if not directory.is_dir():
        return dead
    for path in sorted(directory.iterdir()):
        try:
            if path.name == _AI_EXECUTORS:
                continue
            if str(uuid.UUID(path.name)) != path.name or path.is_symlink():
                continue
            fd = os.open(path, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK)
            try:
                # Empty/partial/non-regular registration is not proof of death.
                if _read_registered_pid(fd) is None:
                    continue
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    continue
                dead.append(path.name)
            finally:
                os.close(fd)
        except (OSError, ValueError, UnicodeError):
            logger.warning('Cannot verify worker lifetime file %s; preserving leases', path.name)
    return dead


def active_attempt_stage(job) -> str | None:
    """AI 审核在向量化前独立领租约；恢复时不能误释放后续 embedding。"""
    stage = job.current_stage.value if job.current_stage else None
    review = (job.stage_states or {}).get('ai_review')
    if stage == 'embedding' and isinstance(review, dict) and review.get('status') == 'running':
        return 'ai_review'
    return stage


def release_ai_review_attempt(job, owner: str | None, token: str, executor: str | None) -> bool:
    """行锁内按 run 全身份 CAS；不触碰候选、题目调用账本或其他阶段。

    新记录有 executor 键即必须匹配有效的本次身份；只有完全缺少此键的历史
    记录允许 tree owner 方式释放。调用方负责提供自释放或本机死亡证明。
    """
    if (job.status not in (ImportJobStatus.running, ImportJobStatus.queued)
            or job.cancel_requested or job.current_stage is None
            or job.current_stage.value != 'embedding'):
        return False
    states = deepcopy(job.stage_states or {})
    state = states.get('ai_review') or {}
    if (state.get('status') != 'running' or not token
            or state.get('attempt_owner') != owner or state.get('attempt_token') != token):
        return False
    if 'attempt_executor' in state:
        if not executor or state.get('attempt_executor') != executor:
            return False
    elif executor is not None or not owner:
        return False
    state.update(status='pending', attempt_token=str(uuid.uuid4()), attempt_owner=None,
                 attempt_expires_at=None, interrupted_at=datetime.now(timezone.utc).isoformat())
    if 'attempt_executor' in state:
        state['attempt_executor'] = None
    states['ai_review'] = state
    job.stage_states = states
    return True


def release_attempt(job, owner: str, token: str) -> bool:
    """Caller holds row lock; compare identity and token again before changing JSON."""
    if job.status not in (ImportJobStatus.running, ImportJobStatus.queued) or job.cancel_requested or job.current_stage is None:
        return False
    stage = active_attempt_stage(job)
    if stage == 'ai_review':
        # tree 凭据不得释放已拥有独立 executor 的新租约。
        return release_ai_review_attempt(job, owner, token, None)
    states = deepcopy(job.stage_states or {})
    state = states.get(stage) or {}
    if (state.get('status') != 'running' or not token or not owner
            or state.get('attempt_owner') != owner or state.get('attempt_token') != token):
        return False
    state.update(status='pending', attempt_token=str(uuid.uuid4()), attempt_owner=None,
                 attempt_expires_at=None, interrupted_at=datetime.now(timezone.utc).isoformat())
    states[stage] = state
    job.stage_states = states
    # Keep outputs, budgets, candidate/human state and review call ledger untouched.
    return True


def recover_dead_leases(db, *, directory: Path = DIRECTORY, owner: str | None = None, dispatcher=None) -> int:
    from app.tasks.parse_tasks import try_dispatch_import_job

    dead = set(dead_instances(directory))
    dead_executors = set(dead_ai_review_executors(directory))
    if owner is not None:
        dead.intersection_update({owner})
    if not dead and not dead_executors:
        return 0
    recovered = []
    # Only the isolated executor proves death for new AI runs. A dead supervisor
    # alone must not release a still-live (possibly orphaned) executor.
    owner_filters = [ImportJob.stage_states[stage]['attempt_owner'].astext.in_(dead)
                     for stage in ('preparing_pdf', 'mineru', 'splitting', 'embedding',
                                   'routing', 'locating_questions', 'extracting_questions', 'ai_review')]
    executor_filter = ImportJob.stage_states['ai_review']['attempt_executor'].astext.in_(dead_executors)
    if owner is not None:
        executor_filter &= ImportJob.stage_states['ai_review']['attempt_owner'].astext == owner
    jobs = db.scalars(select(ImportJob).where(
        ImportJob.status.in_((ImportJobStatus.running, ImportJobStatus.queued)),
        ImportJob.cancel_requested.is_(False),
        or_(*owner_filters, executor_filter),
    ).with_for_update(skip_locked=True).execution_options(populate_existing=True)).all()
    for job in jobs:
        trace_id = restore_import_trace(db, job)
        with trace_context(trace_id):
            stage = active_attempt_stage(job)
            state = (job.stage_states or {}).get(stage) or {}
            current_owner, token = state.get('attempt_owner'), state.get('attempt_token')
            if stage == 'ai_review' and 'attempt_executor' in state:
                executor = state.get('attempt_executor')
                if (isinstance(executor, str) and executor in dead_executors
                        and (owner is None or current_owner == owner)
                        and release_ai_review_attempt(job, current_owner, token, executor)):
                    recovered.append((job.id, trace_id))
            elif current_owner in dead and release_attempt(job, current_owner, token):
                recovered.append((job.id, trace_id))
    db.commit()
    for job_id, trace_id in recovered:
        with trace_context(trace_id):
            try_dispatch_import_job(job_id, dispatcher=dispatcher)
    return len(recovered)


def main() -> None:
    import argparse
    from app.database import SyncSessionLocal

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--identify-pid', type=int)
    parser.add_argument('--owner')
    parser.add_argument('--wait', type=float, default=15)
    args = parser.parse_args()
    if args.identify_pid is not None:
        dead = set(dead_instances())
        matches = []
        if DIRECTORY.is_dir():
            for path in DIRECTORY.iterdir():
                try:
                    if str(uuid.UUID(path.name)) != path.name or path.is_symlink():
                        continue
                    fd = os.open(path, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK)
                    try:
                        if _read_registered_pid(fd) == str(args.identify_pid) and path.name not in dead:
                            matches.append(path.name)
                    finally:
                        os.close(fd)
                except (OSError, ValueError):
                    continue
        if len(matches) > 1:
            parser.error('ambiguous worker identity; refusing targeted release')
        print(matches[0] if matches else '')
        return
    if not args.owner or str(uuid.UUID(args.owner)) != args.owner:
        parser.error('--owner UUID is required for targeted recovery')
    import time
    deadline = time.monotonic() + max(0, args.wait)
    while args.owner not in dead_instances():
        if time.monotonic() >= deadline:
            parser.exit(1, 'worker lifetime still held or unverifiable; leases preserved\n')
        time.sleep(0.2)
    with SyncSessionLocal() as db:
        print(f'recovered import leases: {recover_dead_leases(db, owner=args.owner)}')


if __name__ == '__main__':
    main()
