"""组卷网完整页面 PDF 渲染边界测试。"""

from __future__ import annotations

import errno
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

import fitz
import pytest

import app.services.zjw.paper_renderer as paper_renderer
from app.services.zjw.paper_renderer import (
    PaperRenderScriptReport,
    ProcessGroupCancelled,
    ZjwPaperRenderError,
    ZjwPlaywrightPaperRunner,
    _process_group_exists,
    render_html_to_pdf,
    run_process_group,
    validate_pdf_readable_fd,
)


class FakePaperRenderRunner:
    """渲染脚本替身：记录调用次数，并按需写入可读 PDF 与声明的页数。"""
    def __init__(self, *, reported_page_count: int | None = 1):
        self.calls = 0
        self.reported_page_count = reported_page_count

    def render_pdf(
        self,
        *,
        html_fd: int,
        pdf_fd: int,
        viewport: dict,
        cancel_requested=None,
    ):
        """断言拿到继承的文件描述符与视口，写入真实 PDF 并返回页数报告。"""
        self.calls += 1
        assert os.pread(html_fd, 1024, 0).decode() == "<html>完整页面</html>"
        assert viewport["width"] == 960
        content = _pdf_bytes()
        os.ftruncate(pdf_fd, 0)
        os.pwrite(pdf_fd, content, 0)
        os.fsync(pdf_fd)
        return PaperRenderScriptReport(page_count=self.reported_page_count, raw={})


def test_render_html_to_pdf_uses_inherited_fds_and_returns_verified_summary(tmp_path):
    """验证渲染通过继承的文件描述符完成，并返回校验后的页数、大小与哈希摘要。"""
    html_fd = _open_secure_file(
        tmp_path / "source.html",
        "<html>完整页面</html>".encode(),
    )
    pdf_fd = _open_secure_file(tmp_path / "paper.pdf", b"")
    runner = FakePaperRenderRunner()
    try:
        result = render_html_to_pdf(
            html_fd=html_fd,
            pdf_fd=pdf_fd,
            runner=runner,
        )
    finally:
        os.close(html_fd)
        os.close(pdf_fd)

    assert runner.calls == 1
    assert result.page_count == 1
    assert result.size_bytes > 0
    assert len(result.sha256) == 64


def test_validate_pdf_readable_fd_rejects_fake_pdf(tmp_path):
    """验证伪装成 PDF 的字节流被可读性校验拒绝。"""
    pdf_fd = _open_secure_file(
        tmp_path / "paper.pdf",
        b"%PDF-1.4\nnot a real pdf\n%%EOF\n",
    )
    try:
        with pytest.raises(ZjwPaperRenderError):
            validate_pdf_readable_fd(pdf_fd)
    finally:
        os.close(pdf_fd)


def test_render_html_to_pdf_rejects_reported_page_mismatch(tmp_path):
    """验证脚本声明的页数与实际 PDF 不符时报错。"""
    html_fd = _open_secure_file(
        tmp_path / "source.html",
        "<html>完整页面</html>".encode(),
    )
    pdf_fd = _open_secure_file(tmp_path / "paper.pdf", b"")
    try:
        with pytest.raises(ZjwPaperRenderError):
            render_html_to_pdf(
                html_fd=html_fd,
                pdf_fd=pdf_fd,
                runner=FakePaperRenderRunner(reported_page_count=2),
            )
    finally:
        os.close(html_fd)
        os.close(pdf_fd)


def test_render_html_to_pdf_rejects_pdf_changed_after_validation(tmp_path, monkeypatch):
    """验证校验通过后 PDF 被改动仍会被检出并报错。"""
    html_fd = _open_secure_file(
        tmp_path / "source.html",
        "<html>完整页面</html>".encode(),
    )
    pdf_fd = _open_secure_file(tmp_path / "paper.pdf", b"")
    original_validate = paper_renderer.validate_pdf_readable_fd

    def validate_then_truncate(file_fd: int, *, reported_page_count=None) -> int:
        page_count = original_validate(
            file_fd,
            reported_page_count=reported_page_count,
        )
        os.ftruncate(file_fd, 0)
        return page_count

    monkeypatch.setattr(
        paper_renderer,
        "validate_pdf_readable_fd",
        validate_then_truncate,
    )
    try:
        with pytest.raises(ZjwPaperRenderError):
            render_html_to_pdf(
                html_fd=html_fd,
                pdf_fd=pdf_fd,
                runner=FakePaperRenderRunner(),
            )
    finally:
        os.close(html_fd)
        os.close(pdf_fd)


