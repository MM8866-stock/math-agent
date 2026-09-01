"""第三方 HTTP 日志不得泄露预签名 URL。"""

import importlib
import logging

import pytest


class _CollectingHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(record.getMessage())


@pytest.fixture
def httpx_log_records():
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


def test_fastapi_entrypoint_blocks_httpx_info_urls(httpx_log_records):
    import app.main as main_module

    importlib.reload(main_module)
    logging.getLogger("httpx").info(
        "HTTP Request: https://storage.example/upload?signature=unit-test"
    )

    assert httpx_log_records == []


def test_celery_entrypoint_blocks_httpx_info_urls(httpx_log_records):
    import app.tasks.celery_app as celery_module

    importlib.reload(celery_module)
    logging.getLogger("httpx").info(
        "HTTP Request: https://storage.example/upload?signature=unit-test"
    )

    assert httpx_log_records == []
