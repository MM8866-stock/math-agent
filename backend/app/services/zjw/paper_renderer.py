"""组卷网完整 HTML 页面到 PDF 的隔离渲染边界。"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
import errno
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import tempfile
import time
from typing import Protocol

import fitz

from app.services.zjw.script_runtime import zjw_script_path
from app.utils.file_descriptors import (
    FileDescriptorValidationError,
    validate_regular_fd,
    verified_fd_path,
)


DEFAULT_VIEWPORT = {
    "width": 960,
    "height": 1400,
    "device_scale_factor": 2,
    "font_family": "Microsoft YaHei, Noto Sans CJK SC, sans-serif",
    "background": "white",
}
DEFAULT_RENDER_TIMEOUT_SECONDS = 180.0
DEFAULT_TERMINATE_GRACE_SECONDS = 2.0


class ZjwPaperRenderError(RuntimeError):
    """完整页面无法生成有效 PDF。"""


class ProcessGroupCancelled(RuntimeError):
    """渲染进程组收到取消请求。"""


@dataclass(frozen=True)
class PaperRenderScriptReport:
    """渲染器脚本返回的非敏感摘要。"""

    page_count: int | None = None
    raw: dict = field(default_factory=dict)


@dataclass(frozen=True)
class RenderedPdf:
    """已验证渲染 PDF 的摘要。"""

    page_count: int
    size_bytes: int
    sha256: str


class PaperRenderRunner(Protocol):
    """生产 Playwright 与测试 fake 共用的同步 FD 边界。"""

    def render_pdf(
        self,
        *,
        html_fd: int,
        pdf_fd: int,
        viewport: dict,
        cancel_requested: Callable[[], bool] | None = None,
    ) -> PaperRenderScriptReport:
        """从继承 HTML fd 渲染，并写入继承 PDF fd。"""


@dataclass(frozen=True)
class ZjwPlaywrightPaperRunner:
    """调用显式 Node Playwright 脚本隔离渲染完整页面。"""

    script_path: Path = zjw_script_path("render-paper.mjs")
    cwd: Path = Path(".")
    env: Mapping[str, str] | None = None
    timeout_seconds: float = DEFAULT_RENDER_TIMEOUT_SECONDS
    terminate_grace_seconds: float = DEFAULT_TERMINATE_GRACE_SECONDS

    def render_pdf(
        self,
        *,
        html_fd: int,
        pdf_fd: int,
        viewport: dict,
        cancel_requested: Callable[[], bool] | None = None,
    ) -> PaperRenderScriptReport:
        """调用 Node/Playwright 脚本把 HTML 渲染为 PDF，取消或超时抛渲染错误。"""
        command = [
            "node",
            str(self.script_path),
            "--html-fd",
            str(html_fd),
            "--pdf-fd",
            str(pdf_fd),
            "--viewport-width",
            str(viewport["width"]),
            "--viewport-height",
            str(viewport["height"]),
            "--device-scale-factor",
            str(viewport["device_scale_factor"]),
        ]
        active_env = os.environ.copy()
        if self.env:
            active_env.update(self.env)
        try:
            completed = run_process_group(
                command,
                cwd=self.cwd,
                env=active_env,
                pass_fds=(html_fd, pdf_fd),
                timeout_seconds=self.timeout_seconds,
                terminate_grace_seconds=self.terminate_grace_seconds,
                cancel_requested=cancel_requested,
            )
            raw = json.loads(completed.stdout or "{}")
            return PaperRenderScriptReport(page_count=raw.get("page_count"), raw=raw)
        except (ProcessGroupCancelled, subprocess.TimeoutExpired) as exc:
            raise ZjwPaperRenderError("组卷网页面渲染已取消或超时") from exc
        except Exception as exc:
            raise ZjwPaperRenderError("组卷网页面渲染失败") from exc


def run_process_group(
    command: Sequence[str],
    *,
    cwd: Path | None = None,
    env: Mapping[str, str] | None = None,
    pass_fds: tuple[int, ...] = (),
    timeout_seconds: float,
    terminate_grace_seconds: float,
    cancel_requested: Callable[[], bool] | None = None,
) -> subprocess.CompletedProcess[str]:
    """启动独立进程组，并在超时/取消时清理整个子进程树。"""

    with (
        tempfile.TemporaryFile(mode="w+", encoding="utf-8") as stdout_file,
        tempfile.TemporaryFile(mode="w+", encoding="utf-8") as stderr_file,
    ):
        process = subprocess.Popen(
            list(command),
            cwd=cwd,
            env=None if env is None else dict(env),
            pass_fds=pass_fds,
            start_new_session=True,
            stdout=stdout_file,
            stderr=stderr_file,
            text=True,
        )
        deadline = time.monotonic() + timeout_seconds
        reaped = False
        try:
            while not _process_exited_without_reaping(process):
                if cancel_requested is not None and cancel_requested():
                    _terminate_process_group(process, terminate_grace_seconds)
                    reaped = True
                    raise ProcessGroupCancelled("render_cancelled")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    _terminate_process_group(process, terminate_grace_seconds)
                    reaped = True
                    raise subprocess.TimeoutExpired(command, timeout_seconds)
                time.sleep(min(0.02, remaining))

            # Keep the exited leader unreaped while descendants are signalled. Its
            # PID therefore cannot be reused as an unrelated process-group id.
            _terminate_process_group(process, terminate_grace_seconds)
            reaped = True
            stdout_file.seek(0)
            stderr_file.seek(0)
            stdout = stdout_file.read()
            stderr = stderr_file.read()
            completed = subprocess.CompletedProcess(
                args=list(command),
                returncode=process.returncode,
                stdout=stdout,
                stderr=stderr,
            )
            if completed.returncode != 0:
                raise subprocess.CalledProcessError(
                    completed.returncode,
                    completed.args,
                    output=completed.stdout,
                    stderr=completed.stderr,
                )
            return completed
        finally:
            if not reaped:
                _terminate_process_group(process, terminate_grace_seconds)


def _process_exited_without_reaping(process: subprocess.Popen[str]) -> bool:
    """Observe child exit while retaining its PID until group cleanup finishes."""

    try:
        result = os.waitid(
            os.P_PID,
            process.pid,
            os.WEXITED | os.WNOHANG | os.WNOWAIT,
        )
    except ChildProcessError:
        return process.returncode is not None
    return result is not None and result.si_pid == process.pid


def _process_group_descendants(
    process_group_id: int,
    leader_pid: int,
) -> set[int] | None:
    """Return live group members other than the unreaped leader."""

    try:
        completed = subprocess.run(
            ["ps", "-axo", "pid=,pgid="],
            check=False,
            capture_output=True,
            text=True,
        )
    except OSError:
        return _proc_process_group_descendants(process_group_id, leader_pid)
    if completed.returncode != 0:
        return _proc_process_group_descendants(process_group_id, leader_pid)
    descendants: set[int] = set()
    for line in completed.stdout.splitlines():
        try:
            process_id, group_id = (int(value) for value in line.split())
        except (TypeError, ValueError):
            continue
        if group_id == process_group_id and process_id != leader_pid:
            descendants.add(process_id)
    return descendants


def _proc_process_group_descendants(
    process_group_id: int,
    leader_pid: int,
    *,
    proc_root: Path = Path("/proc"),
) -> set[int] | None:
    """Read Linux procfs when the minimal runtime image has no ``ps`` binary."""

    try:
        entries = list(proc_root.iterdir())
    except OSError:
        return None
    descendants: set[int] = set()
    leader_observed = False
    for entry in entries:
        if not entry.name.isdigit():
            continue
        try:
            process_id = int(entry.name)
            raw_stat = (entry / "stat").read_text(encoding="utf-8")
            fields = raw_stat[raw_stat.rindex(")") + 2 :].split()
            state = fields[0]
            group_id = int(fields[2])
        except (IndexError, OSError, ValueError):
            continue
        if process_id == leader_pid and group_id == process_group_id:
            leader_observed = True
        elif group_id == process_group_id and state != "Z":
            descendants.add(process_id)
    return descendants if leader_observed else None


def _terminate_process_group(process: subprocess.Popen[str], grace_seconds: float) -> None:
    process_group_id = process.pid
    try:
        os.killpg(process_group_id, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        pass
    deadline = time.monotonic() + grace_seconds
    descendants = _process_group_descendants(process_group_id, process.pid)
    while time.monotonic() < deadline:
        leader_exited = _process_exited_without_reaping(process)
        descendants = _process_group_descendants(process_group_id, process.pid)
        if leader_exited and descendants == set():
            break
        time.sleep(0.02)
    if not _process_exited_without_reaping(process) or descendants is None or descendants:
        try:
            os.killpg(process_group_id, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    try:
        process.wait(timeout=max(1.0, grace_seconds))
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()
    except (ProcessLookupError, PermissionError, ChildProcessError):
        pass


def _process_group_exists(process_group_id: int) -> bool:
    try:
        os.killpg(process_group_id, 0)
    except OSError as exc:
        if exc.errno == errno.ESRCH:
            return False
        if exc.errno == errno.EPERM:
            return True
        raise
    return True


def render_html_to_pdf(
    *,
    html_fd: int,
    pdf_fd: int,
    runner: PaperRenderRunner,
    viewport: dict | None = None,
    cancel_requested: Callable[[], bool] | None = None,
) -> RenderedPdf:
    """通过同一组安全 fd 渲染并验证真实 PDF。"""

    _require_regular_fd(html_fd)
    _require_regular_fd(pdf_fd)
    active_viewport = dict(DEFAULT_VIEWPORT | (viewport or {}))
    try:
        report = runner.render_pdf(
            html_fd=html_fd,
            pdf_fd=pdf_fd,
            viewport=active_viewport,
            cancel_requested=cancel_requested,
        )
        with verified_fd_path(pdf_fd):
            page_count = validate_pdf_readable_fd(
                pdf_fd,
                reported_page_count=report.page_count,
            )
            file_stat = validate_regular_fd(pdf_fd)
            digest = _sha256_fd(pdf_fd)
        return RenderedPdf(
            page_count=page_count,
            size_bytes=file_stat.st_size,
            sha256=digest,
        )
    except ZjwPaperRenderError:
        raise
    except Exception as exc:
        raise ZjwPaperRenderError("组卷网页面渲染失败") from exc


def validate_pdf_readable_fd(
    file_fd: int,
    *,
    reported_page_count: int | None = None,
) -> int:
    """使用 PyMuPDF 验证同一已打开 PDF inode。"""

    file_stat = _require_regular_fd(file_fd)
    if file_stat.st_size == 0:
        raise ZjwPaperRenderError("渲染结果不是有效 PDF")
    try:
        with verified_fd_path(file_fd) as descriptor_path:
            with fitz.open(descriptor_path) as document:
                page_count = int(document.page_count)
                if (
                    not document.is_pdf
                    or document.is_repaired
                    or page_count < 1
                    or document.xref_length() < 2
                    or not document.pdf_trailer()
                ):
                    raise ZjwPaperRenderError("渲染结果不是有效 PDF")
    except ZjwPaperRenderError:
        raise
    except Exception as exc:
        raise ZjwPaperRenderError("渲染结果不是有效 PDF") from exc
    if reported_page_count is not None and reported_page_count != page_count:
        raise ZjwPaperRenderError("渲染页数校验失败")
    return page_count


def _require_regular_fd(file_fd: int) -> os.stat_result:
    try:
        return validate_regular_fd(file_fd)
    except FileDescriptorValidationError as exc:
        raise ZjwPaperRenderError("渲染文件句柄无效") from exc


def _sha256_fd(file_fd: int) -> str:
    digest = hashlib.sha256()
    offset = 0
    while chunk := os.pread(file_fd, 1024 * 1024, offset):
        digest.update(chunk)
        offset += len(chunk)
    return digest.hexdigest()
