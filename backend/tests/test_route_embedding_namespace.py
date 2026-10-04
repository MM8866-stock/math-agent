"""模块职责：后端自动化测试（backend/tests/test_route_embedding_namespace.py）。"""

from types import SimpleNamespace

import pytest

from app.services.imports.stages import route as route_module
from app.services.imports.stages.prepare_pdf import ImportStageError
from app.services.questions.embeddings import (
    EMBEDDING_NAMESPACE_QUARANTINED,
    EmbeddingRepositoryError,
)


def test_route_preserves_quarantined_namespace_error(monkeypatch):
    """校验路由保留隔离命名空间错误并标记为不可重试。"""
    attempt = SimpleNamespace(job_id="job-id")
    failed = []
    monkeypatch.setattr(route_module, "_claim", lambda _db, _job_id: attempt)
    monkeypatch.setattr(
        route_module,
        "_publish",
        lambda _db, _attempt: (_ for _ in ()).throw(
            EmbeddingRepositoryError(
                "embedding namespace is quarantined; reprocess after repair completes",
                code=EMBEDDING_NAMESPACE_QUARANTINED,
                retryable=False,
            )
        ),
    )
    monkeypatch.setattr(
        route_module,
        "_fail_current",
        lambda _db, _attempt, error: failed.append(error),
    )

    with pytest.raises(ImportStageError) as raised:
        route_module.run_route(object(), "job-id")

    assert raised.value.code == EMBEDDING_NAMESPACE_QUARANTINED
    assert raised.value.retryable is False
    assert failed == [raised.value]
