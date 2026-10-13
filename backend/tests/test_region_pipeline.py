"""先裁题流水线的区域、确认和逐题发布测试。"""

from __future__ import annotations


import hashlib
import uuid

import pymupdf
import pytest
from sqlalchemy import select

from app.api.dependencies import Identity, UserRole
from app.config import settings
from app.models import (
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
    ProcessingArtifact,
)
from app.services.imports.layout_config import mineru_layout_config
from app.services.imports.question_crops import crop_question
from app.services.imports.stages import layout as layout_module
from app.services.imports.stages.layout import run_locating_questions
from app.services.settings.model_providers import _chat_payload
from app.tasks.import_pipeline.dispatcher import run_import_job
from app.utils.errors import BusinessError, ErrorCode
from tests.conftest import USER_ID

ADMIN = Identity(user_id=USER_ID, role=UserRole.admin)



def _colored_pdf() -> bytes:
    stream = b"1 0 0 rg 0 0 200 220 re f\n0 1 0 rg 0 220 200 180 re f\n"
    return b"".join((
        b"%PDF-1.4\n",
        b"1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n",
        b"2 0 obj<</Type/Pages/Count 1/Kids[3 0 R]>>endobj\n",
        b"3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 200 400]/Contents 4 0 R>>endobj\n",
        f"4 0 obj<</Length {len(stream)}>>stream\n".encode() + stream + b"endstream\nendobj\n",
        b"trailer<</Root 1 0 R>>\n%%EOF\n",
    ))


def _manifest() -> dict:
    """两题 v2 区域清单：与 MinerU v4 定位发布后的规范清单同形（新版裁剪只接受 v2）。"""

    def part(part_id, rect, block_id):
        return {"part_id": part_id, "page_no": 1, "rect": rect, "role": "question",
                "block_ids": [block_id], "source": "blocks", "column": 0}

    return {
        "schema_version": "question-regions-v2",
        "questions": [
            {
                "question_key": "q0001",
                "source_order": 1,
                "question_no": "1",
                "confidence": 0.95,
                "section_key": "s1",
                "answer_status": "source_absent",
                "solution_status": "source_absent",
                "parts": [part("q0001p01", [0, 0, 1000, 400], "p1b1")],
            },
            {
                "question_key": "q0002",
                "source_order": 2,
                "question_no": "2",
                "confidence": 0.5,
                "section_key": "s1",
                "answer_status": "source_absent",
                "solution_status": "source_absent",
                "parts": [part("q0002p01", [0, 600, 1000, 1000], "p1b2")],
            },
        ],
    }


