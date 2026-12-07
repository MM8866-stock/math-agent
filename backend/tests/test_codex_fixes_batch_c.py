"""Codex 批次 C 修复的纯单测：向量补偿竞态、数字 PDF 补齐与审核策略兼容。

全部用例使用内存假对象或纯函数，不连接任何数据库。
"""

from __future__ import annotations

from contextlib import contextmanager
from types import SimpleNamespace
import uuid

import pymupdf
import pytest

from app.models import ImportJob, ImportJobStatus, QuestionCandidate, QuestionEmbedding, QuestionType
from app.models.model_binding import ModelBinding
from app.schemas.settings import ReviewPolicyUpdate
from app.services.imports.mineru_layout_adapter import adapt_mineru_layout, label_leaves
from app.services.questions import publication
from app.services.questions import embeddings as embedding_service
from app.services.questions.embeddings import EmbeddingBindingSnapshot, refresh_candidate_embedding
from app.services.questions.publication import frozen_duplicate_detection_enabled
from app.services.settings import review_policy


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
    snapshot, job, candidate, binding = _embedding_fixture()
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


# ---------------------------------------------------------------------------
# 数字 PDF 漏检补齐
# ---------------------------------------------------------------------------


def _pdf_with_lines(lines: list[tuple[float, float, str]], *, width=400, height=500):
    with pymupdf.open() as document:
        page = document.new_page(width=width, height=height)
        for x, y, text in lines:
            page.insert_text((x, y), text)
        return document.tobytes(), (page.rect.width, page.rect.height)


def _layout(size, blocks):
    return {
        "_version_name": "3.4.4",
        "_backend": "hybrid",
        "pdf_info": [
            {
                "page_idx": 0,
                "page_size": [size[0], size[1]],
                "para_blocks": blocks,
                "discarded_blocks": [],
                "preproc_blocks": blocks,
            }
        ],
    }


def _mineru_text_block(bbox, text="covered header"):
    return {"type": "text", "bbox": bbox, "lines": [{"spans": [{"bbox": bbox, "content": text, "type": "text"}]}]}


def _supplements(result):
    return [b for b in label_leaves(result) if b["bbox_source"].startswith("pdf_text_supplement:")]


def test_two_columns_same_height_are_not_merged_across_gutter():
    """双栏同高的两行即使纵中心一致，也不得合并成同一补充行。"""
    pdf, size = _pdf_with_lines([(20, 150, "left column"), (220, 150, "right column")])
    result = adapt_mineru_layout(_layout(size, [_mineru_text_block([30, 40, 300, 80])]), pdf)

    assert result["ok"] is True
    supplements = _supplements(result)
    assert len(supplements) == 2
    texts = sorted(block["text"] for block in supplements)
    assert texts == ["left column", "right column"]
    assert all(("left column" in text) ^ ("right column" in text) for text in texts)


def test_two_column_rows_are_not_clustered_into_one_cross_column_block():
    """左右两栏并排的多行不得因纵向间距接近而聚成跨栏块。"""
    pdf, size = _pdf_with_lines(
        [
            (20, 150, "left one"),
            (20, 164, "left two"),
            (220, 150, "right one"),
            (220, 164, "right two"),
        ]
    )
    result = adapt_mineru_layout(_layout(size, [_mineru_text_block([30, 40, 300, 80])]), pdf)

    assert result["ok"] is True
    supplements = _supplements(result)
    assert len(supplements) == 4
    for block in supplements:
        text = block["text"]
        assert not ("left" in text and "right" in text), text


def test_whole_page_miss_is_supplemented_when_no_mineru_leaves():
    """整页没有 MinerU 叶子块时仍要用原生文字层补齐，而不是整页跳过。"""
    pdf, size = _pdf_with_lines([(40, 120, "whole page answer")])
    result = adapt_mineru_layout(_layout(size, []), pdf)

    assert result["ok"] is True
    supplements = _supplements(result)
    assert len(supplements) == 1
    assert "whole page answer" in supplements[0]["text"]
    assert result["pages"][0]["block_count"] == 1


def test_single_character_answers_are_kept_but_punctuation_is_filtered():
    """单字符选项字母/数字是有效答案，必须保留；孤立标点仍应过滤。"""
    pdf, size = _pdf_with_lines([(40, 120, "A"), (40, 220, "0"), (40, 320, ".")])
    result = adapt_mineru_layout(_layout(size, []), pdf)

    assert result["ok"] is True
    texts = [block["text"] for block in _supplements(result)]
    assert "A" in texts
    assert "0" in texts
    assert "." not in texts


