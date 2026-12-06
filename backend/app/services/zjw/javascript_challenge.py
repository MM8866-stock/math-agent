"""Offline Playwright boundary for resolving ZJW JavaScript challenge cookies."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
import json
import logging
import os
from pathlib import Path
import re
import shutil
import tempfile
import threading
from typing import Protocol

from app.services.zjw.paper_renderer import run_process_group
from app.services.zjw.script_runtime import zjw_script_path

logger = logging.getLogger(__name__)

DEFAULT_CHROMIUM_TIMEOUT_SECONDS = 8.0
DEFAULT_TERMINATE_GRACE_SECONDS = 0.5
MAX_RUNNER_OUTPUT_BYTES = 4096
MAX_COOKIE_HEADER_BYTES = 2048
MAX_COOKIE_COUNT = 32

_COOKIE_NAME_RE = re.compile(r"[!#$%&'*+\-.^_`|~0-9A-Za-z]+\Z")
_COOKIE_VALUE_RE = re.compile(r"[\x21\x23-\x2b\x2d-\x3a\x3c-\x5b\x5d-\x7e]*\Z")
_ALLOWED_ENV_KEYS = (
    "HOME",
    "LANG",
    "LANGUAGE",
    "LC_ALL",
    "LC_CTYPE",
    "PATH",
    "PLAYWRIGHT_BROWSERS_PATH",
    "TEMP",
    "TMP",
    "TMPDIR",
    "XDG_CACHE_HOME",
)


@dataclass(frozen=True)
class ChallengeCookie:
    """One in-memory cookie emitted by the isolated challenge context."""

    name: str
    value: str


@dataclass(frozen=True)
class JavaScriptChallengeResult:
    """Validated structural result from the fixed offline Node runner."""

    cookies: tuple[ChallengeCookie, ...]


class JavaScriptChallengeRunner(Protocol):
    """Synchronous runner contract used behind an asyncio thread boundary."""

    def resolve(
        self,
        *,
        url: str,
        html: str,
        user_agent: str,
        cancel_requested: Callable[[], bool] | None = None,
    ) -> JavaScriptChallengeResult | None:
        """Return challenge cookies, or ``None`` without exposing runner errors."""


@dataclass(frozen=True)
class ZjwOfflineJavaScriptChallengeRunner:
    """Run the fixed Playwright script with inherited in-memory descriptors."""

    timeout_seconds: float = DEFAULT_CHROMIUM_TIMEOUT_SECONDS
    terminate_grace_seconds: float = DEFAULT_TERMINATE_GRACE_SECONDS

    def resolve(
        self,
        *,
        url: str,
        html: str,
        user_agent: str,
        cancel_requested: Callable[[], bool] | None = None,
    ) -> JavaScriptChallengeResult | None:
        """离线执行 JS 挑战解析，出现任何异常时返回 None。"""
        try:
            return self._resolve(
                url=url,
                html=html,
                user_agent=user_agent,
                cancel_requested=cancel_requested,
            )
        except Exception:
            return None

    def _resolve(
        self,
        *,
        url: str,
        html: str,
        user_agent: str,
        cancel_requested: Callable[[], bool] | None,
    ) -> JavaScriptChallengeResult | None:
        if cancel_requested is not None and cancel_requested():
            return None

        node_executable = shutil.which("node")
        script_path = zjw_script_path("resolve-challenge.mjs")
        if node_executable is None or not script_path.is_file():
            return None
        node_path = Path(node_executable).resolve(strict=True)
        payload = json.dumps(
            {"url": url, "html": html, "userAgent": user_agent},
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")

        output_read_fd, output_write_fd = os.pipe()
        try:
            with tempfile.TemporaryFile(mode="w+b") as input_file:
                input_file.write(payload)
                input_file.flush()
                input_file.seek(0)
                command = [
                    str(node_path),
                    str(script_path),
                    "--input-fd",
                    str(input_file.fileno()),
                    "--output-fd",
                    str(output_write_fd),
                ]
                run_process_group(
                    command,
                    cwd=script_path.parent,
                    env=_runner_environment(),
                    pass_fds=(input_file.fileno(), output_write_fd),
                    timeout_seconds=self.timeout_seconds,
                    terminate_grace_seconds=self.terminate_grace_seconds,
                    cancel_requested=cancel_requested,
                )
            os.close(output_write_fd)
            output_write_fd = -1
            raw_output = _read_pipe_bounded(output_read_fd)
        finally:
            if output_write_fd >= 0:
                os.close(output_write_fd)
            os.close(output_read_fd)

        return _parse_runner_output(raw_output)


async def resolve_javascript_challenge(
    runner: JavaScriptChallengeRunner,
    *,
    url: str,
    html: str,
    user_agent: str,
) -> JavaScriptChallengeResult | None:
    """Run the blocking process boundary while making cancellation wait for cleanup."""

    cancellation = threading.Event()
    worker = asyncio.create_task(
        asyncio.to_thread(
            runner.resolve,
            url=url,
            html=html,
            user_agent=user_agent,
            cancel_requested=cancellation.is_set,
        )
    )
    try:
        # 在本函数等待线程清理并读取异常，避免事件循环记录异常正文。
        await asyncio.wait({worker})
        return worker.result()
    except asyncio.CancelledError:
        cancellation.set()
        while not worker.done():
            try:
                await asyncio.wait({worker})
            except asyncio.CancelledError:
                continue
        if worker.done() and not worker.cancelled():
            failure = worker.exception()
            if failure is not None:
                logger.debug("JavaScript challenge worker failed during cancellation: %s", type(failure).__name__)
        raise
    except Exception:
        return None


def build_cookie_header(result: JavaScriptChallengeResult | None) -> str | None:
    """Build a small RFC 6265 Cookie header from an untrusted runner result."""

    if not isinstance(result, JavaScriptChallengeResult):
        return None
    cookies = result.cookies
    if not cookies or len(cookies) > MAX_COOKIE_COUNT:
        return None

    names: set[str] = set()
    parts: list[str] = []
    for cookie in cookies:
        if not isinstance(cookie, ChallengeCookie):
            return None
        name = cookie.name
        value = cookie.value
        if (
            not isinstance(name, str)
            or not isinstance(value, str)
            or len(name) > MAX_COOKIE_HEADER_BYTES
            or len(value) > MAX_COOKIE_HEADER_BYTES
            or _COOKIE_NAME_RE.fullmatch(name) is None
            or _COOKIE_VALUE_RE.fullmatch(value) is None
            or name in names
        ):
            return None
        names.add(name)
        parts.append(f"{name}={value}")

    header = "; ".join(parts)
    try:
        encoded = header.encode("ascii")
    except UnicodeEncodeError:
        return None
    if not encoded or len(encoded) > MAX_COOKIE_HEADER_BYTES:
        return None
    return header


def _runner_environment() -> dict[str, str]:
    return {
        key: value
        for key in _ALLOWED_ENV_KEYS
        if (value := os.environ.get(key)) is not None
    }


def _read_pipe_bounded(file_descriptor: int) -> bytes:
    os.set_blocking(file_descriptor, False)
    chunks: list[bytes] = []
    remaining = MAX_RUNNER_OUTPUT_BYTES + 1
    while remaining > 0:
        try:
            chunk = os.read(file_descriptor, remaining)
        except BlockingIOError:
            break
        if not chunk:
            break
        chunks.append(chunk)
        remaining -= len(chunk)
    output = b"".join(chunks)
    return output if len(output) <= MAX_RUNNER_OUTPUT_BYTES else b""


def _parse_runner_output(raw_output: bytes) -> JavaScriptChallengeResult | None:
    if not raw_output:
        return None
    try:
        payload = json.loads(raw_output.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict) or payload.get("ok") is not True:
        return None
    raw_cookies = payload.get("cookies")
    if not isinstance(raw_cookies, list) or not raw_cookies or len(raw_cookies) > MAX_COOKIE_COUNT:
        return None

    cookies: list[ChallengeCookie] = []
    for item in raw_cookies:
        if not isinstance(item, dict):
            return None
        name = item.get("name")
        value = item.get("value")
        if not isinstance(name, str) or not isinstance(value, str):
            return None
        cookies.append(ChallengeCookie(name=name, value=value))
    result = JavaScriptChallengeResult(cookies=tuple(cookies))
    return result if build_cookie_header(result) is not None else None
