"""真实隔离 Session 的整卷→裁剪→复用/兜底→第二审；外部 HTTP 全替身。"""
import asyncio
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import uuid

from cryptography.fernet import Fernet
import pytest
from sqlalchemy import select

from app.config import settings
from app.models import (
    CandidateStatus,
    ImportJob,
    ImportJobStatus,
    ModelBinding,
    ModelProvider,
    PaperQuestion,
    QuestionCandidate,
)
from app.pipeline.mineru_client import MinerUResult
from app.services.imports import mineru_reuse as reuse
from app.services.imports.recognition import REUSE_POLICY, REUSE_VERSION, freeze_region_selection
from app.services.imports.reuse_versions import BLOCK_FIELDS_VERSION
from app.services.imports.region_review import region_detail, confirm_regions, reopen_regions
from app.services.imports.stages.extract import run_extracting_questions
from app.services.imports.stages.layout import run_locating_questions
from app.services.imports.stages.mineru import run_mineru
from app.services.imports.stages.embed import run_embedding
from app.services.imports.stages.route import run_route
from app.services.questions.source_review import approval_blockers
from app.services.questions.regeneration import run_regeneration
from app.services.imports.stages.prepare_pdf import ImportStageSuperseded
from tests import mineru_region_fixtures
from tests.conftest import TestSessionLocal
from tests.mineru_region_fixtures import ADMIN, FakeMinerUClient, RecordingGateway, _snapshot, confirm_kwargs, install_gateway, mineru_result, seed_region_job
from tests.snapshot_support import (
    DbStorageSnapshot,
    capture_db_and_storage_snapshot,
    restore_db_and_storage_snapshot,
)

_DEFAULT_STANDARD_PDF = mineru_region_fixtures.standard_pdf
_FALLBACK_FERNET_KEY = Fernet.generate_key().decode()
_READY_SNAPSHOT_CACHE: dict[str, DbStorageSnapshot] = {}


@pytest.fixture
def sessions(clean_business_tables, sync_session_factory):
    """复用共享 NullPool 同步会话工厂并保持与外部导入方的 clean_business_tables 兼容。"""
    return sync_session_factory


