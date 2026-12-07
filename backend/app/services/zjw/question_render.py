"""单题 HTML 到 PNG。沿用试卷渲染的受控 fd 和进程组取消，并支持同卷复用浏览器进程。"""

from __future__ import annotations

import base64
from collections.abc import Callable
import json
import logging
import os
from pathlib import Path
import select
import signal
import subprocess
import tempfile
import time

from app.services.zjw.paper_renderer import (
    ProcessGroupCancelled,
    ZjwPaperRenderError,
    run_process_group,
)
from app.services.zjw.script_runtime import zjw_script_path
from app.utils.file_descriptors import validate_regular_fd, verified_fd_path

logger = logging.getLogger(__name__)
_PNG_HEADER = b"\x89PNG\r\n\x1a\n"
_QUESTION_TIMEOUT_SECONDS = 60.0
_MAX_BATCH_RESPONSE_BYTES = 24 * 1024 * 1024


class ZjwQuestionRenderError(RuntimeError):
    """题目渲染失败异常。"""
    pass


def _kill_process_group(proc: subprocess.Popen, *, grace_seconds: float = 2.0) -> None:
    if proc.poll() is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        proc.wait(timeout=grace_seconds)
        return
    except subprocess.TimeoutExpired:
        pass
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        return
    try:
        proc.wait(timeout=grace_seconds)
    except subprocess.TimeoutExpired:
        pass