def _center(image: bytes) -> tuple[int, int, int]:
    document = pymupdf.open(stream=image, filetype="png")
    try:
        pixmap = document[0].get_pixmap()
        return pixmap.pixel(pixmap.width // 2, pixmap.height // 2)[:3]
    finally:
        document.close()


def test_crop_keeps_only_the_requested_color_region():
    """验证裁剪只保留请求区域的颜色，上下两题各自取到对应色块。"""
    pdf = _colored_pdf()
    _top_pdf, top_images = crop_question(pdf, _manifest()["questions"][0]["parts"])
    _bottom_pdf, bottom_images = crop_question(pdf, _manifest()["questions"][1]["parts"])
    top_red, top_green, _top_blue = _center(top_images[0])
    bottom_red, bottom_green, _bottom_blue = _center(bottom_images[0])
    assert top_green > top_red
    assert bottom_red > bottom_green


def test_text_chat_payload_is_unchanged_but_images_use_multimodal_content():
    """验证纯文本对话载荷保持不变，带图片时使用多模态内容结构。"""
    text = _chat_payload("chat_completions", "demo", [{"role": "user", "content": "只返回 JSON"}], 0, 1, 100, "json_object")
    assert text["messages"] == [{"role": "user", "content": "只返回 JSON"}]
    image = _chat_payload(
        "chat_completions",
        "demo",
        [{"role": "user", "content": [
            {"type": "text", "text": "定位"},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64,aaaa"}},
        ]}],
        0, 1, 100, "json_object",
    )
    assert image["messages"][0]["content"][1]["type"] == "image_url"


@pytest.fixture
def sessions(sync_session_factory):
    """region_pipeline 既有别名：复用 conftest 的同步会话工厂。"""

    return sync_session_factory


def _run_locating(session, job_id, monkeypatch, *, manifest=None, error=None) -> None:
    """按当前 MinerU v4 执行定位：只替换模型侧返回的清单，发布/审核/裁剪全走生产代码。

    旧 region-v1 的注入式定位入口（`locator=`）与原生块标签解码已随协议退役删除，
    因此这里替换 `_locate_mineru`，不改调用方签名。
    """
    fixed = manifest if manifest is not None else _manifest()

    def fake_locate(db, attempt, pdf_bytes):
        if error is not None:
            raise error
        attempt["route"] = "mineru_block_labels"
        attempt["route_history"] = [{"route": "mineru_block_labels", "status": "succeeded"}]
        attempt["layout_stats"] = {"block_evidence": [], "labelled_questions": len(fixed["questions"])}
        attempt["raw_labels"] = {"schema_version": "question-block-labels-v4"}
        attempt["verified_labels"] = {}
        return fixed

    monkeypatch.setattr(layout_module, "_locate_mineru", fake_locate)
    run_locating_questions(session, job_id)


def _seed(session, tmp_path, monkeypatch) -> ImportJob:
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path)
    content = _colored_pdf()
    name = f"{uuid.uuid4()}.pdf"
    (tmp_path / "uploads").mkdir()
    (tmp_path / "uploads" / name).write_bytes(content)
    file_rec = File(
        storage_key=f"uploads/{name}",
        original_filename="sample.pdf",
        mime_type="application/pdf",
        size_bytes=len(content),
        sha256=hashlib.sha256(content).hexdigest(),
        file_type="standard_pdf",
    )
    batch = ImportBatch(created_by=USER_ID, source="local_upload", input_payload={})
    paper = Paper(
        paper_title="裁剪样本",
        source_provider="local_upload",
        content_hash=uuid.uuid4().hex,
    )
    provider = ModelProvider(
        display_name=f"test-provider-{uuid.uuid4()}",
        provider_type="siliconflow",
        api_base_url="https://api.example.invalid/v1",
        api_key_ciphertext=b"test-ciphertext",
        api_key_mask="***-test",
        is_enabled=True,
        version=1,
        created_by=USER_ID,
        updated_by=USER_ID,
    )
    session.add_all([file_rec, batch, paper, provider])
    session.flush()
    revision = ModelProviderRevision(
        provider_id=provider.id,
        provider_version=provider.version,
        provider_type=provider.provider_type,
        api_base_url=provider.api_base_url,
        api_key_ciphertext=provider.api_key_ciphertext,
        api_key_mask=provider.api_key_mask,
        created_by=USER_ID,
    )
    session.add(revision)
    session.flush()
    # 每个用途只能有一个启用绑定，且 (purpose, config_version) 唯一；已存在就复用。
    binding = session.scalar(
        select(ModelBinding).where(
            ModelBinding.purpose == "question_extract_text",
            ModelBinding.status == ModelBindingStatus.active,
        )
    )
    if binding is None:
        binding = ModelBinding(
            purpose="question_extract_text",
            provider_id=provider.id,
            provider_revision_id=revision.id,
            model_name="test/text-model",
            parameters={"timeout_seconds": 30},
            config_version=uuid.uuid4().int % 900_000 + 1000,
            status=ModelBindingStatus.active,
            is_enabled=True,
            created_by=USER_ID,
            updated_by=USER_ID,
        )
        session.add(binding)
        session.flush()
    config_version = binding.config_version
    job = ImportJob(
        batch_id=batch.id,
        paper_id=paper.id,
        job_type=ImportJobType.initial_import,
        status=ImportJobStatus.queued,
        current_stage=ImportJobStage.locating_questions,
        stage_states={},
        stage_inputs={
            # 定位执行只保留当前 MinerU v4：旧 region-v1 快照在领取与排队前就被拒绝。
            "pipeline_version": "mineru-region-v1",
            "recognition_mode": "mineru_llm",
            "layout_config": mineru_layout_config(),
            "extract_binding": {
                "binding_id": str(binding.id),
                "config_version": config_version,
                "purpose": "question_extract_text",
                "model_name": "test/text-model",
                "supports_images": False,
                "shared_from": None,
            },
        },
        stage_outputs={},
    )
    session.add(job)
    session.flush()
    artifact = ProcessingArtifact(
        import_job_id=job.id,
        file_id=file_rec.id,
        stage=ImportJobStage.preparing_pdf,
        artifact_type="standard_pdf",
        artifact_version="test",
        checksum=file_rec.sha256,
    )
    session.add(artifact)
    session.flush()
    job.stage_outputs = {"preparing_pdf": {"artifact_id": str(artifact.id)}}
    session.commit()
    return job