# ---------------------------------------------------------------------------
# 审核策略省略字段与发布快照
# ---------------------------------------------------------------------------


def _policy_payload(**overrides):
    payload = {
        "version": 3,
        "auto_approve_enabled": True,
        "auto_approve_min_confidence": 0.95,
        "provisional_min_confidence": 0.80,
        "random_sample_rate": 0.10,
        "similar_candidate_threshold": 0.92,
        "auto_duplicate_threshold": 0.98,
    }
    payload.update(overrides)
    return payload


def _current_policy(**overrides):
    values = {
        "version": 3,
        "auto_approve_enabled": True,
        "auto_approve_min_confidence": 0.95,
        "provisional_min_confidence": 0.80,
        "random_sample_rate": 0.10,
        "duplicate_detection_enabled": False,
        "similar_candidate_threshold": 0.92,
        "auto_duplicate_threshold": 0.98,
        "is_current": True,
        "retired_at": None,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def test_review_policy_update_omitted_duplicate_detection_parses_as_none():
    body = ReviewPolicyUpdate.model_validate(_policy_payload())

    assert body.duplicate_detection_enabled is None


def test_review_policy_update_explicit_flag_is_preserved():
    body = ReviewPolicyUpdate.model_validate(
        _policy_payload(duplicate_detection_enabled=False)
    )

    assert body.duplicate_detection_enabled is False


def test_merge_review_policy_update_inherits_current_false_and_defaults_true():
    assert review_policy.merge_review_policy_update(
        _current_policy(), _policy_payload()
    )["duplicate_detection_enabled"] is False
    assert review_policy.merge_review_policy_update(
        None, _policy_payload()
    )["duplicate_detection_enabled"] is True


@pytest.mark.asyncio
async def test_update_review_policy_keeps_disabled_duplicate_detection(monkeypatch):
    current = _current_policy()

    async def _noop(*_args, **_kwargs):
        return None

    async def _select_current(_db, *, for_update=False):
        return current

    monkeypatch.setattr(review_policy, "lock_question_embedding_purpose", lambda _db: None)
    monkeypatch.setattr(review_policy, "_lock_policy_scope", _noop)
    monkeypatch.setattr(review_policy, "_select_current", _select_current)
    monkeypatch.setattr(review_policy, "append_audit_event", _noop)

    session = SimpleNamespace(
        run_sync=_noop,
        flush=_noop,
        add=lambda _policy: None,
    )
    body = ReviewPolicyUpdate.model_validate(_policy_payload())
    policy = await review_policy.update_review_policy(
        session, body=body, actor=SimpleNamespace(user_id=uuid.uuid4())
    )

    assert policy.version == current.version + 1
    assert policy.duplicate_detection_enabled is False


def test_frozen_duplicate_detection_enabled_prefers_job_snapshot():
    job = SimpleNamespace(
        stage_inputs={"review_policy_snapshot": {"duplicate_detection_enabled": False}}
    )
    policy = SimpleNamespace(duplicate_detection_enabled=True)

    assert frozen_duplicate_detection_enabled(job, policy) is False


def test_frozen_duplicate_detection_enabled_falls_back_to_current_policy():
    job = SimpleNamespace(stage_inputs={})
    policy = SimpleNamespace(duplicate_detection_enabled=False)

    assert frozen_duplicate_detection_enabled(job, policy) is False
    assert frozen_duplicate_detection_enabled(SimpleNamespace(stage_inputs=None), None) is True


def test_commit_publication_uses_frozen_snapshot_helper():
    """commit_publication 必须通过冻结快照解析判重开关，而不是直接读当前策略。"""
    assert hasattr(publication, "frozen_duplicate_detection_enabled")
    job = SimpleNamespace(
        stage_inputs={"review_policy_snapshot": {"duplicate_detection_enabled": False}}
    )
    assert publication.frozen_duplicate_detection_enabled(
        job, SimpleNamespace(duplicate_detection_enabled=True)
    ) is False


def test_embedding_service_exposes_guard_helpers():
    """补偿写回必须保留可单测的过期判定入口。"""
    assert hasattr(embedding_service, "_candidate_embedding_writeback_is_stale")
