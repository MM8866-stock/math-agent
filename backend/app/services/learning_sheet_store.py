"""学生端照片的磁盘存储。路径只由 UUID 与页序拼接，不使用任何客户端提供的文件名。

目录结构：<STORAGE_ROOT>/learning_sheets/<学生编号>/<记录编号>/<页序>.jpg。照片永久保存，
只在记录或学生档案删除后移除；删除失败或级联删除留下的孤儿目录由对账任务清理。
"""

import logging
import os
from pathlib import Path
import shutil
import time
from uuid import UUID

from app.config import settings

logger = logging.getLogger(__name__)
# 孤儿目录至少存在这么久才清理，避免与刚创建、尚未提交的草稿竞争。
_ORPHAN_GRACE_SECONDS = 3600


def root() -> Path:
    return settings.STORAGE_ROOT.resolve() / "learning_sheets"


def run_dir(student_id: UUID, run_id: UUID) -> Path:
    return root() / str(student_id) / str(run_id)


def page_path(student_id: UUID, run_id: UUID, page: int) -> Path:
    return run_dir(student_id, run_id) / f"{page}.jpg"


def write_page(student_id: UUID, run_id: UUID, page: int, data: bytes) -> None:
    """先写临时文件再原子替换，重复上传同一页以最后一次为准。"""
    target = page_path(student_id, run_id, page)
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = target.with_suffix(".part")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, target)


def read_page(student_id: UUID, run_id: UUID, page: int) -> bytes:
    """缺页时抛 FileNotFoundError，由调用方转换为业务错误。"""
    return page_path(student_id, run_id, page).read_bytes()


def missing_pages(student_id: UUID, run_id: UUID, page_count: int) -> list[int]:
    return [page for page in range(1, page_count + 1) if not page_path(student_id, run_id, page).is_file()]


def remove_run(student_id: UUID, run_id: UUID) -> None:
    shutil.rmtree(run_dir(student_id, run_id), ignore_errors=True)


def remove_student(student_id: UUID) -> None:
    shutil.rmtree(root() / str(student_id), ignore_errors=True)


def stored_runs() -> list[tuple[UUID, UUID, Path]]:
    """列出超过宽限期的记录目录，名称不是 UUID 的条目忽略并告警。"""
    base = root()
    if not base.is_dir():
        return []
    cutoff = time.time() - _ORPHAN_GRACE_SECONDS
    found = []
    for student in base.iterdir():
        for run in student.iterdir() if student.is_dir() else ():
            try:
                ids = UUID(student.name), UUID(run.name)
            except ValueError:
                logger.warning("Unexpected entry in learning sheet store: %s", run)
                continue
            if run.stat().st_mtime < cutoff:
                found.append((*ids, run))
    return found
