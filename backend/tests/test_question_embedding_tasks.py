"""模块职责：后端自动化测试（backend/tests/test_question_embedding_tasks.py）。"""

from contextlib import contextmanager, nullcontext
from types import SimpleNamespace
import uuid

import pytest
from sqlalchemy.exc import OperationalError

from app.clients.embedding import EmbeddingError
from app.models import ImportJob, ImportJobStatus, QuestionCandidate, QuestionEmbedding, QuestionType
from app.models.model_binding import ModelBinding
from app.services.questions.embeddings import (
    EmbeddingBindingSnapshot,
    EmbeddingRefreshScope,
    EmbeddingRepositoryError,
    refresh_candidate_embedding,
)
from app.tasks import question_embedding_tasks as task_module


@pytest.mark.parametrize("retryable", [False, True])
def test_embed_preserves_client_error_classification(monkeypatch, retryable):
    """确认嵌入客户端错误的可重试分类被原样抛出。"""
    error = EmbeddingError("embedding failed", retryable=retryable)

    class FailingClient:
        def __init__(self, **_kwargs):
            pass

        async def embed(self, _inputs):
            raise error

    monkeypatch.setattr(
        task_module,
        "resolve_embedding_binding",
        lambda _session, *, saved_snapshot: SimpleNamespace(client_config=object()),
    )
    monkeypatch.setattr(task_module, "EmbeddingClient", FailingClient)
    monkeypatch.setattr(task_module, "get_model_http_gateway", lambda: object())
    snapshot = SimpleNamespace(to_stage_state=lambda: {})

    with pytest.raises(EmbeddingError) as raised:
        task_module._embed(object(), "question", snapshot)

    assert raised.value is error


@pytest.mark.parametrize(
    "task",
    [
        task_module.dispatch_question_embedding_refresh,
        task_module.dispatch_candidate_embedding_refresh,
        task_module.reconcile_stale_embeddings,
    ],
)
def test_single_embedding_tasks_ack_results_instead_of_broker_redelivery(task):
    """确认单题嵌入任务不启用延迟确认与自动重试，避免 broker 重复投递。"""
    assert task.acks_late is False
    assert not getattr(task, "autoretry_for", ())


def test_try_dispatch_embedding_refresh_defers_broker_failure_to_reconciliation():
    """确认 broker 派发失败时返回未派发状态，交由对账补偿。"""
    entity_id = uuid.uuid4()

    def unavailable(_entity_id):
        raise RuntimeError("broker unavailable")

    assert (
        task_module.try_dispatch_embedding_refresh(
            entity_id,
            dispatcher=unavailable,
        )
        is False
    )


def test_nonretryable_failure_is_persisted_and_returned(monkeypatch):
    """确认不可重试失败被持久化并返回，且触发两次回滚。"""
    entity_id = uuid.uuid4()
    scope = _scope(entity_id)
    session = _Session()
    persisted = []
    monkeypatch.setattr(task_module, "SyncSessionLocal", lambda: nullcontext(session))

    def fail(_session, _entity_id):
        raise EmbeddingError(
            "input is too long",
            retryable=False,
            code="EMBEDDING_INPUT_TOO_LONG",
        )

    monkeypatch.setattr(
        task_module,
        "record_embedding_refresh_failure",
        lambda _session, saved_scope, **error: (
            persisted.append((saved_scope, error)) or object()
        ),
    )

    result = task_module._dispatch_embedding_refresh(
        raw_id=str(entity_id),
        owner="question",
        scope_loader=lambda _session, _entity_id: scope,
        refresh=fail,
    )

    assert result["status"] == "failed"
    assert result["error"] == {
        "code": "EMBEDDING_INPUT_TOO_LONG",
        "detail": "input is too long",
        "retryable": False,
        "persisted": True,
    }
    assert persisted == [
        (
            scope,
            {
                "error_code": "EMBEDDING_INPUT_TOO_LONG",
                "error_detail": "input is too long",
            },
        )
    ]
    assert session.rollbacks == 2