def test_model_configuration_failure_marks_the_job_failed(sessions, tmp_path, monkeypatch):
    """模型不可用时必须落到失败，不能把任务留在运行中等待租约。"""

    unavailable = BusinessError(ErrorCode.RECOGNITION_MODEL_UNAVAILABLE, "题目定位模型尚未启用")

    with sessions() as session:
        job = _seed(session, tmp_path, monkeypatch)
        _run_locating(session, job.id, monkeypatch, error=unavailable)
        session.refresh(job)
        assert job.status is ImportJobStatus.failed
        assert job.error_code == "RECOGNITION_MODEL_UNAVAILABLE"
        state = job.stage_states["locating_questions"]
        assert state["status"] == "failed"
        assert state["error"]["message"] == "题目定位模型尚未启用"


def test_layout_json_parser_tolerates_code_fences_and_prose():
    """验证版面 JSON 解析容忍代码围栏与前后说明文字。"""
    from app.services.imports.stages.layout import _loads_object

    payload = '{"schema_version":"question-regions-v1","questions":[]}'
    assert _loads_object(payload) == {"schema_version": "question-regions-v1", "questions": []}
    assert _loads_object(f"```json\n{payload}\n```") is not None
    assert _loads_object(f"结果如下：\n{payload}\n以上。") is not None
    assert _loads_object("完全不是 JSON") is None


def test_frozen_binding_reason_requires_image_support_for_vision(sessions, tmp_path, monkeypatch):
    """纯文本绑定能用于文本识别，但不能用于视觉识别。"""

    from app.services.imports.recognition import frozen_binding_reason

    with sessions() as session:
        job = _seed(session, tmp_path, monkeypatch)
        snapshot = job.stage_inputs["extract_binding"]
        assert frozen_binding_reason(session, snapshot, images=False) is None
        reason = frozen_binding_reason(session, snapshot, images=True)
        assert reason is not None and "图片能力" in reason


def _layout_binding(session, *, supports_images: bool) -> ModelBinding:
    """建（或复用）一条布局用途的绑定；图片能力只写在绑定参数里。"""

    binding = session.scalar(
        select(ModelBinding).where(
            ModelBinding.purpose == "question_layout",
            ModelBinding.status == ModelBindingStatus.active,
        )
    )
    parameters = {"timeout_seconds": 30, "supports_images": supports_images}
    if binding is not None:
        binding.parameters = parameters
        revision = session.get(ModelProviderRevision, binding.provider_revision_id)
        revision.model_configs = [{"id": binding.model_name, "supports_images": supports_images}]
        session.flush()
        return binding
    provider = ModelProvider(
        display_name=f"layout-provider-{uuid.uuid4()}",
        provider_type="custom",
        api_base_url="https://api.example.invalid/v1",
        api_key_ciphertext=b"test-ciphertext",
        api_key_mask="***-test",
        is_enabled=True,
        version=1,
        created_by=USER_ID,
        updated_by=USER_ID,
    )
    session.add(provider)
    session.flush()
    revision = ModelProviderRevision(
        provider_id=provider.id,
        provider_version=provider.version,
        provider_type=provider.provider_type,
        api_base_url=provider.api_base_url,
        api_key_ciphertext=provider.api_key_ciphertext,
        api_key_mask=provider.api_key_mask,
        model_configs=[{"id": "test/layout-model", "supports_images": supports_images}],
        created_by=USER_ID,
    )
    session.add(revision)
    session.flush()
    binding = ModelBinding(
        purpose="question_layout",
        provider_id=provider.id,
        provider_revision_id=revision.id,
        model_name="test/layout-model",
        parameters=parameters,
        config_version=uuid.uuid4().int % 900_000 + 1000,
        status=ModelBindingStatus.active,
        is_enabled=True,
        created_by=USER_ID,
        updated_by=USER_ID,
    )
    session.add(binding)
    session.flush()
    return binding


