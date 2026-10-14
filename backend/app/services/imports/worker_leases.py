"""本机 POSIX worker 生命周期凭据；不使用超时或 Celery inspect 推断死亡。

worker_init 在 fork 前持有 flock，执行子进程继承同一个打开文件描述符。
仅最后一个持有者退出后锁才释放；禁止主动 LOCK_UN、删除或复用实例文件。
目录必须为本机磁盘，不能放 NFS/共享卷。其他主机/历史无 owner 的租约不处理。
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

from sqlalchemy import or_, select

from app.models import ImportJob, ImportJobStatus

logger = logging.getLogger(__name__)
DIRECTORY = Path(__file__).resolve().parents[4] / '.runtime' / 'worker-leases'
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


def release_attempt(job, owner: str, token: str) -> bool:
    """Caller holds row lock; compare identity and token again before changing JSON."""
    if job.status not in (ImportJobStatus.running, ImportJobStatus.queued) or job.cancel_requested or job.current_stage is None:
        return False
    stage = active_attempt_stage(job)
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
    if owner is not None:
        dead.intersection_update({owner})
    if not dead:
        return 0
    recovered = []
    # No global clearing: only current running leases with a locally proven dead owner.
    jobs = db.scalars(select(ImportJob).where(
        ImportJob.status.in_((ImportJobStatus.running, ImportJobStatus.queued)),
        ImportJob.cancel_requested.is_(False),
        or_(*(ImportJob.stage_states[stage]['attempt_owner'].astext.in_(dead)
              for stage in ('preparing_pdf', 'mineru', 'splitting', 'embedding',
                            'routing', 'locating_questions', 'extracting_questions', 'ai_review'))),
    ).with_for_update(skip_locked=True).execution_options(populate_existing=True)).all()
    for job in jobs:
        stage = active_attempt_stage(job)
        state = (job.stage_states or {}).get(stage) or {}
        owner, token = state.get('attempt_owner'), state.get('attempt_token')
        if owner in dead and release_attempt(job, owner, token):
            recovered.append(job.id)
    db.commit()
    for job_id in recovered:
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