@pytest.mark.parametrize(
    "error",
    [
        EmbeddingError("network failed", retryable=True),
        EmbeddingRepositoryError(
            "provider disabled",
            code="EMBEDDING_PROVIDER_UNAVAILABLE",
            retryable=True,
        ),
        OperationalError("SELECT 1", {}, RuntimeError("database unavailable")),
    ],
)
def test_transient_failure_is_acked_for_beat_retry(monkeypatch, error):
    """确认瞬时失败按可重试返回并交给 beat 重试。"""
    entity_id = uuid.uuid4()
    session = _Session()
    monkeypatch.setattr(task_module, "SyncSessionLocal", lambda: nullcontext(session))
    monkeypatch.setattr(
        task_module,
        "record_embedding_refresh_failure",
        lambda *_args, **_kwargs: pytest.fail("transient failure must not persist"),
    )

    def fail(_session, _entity_id):
        raise error

    result = task_module._dispatch_embedding_refresh(
        raw_id=str(entity_id),
        owner="candidate",
        scope_loader=lambda _session, _entity_id: _scope(entity_id, candidate=True),
        refresh=fail,
    )

    assert result["status"] == "retry_later"
    assert result["error"]["retryable"] is True
    assert session.rollbacks == 2


def test_invalid_entity_id_returns_terminal_ack():
    """确认非法实体 id 直接终结返回，不写持久化错误。"""
    result = task_module._dispatch_embedding_refresh(
        raw_id="not-a-uuid",
        owner="question",
        scope_loader=lambda *_args: pytest.fail("scope lookup must not run"),
        refresh=lambda *_args: pytest.fail("refresh must not run"),
    )

    assert result["status"] == "failed"
    assert result["error"]["code"] == "EMBEDDING_ENTITY_ID_INVALID"
    assert result["error"]["persisted"] is False


def test_invalid_snapshot_persists_scope_carried_by_repository_error(monkeypatch):
    """确认快照非法时按仓库错误携带的范围持久化失败。"""
    entity_id = uuid.uuid4()
    scope = _scope(entity_id, candidate=True)
    session = _Session()
    persisted = []
    monkeypatch.setattr(task_module, "SyncSessionLocal", lambda: nullcontext(session))
    monkeypatch.setattr(
        task_module,
        "record_embedding_refresh_failure",
        lambda _session, saved_scope, **_error: (
            persisted.append(saved_scope) or object()
        ),
    )

    def invalid_scope(_session, _entity_id):
        raise EmbeddingRepositoryError(
            "embedding stage snapshot is invalid",
            code="EMBEDDING_SNAPSHOT_INVALID",
            retryable=False,
            scope=scope,
        )

    result = task_module._dispatch_embedding_refresh(
        raw_id=str(entity_id),
        owner="candidate",
        scope_loader=invalid_scope,
        refresh=lambda *_args: pytest.fail("refresh must not run"),
    )

    assert result["status"] == "failed"
    assert result["error"]["code"] == "EMBEDDING_SNAPSHOT_INVALID"
    assert result["error"]["persisted"] is True
    assert persisted == [scope]


class _Session:
    def __init__(self):
        self.rollbacks = 0

    def rollback(self):
        """累加回滚次数。"""
        self.rollbacks += 1


def _scope(entity_id, *, candidate=False):
    return EmbeddingRefreshScope(
        question_id=None if candidate else entity_id,
        candidate_id=entity_id if candidate else None,
        binding_id=uuid.uuid4(),
        provider_revision_id=uuid.uuid4(),
        embedding_version="question-v1:binding:test",
        content_fingerprint="a" * 64,
    )


# ------------------------------------------------------- 候选向量补偿写回竞态


class _EmptyScalars:
    def all(self) -> list[object]:
        return []


class _FakeSession:
    """只实现 refresh_candidate_embedding 用到的会话表面。"""

    def __init__(self, *, job, candidate, binding, embeddings=None):
        self.job = job
        self.candidate = candidate
        self.binding = binding
        self.embeddings = list(embeddings or [])
        self.executed: list[object] = []
        self.commits = 0
        self.rollbacks = 0

    def scalar(self, statement):
        entity = statement.column_descriptions[0].get("entity")
        if entity is ImportJob:
            return self.job
        if entity is QuestionCandidate:
            return self.candidate
        if entity is ModelBinding:
            return self.binding
        if entity is QuestionEmbedding:
            return self.embeddings[0] if self.embeddings else None
        raise AssertionError(f"unexpected scalar entity: {entity!r}")

    def scalars(self, statement):
        return _EmptyScalars()

    def execute(self, statement):
        self.executed.append(statement)

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1

    @contextmanager
    def no_autoflush(self):
        yield


