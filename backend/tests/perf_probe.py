"""仅用 `-p tests.perf_probe` 启用；MA_PERF_OUTPUT 可指定新的临时 JSON 文件。

正式计时在外部、不加载本插件。阶段有包含关系，不能累加；连接与 SQL 只统计
本进程的 SQLAlchemy 事件，不推断其他进程、原生驱动或事务是否持久化。
"""

from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from functools import wraps
from hashlib import sha256
from inspect import iscoroutinefunction, signature
import json
import os
from pathlib import Path
from statistics import median
import sys
from time import perf_counter, perf_counter_ns

import pytest


def summarize(samples: list[float]) -> dict[str, int | float | None]:
    return {
        "count": len(samples),
        "total_s": sum(samples, 0.0),
        "median_s": median(samples) if samples else None,
        "min_s": min(samples, default=None),
        "max_s": max(samples, default=None),
    }


def _node(item):
    # pytest 的参数 ID 可能含 URL 或正文；只保留稳定指纹供前后核对。
    name, sep, params = item.nodeid.partition("[")
    if sep:
        name += "[" + sha256(params.encode()).hexdigest() + "]"
    return {
        "nodeid": name,
        "fixtures": sorted(item.fixturenames),
        "arguments": list(signature(item.obj).parameters),
        "usefixtures": sorted({n for m in item.iter_markers("usefixtures") for n in m.args}),
        "phases": {},
        "counts": {},
    }