def test_image_capability_gate_reads_the_discovery_record(sessions):
    """绑定参数没写图片能力时按发现记录判定：定位和识别不能对同一个绑定给出相反答案。"""

    from app.services.imports.recognition import frozen_binding_images_ok

    with sessions() as session:
        provider = ModelProvider(
            display_name=f"gate-provider-{uuid.uuid4()}",
            provider_type="custom",
            api_base_url="https://api.example.invalid/v1",
            api_key_ciphertext=b"test-ciphertext",
            api_key_mask="***-test",
            is_enabled=True,
            version=1,
            created_by=USER_ID,
            updated_by=USER_ID,
        )
        session.add(provider)
        session.flush()
        revision = ModelProviderRevision(
            provider_id=provider.id,
            provider_version=provider.version,
            provider_type=provider.provider_type,
            api_base_url=provider.api_base_url,
            api_key_ciphertext=provider.api_key_ciphertext,
            api_key_mask=provider.api_key_mask,
            model_configs=[{"id": "gate/vision-model", "supports_images": True}],
            created_by=USER_ID,
        )
        session.add(revision)
        session.flush()
        record = ModelProviderModel(
            provider_id=provider.id,
            model_id="gate/vision-model",
            display_name="gate/vision-model",
            supports_images=True,
        )
        binding = ModelBinding(
            purpose="question_split",
            provider_revision_id=revision.id,
            provider_id=provider.id,
            model_name="gate/vision-model",
            parameters={"timeout_seconds": 30},
            config_version=uuid.uuid4().int % 900_000 + 1000,
            status=ModelBindingStatus.draft,
            is_enabled=True,
            created_by=USER_ID,
            updated_by=USER_ID,
        )
        session.add_all([record, binding])
        session.flush()
        snapshot = {"binding_id": str(binding.id), "config_version": binding.config_version}

        assert frozen_binding_images_ok(session, snapshot) == (True, None)

        record.supports_images = False
        session.flush()
        allowed, reason = frozen_binding_images_ok(session, snapshot)
        assert allowed is True and reason is None  # Mutable discovery cannot change the frozen revision.


def test_candidate_readiness_follows_the_pipeline_version():
    """旧流水线仍按 splitting 判定，先裁题流水线按 extracting_questions，两者不互认。"""

    from types import SimpleNamespace

    from app.services.imports.recognition import PIPELINE_LEGACY, PIPELINE_REGION
    from app.services.imports.stages.embed import candidates_ready

    def job_with(pipeline, **states):
        return SimpleNamespace(
            stage_inputs={"pipeline_version": pipeline}, stage_states=states
        )

    assert candidates_ready(
        job_with(PIPELINE_REGION, extracting_questions={"status": "succeeded"})
    )
    assert not candidates_ready(job_with(PIPELINE_REGION, splitting={"status": "succeeded"}))
    assert candidates_ready(job_with(PIPELINE_LEGACY, splitting={"status": "succeeded"}))
    assert not candidates_ready(
        job_with(PIPELINE_LEGACY, extracting_questions={"status": "succeeded"})
    )
    assert not candidates_ready(SimpleNamespace(stage_inputs=None, stage_states={}))


def test_extraction_prompts_declare_the_expected_json_fields():
    """逐题识别的提示词必须给出字段模式：模型自创键名会让题干全空（线上实证）。"""

    from app.services.imports.stages import extract

    for key in ("question_no", "stem_markdown", "options", "answer", "solution", "problems"):
        assert f'"{key}"' in extract._EXTRACT_SCHEMA
    assert extract._EXTRACT_SCHEMA in extract._vision_prompt()


def test_layout_failure_retains_route_and_real_retryability(sessions, tmp_path, monkeypatch):
    """验证定位失败时保留路由轨迹，并如实记录是否可重试。"""
    from app.services.imports.stages import layout
    from app.services.imports.stages.prepare_pdf import ImportStageError

    with sessions() as session:
        job = _seed(session, tmp_path, monkeypatch)
        attempt = layout._claim(session, job.id)
        layout._route_result(attempt, "text_labels", "failed", "标签不完整")
        layout._fail(session, attempt, ImportStageError("REGION_LAYOUT_TOO_LARGE", "完整清单超限", retryable=False))
        session.refresh(job)
        state = job.stage_states["locating_questions"]
        assert state["fallback"] == "标签不完整"
        assert state["route_history"][-1]["route"] == "text_labels"
        assert state["attempt_token"] == attempt["token"]
        assert state["error"]["retryable"] is False
        assert job.error_detail["retryable"] is False