class QuestionRenderSession:
    """在单份试卷任务内复用一个无头 Chromium 进程，逐题隔离页面并保留进程组清理与取消检测。"""

    def __init__(self, *, timeout_seconds: float = _QUESTION_TIMEOUT_SECONDS) -> None:
        self._timeout_seconds = float(timeout_seconds)
        self._proc: subprocess.Popen[bytes] | None = None
        self._next_id = 0
        self._stdout_buf = bytearray()

    def __enter__(self) -> QuestionRenderSession:
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def _ensure_started(self) -> subprocess.Popen[bytes]:
        if self._proc is not None and self._proc.poll() is None:
            return self._proc
        self.close()
        script = zjw_script_path("render-question.mjs")
        self._stdout_buf.clear()
        self._proc = subprocess.Popen(
            ["node", str(script), "--batch-stdio"],
            cwd=Path("."),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
        return self._proc

    def close(self) -> None:
        proc = self._proc
        self._proc = None
        self._stdout_buf.clear()
        if proc is None:
            return
        try:
            if proc.stdin is not None and not proc.stdin.closed:
                proc.stdin.close()
        except OSError:
            pass
        try:
            proc.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            _kill_process_group(proc)
        for pipe in (proc.stdout, proc.stderr):
            if pipe is not None and not pipe.closed:
                try:
                    pipe.close()
                except OSError:
                    pass

    def _read_response_line(
        self,
        proc: subprocess.Popen[bytes],
        *,
        deadline: float,
        cancel_requested: Callable[[], bool] | None,
    ) -> bytes:
        assert proc.stdout is not None
        fd = proc.stdout.fileno()
        while True:
            nl = self._stdout_buf.find(b"\n")
            if nl != -1:
                line = bytes(self._stdout_buf[:nl])
                del self._stdout_buf[: nl + 1]
                return line
            if cancel_requested is not None and cancel_requested():
                self.close()
                raise ZjwQuestionRenderError("题目渲染已取消")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                self.close()
                raise ZjwQuestionRenderError("题目渲染超时")
            ready, _, _ = select.select([fd], [], [], min(0.1, remaining))
            if not ready:
                if proc.poll() is not None:
                    break
                continue
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            self._stdout_buf.extend(chunk)
            if len(self._stdout_buf) > _MAX_BATCH_RESPONSE_BYTES:
                self.close()
                raise ZjwQuestionRenderError("题目渲染输出超过限制")
        self.close()
        raise ZjwQuestionRenderError("题目渲染失败")

    def render(self, html: str, *, cancel_requested: Callable[[], bool] | None = None) -> bytes:
        """在复用的浏览器实例中渲染单题 HTML 为 PNG。"""
        if not isinstance(html, str) or not html.strip():
            raise ZjwQuestionRenderError("题目 HTML 为空")
        if cancel_requested is not None and cancel_requested():
            raise ZjwQuestionRenderError("题目渲染已取消")
        proc = self._ensure_started()
        assert proc.stdin is not None
        self._next_id += 1
        req_id = self._next_id
        payload = (
            json.dumps(
                {"id": req_id, "html_b64": base64.b64encode(html.encode("utf-8")).decode("ascii")},
                separators=(",", ":"),
            )
            + "\n"
        ).encode("utf-8")
        try:
            proc.stdin.write(payload)
            proc.stdin.flush()
        except OSError as exc:
            self.close()
            raise ZjwQuestionRenderError("题目渲染失败") from exc

        line = self._read_response_line(
            proc,
            deadline=time.monotonic() + self._timeout_seconds,
            cancel_requested=cancel_requested,
        )
        try:
            result = json.loads(line.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            self.close()
            raise ZjwQuestionRenderError("题目渲染失败") from exc
        if not isinstance(result, dict) or result.get("id") != req_id:
            self.close()
            raise ZjwQuestionRenderError("题目渲染失败")
        if not result.get("ok"):
            err = str(result.get("error") or "")
            if "exceeds pixel limit" in err:
                raise ZjwQuestionRenderError("题目渲染失败：超出像素上限")
            logger.warning("ZJW batch question render failed: %s", err[:240])
            raise ZjwQuestionRenderError("题目渲染失败")
        try:
            content = base64.b64decode(result["png_b64"], validate=True)
        except Exception as exc:
            raise ZjwQuestionRenderError("题目渲染结果不是 PNG") from exc
        if not content.startswith(_PNG_HEADER):
            raise ZjwQuestionRenderError("题目渲染结果不是 PNG")
        return content


def _safe_stderr_summary(stderr: str | None) -> str:
    if not stderr:
        return ""
    lines = [line.strip() for line in stderr.splitlines() if line.strip()]
    for line in lines:
        if line.startswith("Error:"):
            return line[:240]
    return (lines[0] if lines else "")[:240]


def render_question_png(html: str, *, cancel_requested: Callable[[], bool] | None = None) -> bytes:
    """把题目 HTML 渲染为 PNG 字节，空 HTML 或结果非 PNG 时抛错。"""
    if not isinstance(html, str) or not html.strip():
        raise ZjwQuestionRenderError("题目 HTML 为空")
    with tempfile.TemporaryFile() as html_file, tempfile.TemporaryFile() as png_file:
        html_file.write(html.encode("utf-8"))
        html_file.flush()
        os.lseek(html_file.fileno(), 0, os.SEEK_SET)
        _render_fds(html_file.fileno(), png_file.fileno(), cancel_requested=cancel_requested)
        os.lseek(png_file.fileno(), 0, os.SEEK_SET)
        content = png_file.read()
    if not content.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ZjwQuestionRenderError("题目渲染结果不是 PNG")
    return content


def _render_fds(html_fd: int, png_fd: int, *, cancel_requested: Callable[[], bool] | None) -> None:
    try:
        validate_regular_fd(html_fd)
        validate_regular_fd(png_fd)
    except Exception as exc:
        raise ZjwQuestionRenderError("渲染文件句柄无效") from exc
    script = zjw_script_path("render-question.mjs")
    command = ["node", str(script), "--html-fd", str(html_fd), "--png-fd", str(png_fd)]
    try:
        completed = run_process_group(
            command,
            cwd=Path("."),
            pass_fds=(html_fd, png_fd),
            timeout_seconds=60.0,
            terminate_grace_seconds=2.0,
            cancel_requested=cancel_requested,
        )
        json.loads(completed.stdout or "{}")
        with verified_fd_path(png_fd):
            validate_regular_fd(png_fd)
    except ZjwQuestionRenderError:
        raise
    except ProcessGroupCancelled as exc:
        logger.warning("ZJW question render cancelled")
        raise ZjwQuestionRenderError("题目渲染已取消") from exc
    except subprocess.TimeoutExpired as exc:
        logger.warning("ZJW question render timed out after %ss", exc.timeout)
        raise ZjwQuestionRenderError("题目渲染超时") from exc
    except subprocess.CalledProcessError as exc:
        summary = _safe_stderr_summary(exc.stderr)
        logger.warning(
            "ZJW question render script failed (returncode=%s): %s",
            exc.returncode,
            summary or "<empty>",
        )
        if "exceeds pixel limit" in (exc.stderr or ""):
            raise ZjwQuestionRenderError("题目渲染失败：超出像素上限") from exc
        raise ZjwQuestionRenderError("题目渲染失败") from exc
    except (ZjwPaperRenderError, Exception) as exc:
        logger.warning("ZJW question render failed: %s", type(exc).__name__, exc_info=True)
        raise ZjwQuestionRenderError("题目渲染失败") from exc