def _snapshot() -> EmbeddingBindingSnapshot:
    return EmbeddingBindingSnapshot(
        binding_id=uuid.uuid4(),
        binding_config_version=1,
        provider_revision_id=uuid.uuid4(),
        provider_revision_version=1,
        model_name="test-embedding-model",
        embedding_version="test-embedding-v1",
        api_path="/embeddings",
        max_input_tokens=8192,
        batch_token_budget=16384,
        batch_size=8,
        max_concurrency=1,
        timeout_seconds=30,
        max_attempts=2,
    )


def _vector() -> list[float]:
    return [0.0] * 1024


def _embedding_fixture(*, status=ImportJobStatus.succeeded):
    snapshot = _snapshot()
    job = ImportJob(
        id=uuid.uuid4(),
        status=status,
        retry_count=0,
        stage_states={},
        stage_inputs={"embedding_binding_snapshot": snapshot.to_stage_state()},
    )
    candidate = QuestionCandidate(
        id=uuid.uuid4(),
        import_job_id=job.id,
        question_type=QuestionType.choice,
        stem_text="stem text",
        options_json=None,
        formulas=None,
        content_fingerprint="fingerprint-1",
        embedding_status="stale",
    )
    candidate.embedding_trace_id = candidate.id.hex
    binding = SimpleNamespace(
        id=snapshot.binding_id,
        embedding_version=snapshot.embedding_version,
        embedding_namespace_state="trusted",
    )
    return snapshot, job, candidate, binding


def _refresh(*, mutate):
    _snapshot_obj, job, candidate, binding = _embedding_fixture()
    session = _FakeSession(job=job, candidate=candidate, binding=binding)

    def embed(_text, _snapshot):
        if mutate is not None:
            mutate(session)
        return _vector()

    changed = refresh_candidate_embedding(session, candidate.id, embed=embed)
    return changed, session, job, candidate


@pytest.mark.parametrize(
    "mutate",
    [
        pytest.param(
            lambda session: setattr(session.job, "status", ImportJobStatus.queued),
            id="job-requeued",
        ),
        pytest.param(
            lambda session: setattr(
                session.job,
                "stage_states",
                {"embedding": {"status": "running"}},
            ),
            id="embedding-stage-running",
        ),
        pytest.param(
            lambda session: setattr(session.job, "retry_count", 1),
            id="job-generation-bumped",
        ),
        pytest.param(
            lambda session: setattr(
                session.job,
                "stage_inputs",
                {
                    "embedding_binding_snapshot": {
                        **session.job.stage_inputs["embedding_binding_snapshot"],
                        "model_name": "another-embedding-model",
                    }
                },
            ),
            id="binding-snapshot-changed",
        ),
        pytest.param(
            lambda session: setattr(session.candidate, "stem_text", "edited stem"),
            id="candidate-content-changed",
        ),
        pytest.param(
            lambda session: setattr(session.candidate, "content_fingerprint", "fingerprint-2"),
            id="candidate-fingerprint-changed",
        ),
        pytest.param(
            lambda session: session.embeddings.append(object()),
            id="current-embedding-appeared",
        ),
    ],
)
def test_candidate_embedding_discards_stale_result_after_outbound_call(mutate):
    changed, session, _job, candidate = _refresh(mutate=mutate)

    assert changed is False
    assert session.executed == []
    assert session.commits == 0
    assert candidate.embedding_status == "stale"


def test_candidate_embedding_writes_result_when_nothing_changed():
    changed, session, _job, candidate = _refresh(mutate=None)

    assert changed is True
    assert len(session.executed) == 1
    assert session.commits == 1
    assert candidate.embedding_status == "succeeded"
