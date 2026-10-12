"""第三方 HTTP 日志不得泄露预签名 URL。"""

import importlib
import logging

import pytest


class _CollectingHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        """收集日志记录文本，供断言检查。"""
        self.messages.append(record.getMessage())


@pytest.fixture
def httpx_log_records():
    """接管 httpx 日志并返回收集到的消息列表，结束后还原。"""
    logger = logging.getLogger("httpx")
    previous_level = logger.level
    handler = _CollectingHandler()
    logger.setLevel(logging.INFO)
    logger.addHandler(handler)
    try:
        yield handler.messages
    finally:
        logger.removeHandler(handler)
        logger.setLevel(previous_level)


@pytest.mark.parametrize(
    "module_name",
    ["app.main", "app.tasks.celery_app"],
)
def test_entrypoint_blocks_httpx_info_urls(httpx_log_records, module_name):
    module = importlib.import_module(module_name)
    # reload 会在同一个模块命名空间里重新执行入口点：`app.main.app` 被换成一个新的
    # FastAPI 实例，`app.tasks.celery_app.celery_app` 被换成新的 Celery 实例。其它测试
    # 模块是在收集阶段 `from app.main import app` 的，它们仍然持有原对象，而
    # `client` fixture 在函数体内按名取 `app.main.app`，于是同一个进程里出现两个 app：
    # 用例改的是旧对象的 dependency_overrides，请求却打到新对象上，覆盖静默失效
    # （表现为管理员身份泄漏，`/reviews/papers` 对普通用户返回全部试卷）。
    # 这里把模块命名空间快照并在结束后还原，让入口点单例在整个测试会话里保持同一性。
    snapshot = dict(module.__dict__)
    try:
        importlib.reload(module)
        logging.getLogger("httpx").info(
            "HTTP Request: https://storage.example/upload?signature=unit-test"
        )

        assert httpx_log_records == []
    finally:
        module.__dict__.clear()
        module.__dict__.update(snapshot)
