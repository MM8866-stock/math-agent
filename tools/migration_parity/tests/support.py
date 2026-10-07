"""纯标准库夹具；本地服务不代表 Python 或 Java 业务实现。"""

import copy
import hashlib
import json
from pathlib import Path
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

BASE_CASE = {
    "case_id": "A-health-001",
    "capability_ids": ["health"],
    "unit": "A",
    "coverage_class": "dual",
    "description": "健康检查",
    "isolation": "fresh_fixture",
    "limitations": [],
    "request": {
        "method": "GET",
        "path": "/api/v1/health",
        "query": {},
        "headers": {"Accept": "application/json"},
        "identity": "none",
    },
    "expect": {"status": 200, "json_paths": {"$.status": "ok"}},
    "compare": {
        "mode": "json",
        "header_names": ["content-type"],
        "ignore_paths": [],
        "allow_extra_paths": [],
    },
}


def case_document() -> dict:
    """每次返回包含独立嵌套用例的格式版本 1 文档。"""
    return {
        "schema_version": 1,
        "contract_revision": "smoke-v1",
        "fixture_set": "papers-v1",
        "cases": [copy.deepcopy(BASE_CASE)],
    }


@contextmanager
def serve(handler: type[BaseHTTPRequestHandler]) -> Iterator[str]:
    """在回环临时端口提供测试服务，正常或异常退出都释放监听。"""
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        thread = Thread(
            target=server.serve_forever,
            kwargs={"poll_interval": 0.01},
            daemon=True,
        )
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            thread.join(timeout=2)


def environment_ticket(directory: Path, *, origin: str = "http://127.0.0.1:18000",
                       now: int = 1000, case_sha256: str = "a" * 64,
                       prepare_id: str = "unit-run") -> tuple[Path, dict]:
    """合成票据仅供工具测试；不代表真实数据库、角色或准备证据。"""
    expected = {"contract_revision": "smoke-v1", "fixture_set": "papers-v1",
                "dependency_profile": "none-v1", "schema_heads": ["unit-head"],
                "case_sha256": case_sha256, "fixture_sha256": "b" * 64}
    evidence = directory / f"{prepare_id}-readback.json"
    evidence.write_text(json.dumps({"synthetic_only": True, "schema_heads": ["unit-head"],
                                    "fixture_sha256": "b" * 64}), encoding="utf-8")
    ticket = {"schema_version": 1, "environment_id": "unit-env", "prepare_id": prepare_id,
              "case_id": "A-health-001", "target": "python", "origin": origin,
              "prepared_at": now, "expires_at": now + 300, **expected,
              "evidence_sha256": hashlib.sha256(evidence.read_bytes()).hexdigest(),
              "evidence_file": evidence.name,
              "build": {"kind": "python-api", "revision": "unit", "image_id": "unit"},
              "roles": {"api": "python", "worker": None, "beat": None}, "auth_bypass": False}
    path = directory / f"{prepare_id}-environment.json"
    path.write_text(json.dumps(ticket), encoding="utf-8")
    (directory / "current-prepare.json").write_text(json.dumps({"prepare_id": prepare_id}), encoding="utf-8")
    return path, expected
