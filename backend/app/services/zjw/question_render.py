"""单题 HTML 到 PNG。沿用试卷渲染的受控 fd 和进程组取消。"""

from __future__ import annotations

from collections.abc import Callable
import json
import logging
import os
from pathlib import Path
import subprocess
import tempfile

from app.services.zjw.paper_renderer import (
    ProcessGroupCancelled,
    ZjwPaperRenderError,
    run_process_group,
)
from app.services.zjw.script_runtime import zjw_script_path
from app.utils.file_descriptors import validate_regular_fd, verified_fd_path

logger = logging.getLogger(__name__)


class ZjwQuestionRenderError(RuntimeError):
    """题目渲染失败异常。"""
    pass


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
