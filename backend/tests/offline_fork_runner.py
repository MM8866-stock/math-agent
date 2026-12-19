"""离线契约测试的预导入隔离并发 Fork 执行器（SSOT）。

问题：数十个 ``test_e2e_*_offline.py`` 文件每个场景都冷启动一个 ``python -I -B -c`` 子进程，
每次重复导入 pydantic / sqlalchemy / httpx / fastapi / celery / cryptography / fitz / magic
等三方库，在 Oracle 4 核 ARM64 上累计耗费 250+ 秒 CPU 时间。

机制：
1. 每个 pytest 进程按需启动单个常驻 ``python -I -B`` 孤立父进程；
2. 该父进程严格保持单线程（``threading.active_count() == 1``），仅预导入只读三方库
   （绝不导入任何 ``app.*``、``e2e_*`` 或 ``tests.*`` 模块）；
3. 每次场景调用在单线程事件循环中通过 ``os.fork()`` 在 ~0.5ms 内派生真正独立的 OS 子进程：
   - 独立地址空间、独立文件描述符表、独立工作目录与环境变量；
   - 支持多个并发 ``ThreadPoolExecutor`` 请求同时派发，避免长等待场景阻塞其余任务；
   - 子进程内冷导入 ``app.*`` / ``e2e_*``、自行挂接 ``sys.addaudithook`` 并调用 ``_isolated_settings.arm``；
   - 标准输出/错误重定向至私有临时文件（无管道缓冲死锁），退出即彻底回收全部句柄与状态。
"""

from __future__ import annotations

import atexit
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
import copy
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import threading
import uuid

