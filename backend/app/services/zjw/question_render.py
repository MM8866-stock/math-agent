"""单题 HTML 到 PNG。沿用试卷渲染的受控 fd 和进程组取消。"""

from __future__ import annotations

from collections.abc import Callable
import json
import os
from pathlib import Path
import tempfile

from app.services.zjw.paper_renderer import (
    ZjwPaperRenderError,
    run_process_group,
)
from app.services.zjw.script_runtime import zjw_script_path
from app.utils.file_descriptors import validate_regular_fd, verified_fd_path


class ZjwQuestionRenderError(RuntimeError):
    """题目渲染失败异常。"""
    pass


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
    except (ZjwPaperRenderError, Exception) as exc:
        raise ZjwQuestionRenderError("题目渲染失败") from exc
