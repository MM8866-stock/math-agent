"""单题 HTML 到 PNG。沿用试卷渲染的受控 fd 和进程组取消，并支持同卷复用浏览器进程。"""

from __future__ import annotations

import atexit
import base64
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
import json
import logging
import os
from pathlib import Path
import select
import signal
import subprocess
import tempfile
import threading
import time

from app.services.zjw.paper_renderer import ProcessGroupCancelled, run_process_group
from app.services.zjw.script_runtime import zjw_script_path
from app.utils.file_descriptors import validate_regular_fd, verified_fd_path

logger = logging.getLogger(__name__)
_PNG_HEADER = b"\x89PNG\r\n\x1a\n"
_QUESTION_TIMEOUT_SECONDS = 60.0
_MAX_BATCH_RESPONSE_BYTES = 24 * 1024 * 1024
_DEFAULT_RENDER_CONCURRENCY = 4
_MAX_RENDER_CONCURRENCY = 8
_DEFAULT_SESSION_IDLE_SECONDS = 120.0


class ZjwQuestionRenderError(RuntimeError):
    """题目渲染失败异常。"""
    pass


def _process_alive(pid: int) -> bool:
    if pid <= 1:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _signal_browser(pid: int, sig: int) -> None:
    try:
        if os.getpgid(pid) == pid:
            os.killpg(pid, sig)
        else:
            os.kill(pid, sig)
    except OSError:
        pass


def _kill_browser(pid: int) -> None:
    """Node 被硬杀或异常退出后，尽量清理其启动的 Chromium，避免 macOS 下孤儿残留。"""
    if not _process_alive(pid):
        return
    _signal_browser(pid, signal.SIGTERM)
    deadline = time.monotonic() + 1.0
    while time.monotonic() < deadline:
        if not _process_alive(pid):
            return
        time.sleep(0.05)
    _signal_browser(pid, signal.SIGKILL)


def _render_error_category(message: str | bytes | None) -> str:
    if isinstance(message, bytes):
        message = message.decode("utf-8", errors="replace")
    lowered = (message or "").lower()
    if "pixel" in lowered and "limit" in lowered:
        return "pixel_limit_exceeded"
    if "bounding box" in lowered and ("empty" in lowered or "zero" in lowered):
        return "empty_bounding_box"
    if "timeout" in lowered or "timed out" in lowered:
        return "timeout"
    if "cancel" in lowered:
        return "cancelled"
    return "render_failed"


def _kill_process_group(proc: subprocess.Popen, *, grace_seconds: float = 2.0) -> None:
    if proc.poll() is not None:
        return
    # macOS 对仅剩僵尸进程的进程组返回 EPERM；继续 wait 回收子进程。
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        pass
    try:
        proc.wait(timeout=grace_seconds)
        return
    except subprocess.TimeoutExpired:
        pass
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    try:
        proc.wait(timeout=grace_seconds)
    except subprocess.TimeoutExpired:
        pass