def test_render_script_disables_javascript_and_blocks_all_network_protocols(tmp_path):
    """验证渲染脚本关闭 JavaScript 并拦截所有网络协议，只放行内联数据。"""
    script_dir = tmp_path / "runtime"
    script_dir.mkdir()
    source_script = Path(__file__).parents[2] / "scripts" / "zjw" / "render-paper.mjs"
    source_args = source_script.with_name("args.mjs")
    (script_dir / "render-paper.mjs").write_text(source_script.read_text(encoding="utf-8"))
    (script_dir / "args.mjs").write_text(source_args.read_text(encoding="utf-8"))
    _write_fake_playwright(script_dir)
    trace_path = tmp_path / "trace.json"
    malicious_html = b"""<html><body>
    <script>fetch('http://127.0.0.1:65530/secret')</script>
    <img src="http://169.254.169.254/latest/meta-data/">
    <img src="https://example.com/tracker.png">
    </body></html>"""
    html_fd = _open_secure_file(tmp_path / "source.html", malicious_html)
    pdf_fd = _open_secure_file(tmp_path / "paper.pdf", b"")
    runner = ZjwPlaywrightPaperRunner(
        script_path=script_dir / "render-paper.mjs",
        env={"FAKE_PLAYWRIGHT_TRACE": str(trace_path)},
    )
    try:
        runner.render_pdf(
            html_fd=html_fd,
            pdf_fd=pdf_fd,
            viewport={"width": 960, "height": 1400, "device_scale_factor": 2},
        )
    finally:
        os.close(html_fd)
        os.close(pdf_fd)

    trace = json.loads(trace_path.read_text(encoding="utf-8"))
    assert trace["javaScriptEnabled"] is False
    assert trace["waitedForImages"] is True
    assert "fetch('http://127.0.0.1:65530/secret')" in trace["html"]
    assert trace["decisions"] == {
        "blob:https://local.test/id": "continue",
        "data:image/png;base64,AA==": "continue",
        "http://127.0.0.1/private": "abort",
        "https://example.com/a.png": "abort",
        "ws://127.0.0.1/socket": "abort",
    }


def test_process_group_timeout_terminates_child_tree(tmp_path, monkeypatch):
    """验证超时后整个进程组连同子进程树都被清理。

    子进程拉起孙进程并以原子重命名落盘 pid 后再推进超时计时器，既避免高负载下
    0.2s 短超时在写 pid 前误杀组长，又保留真实的进程组超时与 SIGTERM/SIGKILL 清理。
    """
    child_pid_path = tmp_path / "child.pid"
    child_pid_tmp = tmp_path / "child.pid.tmp"
    command = [
        sys.executable,
        "-c",
        (
            "import os,pathlib,subprocess,sys,time; "
            "p=subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)']); "
            f"tmp=pathlib.Path({str(child_pid_tmp)!r}); "
            "tmp.write_text(str(p.pid)); "
            f"os.replace(tmp,{str(child_pid_path)!r}); "
            "time.sleep(60)"
        ),
    ]

    real_monotonic = time.monotonic
    base = real_monotonic()
    ready_at: float | None = None

    def monotonic_after_child_ready() -> float:
        nonlocal ready_at
        now = real_monotonic()
        if ready_at is None:
            if child_pid_path.exists():
                ready_at = now
            elif now - base < 5.0:
                return base
            else:
                ready_at = now
        return base + (now - ready_at)

    with monkeypatch.context() as scoped_patch:
        scoped_patch.setattr(paper_renderer.time, "monotonic", monotonic_after_child_ready)
        with pytest.raises(subprocess.TimeoutExpired):
            run_process_group(command, timeout_seconds=0.2, terminate_grace_seconds=0.2)

    child_pid = int(child_pid_path.read_text())
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and _pid_exists(child_pid):
        time.sleep(0.05)
    assert not _pid_exists(child_pid)