@pytest.mark.parametrize("superseded", ["new_attempt", "cancelled", "advanced"])
def test_late_layout_failure_does_not_overwrite_current_state(sessions, tmp_path, monkeypatch, superseded):
    """验证迟到的失败不会覆盖已被新尝试、取消或推进的状态。"""
    from copy import deepcopy
    from app.services.imports.stages import layout

    with sessions() as session:
        job = _seed(session, tmp_path, monkeypatch)
        attempt = layout._claim(session, job.id)
        if superseded == "new_attempt":
            job.stage_states = {"locating_questions": {"status": "running", "attempt_token": "new-token"}}
        elif superseded == "cancelled":
            job.cancel_requested = True
            job.status = ImportJobStatus.cancelled
        else:
            job.current_stage = ImportJobStage.awaiting_region_review
            job.status = ImportJobStatus.awaiting_region_review
        session.commit()
        prior = (job.status, job.current_stage, deepcopy(job.stage_states))
        layout._fail(session, attempt, RuntimeError("late failure"))
        session.refresh(job)
        assert (job.status, job.current_stage, job.stage_states) == prior


def _retired_job(session, tmp_path, monkeypatch, *, pipeline, stage, layout_config=None):
    """把批次任务改成退役快照：定位仍需执行而冻结的是旧协议。"""
    job = _seed(session, tmp_path, monkeypatch)
    inputs = {"pipeline_version": pipeline, "recognition_mode": "mineru_llm"}
    if layout_config is not None:
        inputs["layout_config"] = layout_config
    job.stage_inputs = inputs
    job.current_stage = stage
    job.status = ImportJobStatus.queued
    session.commit()
    return job


def test_dispatcher_fails_closed_before_any_stage_for_a_retired_region_snapshot(sessions, tmp_path, monkeypatch):
    """旧 region-v1 快照在派发前失败关闭：不运行任何阶段、不发外部请求、任务原样落失败。"""
    with sessions() as session:
        job = _retired_job(session, tmp_path, monkeypatch, pipeline="region-v1", stage=ImportJobStage.preparing_pdf)
        before_outputs = dict(job.stage_outputs or {})
        assert run_import_job(session, job.id) is False
        session.refresh(job)
        assert job.status is ImportJobStatus.failed
        assert job.error_code == "REGION_LAYOUT_VERSION"
        assert job.error_detail["retryable"] is False
        assert job.stage_states["preparing_pdf"]["status"] == "failed"
        assert job.stage_outputs == before_outputs


def test_dispatcher_fails_closed_for_a_frozen_v3_snapshot_before_mineru(sessions, tmp_path, monkeypatch):
    """v3 冻结的 MinerU 快照连整卷 OCR 都不执行：任何阶段前失败关闭，不刷新协议。"""
    frozen = {**mineru_layout_config(), "label_schema_version": "question-block-labels-v3"}
    with sessions() as session:
        job = _retired_job(
            session, tmp_path, monkeypatch,
            pipeline="mineru-region-v1", stage=ImportJobStage.mineru, layout_config=frozen,
        )
        before_outputs = dict(job.stage_outputs or {})
        assert run_import_job(session, job.id) is False
        session.refresh(job)
        assert job.status is ImportJobStatus.failed
        assert job.error_code == "REGION_LAYOUT_VERSION"
        # 失败记在派发时所在的阶段上：连整卷 OCR 都没有执行，也没有发布任何新产物。
        assert job.stage_states["mineru"]["status"] == "failed"
        assert job.stage_inputs["layout_config"] == frozen
        assert job.stage_outputs == before_outputs


def test_dispatcher_keeps_dispatching_after_locating_already_succeeded(sessions, tmp_path, monkeypatch):
    """历史定位完成后仍派发下游阶段，不依赖下游异常处理的具体策略。"""
    from app.tasks.import_pipeline import dispatcher

    calls = []

    def complete_embedding(session, job_id):
        calls.append(job_id)
        current = session.get(ImportJob, job_id)
        current.stage_states = {**current.stage_states, "embedding": {"status": "succeeded"}}
        current.current_stage = ImportJobStage.deduplicating
        session.commit()

    monkeypatch.setitem(dispatcher._RUNNERS, "embedding", complete_embedding)
    with sessions() as session:
        job = _retired_job(session, tmp_path, monkeypatch, pipeline="region-v1", stage=ImportJobStage.embedding)
        job.stage_states = {"locating_questions": {"status": "succeeded"}}
        frozen_inputs = dict(job.stage_inputs)
        session.commit()
        assert run_import_job(session, job.id) is True
        session.refresh(job)
        assert calls == [job.id]
        assert job.error_code is None
        assert job.current_stage is ImportJobStage.deduplicating
        assert job.stage_inputs == frozen_inputs
        assert job.stage_states["embedding"]["status"] == "succeeded"