_SERVER_SCRIPT = r'''
import json
import os
import select
import signal
import sys
import time
import traceback

# 仅预导入只读三方重型依赖；绝不触碰 app.* / e2e_* / tests.*，保持业务与冷导入断言完全纯净。
for _mod in (
    "pydantic",
    "pydantic_settings",
    "sqlalchemy",
    "sqlalchemy.orm",
    "sqlalchemy.ext.asyncio",
    "httpx",
    "httpcore",
    "cryptography",
    "cryptography.fernet",
    "jwt",
    "fastapi",
    "starlette",
    "celery",
    "redis",
    "fitz",
    "magic",
):
    try:
        __import__(_mod)
    except Exception:
        pass

import threading as _threading
if _threading.active_count() != 1:
    sys.stderr.write(f"FORK_SERVER_NOT_SINGLE_THREADED: {_threading.active_count()}\n")
    sys.exit(2)

_BASE_SYS_PATH = list(sys.path)
_IN_FD = os.dup(0)
_OUT_FD = os.dup(1)
_RPC_OUT = os.fdopen(_OUT_FD, "w", encoding="utf-8", buffering=1)
_DEVNULL_FD = os.open(os.devnull, os.O_RDONLY)


def _run_child(req: dict) -> None:
    try:
        os.dup2(_DEVNULL_FD, 0)
        os.close(_DEVNULL_FD)
    except OSError:
        pass
    try:
        os.close(_IN_FD)
    except OSError:
        pass
    try:
        _RPC_OUT.close()
    except Exception:
        pass

    out_fd = os.open(req["stdout_path"], os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    err_fd = os.open(req["stderr_path"], os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.dup2(out_fd, 1)
    os.dup2(err_fd, 2)
    if out_fd > 2:
        os.close(out_fd)
    if err_fd > 2:
        os.close(err_fd)

    sys.stdout = os.fdopen(1, "w", encoding="utf-8", closefd=False)
    sys.stderr = os.fdopen(2, "w", encoding="utf-8", closefd=False)
    sys.stdin = os.fdopen(0, "r", encoding="utf-8", closefd=False)

    os.environ.clear()
    os.environ.update(req["env"])
    os.chdir(req["cwd"])
    sys.path[:] = list(_BASE_SYS_PATH)
    sys.argv = ["-c", *req.get("argv", [])]

    rc = 0
    try:
        code_obj = compile(req["code"], "<string>", "exec")
        exec(code_obj, {"__name__": "__main__"})
    except SystemExit as exc:
        if exc.code is None:
            rc = 0
        elif isinstance(exc.code, int):
            rc = exc.code
        else:
            sys.stderr.write(f"{exc.code}\n")
            rc = 1
    except BaseException:
        traceback.print_exc()
        rc = 1
    finally:
        try:
            sys.stdout.flush()
        except Exception:
            pass
        try:
            sys.stderr.flush()
        except Exception:
            pass
    os._exit(rc)


_children: dict[int, tuple[str, float]] = {}
_in_buf = bytearray()
_stdin_eof = False
_shutting_down = False


def _finish_pid(pid: int, status: int, *, timed_out: bool) -> None:
    req_id, _ = _children.pop(pid)
    if os.WIFEXITED(status):
        rc = os.WEXITSTATUS(status)
    elif os.WIFSIGNALED(status):
        rc = -os.WTERMSIG(status)
    else:
        rc = 1
    _RPC_OUT.write(json.dumps({"id": req_id, "returncode": rc, "timed_out": timed_out}) + "\n")
    _RPC_OUT.flush()


while True:
    # 1) 读取并处理来自父进程的请求指令（有在途子进程时非阻塞轮询，无子进程时阻塞等待）。
    if not _stdin_eof and not _shutting_down:
        timeout = 0.005 if _children else None
        ready, _, _ = select.select([_IN_FD], [], [], timeout)
        if ready:
            chunk = os.read(_IN_FD, 65536)
            if not chunk:
                _stdin_eof = True
            else:
                _in_buf.extend(chunk)
                while True:
                    nl = _in_buf.find(b"\n")
                    if nl == -1:
                        break
                    line = bytes(_in_buf[:nl]).decode("utf-8").strip()
                    del _in_buf[: nl + 1]
                    if not line:
                        continue
                    req = json.loads(line)
                    if req.get("cmd") == "shutdown":
                        _shutting_down = True
                        break
                    pid = os.fork()
                    if pid == 0:
                        _run_child(req)
                    _children[pid] = (
                        req["id"],
                        time.monotonic() + float(req.get("timeout", 60.0)),
                    )
    elif _children:
        time.sleep(0.005)

    # 2) 非阻塞回收全部已结束子进程并回报对应 req_id。
    while _children:
        try:
            wpid, status = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            break
        if wpid == 0:
            break
        if wpid in _children:
            _finish_pid(wpid, status, timed_out=False)

    # 3) 检查超时子进程。
    now = time.monotonic()
    for pid, (_, deadline) in list(_children.items()):
        if now >= deadline:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            try:
                _, status = os.waitpid(pid, 0)
            except ChildProcessError:
                status = 0
            if pid in _children:
                _finish_pid(pid, status, timed_out=True)

    if (_shutting_down or _stdin_eof) and not _children:
        break
'''