def test_process_group_cancel_cleans_descendant_after_leader_already_exited(tmp_path):
    """验证组长进程已退出时，取消仍会清理残留的后代进程。"""
    child_pid_path = tmp_path / "orphan-child.pid"
    command = [
        sys.executable,
        "-c",
        (
            "import pathlib,subprocess,sys; "
            "p=subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)']); "
            f"pathlib.Path({str(child_pid_path)!r}).write_text(str(p.pid))"
        ),
    ]

    def cancel_after_leader_exit() -> bool:
        deadline = time.monotonic() + 2
        while not child_pid_path.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        time.sleep(0.1)
        return True

    with pytest.raises(ProcessGroupCancelled):
        run_process_group(
            command,
            timeout_seconds=5,
            terminate_grace_seconds=0.1,
            cancel_requested=cancel_after_leader_exit,
        )

    child_pid = int(child_pid_path.read_text())
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline and _pid_exists(child_pid):
        time.sleep(0.05)
    assert not _pid_exists(child_pid)


def test_process_group_cleans_detached_stdio_child_after_leader_success(tmp_path):
    """验证组长正常退出后，分离 stdio 的子进程也会被清理。"""
    child_pid_path = tmp_path / "normal-exit-child.pid"
    command = [
        sys.executable,
        "-c",
        (
            "import pathlib,subprocess,sys; "
            "p=subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)'], "
            "stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL); "
            f"pathlib.Path({str(child_pid_path)!r}).write_text(str(p.pid))"
        ),
    ]

    run_process_group(
        command,
        timeout_seconds=5,
        terminate_grace_seconds=0.1,
    )

    child_pid = int(child_pid_path.read_text())
    try:
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline and _pid_exists(child_pid):
            time.sleep(0.05)
        assert not _pid_exists(child_pid)
    finally:
        if _pid_exists(child_pid):
            os.kill(child_pid, signal.SIGKILL)


def test_process_group_never_signals_after_reaping_leader(monkeypatch):
    """验证组长进程被回收后不再向进程组发送信号。"""
    original_killpg = os.killpg

    def guarded_killpg(process_group_id: int, requested_signal: int) -> None:
        try:
            os.waitid(
                os.P_PID,
                process_group_id,
                os.WEXITED | os.WNOHANG | os.WNOWAIT,
            )
        except ChildProcessError as exc:
            raise AssertionError("process group was signalled after leader reap") from exc
        original_killpg(process_group_id, requested_signal)

    monkeypatch.setattr(os, "killpg", guarded_killpg)

    completed = run_process_group(
        [sys.executable, "-c", "print('completed')"],
        timeout_seconds=5,
        terminate_grace_seconds=0.1,
    )

    assert completed.stdout.strip() == "completed"


def test_procfs_fallback_finds_live_descendants_and_ignores_zombies(tmp_path):
    """验证 /proc 回退扫描能找到存活后代，并忽略僵尸与其他进程组。"""
    fixtures = {
        "123": "123 (leader process) Z 1 123 123 0 0\n",
        "456": "456 (live child) S 123 123 123 0 0\n",
        "457": "457 (zombie child) Z 123 123 123 0 0\n",
        "999": "999 (other group) S 1 999 999 0 0\n",
    }
    for process_id, stat in fixtures.items():
        process_dir = tmp_path / process_id
        process_dir.mkdir()
        (process_dir / "stat").write_text(stat, encoding="utf-8")

    descendants = paper_renderer._proc_process_group_descendants(
        123,
        123,
        proc_root=tmp_path,
    )

    assert descendants == {456}