class QuestionRenderSession:
    """在单份试卷任务内复用一个无头 Chromium 进程，逐题隔离页面并保留进程组清理与取消检测。"""

    def __init__(self, *, timeout_seconds: float = _QUESTION_TIMEOUT_SECONDS) -> None:
        self._timeout_seconds = float(timeout_seconds)
        self._proc: subprocess.Popen[bytes] | None = None
        self._browser_pid: int | None = None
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
        self._browser_pid = None
        self._proc = subprocess.Popen(
            ["node", str(script), "--batch-stdio"],
            cwd=Path("."),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        return self._proc

    def close(self) -> None:
        proc = self._proc
        browser_pid = self._browser_pid
        self._proc = None
        self._browser_pid = None
        self._stdout_buf.clear()
        if proc is None:
            if browser_pid is not None:
                _kill_browser(browser_pid)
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
        if browser_pid is not None:
            # 即使 Node 正常退出，也确认其启动的 Chromium 没有变成孤儿进程。
            _kill_browser(browser_pid)
        if proc.stdout is not None and not proc.stdout.closed:
            try:
                proc.stdout.close()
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

    def _write_request(
        self,
        proc: subprocess.Popen[bytes],
        payload: bytes,
        *,
        deadline: float,
        cancel_requested: Callable[[], bool] | None,
    ) -> None:
        assert proc.stdin is not None
        fd = proc.stdin.fileno()
        os.set_blocking(fd, False)
        view = memoryview(payload)
        sent = 0
        try:
            while sent < len(view):
                if cancel_requested is not None and cancel_requested():
                    self.close()
                    raise ZjwQuestionRenderError("题目渲染已取消")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    self.close()
                    raise ZjwQuestionRenderError("题目渲染超时")
                _, writable, _ = select.select([], [fd], [], min(0.1, remaining))
                if not writable:
                    if proc.poll() is not None:
                        self.close()
                        raise ZjwQuestionRenderError("题目渲染失败")
                    continue
                try:
                    written = os.write(fd, view[sent:sent + 65536])
                except BlockingIOError:
                    continue
                except OSError as exc:
                    self.close()
                    raise ZjwQuestionRenderError("题目渲染失败") from exc
                if written <= 0:
                    self.close()
                    raise ZjwQuestionRenderError("题目渲染失败")
                sent += written
        finally:
            try:
                os.set_blocking(fd, True)
            except OSError:
                pass

    def _exchange(
        self,
        request: dict,
        *,
        cancel_requested: Callable[[], bool] | None,
    ) -> dict:
        if cancel_requested is not None and cancel_requested():
            self.close()
            raise ZjwQuestionRenderError("题目渲染已取消")
        proc = self._ensure_started()
        assert proc.stdin is not None
        self._next_id += 1
        req_id = self._next_id
        payload = (json.dumps({"id": req_id, **request}, ensure_ascii=False, separators=(",", ":")) + "\n").encode()
        deadline = time.monotonic() + self._timeout_seconds
        self._write_request(proc, payload, deadline=deadline, cancel_requested=cancel_requested)
        line = self._read_response_line(
            proc,
            deadline=deadline,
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
        browser_pid = result.get("browser_pid")
        if isinstance(browser_pid, int) and browser_pid > 1:
            self._browser_pid = browser_pid
        return result

    def render(self, html: str, *, cancel_requested: Callable[[], bool] | None = None) -> bytes:
        """在复用的浏览器实例中渲染单题 HTML 为 PNG。"""
        if not isinstance(html, str) or not html.strip():
            raise ZjwQuestionRenderError("题目 HTML 为空")
        result = self._exchange({"html": html}, cancel_requested=cancel_requested)
        if not result.get("ok"):
            category = _render_error_category(str(result.get("error") or ""))
            logger.warning("ZJW batch question render failed: category=%s", category)
            if category in {"timeout", "cancelled"}:
                self.close()
            if category == "pixel_limit_exceeded":
                raise ZjwQuestionRenderError("题目渲染失败：超出像素上限")
            raise ZjwQuestionRenderError("题目渲染失败")
        try:
            content = base64.b64decode(result["png_b64"], validate=True)
        except Exception as exc:
            self.close()
            raise ZjwQuestionRenderError("题目渲染结果不是 PNG") from exc
        if not content.startswith(_PNG_HEADER):
            self.close()
            raise ZjwQuestionRenderError("题目渲染结果不是 PNG")
        return content

    @staticmethod
    def _render_concurrency(value: int | None) -> int:
        if value is None:
            raw = os.getenv("ZJW_RENDER_CONCURRENCY", "")
            try:
                value = int(raw.strip()) if raw.strip() else _DEFAULT_RENDER_CONCURRENCY
            except ValueError:
                value = _DEFAULT_RENDER_CONCURRENCY
        return max(1, min(int(value), _MAX_RENDER_CONCURRENCY))

    def render_batch(
        self,
        items: Sequence[tuple[str, str]],
        *,
        concurrency: int | None = None,
        cancel_requested: Callable[[], bool] | None = None,
    ) -> dict[str, bytes]:
        """在默认 Context 的固定 Page 池中并发渲染一批题目。"""
        normalized = list(items)
        if not normalized:
            return {}
        keys = [key for key, _ in normalized]
        if any(not isinstance(key, str) or not key for key in keys) or len(set(keys)) != len(keys):
            raise ZjwQuestionRenderError("题目批量渲染键无效")
        if any(not isinstance(html, str) or not html.strip() for _, html in normalized):
            raise ZjwQuestionRenderError("题目 HTML 为空")
        with tempfile.TemporaryDirectory(prefix="zjw-render-") as output_dir:
            result = self._exchange(
                {
                    "batch": [{"key": key, "html": html} for key, html in normalized],
                    "concurrency": self._render_concurrency(concurrency),
                    "output_dir": output_dir,
                },
                cancel_requested=cancel_requested,
            )
            raw_results = result.get("results")
            if not result.get("ok") or not isinstance(raw_results, list) or len(raw_results) != len(normalized):
                self.close()
                raise ZjwQuestionRenderError("题目批量渲染协议异常")
            rendered: dict[str, bytes] = {}
            for index, ((key, _), item) in enumerate(zip(normalized, raw_results, strict=True)):
                if not isinstance(item, dict) or item.get("key") != key or not isinstance(item.get("ok"), bool):
                    self.close()
                    raise ZjwQuestionRenderError("题目批量渲染协议异常")
                if not item["ok"]:
                    category = _render_error_category(str(item.get("error") or ""))
                    if category in {"timeout", "cancelled"}:
                        self.close()
                    if category == "pixel_limit_exceeded":
                        raise ZjwQuestionRenderError("题目渲染失败：超出像素上限")
                    raise ZjwQuestionRenderError("题目渲染失败")
                expected = Path(output_dir) / f"{index}.png"
                if item.get("png_file") != str(expected):
                    self.close()
                    raise ZjwQuestionRenderError("题目批量渲染协议异常")
                try:
                    if expected.stat().st_size > _MAX_BATCH_RESPONSE_BYTES:
                        raise OSError("oversized render")
                    content = expected.read_bytes()
                except OSError as exc:
                    self.close()
                    raise ZjwQuestionRenderError("题目渲染结果读取失败") from exc
                if not content.startswith(_PNG_HEADER):
                    self.close()
                    raise ZjwQuestionRenderError("题目渲染结果不是 PNG")
                rendered[key] = content
            return rendered


_render_pool_lock = threading.Lock()
_render_pool_session: QuestionRenderSession | None = None
_render_pool_last_used = 0.0


def _render_session_idle_seconds() -> float:
    raw = os.getenv("ZJW_RENDER_SESSION_IDLE_SECONDS", "")
    try:
        value = float(raw.strip()) if raw.strip() else _DEFAULT_SESSION_IDLE_SECONDS
    except ValueError:
        value = _DEFAULT_SESSION_IDLE_SECONDS
    return max(0.0, value)


def _close_pooled_render_session(*_args, **_kwargs) -> None:
    global _render_pool_session, _render_pool_last_used
    with _render_pool_lock:
        session = _render_pool_session
        _render_pool_session = None
        _render_pool_last_used = 0.0
        if session is not None:
            session.close()


@contextmanager
def acquire_render_session() -> Iterator[QuestionRenderSession]:
    """独占借用 Worker 级常驻渲染会话；异常会话绝不归还池中。"""
    global _render_pool_session, _render_pool_last_used
    _render_pool_lock.acquire()
    try:
        now = time.monotonic()
        session = _render_pool_session
        expired = session is not None and now - _render_pool_last_used >= _render_session_idle_seconds()
        dead = session is not None and session._proc is not None and session._proc.poll() is not None
        if expired or dead:
            assert session is not None
            session.close()
            session = None
            _render_pool_session = None
        if session is None:
            session = QuestionRenderSession()
            _render_pool_session = session
        try:
            yield session
        except BaseException:
            session.close()
            if _render_pool_session is session:
                _render_pool_session = None
                _render_pool_last_used = 0.0
            raise
        else:
            _render_pool_last_used = time.monotonic()
    finally:
        _render_pool_lock.release()


atexit.register(_close_pooled_render_session)
try:
    from celery.signals import worker_process_shutdown

    worker_process_shutdown.connect(_close_pooled_render_session, weak=False)
except ImportError:  # pragma: no cover - Celery worker runtime always provides this dependency.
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
    except ProcessGroupCancelled as exc:
        logger.warning("ZJW question render cancelled: category=cancelled")
        raise ZjwQuestionRenderError("题目渲染已取消") from exc
    except subprocess.TimeoutExpired as exc:
        logger.warning("ZJW question render timed out: category=timeout")
        raise ZjwQuestionRenderError("题目渲染超时") from exc
    except subprocess.CalledProcessError as exc:
        category = _render_error_category(exc.stderr)
        logger.warning(
            "ZJW question render script failed: returncode=%s category=%s",
            exc.returncode,
            category,
        )
        if category == "pixel_limit_exceeded":
            raise ZjwQuestionRenderError("题目渲染失败：超出像素上限") from exc
        raise ZjwQuestionRenderError("题目渲染失败") from exc
    except Exception as exc:
        logger.warning("ZJW question render failed: category=render_failed")
        raise ZjwQuestionRenderError("题目渲染失败") from exc