class IsolatedForkServer:
    """常驻 -I -B 单线程预导入父进程，支持并发 ThreadPoolExecutor 隔离 Fork 执行。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None
        self._reader: threading.Thread | None = None
        self._pending: dict[str, tuple[threading.Event, dict]] = {}
        atexit.register(self.close)

    def _read_loop(self, proc: subprocess.Popen[str]) -> None:
        assert proc.stdout is not None
        try:
            for line in proc.stdout:
                line = line.strip()
                if not line:
                    continue
                resp = json.loads(line)
                req_id = resp.get("id")
                with self._lock:
                    slot = self._pending.get(req_id)
                if slot is not None:
                    event, holder = slot
                    holder["resp"] = resp
                    event.set()
        except Exception as exc:
            with self._lock:
                for event, holder in self._pending.values():
                    holder["error"] = f"读取隔离执行器输出失败: {exc}"
                    event.set()
        finally:
            # 若服务端意外退出，唤醒全部等待方并附带 stderr。
            err_text = ""
            if proc.stderr is not None:
                with suppress(OSError, ValueError):
                    err_text = proc.stderr.read()
            with self._lock:
                for event, holder in self._pending.values():
                    if "resp" not in holder and "error" not in holder:
                        holder["error"] = f"离线 fork 执行器异常退出: {err_text}"
                        event.set()

    def _ensure_started_locked(self) -> subprocess.Popen[str]:
        if self._proc is not None and self._proc.poll() is None:
            return self._proc
        self._close_locked()
        base_env = {
            "PATH": os.environ.get("PATH", os.defpath),
            "HOME": os.environ.get("HOME", tempfile.gettempdir()),
            "TMPDIR": os.environ.get("TMPDIR", tempfile.gettempdir()),
            "LANG": "en_US.UTF-8",
            "LC_ALL": "en_US.UTF-8",
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        proc = subprocess.Popen(
            [sys.executable, "-I", "-B", "-c", _SERVER_SCRIPT],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=base_env,
            text=True,
            bufsize=1,
        )
        self._proc = proc
        reader = threading.Thread(target=self._read_loop, args=(proc,), daemon=True)
        reader.start()
        self._reader = reader
        return proc

    def run(
        self,
        code: str,
        *,
        cwd: str | Path,
        env: Mapping[str, str],
        argv: Sequence[str] = (),
        timeout: float = 60.0,
    ) -> subprocess.CompletedProcess[str]:
        """在独立 fork 子进程中并发执行 Python 代码并返回标准 CompletedProcess。"""
        with tempfile.TemporaryDirectory(prefix="ma-fork-io-") as io_dir:
            stdout_path = str(Path(io_dir) / "stdout.txt")
            stderr_path = str(Path(io_dir) / "stderr.txt")
            req_id = uuid.uuid4().hex
            event = threading.Event()
            holder: dict = {}
            payload = {
                "id": req_id,
                "code": code,
                "cwd": str(cwd),
                "env": {str(k): str(v) for k, v in env.items()},
                "argv": [str(a) for a in argv],
                "timeout": float(timeout),
                "stdout_path": stdout_path,
                "stderr_path": stderr_path,
            }
            with self._lock:
                self._pending[req_id] = (event, holder)
                try:
                    proc = self._ensure_started_locked()
                    assert proc.stdin is not None
                    proc.stdin.write(json.dumps(payload) + "\n")
                    proc.stdin.flush()
                except Exception:
                    self._pending.pop(req_id, None)
                    raise

            try:
                event.wait()
            finally:
                with self._lock:
                    self._pending.pop(req_id, None)

            if "error" in holder:
                raise RuntimeError(holder["error"])
            resp = holder["resp"]

            stdout = Path(stdout_path).read_text(encoding="utf-8", errors="replace") if Path(stdout_path).exists() else ""
            stderr = Path(stderr_path).read_text(encoding="utf-8", errors="replace") if Path(stderr_path).exists() else ""
            cmd = [sys.executable, "-I", "-B", "-c", "<offline-child>", *map(str, argv)]
            if resp.get("timed_out"):
                raise subprocess.TimeoutExpired(cmd=cmd, timeout=timeout, output=stdout, stderr=stderr)
            return subprocess.CompletedProcess(
                args=cmd,
                returncode=int(resp["returncode"]),
                stdout=stdout,
                stderr=stderr,
            )

    def _close_locked(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        try:
            if proc.poll() is None and proc.stdin is not None:
                proc.stdin.write(json.dumps({"cmd": "shutdown"}) + "\n")
                proc.stdin.flush()
                proc.stdin.close()
                proc.wait(timeout=3.0)
        except (OSError, subprocess.TimeoutExpired, ValueError):
            with suppress(OSError):
                os.kill(proc.pid, signal.SIGKILL)
            with suppress(OSError, subprocess.TimeoutExpired):
                proc.wait(timeout=1.0)
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            if stream is not None:
                with suppress(OSError, ValueError):
                    stream.close()

    def close(self) -> None:
        with self._lock:
            self._close_locked()


_DEFAULT_SERVER = IsolatedForkServer()


def run_isolated_python(
    code: str,
    *,
    cwd: str | Path,
    env: Mapping[str, str],
    argv: Sequence[str] = (),
    timeout: float = 60.0,
) -> subprocess.CompletedProcess[str]:
    """公共入口：在预导入隔离 fork 子进程中并发执行一次性离线测试脚本。"""
    return _DEFAULT_SERVER.run(code, cwd=cwd, env=env, argv=argv, timeout=timeout)


class ModuleChildPrefetcher:
    """模块级并发预取与去重缓存：仅在 pytest 模块执行窗口内生效，退出即清空。"""

    def __init__(
        self,
        module_file: str | Path,
        *,
        max_workers: int | None = None,
        skip_methods: Sequence[str] = (),
    ) -> None:
        self._module_path = Path(module_file).resolve()
        self._max_workers = max_workers or min(4, max(1, os.cpu_count() or 1))
        self._skip = frozenset(skip_methods)
        self._lock = threading.Lock()
        self._active = False
        self._inflight: dict[tuple, threading.Event] = {}
        self._results: dict[tuple, tuple[object, BaseException | None]] = {}

    def run_cached(self, key: tuple, runner: Callable[[], object]):
        """在活跃预取窗口内按 key 去重并复用子进程结果（深拷贝返回）；窗口外直通执行。"""
        with self._lock:
            if not self._active:
                active = False
                wait_event = None
                own_event = None
            elif key in self._results:
                value, error = self._results[key]
                if error is not None:
                    raise error
                return copy.deepcopy(value)
            elif key in self._inflight:
                wait_event = self._inflight[key]
                own_event = None
                active = True
            else:
                wait_event = None
                own_event = threading.Event()
                self._inflight[key] = own_event
                active = True

        if not active:
            return runner()

        if wait_event is not None:
            wait_event.wait()
            with self._lock:
                value, error = self._results[key]
            if error is not None:
                raise error
            return copy.deepcopy(value)

        assert own_event is not None
        try:
            result = runner()
        except BaseException as exc:
            with self._lock:
                self._results[key] = (None, exc)
                self._inflight.pop(key, None)
            own_event.set()
            raise
        with self._lock:
            self._results[key] = (result, None)
            self._inflight.pop(key, None)
        own_event.set()
        return copy.deepcopy(result)

    def pytest_fixture(self):
        """生成绑定到目标测试模块的 autouse module-scope fixture。"""
        import pytest

        @pytest.fixture(scope="module", autouse=True)
        def _prefetch_module_children(request):
            selected = [
                item
                for item in request.session.items
                if Path(item.path).resolve() == self._module_path
                and getattr(item, "cls", None) is not None
                and item.originalname not in self._skip
            ]
            with self._lock:
                self._active = True
                self._inflight.clear()
                self._results.clear()
            try:
                if len(selected) > 1:
                    seen: list[tuple[type, str]] = []
                    seen_set: set[tuple[type, str]] = set()
                    for item in selected:
                        pair = (item.cls, item.originalname)
                        if pair not in seen_set:
                            seen_set.add(pair)
                            seen.append(pair)

                    def _probe(pair: tuple[type, str]) -> None:
                        cls, method_name = pair
                        with suppress(BaseException):
                            getattr(cls(method_name), method_name)()

                    with ThreadPoolExecutor(
                        max_workers=min(len(seen), self._max_workers)
                    ) as pool:
                        list(pool.map(_probe, seen))
                yield
            finally:
                with self._lock:
                    self._active = False
                    self._inflight.clear()
                    self._results.clear()

        return _prefetch_module_children