class Gateway(RecordingGateway):
    def __init__(self):
        super().__init__()
        self.text_calls = []

    async def chat(self, **kwargs):
        messages = kwargs.get("messages") or []
        if isinstance(messages[0].get("content"), str) and "只整理下面" in messages[0]["content"]:
            import json
            source = json.loads(messages[1]["content"])
            self.text_calls.append(source)
            raw = structured(source)
            return {"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(raw, ensure_ascii=False)}}]}
        return await super().chat(**kwargs)

    async def embed(self, **kwargs):
        # Reused source text is intentionally now embedded, unlike the old visual
        # fixture which prohibited OCR body text from reaching this stage.
        from app.clients.embedding_constants import EMBEDDING_DIMENSION
        self.embed_calls += 1
        return {"data": [{"index": i, "embedding": [1.0] + [0.0] * (EMBEDDING_DIMENSION - 1)} for i, _ in enumerate(kwargs["input_texts"])]}


def structured(source):
    return {"question_key": source["question_key"], "question_no": source.get("question_no"), "stem_markdown": "\n".join(p["markdown"] for p in source["parts"]), "options": [], "answer": "", "solution": "", "formulas": [], "figure_refs": [], "source_refs": {"stem_markdown": [p["part_id"] for p in source["parts"]], "answer": [], "solution": []}, "problems": []}


def ready(session, tmp_path, monkeypatch):
    storage_root = tmp_path / "storage"
    monkeypatch.setattr(settings, "STORAGE_ROOT", storage_root)
    if not (settings.MODEL_SECRET_ENCRYPTION_KEY or "").strip():
        monkeypatch.setattr(settings, "MODEL_SECRET_ENCRYPTION_KEY", _FALLBACK_FERNET_KEY)
    current_key = str(settings.MODEL_SECRET_ENCRYPTION_KEY or "")
    gateway = Gateway()
    install_gateway(monkeypatch, gateway)
    monkeypatch.setattr("app.services.imports.recognition_execution.get_model_http_gateway", lambda: gateway)

    is_clean_default = (
        mineru_region_fixtures.standard_pdf is _DEFAULT_STANDARD_PDF
        and session.scalar(select(ImportJob.id).limit(1)) is None
        and session.scalar(select(ModelProvider.id).limit(1)) is None
    )
    cached = _READY_SNAPSHOT_CACHE.get(current_key) if is_clean_default else None
    if cached is not None:
        meta = restore_db_and_storage_snapshot(session, storage_root, cached)
        seeded = meta["seeded"]
        job = session.get(ImportJob, seeded["job_id"])
        whole = FakeMinerUClient(mineru_result(tmp_path))
        whole.submit_calls = 1
        whole.poll_calls = 1
        whole.submitted_names = list(meta["submitted_names"])
        return job, seeded, gateway, whole

    seeded = seed_region_job(session, settings.STORAGE_ROOT)
    job = session.get(ImportJob, seeded["job_id"])
    binding = session.get(ModelBinding, uuid.UUID(job.stage_inputs["extract_binding"]["binding_id"]))
    previous = session.get(ImportJob, seeded["old_job_id"])
    previous.created_at = job.created_at - timedelta(seconds=1)
    job.stage_inputs = {**job.stage_inputs, "extract_binding": _snapshot(binding, operation="question_extract_text", images=False), "recognition_mode": "mineru_llm", "reuse_policy": REUSE_POLICY, "reuse_extraction_version": REUSE_VERSION, "review_mode": "manual", "source_edition": "student"}
    session.commit()
    whole = FakeMinerUClient(mineru_result(tmp_path))
    run_mineru(session, job.id, client=whole)
    run_locating_questions(session, job.id)
    session.refresh(job)
    assert job.status == ImportJobStatus.awaiting_region_review
    assert not gateway.text_calls
    detail = region_detail(session, job.id, ADMIN)
    confirm_regions(session, job.id, detail["revision"], [], ADMIN, **confirm_kwargs(detail))
    if is_clean_default and current_key not in _READY_SNAPSHOT_CACHE:
        _READY_SNAPSHOT_CACHE[current_key] = capture_db_and_storage_snapshot(
            session,
            storage_root,
            encryption_key=current_key,
            metadata={
                "seeded": seeded,
                "submitted_names": list(whole.submitted_names),
            },
        )
    return job, seeded, gateway, whole


def active(session, job):
    return list(session.scalars(select(QuestionCandidate).where(QuestionCandidate.import_job_id == job.id, QuestionCandidate.status != CandidateStatus.superseded).order_by(QuestionCandidate.source_order)))


def test_real_pipeline_reuses_with_zero_per_question_ocr_or_vision(sessions, tmp_path, monkeypatch):
    with sessions() as session:
        job, seeded, gateway, whole = ready(session, tmp_path, monkeypatch)
        monkeypatch.setattr(reuse, "reparse_content", lambda *a, **k: pytest.fail("normal path invoked per-question OCR"))
        run_extracting_questions(session, job.id)
        assert len(gateway.text_calls) == 2 and gateway.vision_calls == 0
        assert whole.submit_calls == 1
        rows = active(session, job)
        assert all(r.split_evidence["reuse"]["status"] == "whole_reused" for r in rows)
        assert all(r.status == CandidateStatus.review_required for r in rows)
        run_embedding(session, job.id)
        run_route(session, job.id)
        session.refresh(job)
        assert job.stage_outputs["question_review"]["status"] == "pending"
        assert [x.question_id for x in session.scalars(select(PaperQuestion).where(PaperQuestion.paper_id == seeded["paper_id"]).order_by(PaperQuestion.source_order))] == seeded["old_question_ids"]
        reopened = reopen_regions(session, job.id, job.stage_outputs["regions"]["revision"], ADMIN)
        confirm_regions(session, job.id, reopened["revision"], [], ADMIN, **confirm_kwargs(reopened))
        run_extracting_questions(session, job.id)
        assert len(gateway.text_calls) == 2
        assert [r.id for r in active(session, job)] == [r.id for r in rows]


@pytest.mark.parametrize("failed", [False, True])
def test_one_fallback_only_and_keep_successful_peer(sessions, tmp_path, monkeypatch, failed):
    with sessions() as session:
        job, _, gateway, _ = ready(session, tmp_path, monkeypatch)
        original = reuse.extract_content
        def mapping(bundle, *args, **kwargs):
            if bundle["question_key"] == "q0002":
                raise reuse.ReuseUnavailable("REUSE_BLOCK_MISSING", "没有可靠块引用")
            return original(bundle, *args, **kwargs)
        monkeypatch.setattr(reuse, "extract_content", mapping)
        class Client:
            submits = 0
            async def submit_file(self, path, **kwargs):
                self.submits += 1
                assert path.read_bytes().startswith(b"%PDF")
                if failed:
                    raise TimeoutError("external secret must not be shown")
                return "test-batch"
            async def poll_result(self, batch, directory, **kwargs):
                return MinerUResult(batch_id=batch, full_md="2. 只来自本题确认图片")
        client = Client()
        reuse.run_reuse_extract(session, job.id, client=client)
        rows = active(session, job)
        assert len(rows) == 2 and client.submits == 1
        assert rows[0].split_evidence["reuse"]["status"] == "whole_reused"
        assert rows[1].split_evidence["reuse"]["status"] == ("reparse_failed" if failed else "reparse_completed")
        if failed:
            assert "missing_stem" in approval_blockers(rows[1])
            assert "secret" not in rows[1].split_evidence["reuse"]["reason"]
        run_embedding(session, job.id)
        run_route(session, job.id)
        session.refresh(job)
        assert job.stage_outputs["question_review"]["status"] == "pending"
        reopened = reopen_regions(session, job.id, job.stage_outputs["regions"]["revision"], ADMIN)
        confirm_regions(session, job.id, reopened["revision"], [], ADMIN, **confirm_kwargs(reopened))
        reuse.run_reuse_extract(session, job.id, client=client)
        assert client.submits == 1


def test_all_failed_or_recrop_questions_still_visible_without_automatic_calls(sessions, tmp_path, monkeypatch):
    with sessions() as session:
        job, _, gateway, _ = ready(session, tmp_path, monkeypatch)
        monkeypatch.setattr(reuse, "extract_content", lambda *a, **k: (_ for _ in ()).throw(reuse.ReuseUnavailable("REUSE_CROP_CUT", "裁漏必须退回", recrop=True)))
        monkeypatch.setattr(reuse, "reparse_content", lambda *a, **k: pytest.fail("OCR cannot recover outside confirmed crop"))
        run_extracting_questions(session, job.id)
        rows = active(session, job)
        assert len(rows) == 2 and not gateway.text_calls
        assert all(r.split_evidence["reuse"]["status"] == "needs_recrop" for r in rows)
        run_embedding(session, job.id)
        run_route(session, job.id)
        session.refresh(job)
        assert job.stage_outputs["question_review"]["status"] == "pending"
        assert gateway.embed_calls == 0


def test_annotated_gate_not_invented_answers(sessions, tmp_path, monkeypatch):
    with sessions() as session:
        job, _, gateway, _ = ready(session, tmp_path, monkeypatch)
        job.stage_inputs = {**job.stage_inputs, "source_edition": "annotated"}
        session.commit()
        run_extracting_questions(session, job.id)
        rows = active(session, job)
        assert len(rows) == 2 and len(gateway.text_calls) == 2
        assert all(not r.answer_text and not r.solution_text for r in rows)


def test_concurrent_duplicate_delivery_does_not_reserve_or_call_twice(sessions, tmp_path, monkeypatch):
    with sessions() as session:
        job, _, gateway, _ = ready(session, tmp_path, monkeypatch)
        invokes = []
        def invoke(bundle, content, messages):
            invokes.append(bundle["question_key"])
            with sessions() as other:
                run_extracting_questions(other, job.id, extractor=lambda *a: pytest.fail("second worker acquired live lease"))
            return structured({"question_key": bundle["question_key"], "question_no": bundle.get("question_no"), **content})
        run_extracting_questions(session, job.id, extractor=invoke)
        assert invokes == ["q0001", "q0002"]


def test_recovery_after_reserved_submit_never_resubmits(sessions, tmp_path, monkeypatch):
    with sessions() as session:
        job, _, _, _ = ready(session, tmp_path, monkeypatch)
        monkeypatch.setattr(reuse, "extract_content", lambda *a, **k: (_ for _ in ()).throw(reuse.ReuseUnavailable("REUSE_BLOCK_MISSING", "missing")))
        calls = []
        def interrupted(*args, **kwargs):
            calls.append(1)
            raise SystemExit("simulated process crash")
        monkeypatch.setattr(reuse, "reparse_content", interrupted)
        with pytest.raises(SystemExit):
            run_extracting_questions(session, job.id)
        session.refresh(job)
        states = deepcopy(job.stage_states)
        states["extracting_questions"]["attempt_expires_at"] = (datetime.now(timezone.utc) - timedelta(seconds=10)).isoformat()
        job.stage_states = states
        session.commit()
        monkeypatch.setattr(reuse, "reparse_content", lambda *a, **k: pytest.fail("already occupied submission"))
        # Only first key was reserved before the crash; suppress the peer here so
        # the assertion specifically fences resumed q0001 rather than new work.
        monkeypatch.setattr(reuse, "reparse_content", lambda db, job, bundle, **k: ({"parts": [{"part_id": bundle["parts"][0]["part_id"], "role": "question", "markdown": "题2"}]} if bundle["question_key"] == "q0002" else pytest.fail("resubmitted q1")))
        run_extracting_questions(session, job.id)
        assert len(calls) == 1
        assert active(session, job)[0].split_evidence["reuse"]["code"] == "REUSE_CALL_OCCUPIED"


def test_late_text_after_cancel_cannot_publish(sessions, tmp_path, monkeypatch):
    with sessions() as session:
        job, _, _, _ = ready(session, tmp_path, monkeypatch)
        def late(bundle, content, messages):
            with sessions() as other:
                current = other.get(ImportJob, job.id, with_for_update=True)
                current.cancel_requested = True
                other.commit()
            return structured({"question_key": bundle["question_key"], "question_no": bundle.get("question_no"), **content})
        with pytest.raises(ImportStageSuperseded):
            run_extracting_questions(session, job.id, extractor=late)
        assert active(session, job) == []


def test_explicit_reparse_request_id_outbox_and_new_pending_candidate(sessions, tmp_path, monkeypatch):
    with sessions() as session:
        job, _, _, _ = ready(session, tmp_path, monkeypatch)
        from tests.test_visual_reparse import seed_vision, preview
        seed_vision(session, job)
        run_extracting_questions(session, job.id)
        run_embedding(session, job.id)
        run_route(session, job.id)
        row = active(session, job)[0]
        candidate_id = row.id
        operation_id = uuid.uuid4()
        from app.api.reviews import reparse_candidate
        from app.schemas.candidates import ReparseCandidate
        body = ReparseCandidate(version=row.version, bundle_hash=row.split_evidence["bundle_hash"], content_hash=row.split_evidence["content_hash"], operation_id=operation_id, configuration_hash=preview(candidate_id)["configuration_hash"])
        deliveries = []
        monkeypatch.setattr("app.api.reviews.dispatch_regeneration", lambda *args: deliveries.append(args))
        async def queue_twice():
            async with TestSessionLocal() as db:
                await reparse_candidate(candidate_id, body, ADMIN, db)
            async with TestSessionLocal() as db:
                await reparse_candidate(candidate_id, body, ADMIN, db)
        asyncio.run(queue_twice())
        assert len(deliveries) == 1
        monkeypatch.setattr(reuse, "reparse_content", lambda *a, **kw: pytest.fail("人工重解析不得调用 MinerU"))
        outcome = run_regeneration(session, candidate_id, str(operation_id))
        assert outcome["status"] == "completed", outcome
        child = session.get(QuestionCandidate, uuid.UUID(outcome["candidate_id"]))
        assert child.status == CandidateStatus.review_required
        assert child.split_evidence["reuse"]["status"] == "vision_reparse_completed"
        assert run_regeneration(session, candidate_id, str(operation_id))["status"] == "completed"
        assert str(operation_id) in child.split_evidence["reparse_operations"]
        async def replay_on_successor():
            async with TestSessionLocal() as db:
                replay = ReparseCandidate(version=child.version, bundle_hash=child.split_evidence["bundle_hash"], content_hash=child.split_evidence["content_hash"], operation_id=operation_id)
                await reparse_candidate(child.id, replay, ADMIN, db)
        asyncio.run(replay_on_successor())
        assert len(deliveries) == 1


def test_legacy_reuse_freeze_needs_only_layout_binding_and_block_fields_version(sessions, tmp_path, monkeypatch):
    """历史复用路线（reuse_strategy=True）只冻结定位绑定与块角色组装版本，不冻结文本绑定。

    这是保留的兼容构造能力：新默认自动 AI 审核已不再走这条路线（见 test_ai_review_config.py）。
    """
    with sessions() as session:
        job, _, _, _ = ready(session, tmp_path, monkeypatch)
        monkeypatch.setattr(settings, "MINERU_REGION_ENABLED", True)
        monkeypatch.setattr(settings, "MINERU_TOKEN", "offline-test")
        async def freeze():
            async with TestSessionLocal() as db:
                return await freeze_region_selection(db, "mineru_llm", version="mineru-region-v1", source_edition="student", reuse_strategy=True)
        selection = asyncio.run(freeze())
        assert selection["reuse_policy"] == REUSE_POLICY
        assert selection["reuse_extraction_version"] == BLOCK_FIELDS_VERSION
        assert "extract_binding" not in selection
        assert "recognition_review" not in selection

def test_fallback_cannot_silently_drop_unavailable_figures(sessions, tmp_path, monkeypatch):
    with sessions() as session:
        job, _, gateway, _ = ready(session, tmp_path, monkeypatch)
        original = reuse.extract_content
        def mapping(bundle, *args, **kwargs):
            if bundle["question_key"] == "q0002":
                raise reuse.ReuseUnavailable("REUSE_RESOURCE_MISSING", "配图缺失")
            return original(bundle, *args, **kwargs)
        monkeypatch.setattr(reuse, "extract_content", mapping)
        class Client:
            calls = 0
            async def submit_file(self, path, **kwargs):
                self.calls += 1
                return "one"
            async def poll_result(self, batch, directory, **kwargs):
                return MinerUResult(batch_id=batch, full_md="单题OCR未提供配图")
        client = Client()
        reuse.run_reuse_extract(session, job.id, client=client)
        rows = active(session, job)
        assert client.calls == 1
        assert len(gateway.text_calls) == 1
        assert rows[1].split_evidence["reuse"]["code"] == "REPARSE_RESOURCE_MISSING"
        assert "missing_stem" in approval_blockers(rows[1])
