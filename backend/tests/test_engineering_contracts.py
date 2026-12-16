"""后端工程规范离线契约测试。

将原文档中可机械判定的不变量固化为离线回归检查，不依赖数据库或外部网络。
"""

from __future__ import annotations

import ast
import importlib
import logging
import re
import sys
from pathlib import Path

import pytest

from app.utils.errors import _ERROR_HTTP_STATUS, ErrorCode, error_response
from app.utils.tracing_logging import install_trace_logging

BACKEND_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_ROOT.parent


def test_every_error_code_has_explicit_http_status() -> None:
    """每个 ErrorCode 必须在 _ERROR_HTTP_STATUS 中有显式 HTTP 状态码映射。"""
    defined = set(ErrorCode)
    mapped = set(_ERROR_HTTP_STATUS)
    missing = sorted(code.value for code in defined - mapped)
    extra = sorted(code.value for code in mapped - defined)
    assert not missing, f"ErrorCode 缺少 _ERROR_HTTP_STATUS 映射: {missing}"
    assert not extra, f"_ERROR_HTTP_STATUS 存在多余键: {extra}"


def test_frontend_error_messages_only_reference_valid_backend_error_codes() -> None:
    """前端 errors.ts 的 messages 表不得包含后端不存在或拼错的 ErrorCode。"""
    fe_errors_path = REPO_ROOT / "frontend" / "src" / "lib" / "view-models" / "errors.ts"
    source = fe_errors_path.read_text(encoding="utf-8")
    match = re.search(
        r"const messages:\s*Record<string,\s*string>\s*=\s*\{(?P<body>.*?)\n\}",
        source,
        re.DOTALL,
    )
    assert match is not None, "未能从 frontend/src/lib/view-models/errors.ts 解析 messages 映射"

    fe_codes = set(re.findall(r"^\s*([A-Z][A-Z0-9_]+)\s*:", match.group("body"), re.MULTILINE))
    backend_codes = {code.value for code in ErrorCode}
    unknown = sorted(fe_codes - backend_codes)
    assert not unknown, f"前端 errors.ts 引用了后端不存在的 ErrorCode: {unknown}"


def test_error_response_includes_trace_and_request_id() -> None:
    """统一错误响应结构必须同时包含 code、message、request_id 与 trace_id。"""
    response = error_response(None, ErrorCode.RESOURCE_NOT_FOUND, "Question not found")
    assert response.status_code == 404
    import json

    payload = json.loads(response.body.decode("utf-8"))
    assert set(payload["error"]) >= {"code", "message", "request_id", "trace_id"}
    assert payload["error"]["code"] == ErrorCode.RESOURCE_NOT_FOUND.value


def test_trace_logging_keeps_http_client_loggers_at_warning_or_higher() -> None:
    """日志初始化必须将 httpx/httpcore/openai 保持在 WARNING 及以上，防泄漏预签名查询串。"""
    install_trace_logging()
    for logger_name in ("httpx", "httpcore", "openai", "openai._base_client"):
        level = logging.getLogger(logger_name).level
        assert level >= logging.WARNING, (
            f"logger {logger_name!r} 级别被调低至 {logging.getLevelName(level)}，须 >= WARNING"
        )


@pytest.mark.parametrize(
    ("module_name", "rel_path"),
    [
        ("app.main", "app/main.py"),
        ("app.tasks.celery_app", "app/tasks/celery_app.py"),
    ],
)
def test_entrypoint_blocks_httpx_info_urls(module_name: str, rel_path: str) -> None:
    """API 与 Celery 入口须在模块顶层安装日志防泄漏钩子，且不通过 reload 替换全局单例。"""
    source_path = BACKEND_ROOT / rel_path
    tree = ast.parse(source_path.read_text(encoding="utf-8"), filename=rel_path)
    calls_install_at_top_level = any(
        isinstance(node, ast.Expr)
        and isinstance(node.value, ast.Call)
        and isinstance(node.value.func, ast.Name)
        and node.value.func.id == "install_trace_logging"
        for node in tree.body
    )
    assert calls_install_at_top_level, f"{rel_path} 缺少顶层 install_trace_logging() 调用"

    importlib.import_module(module_name)
    httpx_logger = logging.getLogger("httpx")
    assert httpx_logger.level >= logging.WARNING, (
        f"导入 {module_name} 后 httpx 日志级别为 {logging.getLevelName(httpx_logger.level)}，须 >= WARNING"
    )

    class _CollectingHandler(logging.Handler):
        def __init__(self) -> None:
            super().__init__()
            self.messages: list[str] = []

        def emit(self, record: logging.LogRecord) -> None:
            self.messages.append(record.getMessage())

    previous_level = httpx_logger.level
    handler = _CollectingHandler()
    httpx_logger.addHandler(handler)
    try:
        httpx_logger.setLevel(logging.INFO)
        install_trace_logging()
        assert httpx_logger.level >= logging.WARNING
        httpx_logger.info(
            "HTTP Request: https://storage.example/upload?signature=unit-test"
        )
        assert handler.messages == []
    finally:
        httpx_logger.removeHandler(handler)
        httpx_logger.setLevel(previous_level)


def test_all_orm_model_modules_registered_in_models_package() -> None:
    """backend/app/models/*.py 必须全部由 app.models 导入，保证 Alembic 元数据可见。"""
    import app.models  # noqa: F401

    models_dir = BACKEND_ROOT / "app" / "models"
    expected = {path.stem for path in models_dir.glob("*.py") if path.name != "__init__.py"}
    loaded = {
        name.removeprefix("app.models.")
        for name in sys.modules
        if name.startswith("app.models.") and "." not in name.removeprefix("app.models.")
    }
    unregistered = sorted(expected - loaded)
    assert not unregistered, f"以下模型模块未在 app/models/__init__.py 登记: {unregistered}"


def test_alembic_migrations_have_single_head() -> None:
    """Alembic 迁移目录必须保持单一 head，不得意外分叉。"""
    versions_dir = BACKEND_ROOT / "alembic" / "versions"
    revisions: set[str] = set()
    referenced_downs: set[str] = set()

    for path in sorted(versions_dir.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        rev: str | None = None
        down: str | tuple[str, ...] | list[str] | None = None
        for node in tree.body:
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name) and target.id == "revision":
                        rev = ast.literal_eval(node.value)
                    elif isinstance(target, ast.Name) and target.id == "down_revision":
                        down = ast.literal_eval(node.value)
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                if node.target.id == "revision" and node.value is not None:
                    rev = ast.literal_eval(node.value)
                elif node.target.id == "down_revision" and node.value is not None:
                    down = ast.literal_eval(node.value)
        assert rev is not None, f"迁移文件缺少 revision: {path.name}"
        revisions.add(rev)
        if isinstance(down, str):
            referenced_downs.add(down)
        elif isinstance(down, (tuple, list)):
            referenced_downs.update(down)

    heads = sorted(revisions - referenced_downs)
    assert len(heads) == 1, f"Alembic 迁移存在多个 head（或无 head）: {heads}"