def test_process_group_exists_treats_eperm_as_existing(monkeypatch):
    """验证探测进程组时权限不足视为进程组仍存在。"""
    def permission_denied(_process_group_id, _signal_number):
        raise PermissionError(errno.EPERM, "fixture permission denied")

    monkeypatch.setattr(os, "killpg", permission_denied)

    assert _process_group_exists(12345) is True


def test_process_group_exists_treats_esrch_as_missing(monkeypatch):
    """验证探测进程组时进程不存在视为已消失。"""
    def process_missing(_process_group_id, _signal_number):
        raise ProcessLookupError(errno.ESRCH, "fixture process missing")

    monkeypatch.setattr(os, "killpg", process_missing)

    assert _process_group_exists(12345) is False


def test_terminate_process_group_does_not_mask_permission_errors(monkeypatch):
    """验证终止进程组不会把权限错误吞掉。"""
    class FakeProcess:
        pid = 12345
        returncode = 0

        def wait(self, timeout=None):
            del timeout
            return 0

        def kill(self):
            return None

    monkeypatch.setattr(
        os,
        "killpg",
        lambda _group, _signal: (_ for _ in ()).throw(
            PermissionError(errno.EPERM, "permission denied")
        ),
    )
    paper_renderer._terminate_process_group(FakeProcess(), 0)


def test_process_group_exists_propagates_unexpected_errors(monkeypatch):
    """验证探测进程组遇到意外错误时向上抛出，不被吞掉。"""
    def invalid_probe(_process_group_id, _signal_number):
        raise OSError(errno.EINVAL, "fixture invalid probe")

    monkeypatch.setattr(os, "killpg", invalid_probe)

    with pytest.raises(OSError, match="fixture invalid probe"):
        _process_group_exists(12345)


def _open_secure_file(path: Path, content: bytes) -> int:
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    if content:
        os.write(fd, content)
        os.fsync(fd)
    os.lseek(fd, 0, os.SEEK_SET)
    return fd


def _write_fake_playwright(script_dir: Path) -> None:
    package_dir = script_dir / "node_modules" / "playwright"
    package_dir.mkdir(parents=True)
    (package_dir / "package.json").write_text(
        json.dumps({"name": "playwright", "type": "module", "exports": "./index.mjs"}),
        encoding="utf-8",
    )
    (package_dir / "index.mjs").write_text(
        """import { writeFileSync } from 'node:fs';
const trace = { decisions: {} };
const page = {
  async route(_pattern, handler) {
    for (const url of [
      'http://127.0.0.1/private',
      'https://example.com/a.png',
      'ws://127.0.0.1/socket',
      'data:image/png;base64,AA==',
      'blob:https://local.test/id'
    ]) {
      const route = {
        request: () => ({ url: () => url }),
        abort: async () => { trace.decisions[url] = 'abort'; },
        continue: async () => { trace.decisions[url] = 'continue'; }
      };
      await handler(route);
    }
  },
  async setContent(html) {
    trace.html = html;
    trace.imageCount = (html.match(/<img/g) || []).length;
  },
  // render-paper.mjs 自 353d134a 起会等待全部图片解码并校验 broken 数量（缺图不再静默丢弃），
  // 替身必须实现这两个入口，否则真实脚本会以 TypeError 退出。
  async waitForFunction(_predicate) { trace.waitedForImages = true; },
  async evaluate(_callback) { return { total: trace.imageCount, broken: 0 }; },
  async pdf() { return Buffer.from('%PDF-1.4\\n%%EOF\\n'); }
};
export const chromium = {
  async launch() {
    return {
      async newPage(options) { trace.javaScriptEnabled = options.javaScriptEnabled; return page; },
      async close() { writeFileSync(process.env.FAKE_PLAYWRIGHT_TRACE, JSON.stringify(trace)); }
    };
  }
};
""",
        encoding="utf-8",
    )


def _pid_exists(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def _pdf_bytes() -> bytes:
    document = fitz.open()
    document.new_page()
    content = document.tobytes()
    document.close()
    return content
