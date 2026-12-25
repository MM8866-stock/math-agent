"""组卷网「先导原题 → 后台按日配额自动慢补解析」纯单测与 PostgreSQL 集成测试。

全套测试仅注入假 fetcher / 假模型网关 / 假 MinerU 定位 / 假 AI 审核，
严禁向 zujuan.xkw.com 或真实大模型网关发起任何网络请求。
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import hashlib
import json
from types import SimpleNamespace
import uuid

import fitz
import pytest
from cryptography.fernet import Fernet
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from app.api.dependencies import Identity, UserRole
from app.clients.split_constants import VISION_PURPOSE
from app.config import settings
from app.models import (
    CandidateStatus,
    File,
    ImportBatch,
    ImportJob,
    ImportJobStage,
    ImportJobStatus,
    ImportJobType,
    ModelBinding,
    ModelBindingStatus,
    ModelProvider,
    ModelProviderModel,
    ModelProviderRevision,
    Paper,
    PaperQuestion,
    ProcessingArtifact,
    Question,
    QuestionCandidate,
    QuestionSolutionSource,
    ZjwSolutionBackfillConfig,
    ZjwSolutionBackfillRun,
)
from app.services.imports.ai_review_contract import review_echo_token
from app.services.imports.ai_review_transcription_v7 import TRANSCRIPTION_V7_SCHEMA
from app.services.imports.artifacts import get_or_create_artifact
from app.services.imports.limits import MAX_ASSET_BYTES
from app.services.imports.recognition import PIPELINE_ZJW_QUESTION
from app.services.questions.fingerprint import question_fingerprint
from app.services.questions.review import approve_candidate, update_candidate
from app.services.questions.source_review import content_hash_of
from app.services.zjw import question_llm as pipeline
from app.services.zjw import solution_backfill as backfill_svc
from app.services.zjw.question_fetch import ZjwQuestionFetchError
from app.services.zjw.restrictions import KNOWN_RATE_LIMIT_ANSWER_IMAGE_SHA256
from app.services.zjw.solution_backfill import (
    _build_updated_bundle,
    count_backfill_backlog,
    current_quota_date,
    find_next_backfill_candidate,
    get_backfill_config,
    get_backfill_status,
    reset_backfill_circuit,
    run_backfill_tick,
    sync_backfilled_published_question,
    update_backfill_config,
)
from app.services.zjw.solution_figure_detection import (
    SOLUTION_FIGURE_FIELD,
    ZJW_SOLUTION_CROP,
)
from app.tasks.celery_app import build_beat_schedule, celery_app
from app.utils.errors import BusinessError
from tests.conftest import TEST_DB_SYNC_URL, USER_ID

URL_PAPER_1 = "https://zujuan.xkw.com/11p123.html"
URL_PAPER_2 = "https://zujuan.xkw.com/11p456.html"
DETAIL_456 = "https://zujuan.xkw.com/11q456.html"
DETAIL_789 = "https://zujuan.xkw.com/11q789.html"


def _png(width: int = 40, height: int = 40, *, shade: tuple[float, float, float] | None = None) -> bytes:
    """生成最小合法 PNG 字节。"""
    doc = fitz.open()
    page = doc.new_page(width=width, height=height)
    if shade is not None:
        page.draw_rect(fitz.Rect(0, 0, width, height), color=shade, fill=shade)
    raw = page.get_pixmap().tobytes("png")
    doc.close()
    return raw


def _zjw_paper_html(bank: str, qid: str, title: str = "样例试卷") -> str:
    return f"""
    <main class="page exam-detail">
      <h2><span class="txt">{title}</span></h2>
      <section class="exam-list">
        <div class="sec-item">
          <h4 class="sec-title"><span>一、解答题</span></h4>
          <div class="sec-list">
            <div class="tk-quest-item quesroot" bankid="{bank}" questionid="{qid}">
              <div class="msg-box">
                <div class="left-msg">
                  <span class="addi-info"><span class="info-cnt">解答题</span></span>
                </div>
              </div>
              <div class="wrapper quesdiv">
                <div class="exam-item__cnt">1. 已知 $x>0$，求最大值。</div>
                <a data-btn-type="quesDetail" href="/{bank}q{qid}.html">查看解析</a>
              </div>
            </div>
          </div>
        </div>
      </section>
    </main>
    """


# ------------------------------------------------------------------ 纯单测（不依赖数据库）


def test_current_quota_date_uses_shanghai_timezone():
    """北京时间 23:59 与次日 00:00（UTC 15:59 与 16:00）准确切分单日配额口径。"""
    before_midnight_utc = datetime(2026, 12, 14, 15, 59, tzinfo=timezone.utc)
    after_midnight_utc = datetime(2026, 12, 14, 16, 0, tzinfo=timezone.utc)

    assert current_quota_date(before_midnight_utc).isoformat() == "2026-12-14"
    assert current_quota_date(after_midnight_utc).isoformat() == "2026-12-15"


def test_backfill_config_model_defaults_and_constraints():
    """慢补全局配置默认暂停（enabled=False）且单日上限默认及最高为 1000 题。"""
    cols = ZjwSolutionBackfillConfig.__table__.columns
    assert cols["enabled"].default.arg is False
    assert cols["daily_limit"].default.arg == 1000
    assert cols["min_interval_seconds"].default.arg == 25
    assert cols["max_interval_seconds"].default.arg == 45
    assert cols["cooldown_hours"].default.arg == 24
    constraint_names = {c.name for c in ZjwSolutionBackfillConfig.__table__.constraints}
    assert "ck_zjw_backfill_config_daily_limit" in constraint_names
    assert "ck_zjw_backfill_config_singleton" in constraint_names


def test_build_updated_bundle_preserves_stem_and_strips_old_solution_crops():
    """更新题包仅替换 answer 片段并剥离旧派生解析裁图，题干片段与原配图资产保持完整。"""
    stem_asset_id = str(uuid.uuid4())
    old_crop_asset_id = str(uuid.uuid4())
    new_answer_art = SimpleNamespace(id=uuid.uuid4())
    job = SimpleNamespace(
        stage_outputs={
            "zjw_questions": {
                "questions": {
                    "q0001": {
                        "bundle": {
                            "source_type": "zjw_question",
                            "question_key": "q0001",
                            "question_no": "1",
                            "parts": [
                                {
                                    "part_id": "stem",
                                    "role": "question",
                                    "page_no": None,
                                    "rect": None,
                                    "image_sha256": "11" * 32,
                                    "image_artifact_id": str(uuid.uuid4()),
                                },
                                {
                                    "part_id": "answer",
                                    "role": "answer_solution",
                                    "page_no": None,
                                    "rect": None,
                                    "image_sha256": next(iter(KNOWN_RATE_LIMIT_ANSWER_IMAGE_SHA256)),
                                    "image_artifact_id": str(uuid.uuid4()),
                                },
                            ],
                            "figure_assets": [
                                {
                                    "figure_id": "q0001-f0001",
                                    "source_part_id": "stem",
                                    "artifact_id": stem_asset_id,
                                    "sha256": "22" * 32,
                                    "kind": "figure",
                                },
                                {
                                    "figure_id": "solution-crop-001",
                                    "source_part_id": "answer",
                                    "artifact_id": old_crop_asset_id,
                                    "sha256": "33" * 32,
                                    "kind": ZJW_SOLUTION_CROP,
                                },
                            ],
                            "figure_contract": "strict",
                        }
                    }
                }
            }
        }
    )
    cand = SimpleNamespace(question_no="1")

    new_bundle = _build_updated_bundle(job, cand, "q0001", new_answer_art, "99" * 32)
    assert new_bundle["answer_state"] == "selected"
    assert new_bundle["solution_state"] == "selected"
    assert [p["part_id"] for p in new_bundle["parts"]] == ["stem", "answer"]
    assert new_bundle["parts"][0]["image_sha256"] == "11" * 32
    assert new_bundle["parts"][1]["image_sha256"] == "99" * 32
    assert new_bundle["parts"][1]["image_artifact_id"] == str(new_answer_art.id)
    assert [a["figure_id"] for a in new_bundle["figure_assets"]] == ["q0001-f0001"]
    assert new_bundle["figure_contract"] == "strict"
    assert new_bundle["bundle_hash"] == pipeline.zjw_bundle_hash(new_bundle)


def test_celery_beat_registers_backfill_tick_schedule():
    """Celery Beat 默认每 30 秒注册一次慢补解析周期任务且任务模块已纳入发现列表。"""
    schedule = build_beat_schedule()
    assert "tick-zjw-solution-backfill" in schedule
    assert schedule["tick-zjw-solution-backfill"]["task"] == "app.tasks.tick_zjw_solution_backfill"
    assert schedule["tick-zjw-solution-backfill"]["schedule"] == 30.0
    assert "app.tasks.zjw_solution_backfill_tasks" in celery_app.conf.include


def test_sync_backfilled_published_question_handles_unpublished_and_published(monkeypatch):
    """未发布题目不触发回写；已发布题目补解析通过后原地同步答案、四栏解析、配图与来源。"""
    job_id = uuid.uuid4()
    cand_id = uuid.uuid4()
    question_id = uuid.uuid4()
    artifact_id = uuid.uuid4()
    job = SimpleNamespace(id=job_id)

    sol_fig = {"artifact_id": str(artifact_id), "path": "/api/v1/x", "role": "solution"}
    cand = SimpleNamespace(
        id=cand_id,
        import_job_id=job_id,
        source_order=1,
        question_type="subjective",
        stem_text="原题题干",
        options_json=None,
        answer_text="A",
        analysis_text="新增分析",
        solution_text="新增详解",
        key_point_text="新增点睛",
        notes_text="新增备注",
        formulas=None,
        figures=[sol_fig],
        content_fingerprint="f" * 64,
        split_evidence={
            "question_key": "q0001",
            "bundle_hash": "b" * 64,
            "content_hash": "c" * 64,
            "zjw_solution_backfill": {
                "question_key": "q0001",
                "bundle_hash": "b" * 64,
                "answer_artifact_id": str(artifact_id),
                "answer_sha256": "a" * 64,
            },
        },
    )

    class _EmptyDb:
        def scalar(self, *_a, **_k):
            return None

    assert sync_backfilled_published_question(_EmptyDb(), job, cand) == (None, False)  # type: ignore[arg-type]

    pq = SimpleNamespace(question_id=question_id, source_evidence={"bundle_hash": "0" * 64})
    question = SimpleNamespace(
        id=question_id,
        subject="math",
        question_type="subjective",
        stem_text="原题题干",
        options_json=None,
        answer_text=None,
        analysis_text=None,
        solution_text=None,
        key_point_text=None,
        notes_text=None,
        formulas=None,
        figures=None,
        content_fingerprint="1" * 64,
        content_provenance=None,
        embedding_trace_id=None,
        reviewed_by=None,
        reviewed_at=None,
        updated_by=None,
    )
    answer_artifact = SimpleNamespace(id=artifact_id, import_job_id=job_id)

    class _FakeDb:
        def __init__(self) -> None:
            self.added: list[object] = []
            self.executed: list[object] = []
            self.flushed = False
            self._scalar_calls = 0

        def scalar(self, *_a, **_k):
            self._scalar_calls += 1
            return pq if self._scalar_calls == 1 else None

        def get(self, model, ident, **_k):
            if model is Question and ident == question_id:
                return question
            if model is ProcessingArtifact and ident == artifact_id:
                return answer_artifact
            return None

        def execute(self, stmt):
            self.executed.append(stmt)

        def add(self, obj):
            self.added.append(obj)

        def flush(self):
            self.flushed = True

    fake_db = _FakeDb()
    replaced_refs: list[tuple] = []
    marked: list[object] = []
    monkeypatch.setattr(backfill_svc, "validate_question_figures_sync", lambda _db, figs, **_k: figs)
    monkeypatch.setattr(backfill_svc, "require_option_figure_binding", lambda *_a, **_k: None)
    monkeypatch.setattr(backfill_svc, "options_for_question", lambda _c, _f: None)
    monkeypatch.setattr(backfill_svc, "candidate_content_provenance", lambda _c: {"answer": {"source": "original"}})
    monkeypatch.setattr(
        backfill_svc,
        "replace_question_figure_references_sync",
        lambda _db, *, question_id, figures: replaced_refs.append((question_id, figures)),
    )
    monkeypatch.setattr(backfill_svc, "mark_embedding_content_changed", marked.append)

    synced_q, changed = sync_backfilled_published_question(fake_db, job, cand, actor_user_id=USER_ID)  # type: ignore[arg-type]
    assert synced_q is question
    assert changed is True
    assert fake_db.flushed is True
    assert question.answer_text == "A"
    assert question.analysis_text == "新增分析"
    assert question.solution_text == "新增详解"
    assert question.key_point_text == "新增点睛"
    assert question.notes_text == "新增备注"
    assert question.figures == [sol_fig]
    assert question.reviewed_by == USER_ID
    assert question.updated_by == USER_ID
    assert pq.source_evidence["bundle_hash"] == "b" * 64
    assert marked == [question]
    assert len(fake_db.executed) == 1
    assert replaced_refs == [(question_id, [sol_fig])]
    assert len(fake_db.added) == 1
    source_row = fake_db.added[0]
    assert isinstance(source_row, QuestionSolutionSource)
    assert source_row.question_id == question_id
    assert source_row.artifact_id == artifact_id
    assert source_row.bundle_hash == "b" * 64
    assert source_row.image_sha256 == "a" * 64


# ------------------------------------------------------------------ PostgreSQL 集成测试


@pytest.fixture
def db(clean_business_tables, monkeypatch, tmp_path):
    """绑定测试库的同步会话，禁用外网与加密密钥依赖。"""
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path)
    monkeypatch.setattr(settings, "MODEL_SECRET_ENCRYPTION_KEY", Fernet.generate_key().decode())
    engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
    with Session(engine, expire_on_commit=False) as session:
        yield session
    engine.dispose()


def _next_config_version() -> int:
    return uuid.uuid4().int % 900_000 + 10_000


def _seed_model_binding(db: Session, *, purpose: str, model_id: str) -> dict:
    from app.services.secrets import encrypt_secret

    provider = ModelProvider(
        display_name=f"backfill-provider-{purpose}-{uuid.uuid4()}",
        provider_type="custom",
        api_base_url="https://example.invalid/v1",
        api_key_ciphertext=encrypt_secret("sk-test-not-sent"),
        api_key_mask="***-test",
        is_enabled=True,
        version=1,
        created_by=USER_ID,
        updated_by=USER_ID,
    )
    db.add(provider)
    db.flush()
    revision = ModelProviderRevision(
        provider_id=provider.id,
        provider_version=provider.version,
        provider_type=provider.provider_type,
        api_base_url=provider.api_base_url,
        api_key_ciphertext=provider.api_key_ciphertext,
        api_key_mask=provider.api_key_mask,
        model_configs=[{
            "id": model_id,
            "supports_images": True,
            "supports_chat": True,
            "max_output_tokens": 16384,
        }],
        created_by=USER_ID,
    )
    db.add(revision)
    db.add(ModelProviderModel(
        provider_id=provider.id,
        model_id=model_id,
        display_name=model_id,
        context_window=128000,
        max_output_tokens=16384,
        supports_images=True,
        supports_chat=True,
    ))
    db.flush()
    binding = ModelBinding(
        purpose=purpose,
        provider_id=provider.id,
        provider_revision_id=revision.id,
        model_name=model_id,
        parameters={
            "timeout_seconds": 30,
            "supports_images": True,
            "max_output_tokens": 4096,
            "max_attempts": 1,
        },
        config_version=_next_config_version(),
        status=ModelBindingStatus.active,
        is_enabled=True,
        created_by=USER_ID,
        updated_by=USER_ID,
    )
    db.add(binding)
    db.flush()
    return {
        "binding_id": str(binding.id),
        "config_version": binding.config_version,
        "purpose": purpose,
        "requested_purpose": purpose,
        "model_name": model_id,
        "supports_images": True,
        "shared_from": None,
        "provider_id": str(provider.id),
        "provider_version": provider.version,
        "process_policy_version": 1,
        "model_capabilities": {"supports_images": True, "max_output_tokens": 16384},
        "request_parameters": {
            "max_input_chars": 200000,
            "max_output_tokens": 4096,
            "max_attempts": 1,
            "timeout_seconds": 30,
            "response_format": "json_object",
            "api_path": "/chat/completions",
            "temperature": 0.0,
            "top_p": 1.0,
        },
    }


def _seed_zjw_candidate(
    db: Session,
    *,
    paper_title: str = "上海某中学测试卷",
    source_url: str | None = URL_PAPER_1,
    edition: str = "student",
    cache_html: bool = True,
    bank: str = "11",
    qid: str = "456",
    rate_limited_digest: str | None = None,
    candidate_status: CandidateStatus = CandidateStatus.review_required,
    publish_question: bool = False,
    with_stem_figure: bool = False,
) -> tuple[ImportJob, Paper, QuestionCandidate, Question | None]:
    batch = ImportBatch(created_by=USER_ID, source="zjw", input_payload={})
    paper = Paper(paper_title=paper_title, subject="math", source_provider="zjw", source_url=source_url or URL_PAPER_1)
    db.add_all([batch, paper])
    db.flush()

    qkey = "q0001"
    job = ImportJob(
        batch_id=batch.id,
        paper_id=paper.id,
        job_type=ImportJobType.initial_import,
        current_stage=ImportJobStage.extracting_questions,
        status=ImportJobStatus.succeeded,
        source_url=source_url,
        stage_inputs={
            "pipeline_version": PIPELINE_ZJW_QUESTION,
            "source_edition": edition,
            "source_url": source_url,
        },
        stage_states={},
        stage_outputs={},
    )
    db.add(job)
    db.flush()

    if cache_html:
        raw_html = _zjw_paper_html(bank, qid, paper_title).encode("utf-8")
        html_sha = hashlib.sha256(raw_html).hexdigest()
        stored_html = pipeline.store_binary_asset(
            raw_html,
            suffix=".html",
            filename="paper.html",
            mime_type="text/html; charset=utf-8",
            max_bytes=MAX_ASSET_BYTES * 8,
        )
        html_file = File(
            storage_key=stored_html.storage_key,
            original_filename=stored_html.original_filename,
            mime_type="text/html; charset=utf-8",
            size_bytes=stored_html.size_bytes,
            sha256=stored_html.sha256,
            file_type="source_html",
        )
        db.add(html_file)
        db.flush()
        html_art = get_or_create_artifact(
            db,
            job.id,
            "zjw_source_html",
            f"test-html-{uuid.uuid4().hex[:8]}",
            file_id=html_file.id,
            stage=ImportJobStage.extracting_questions,
            checksum=stored_html.sha256,
            artifact_metadata={"content_sha256": html_sha, "source_edition": edition},
        )
        pipeline._set_source_html_pointer(job, html_art.id)

    stem_png = _png(60, 40)
    stem_sha = hashlib.sha256(stem_png).hexdigest()
    stem_art = pipeline._persist_png(
        db,
        job,
        stem_png,
        version=f"zjw-{qkey}-stem-{stem_sha[:16]}",
        metadata={"question_key": qkey, "part_id": "stem", "kind": "stem_render"},
    )
    parts = [
        {
            "part_id": "stem",
            "role": "question",
            "page_no": None,
            "rect": None,
            "image_sha256": stem_sha,
            "kind": "stem_render",
            "image_artifact_id": str(stem_art.id),
        }
    ]
    if rate_limited_digest is not None:
        parts.append({
            "part_id": "answer",
            "role": "answer_solution",
            "page_no": None,
            "rect": None,
            "image_sha256": rate_limited_digest,
            "kind": "answer_render",
            "image_artifact_id": str(stem_art.id),
        })

    figure_assets: list[dict] = []
    figures: list[dict] | None = None
    figure_refs: list[dict] = []
    if with_stem_figure:
        fig_png = _png(50, 30, shade=(0.2, 0.3, 0.8))
        fig_sha = hashlib.sha256(fig_png).hexdigest()
        fig_id = f"{qkey}-f0001"
        fig_art = pipeline._persist_png(
            db,
            job,
            fig_png,
            version=f"zjw-{qkey}-{fig_id}-{fig_sha[:16]}",
            metadata={
                "question_key": qkey,
                "figure_id": fig_id,
                "source_part_id": "stem",
                "derived_from": "zjw_content_asset",
            },
            artifact_type="question_figure",
        )
        figure_assets.append({
            "figure_id": fig_id,
            "source_part_id": "stem",
            "artifact_id": str(fig_art.id),
            "sha256": fig_sha,
            "kind": "figure",
        })
        fig_entry = {
            "artifact_id": str(fig_art.id),
            "path": f"/api/v1/question-candidates/temp/figures/{fig_art.id}",
            "role": "stem",
        }
        figures = [fig_entry]
        figure_refs = [{"figure_id": fig_id, "source_part_id": "stem", "artifact_id": str(fig_art.id), "role": "stem"}]

    bundle = {
        "source_type": "zjw_question",
        "question_key": qkey,
        "question_no": "1",
        "parts": parts,
        "figure_assets": figure_assets,
        "answer_state": "selected" if edition == "annotated" else "not_selected",
        "solution_state": "selected" if edition == "annotated" else "not_selected",
    }
    bundle["bundle_hash"] = pipeline.zjw_bundle_hash(bundle)
    stem_art.artifact_metadata = {**dict(stem_art.artifact_metadata or {}), "bundle_hash": bundle["bundle_hash"]}
    if with_stem_figure:
        fig_art_db = db.get(ProcessingArtifact, uuid.UUID(figure_assets[0]["artifact_id"]))
        assert fig_art_db is not None
        fig_art_db.artifact_metadata = {
            **dict(fig_art_db.artifact_metadata or {}),
            "bundle_hash": bundle["bundle_hash"],
        }

    job.stage_outputs = {
        "zjw_questions": {
            "schema": PIPELINE_ZJW_QUESTION,
            "questions": {qkey: {"bundle": bundle, "result": {}}},
        }
    }

    cand = QuestionCandidate(
        id=uuid.uuid4(),
        import_job_id=job.id,
        source_order=1,
        question_no="1",
        question_type="subjective",
        stem_text="原题题干：已知 $x>0$，求最大值。",
        options_json=None,
        answer_text=None,
        analysis_text=None,
        solution_text=None,
        key_point_text=None,
        figures=figures,
        split_evidence={
            "pipeline_version": PIPELINE_ZJW_QUESTION,
            "source_type": "zjw_question",
            "question_key": qkey,
            "bundle_hash": bundle["bundle_hash"],
            "answer_state": bundle["answer_state"],
            "solution_state": bundle["solution_state"],
            "figure_refs": figure_refs,
            "problems": [],
            "materials": {
                "image_artifact_ids": [p["image_artifact_id"] for p in parts],
                "image_sha256": [p["image_sha256"] for p in parts],
            },
        },
        status=candidate_status,
        hard_gate_failed=False,
    )
    cand.split_evidence["content_hash"] = content_hash_of(cand)
    cand.content_fingerprint = question_fingerprint({
        "question_type": cand.question_type,
        "stem_text": cand.stem_text,
        "options_json": cand.options_json,
        "formulas": None,
    })
    db.add(cand)
    db.flush()

    published: Question | None = None
    if publish_question:
        published = Question(
            id=uuid.uuid4(),
            subject="math",
            question_type=cand.question_type,
            stem_text=cand.stem_text,
            options_json=cand.options_json,
            answer_text=None,
            analysis_text=None,
            solution_text=None,
            key_point_text=None,
            figures=figures,
            created_by_job_id=job.id,
            content_fingerprint=cand.content_fingerprint,
        )
        db.add(published)
        db.flush()
        db.add(PaperQuestion(paper_id=paper.id, question_id=published.id, candidate_id=cand.id, source_order=1))
        db.flush()
    db.commit()
    return job, paper, cand, published


def _fake_v7_reviewer(*, mutate_stem: bool = False):
    def _review(request: dict) -> dict:
        c = request["candidate"]
        image_ids = [img["image_id"] for img in request["images"]]
        fields = {
            f: ("match" if c.get(f) else "absent")
            for f in (
                "stem_text",
                "options_json",
                "answer_text",
                "analysis_text",
                "solution_text",
                "key_point_text",
                "notes_text",
                "figures",
                "formulas",
            )
        }
        if mutate_stem:
            fields["stem_text"] = {
                "issue_type": "text_incorrect",
                "action": "replace",
                "value": "被模型擅自改写的题干",
                "evidence": {"image_ids": image_ids[:1], "observation": "尝试篡改题干"},
            }
        return {
            "schema_version": TRANSCRIPTION_V7_SCHEMA,
            "echo_token": review_echo_token(request),
            "inspected_image_ids": image_ids,
            "material": "complete",
            "fields": fields,
            "solution_figure_required": bool(any(img["image_id"].startswith("figure:solution-crop") for img in request["images"])),
        }

    return _review


def _fake_v7_verifier(request: dict) -> dict:
    if request.get("adjudication_mode") == "adjudicate-v1":
        cand = request["candidate"]
        fields = {
            name: "match" if cand.get(name) else "absent"
            for name in (
                "stem_text", "options_json", "answer_text", "solution_text",
                "figures", "notes_text", "formulas",
            )
        }
        return {
            "schema_version": request["response_schema"],
            "echo_token": request["echo_token"],
            "inspected_image_ids": [img["image_id"] for img in request["images"]],
            "material": "complete",
            "fields": fields,
            "solution_figure_required": False,
        }
    ids = request.get("expected_solution_figure_ids", [])
    return {
        "schema_version": request["schema"],
        "echo_token": request["echo_token"],
        "verified": True,
        "issues": [],
        "checked_fields": request["checked_fields"],
        "inspected_image_ids": [img["image_id"] for img in request["images"]],
        "solution_figure_ids": ids,
        "solution_figures": "complete" if ids else "none",
        "reference_equivalences": [],
    }


class _FakeVisionGateway:
    def __init__(self, payload_obj: dict):
        self.payload_obj = payload_obj

    async def chat(self, **_kwargs) -> dict:
        return {
            "choices": [{
                "finish_reason": "stop",
                "message": {
                    "role": "assistant",
                    "content": json.dumps(self.payload_obj, ensure_ascii=False),
                },
            }]
        }


def test_integration_update_backfill_config_partial_and_limit_guard(db):
    """局部更新配置绝不覆盖未传字段，超过 1000 题时精准拒绝。"""
    cfg = get_backfill_config(db)
    assert cfg.enabled is False
    assert cfg.daily_limit == 1000

    updated = update_backfill_config(db, {"enabled": True})
    db.commit()
    assert updated.enabled is True
    assert updated.daily_limit == 1000
    assert updated.min_interval_seconds == 25
    assert updated.max_interval_seconds == 45
    assert updated.cooldown_hours == 24

    with pytest.raises(BusinessError):
        update_backfill_config(db, {"daily_limit": 1001})
    db.rollback()


def test_integration_global_running_unique_index_and_lease_reclaim(db):
    """部分唯一索引禁止双并发执行；未超期返回 already_running，已超期租约会被自动回收。"""
    _seed_zjw_candidate(db)
    update_backfill_config(db, {"enabled": True})
    db.commit()

    job = db.scalar(select(ImportJob))
    cand = db.scalar(select(QuestionCandidate))
    assert job is not None and cand is not None

    now = datetime.now(timezone.utc)
    active_run = ZjwSolutionBackfillRun(
        id=uuid.uuid4(),
        candidate_id=cand.id,
        import_job_id=job.id,
        question_key="q0001",
        quota_date=current_quota_date(now),
        counted_against_quota=True,
        status="running",
        started_at=now,
        lease_expires_at=now + timedelta(minutes=5),
    )
    db.add(active_run)
    db.commit()

    res = run_backfill_tick(db)
    assert res == {"executed": False, "status": "skipped", "reason": "already_running"}

    active_run_db = db.get(ZjwSolutionBackfillRun, active_run.id)
    assert active_run_db is not None
    active_run_db.lease_expires_at = now - timedelta(seconds=10)
    db.commit()

    # 超期租约被回收后应继续进入校验，因已先禁用开关故返回 disabled
    update_backfill_config(db, {"enabled": False})
    db.commit()
    res_after = run_backfill_tick(db)
    assert res_after["reason"] == "disabled"
    db.expire_all()
    reclaimed = db.get(ZjwSolutionBackfillRun, active_run.id)
    assert reclaimed is not None and reclaimed.status == "failed"
    assert reclaimed.error_code == "BACKFILL_LEASE_EXPIRED"


def test_integration_run_backfill_tick_guards_and_circuit_states(db):
    """验证开关暂停、认证熔断、风控冷却、冷却到期自动复位、间隔限制与日配额耗尽。"""
    job, _paper, cand, _pub = _seed_zjw_candidate(db)

    assert run_backfill_tick(db)["reason"] == "disabled"

    update_backfill_config(db, {"enabled": True, "daily_limit": 1, "min_interval_seconds": 30, "max_interval_seconds": 30})
    cfg = get_backfill_config(db)
    now = datetime.now(timezone.utc)
    cfg.circuit_state = "open_auth_required"
    db.commit()
    assert get_backfill_status(db)["circuit_state"] == "open_auth_required"
    assert run_backfill_tick(db)["reason"] == "open_auth_required"
    assert reset_backfill_circuit(db).circuit_state == "closed"
    db.commit()

    cfg = get_backfill_config(db)
    cfg.circuit_state = "open_rate_limited"
    cfg.circuit_until = now + timedelta(hours=2)
    db.commit()
    assert run_backfill_tick(db)["reason"] == "open_rate_limited"

    # 冷却到期应自动关闭熔断并继续往下检查间隔冷却
    cfg = get_backfill_config(db)
    cfg.circuit_until = now - timedelta(seconds=5)
    cfg.last_fetch_at = now - timedelta(seconds=2)
    db.commit()
    assert run_backfill_tick(db)["reason"] == "interval_cooldown"
    assert get_backfill_config(db).circuit_state == "closed"

    # 清空 last_fetch_at 后检查日配额耗尽拦截
    cfg = get_backfill_config(db)
    cfg.last_fetch_at = None
    db.add(
        ZjwSolutionBackfillRun(
            id=uuid.uuid4(),
            candidate_id=cand.id,
            import_job_id=job.id,
            question_key="q0001",
            quota_date=current_quota_date(now),
            counted_against_quota=True,
            status="succeeded",
            started_at=now - timedelta(minutes=1),
            finished_at=now - timedelta(seconds=50),
        )
    )
    db.commit()
    assert run_backfill_tick(db)["reason"] == "daily_limit_reached"


def test_backfill_waits_for_source_without_spending_quota(db):
    from app.services.zjw import source_gate

    _, _, candidate, _ = _seed_zjw_candidate(db, cache_html=False)

    class PauseBeforePage:
        def fetch_html(self, url, header):
            source_gate.set_paused(desired=True, revision=source_gate.status().revision)
            raise source_gate.SourcePaused

    outcome = run_backfill_tick(db, force_once=True, fetcher=PauseBeforePage())
    assert outcome["status"] == "skipped"
    assert outcome["reason"] == "ZJW_SOURCE_PAUSED"
    run = db.get(ZjwSolutionBackfillRun, uuid.UUID(outcome["run_id"]))
    assert run.counted_against_quota is False
    assert run.status == "skipped"
    assert run_backfill_tick(db, force_once=True, fetcher=PauseBeforePage())["reason"] == "ZJW_SOURCE_PAUSED"
    assert list(db.scalars(select(ZjwSolutionBackfillRun.id))) == [run.id]
    assert source_gate.resume()
    assert find_next_backfill_candidate(db)[0].id == candidate.id


def test_integration_lazy_html_fetch_and_detail_url_not_found_skip(db):
    """缺少本地试卷 HTML 时自动拉取并缓存；页面无单题链接时标 skipped 且不重选。"""
    job, _paper, cand, _pub = _seed_zjw_candidate(db, cache_html=False, bank="11", qid="456")

    class _MissingQuestionFetcher:
        def fetch_html(self, url, header):
            del url, header
            # 详情链接也可由 bankid 和 questionid 生成，两种信息都应缺失。
            return (
                _zjw_paper_html("11", "456").replace(' questionid="456"', "")
                .replace('<a data-btn-type="quesDetail" href="/11q456.html">查看解析</a>', "")
            )

        def fetch_answer(self, *_a):
            raise AssertionError("缺失 detail_url 时绝不应调用答案接口")

    outcome = run_backfill_tick(db, force_once=True, fetcher=_MissingQuestionFetcher())
    assert outcome["status"] == "skipped"
    assert outcome["reason"] == "DETAIL_URL_NOT_FOUND"

    # 已缓存 HTML，且该候选已从待补队列永久排除
    db.expire_all()
    job_db = db.get(ImportJob, job.id)
    assert job_db is not None
    assert pipeline._source_html_pointer(job_db) is not None
    assert find_next_backfill_candidate(db) is None
    assert db.scalar(select(ZjwSolutionBackfillRun).where(ZjwSolutionBackfillRun.candidate_id == cand.id)).counted_against_quota is False


def test_integration_priority_backfill_preserves_stem_syncs_published_and_handles_rate_limit(db, monkeypatch):
    """优先补风控受损题（含原已误通过空题）→ 保留原题干与题干配图 → AI 审核同步已发布题库。"""
    _seed_model_binding(db, purpose=VISION_PURPOSE, model_id="test/vision")
    review_binding = _seed_model_binding(db, purpose="question_review", model_id="test/review")
    secondary_binding = _seed_model_binding(
        db, purpose="question_secondary_review", model_id="test/secondary-review",
    )

    dispatched: list[uuid.UUID] = []
    monkeypatch.setattr("app.services.zjw.solution_backfill._dispatch_question_embedding", dispatched.append)

    bogus_sha = next(iter(KNOWN_RATE_LIMIT_ANSWER_IMAGE_SHA256))
    job_student, _p_stu, cand_student, _pub_stu = _seed_zjw_candidate(
        db, paper_title="学生版原卷", source_url=URL_PAPER_1, edition="student", qid="111",
    )
    job_damaged, _p_dmg, cand_damaged, pub_damaged = _seed_zjw_candidate(
        db,
        paper_title="风控受损误放行卷",
        source_url=URL_PAPER_2,
        edition="annotated",
        qid="456",
        rate_limited_digest=bogus_sha,
        candidate_status=CandidateStatus.approved,
        publish_question=True,
        with_stem_figure=True,
    )
    assert pub_damaged is not None
    orig_stem_text = cand_damaged.stem_text
    orig_stem_figures = list(cand_damaged.figures or [])

    backlog_before = count_backfill_backlog(db)
    assert backlog_before["total_questions"] == 2
    assert backlog_before["rate_limited_questions"] == 1
    assert backlog_before["student_questions"] == 1

    class _SuccessFetcher:
        def fetch_answer(self, detail_url, _html, _cookie):
            assert detail_url == DETAIL_456
            return _png(400, 400, shade=(0.95, 0.95, 0.95))

    gateway = _FakeVisionGateway({
        "source_blocked": None,
        "answer": "$\\frac{1}{2}$",
        "analysis": "构造基本不等式分析。",
        "solution": "因为 $x>0$，所以原式最大值为 $\\frac{1}{2}$。",
        "key_point": "核心点睛：配凑常数项。",
        "notes_text": "",
        SOLUTION_FIGURE_FIELD: {"status": "found", "regions": [{"source_part_id": "answer", "rect": [100, 100, 900, 900]}]},
    })

    def _mineru_locator(page, answer_bytes):
        assert page.question_key == "q0001"
        assert answer_bytes.startswith(b"\x89PNG")
        return {"status": "found", "regions": [{"source_part_id": "answer", "rect": [120, 150, 880, 850]}]}

    res1 = run_backfill_tick(
        db,
        force_once=True,
        fetcher=_SuccessFetcher(),
        gateway=gateway,
        mineru_locator=_mineru_locator,
        reviewer=_fake_v7_reviewer(mutate_stem=False),
        post_repair_verifier=_fake_v7_verifier,
        review_binding=review_binding,
        secondary_binding=secondary_binding,
        cookie_header_override="user_token=ok; bankId=11",
    )
    assert res1["executed"] is True
    assert res1["status"] == "succeeded"
    assert res1["candidate_id"] == str(cand_damaged.id)
    assert res1["candidate_status"] == "approved"
    assert res1["synced_question_id"] == str(pub_damaged.id)
    assert dispatched == [pub_damaged.id]

    db.expire_all()
    refreshed_dmg = db.get(QuestionCandidate, cand_damaged.id)
    refreshed_pub = db.get(Question, pub_damaged.id)
    assert refreshed_dmg is not None and refreshed_pub is not None
    # 原题题干与题干配图必须完全不变
    assert refreshed_dmg.stem_text == orig_stem_text
    assert refreshed_pub.stem_text == orig_stem_text
    assert [f for f in (refreshed_dmg.figures or []) if f.get("role") != "solution"] == orig_stem_figures
    assert any(f.get("role") == "solution" for f in (refreshed_dmg.figures or []))
    # 答案、分析、详解、点睛均已补全并同步到正式题表
    assert refreshed_pub.answer_text == "$\\frac{1}{2}$"
    assert refreshed_pub.analysis_text == "构造基本不等式分析。"
    assert refreshed_pub.solution_text == "因为 $x>0$，所以原式最大值为 $\\frac{1}{2}$。"
    assert refreshed_pub.key_point_text == "核心点睛：配凑常数项。"
    sol_src = db.scalar(select(QuestionSolutionSource).where(QuestionSolutionSource.candidate_id == cand_damaged.id))
    assert sol_src is not None and sol_src.question_id == pub_damaged.id

    # 第 2 次：若 AI 审核尝试改写题干，必须拦截改写并强制降级人工核对；同时验证剩余待补为学生版原卷
    class _StudentFetcher:
        def fetch_answer(self, detail_url, _html, _cookie):
            assert "11q111.html" in detail_url
            return _png(300, 300)

    res2 = run_backfill_tick(
        db,
        force_once=True,
        fetcher=_StudentFetcher(),
        gateway=_FakeVisionGateway({
            "source_blocked": None,
            "answer": "2",
            "analysis": "常规思路。",
            "solution": "计算可得 2。",
            "key_point": "点睛。",
            "notes_text": "",
            SOLUTION_FIGURE_FIELD: {"status": "none", "regions": []},
        }),
        mineru_locator=lambda _p, _b: {"status": "none", "regions": []},
        reviewer=_fake_v7_reviewer(mutate_stem=True),
        review_binding=review_binding,
        secondary_skip_reason="disabled",
        cookie_header_override="user_token=ok; bankId=11",
    )
    assert res2["candidate_id"] == str(cand_student.id)
    assert res2["candidate_status"] == "review_required"
    db.expire_all()
    stu_db = db.get(QuestionCandidate, cand_student.id)
    assert stu_db is not None
    assert stu_db.stem_text == "原题题干：已知 $x>0$，求最大值。"
    assert stu_db.answer_text == "2"

    # 若再次触发 rate_limited 报错，则立即打开 open_rate_limited 熔断并记录风控运行流水
    _seed_zjw_candidate(db, paper_title="第三份卷", qid="987")

    class _RateLimitFetcher:
        def fetch_answer(self, *_a):
            raise ZjwQuestionFetchError("rate_limited", request_kind="image", http_status=200)

    res3 = run_backfill_tick(
        db,
        force_once=True,
        fetcher=_RateLimitFetcher(),
        cookie_header_override="user_token=ok; bankId=11",
    )
    assert res3["status"] == "rate_limited"
    cfg_after = get_backfill_config(db)
    assert cfg_after.circuit_state == "open_rate_limited"
    assert cfg_after.circuit_until is not None


@pytest.mark.asyncio
async def test_integration_zjw_backfill_settings_api_requires_authentication(
    clean_business_tables, unauthenticated_client, monkeypatch,
):
    """未认证调用慢补管理接口必须返回 401，独立于已认证 client 避免依赖覆盖冲突。"""
    monkeypatch.setattr(settings, "AUTH_BYPASS_FOR_TEST", "0")
    monkeypatch.delenv("AUTH_BYPASS_FOR_TEST", raising=False)
    anon = await unauthenticated_client.get("/api/v1/settings/zjw-solution-backfill")
    assert anon.status_code == 401


@pytest.mark.asyncio
async def test_integration_zjw_backfill_settings_api_endpoints(clean_business_tables, client, monkeypatch):
    """Settings 4 个管理接口正确校验权限、配置边界并触发单题试跑与解除熔断。"""
    get_resp = await client.get("/api/v1/settings/zjw-solution-backfill")
    assert get_resp.status_code == 200
    payload = get_resp.json()
    assert payload["enabled"] is False
    assert payload["daily_limit"] == 1000
    assert payload["circuit_state"] == "closed"

    bad_put = await client.put("/api/v1/settings/zjw-solution-backfill", json={"daily_limit": 1001})
    assert bad_put.status_code == 422

    ok_put = await client.put("/api/v1/settings/zjw-solution-backfill", json={"enabled": True, "daily_limit": 600})
    assert ok_put.status_code == 200
    assert ok_put.json()["enabled"] is True
    assert ok_put.json()["daily_limit"] == 600

    monkeypatch.setattr(
        "app.api.settings.run_backfill_tick",
        lambda _db, force_once=False: {"executed": False, "status": "idle", "reason": "no_backlog", "force_once": force_once},
    )
    run_resp = await client.post("/api/v1/settings/zjw-solution-backfill/run-once")
    assert run_resp.status_code == 200
    assert run_resp.json()["result"]["reason"] == "no_backlog"

    reset_resp = await client.post("/api/v1/settings/zjw-solution-backfill/reset-circuit")
    assert reset_resp.status_code == 200
    assert reset_resp.json()["circuit_state"] == "closed"


@pytest.mark.asyncio
async def test_integration_human_approval_of_backfilled_published_question_updates_formal_question(db, db_session):
    """已入库无解析题目在慢补转人工后，人工修改并点通过时原地同步正式题与来源，不报内容冲突。"""
    _seed_model_binding(db, purpose=VISION_PURPOSE, model_id="test/vision")
    review_binding = _seed_model_binding(db, purpose="question_review", model_id="test/review")
    bogus_sha = next(iter(KNOWN_RATE_LIMIT_ANSWER_IMAGE_SHA256))

    job, paper, cand, published = _seed_zjw_candidate(
        db,
        paper_title="误放行待人工修订卷",
        source_url=URL_PAPER_2,
        edition="annotated",
        qid="456",
        rate_limited_digest=bogus_sha,
        candidate_status=CandidateStatus.approved,
        publish_question=True,
    )
    assert published is not None
    job.stage_outputs["question_review"] = {
        "status": "finalized",
        "current_result_replaced": True,
        "publication_only": False,
    }
    paper.current_result_job_id = job.id
    db.commit()

    class _SuccessFetcher:
        def fetch_answer(self, detail_url, _html, _cookie):
            assert detail_url == DETAIL_456
            return _png(400, 400, shade=(0.95, 0.95, 0.95))

    res = await asyncio.to_thread(
        run_backfill_tick,
        db,
        force_once=True,
        fetcher=_SuccessFetcher(),
        gateway=_FakeVisionGateway({
            "source_blocked": None,
            "answer": "4",
            "analysis": "AI 分析。",
            "solution": "AI 解析。",
            "key_point": "AI 点睛。",
            "notes_text": "",
            SOLUTION_FIGURE_FIELD: {"status": "none", "regions": []},
        }),
        mineru_locator=lambda _p, _b: {"status": "none", "regions": []},
        reviewer=_fake_v7_reviewer(mutate_stem=True),
        review_binding=review_binding,
        secondary_skip_reason="disabled",
        cookie_header_override="user_token=ok; bankId=11",
    )
    assert res["candidate_status"] == "review_required"

    # AI 审核未通过时，正式题必须保持无解析原状，不被未审核内容污染
    db.expire_all()
    pub_before = db.get(Question, published.id)
    assert pub_before is not None
    assert pub_before.answer_text is None
    assert pub_before.solution_text is None

    # 人工在审核中心修订解析并点击通过
    identity = Identity(user_id=USER_ID, role=UserRole.admin)
    cand_async = await db_session.get(QuestionCandidate, cand.id)
    assert cand_async is not None
    await update_candidate(
        db_session,
        candidate=cand_async,
        values={"analysis_text": "人工复核分析。", "solution_text": "人工修订完整详解。"},
        identity=identity,
    )
    approved_q, needs_refresh = await approve_candidate(
        db_session,
        candidate=cand_async,
        identity=identity,
        bundle_hash=(cand_async.split_evidence or {})["bundle_hash"],
        content_hash=(cand_async.split_evidence or {})["content_hash"],
    )
    await db_session.commit()

    assert approved_q is not None and approved_q.id == published.id
    assert needs_refresh is True
    assert approved_q.answer_text == "4"
    assert approved_q.analysis_text == "人工复核分析。"
    assert approved_q.solution_text == "人工修订完整详解。"
    assert approved_q.key_point_text == "AI 点睛。"
    assert approved_q.reviewed_by == USER_ID

    db.expire_all()
    src = db.scalar(select(QuestionSolutionSource).where(QuestionSolutionSource.candidate_id == cand.id))
    assert src is not None and src.question_id == published.id
    assert src.bundle_hash == (cand_async.split_evidence or {})["bundle_hash"]