class Probe:
    """每次 pytest 会话各自注册并清理，不从此处主动导入项目夹具。"""

    def __init__(self):
        self.stack = ExitStack()
        self.samples = {key: [] for key in (
            "python_start", "pytest_start", "initial_conftests", "collection",
            "setup", "call", "teardown", "schema_reset", "migration", "cleanup",
            "truncate", "seed_controls", "seed_policies", "alembic_upgrade", "alembic_downgrade",
        )}
        self.in_cleanup = ContextVar("in_cleanup", default=False)
        self.connections = 0
        self.commit_attempts = 0
        self.nodes = {}
        self.current = None
        self.instrumented = False

    @contextmanager
    def measure(self, key):
        token = self.in_cleanup.set(True) if key == "cleanup" else None
        start = perf_counter()
        try:
            yield
        finally:
            self.samples[key].append(perf_counter() - start)
            if token is not None:
                self.in_cleanup.reset(token)

    def wrap(self, module, name, key):
        original = getattr(module, name)

        @wraps(original)
        def timed(*args, **kwargs):
            with self.measure(key):
                return original(*args, **kwargs)

        @wraps(original)
        async def async_timed(*args, **kwargs):
            with self.measure(key):
                return await original(*args, **kwargs)

        setattr(module, name, async_timed if iscoroutinefunction(original) else timed)
        self.stack.callback(setattr, module, name, original)

    def pytest_plugin_registered(self, plugin):
        if self.instrumented or plugin is not sys.modules.get("tests.conftest"):
            return
        self.instrumented = True
        from sqlalchemy import event
        from sqlalchemy.engine import Engine

        self.wrap(plugin, "_reset_test_schema", "schema_reset")
        self.wrap(plugin, "_upgrade_test_database", "migration")
        self.wrap(plugin, "_truncate_business_tables", "cleanup")
        self.wrap(plugin, "_seed_model_purpose_controls", "seed_controls")
        for name, callback in (
            ("connect", self.connected), ("commit", self.committing),
            ("before_cursor_execute", self.before_sql), ("after_cursor_execute", self.after_sql),
        ):
            event.listen(Engine, name, callback)
            self.stack.callback(event.remove, Engine, name, callback)

    def connected(self, dbapi_connection, connection_record):
        self.connections += 1

    def committing(self, conn):
        self.commit_attempts += 1

    def before_sql(self, conn, cursor, statement, parameters, context, executemany):
        # 只在这条语句的执行上下文存放起点，不在连接上跨语句共享。
        if statement.lstrip()[:9].upper().rstrip() == "TRUNCATE":
            context._ma_probe = ("truncate", perf_counter())
        elif self.in_cleanup.get() and statement.startswith("INSERT INTO process_policies "):
            context._ma_probe = ("seed_policies", perf_counter())

    def after_sql(self, conn, cursor, statement, parameters, context, executemany):
        if span := getattr(context, "_ma_probe", None):
            key, start = span
            self.samples[key].append(perf_counter() - start)
            del context._ma_probe

    @pytest.hookimpl(wrapper=True, tryfirst=True)
    def pytest_collection(self, session):
        with self.measure("collection"):
            return (yield)

    def pytest_collection_finish(self, session) -> None:
        self.nodes = {item: _node(item) for item in session.items}
        # 历史契约也会直接运行 Alembic；其次数单列，不再加到公共升级时间。
        if command := sys.modules.get("alembic.command"):
            self.wrap(command, "upgrade", "alembic_upgrade")
            self.wrap(command, "downgrade", "alembic_downgrade")

    def counts(self):
        return {
            "connections": self.connections, "commit_attempts": self.commit_attempts,
            **{k: len(v) for k, v in self.samples.items()},
        }

    @pytest.hookimpl(wrapper=True, tryfirst=True)
    def pytest_runtest_protocol(self, item):
        self.current = self.nodes[item]
        before = self.counts()
        try:
            return (yield)
        finally:
            self.current["counts"] = {
                k: n - before[k] for k, n in self.counts().items() if n != before[k]
            }
            self.current = None

    def pytest_runtest_logreport(self, report) -> None:
        self.samples[report.when].append(report.duration)
        self.current["phases"][report.when] = {
            "outcome": "wasxfail" if hasattr(report, "wasxfail") else report.outcome,
            "duration_s": report.duration,
        }

    def result(self, exitstatus):
        nodes = list(self.nodes.values())
        return {
            "exitstatus": int(exitstatus),
            "instrumented": self.instrumented,
            "comparable": exitstatus == 0 and self.instrumented and bool(nodes) and all(
                n["phases"].get(k, {}).get("outcome") == "passed"
                for n in nodes for k in ("setup", "call", "teardown")
            ),
            "connections": self.connections,
            "commit_attempts": self.commit_attempts,
            "metrics": {k: summarize(v) for k, v in self.samples.items()},
            "nodes": nodes,
        }

    def pytest_terminal_summary(self, terminalreporter, exitstatus, config) -> None:
        terminalreporter.write_sep("=", "perf_probe（秒，分项不可累加）")
        terminalreporter.write_line(
            f"nodes={len(self.nodes)} instrumented={self.instrumented} "
            f"connections={self.connections} commit_attempts={self.commit_attempts}"
        )
        for key, values in self.samples.items():
            terminalreporter.write_line(f"{key}: count={len(values)} total_s={sum(values):.6f}")

    @pytest.hookimpl(wrapper=True, tryfirst=True)
    def pytest_sessionfinish(self, session):
        result = yield
        if target := os.getenv("MA_PERF_OUTPUT"):
            with Path(target).open("x", encoding="utf-8") as output:
                json.dump(self.result(session.exitstatus), output, ensure_ascii=False)
        return result


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_load_initial_conftests(early_config):
    end = perf_counter_ns()
    probe = Probe()
    early_config.add_cleanup(probe.stack.close)
    # 可选起点来自同机外部启动器及 Python 入口；未提供时不虚构启动时间。
    if start := os.getenv("MA_PERF_PYTHON_NS"):
        probe.samples["pytest_start"].append((end - int(start)) / 1e9)
        if launch := os.getenv("MA_PERF_START_NS"):
            probe.samples["python_start"].append((int(start) - int(launch)) / 1e9)
    with probe.measure("initial_conftests"):
        result = yield
    # pytest 会回放已注册插件；未指定测试路径时也能捕获 collection 中加载的夹具。
    early_config.pluginmanager.register(probe)
    return result
