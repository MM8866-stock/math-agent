"""先裁题流水线的区域、确认和逐题发布测试。"""

from __future__ import annotations

import hashlib
import uuid

import pymupdf
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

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
    ModelProviderRevision,
    Paper,
    ProcessingArtifact,
    QuestionCandidate,
)
from app.services.imports.question_crops import crop_question
from app.services.imports.region_review import confirm_regions, save_regions
from app.services.imports.question_regions import parse_region_manifest
from app.services.imports.stages.extract import run_extracting_questions
from app.services.imports.stages.layout import (
    _manifest_from_blocks,
    _page_text_blocks,
    run_locating_questions,
)
from app.services.settings.model_providers import _chat_payload
from app.tasks.import_pipeline.dispatcher import run_import_job
from app.utils.errors import BusinessError, ErrorCode
from tests.conftest import TEST_DB_SYNC_URL, USER_ID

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
    return {
        "schema_version": "question-regions-v1",
        "questions": [
            {
                "question_key": "q0001",
                "source_order": 1,
                "question_no": "1",
                "confidence": 0.95,
                "parts": [{"page_no": 1, "rect": [0, 0, 1000, 400], "role": "question"}],
            },
            {
                "question_key": "q0002",
                "source_order": 2,
                "question_no": "2",
                "confidence": 0.5,
                "parts": [{"page_no": 1, "rect": [0, 600, 1000, 1000], "role": "question"}],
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
    pdf = _colored_pdf()
    _top_pdf, top_images = crop_question(pdf, _manifest()["questions"][0]["parts"])
    _bottom_pdf, bottom_images = crop_question(pdf, _manifest()["questions"][1]["parts"])
    top_red, top_green, _top_blue = _center(top_images[0])
    bottom_red, bottom_green, _bottom_blue = _center(bottom_images[0])
    assert top_green > top_red
    assert bottom_red > bottom_green


def test_text_chat_payload_is_unchanged_but_images_use_multimodal_content():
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
def sessions(setup_database):
    engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    try:
        yield factory
    finally:
        engine.dispose()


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
            "pipeline_version": "region-v1",
            "recognition_mode": "mineru_llm",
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


def test_review_waits_for_confirmation_and_rejects_incomplete_warnings(sessions, tmp_path, monkeypatch):
    with sessions() as session:
        job = _seed(session, tmp_path, monkeypatch)
        run_locating_questions(session, job.id, locator=lambda _pdf: _manifest())
        session.refresh(job)
        assert job.status is ImportJobStatus.awaiting_region_review
        assert run_import_job(session, job.id) is False
        session.refresh(job)
        assert job.status is ImportJobStatus.awaiting_region_review
        with pytest.raises(BusinessError, match="低置信"):
            confirm_regions(session, job.id, 1, [], ADMIN)



def test_model_configuration_failure_marks_the_job_failed(sessions, tmp_path, monkeypatch):
    """模型不可用时必须落到失败，不能把任务留在运行中等待租约。"""

    def unavailable(_pdf):
        raise BusinessError(ErrorCode.RECOGNITION_MODEL_UNAVAILABLE, "题目定位模型尚未启用")

    with sessions() as session:
        job = _seed(session, tmp_path, monkeypatch)
        run_locating_questions(session, job.id, locator=unavailable)
        session.refresh(job)
        assert job.status is ImportJobStatus.failed
        assert job.error_code == "RECOGNITION_MODEL_UNAVAILABLE"
        state = job.stage_states["locating_questions"]
        assert state["status"] == "failed"
        assert state["error"]["message"] == "题目定位模型尚未启用"

def test_stale_region_save_does_not_overwrite_the_newer_revision(sessions, tmp_path, monkeypatch):
    with sessions() as session:
        job = _seed(session, tmp_path, monkeypatch)
        run_locating_questions(session, job.id, locator=lambda _pdf: _manifest())
    with sessions() as first, sessions() as second:
        updated = _manifest()
        updated["questions"][0]["parts"][0]["rect"] = [0, 0, 1000, 350]
        save_regions(first, job.id, 1, updated, ADMIN)
        with pytest.raises(BusinessError, match="重新加载"):
            save_regions(second, job.id, 1, _manifest(), ADMIN)


def test_confirmed_extraction_publishes_only_after_every_question_succeeds(sessions, tmp_path, monkeypatch):
    calls: list[str] = []

    def extract(question, images, _pdf, mode):
        calls.append(question["question_key"])
        assert mode == "mineru_llm"
        assert images and images[0].startswith(b"\x89PNG")
        if question["question_key"] == "q0002" and calls.count("q0002") == 1:
            raise RuntimeError("第二题暂时失败")
        return {"stem_markdown": question["question_key"], "answer": "A"}

    with sessions() as session:
        job = _seed(session, tmp_path, monkeypatch)
        run_locating_questions(session, job.id, locator=lambda _pdf: _manifest())
        assert confirm_regions(session, job.id, 1, ["q0002:low_confidence"], ADMIN)["dispatched"] is True
        assert confirm_regions(session, job.id, 1, ["q0002:low_confidence"], ADMIN)["dispatched"] is False
        run_extracting_questions(session, job.id, extractor=extract)
        session.refresh(job)
        assert job.status is ImportJobStatus.failed
        assert job.error_detail["question_key"] == "q0002"
        assert session.scalar(select(QuestionCandidate.id).where(QuestionCandidate.import_job_id == job.id)) is None
        run_extracting_questions(session, job.id, extractor=extract)
        rows = list(session.scalars(select(QuestionCandidate).where(QuestionCandidate.import_job_id == job.id)))
        assert sorted(row.question_no for row in rows) == ["1", "2"]
        assert calls == ["q0001", "q0002", "q0002"]


def _text_pdf() -> bytes:
    stream = b"BT /F1 12 Tf 40 340 Td (QUESTION-ONE) Tj 0 -260 Td (QUESTION-TWO) Tj ET\n"
    return b"".join((
        b"%PDF-1.4\n",
        b"1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n",
        b"2 0 obj<</Type/Pages/Count 1/Kids[3 0 R]>>endobj\n",
        b"3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 300 400]/Contents 4 0 R"
        b"/Resources<</Font<</F1 5 0 R>>>>>>endobj\n",
        f"4 0 obj<</Length {len(stream)}>>stream\n".encode() + stream + b"endstream\nendobj\n",
        b"5 0 obj<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>endobj\n",
        b"trailer<</Root 1 0 R>>\n%%EOF\n",
    ))


def test_text_blocks_carry_normalized_coordinates():
    blocks = _page_text_blocks(_text_pdf())
    assert [block["text"] for block in blocks] == ["QUESTION-ONE", "QUESTION-TWO"]
    assert all(block["page_no"] == 1 for block in blocks)
    assert all(block["id"].startswith("p1b") for block in blocks)
    for block in blocks:
        x0, y0, x1, y1 = block["rect"]
        assert 0 <= x0 < x1 <= 1000 and 0 <= y0 < y1 <= 1000
    assert blocks[0]["rect"][1] < blocks[1]["rect"][1]


def test_text_layout_groups_blocks_into_valid_regions():
    blocks = [
        {"id": "p1b1", "page_no": 1, "rect": [50.0, 100.0, 950.0, 200.0], "text": "1."},
        {"id": "p2b1", "page_no": 2, "rect": [50.0, 60.0, 950.0, 160.0], "text": "续"},
        {"id": "p1b2", "page_no": 1, "rect": [50.0, 220.0, 950.0, 320.0], "text": "2."},
    ]
    manifest = _manifest_from_blocks(
        {
            "questions": [
                {"question_no": "1", "block_ids": ["p1b1", "p2b1"], "confidence": 0.9},
                {"question_no": "2", "block_ids": ["p1b2", "p1b9"]},
            ]
        },
        blocks,
    )
    assert manifest["schema_version"] == "question-regions-v1"
    first, second = manifest["questions"]
    assert first["parts"] == [
        {"page_no": 1, "rect": [50.0, 100.0, 950.0, 200.0], "role": "question"},
        {"page_no": 2, "rect": [50.0, 60.0, 950.0, 160.0], "role": "question"},
    ]
    assert first["source_order"] == 1 and first["question_key"] == "q0001"
    assert len(second["parts"]) == 1
    parsed = parse_region_manifest(manifest, page_count=2)
    assert all(question["valid"] for question in parsed["questions"])


def test_question_bands_cover_options_and_figures_up_to_the_next_question():
    """模型只圈题号行时，区域要补齐到下一题之前，并含题干、选项和图形。"""

    blocks = [
        {"id": "p1b1", "page_no": 1, "rect": [50.0, 100.0, 300.0, 110.0], "text": "1."},
        {"id": "p1b2", "page_no": 1, "rect": [50.0, 120.0, 950.0, 140.0], "text": "题干"},
        {"id": "p1b3", "page_no": 1, "rect": [60.0, 150.0, 400.0, 170.0], "text": "A. 选项"},
        {"id": "p1b4", "page_no": 1, "rect": [60.0, 200.0, 500.0, 300.0], "text": "", "image": True},
        {"id": "p1b5", "page_no": 1, "rect": [50.0, 400.0, 300.0, 410.0], "text": "2."},
        {"id": "p1b6", "page_no": 1, "rect": [50.0, 420.0, 950.0, 520.0], "text": "第二题题干"},
        {"id": "p1b7", "page_no": 1, "rect": [400.0, 940.0, 600.0, 950.0], "text": "第 1 页 共 2 页"},
    ]
    manifest = _manifest_from_blocks(
        {
            "questions": [
                {"question_no": "1", "block_ids": ["p1b1"]},
                {"question_no": "2", "block_ids": ["p1b5"]},
            ]
        },
        blocks,
    )
    first, second = manifest["questions"]
    assert first["parts"] == [{"page_no": 1, "rect": [50.0, 100.0, 950.0, 300.0], "role": "question"}]
    # 末题不受页脚页码影响：下边界停在正文末行，而不是页面底部。
    assert second["parts"] == [{"page_no": 1, "rect": [50.0, 400.0, 950.0, 520.0], "role": "question"}]


def test_layout_json_parser_tolerates_code_fences_and_prose():
    from app.services.imports.stages.layout import _loads_object

    payload = '{"schema_version":"question-regions-v1","questions":[]}'
    assert _loads_object(payload) == {"schema_version": "question-regions-v1", "questions": []}
    assert _loads_object(f"```json\n{payload}\n```") is not None
    assert _loads_object(f"结果如下：\n{payload}\n以上。") is not None
    assert _loads_object("完全不是 JSON") is None


def test_question_number_anchors_split_the_paper_into_bands():
    """题号行是分题锚点：每题覆盖到下一题之前，跨页自动接续。"""

    from app.services.imports.stages.layout import _manifest_from_anchors, _rule_anchors

    blocks = [
        {"id": "p1b1", "page_no": 1, "rect": [60, 100, 200, 120], "text": "一、选择题"},
        {"id": "p1b2", "page_no": 1, "rect": [60, 130, 700, 150], "text": "1. 已知集合 A"},
        {"id": "p1b3", "page_no": 1, "rect": [70, 160, 400, 180], "text": "A. 选项一"},
        {"id": "p1b4", "page_no": 1, "rect": [60, 200, 700, 240], "text": "2. 下一题"},
        {"id": "p2b1", "page_no": 2, "rect": [60, 90, 700, 110], "text": "3. 第三题"},
        {"id": "p2b2", "page_no": 2, "rect": [60, 900, 700, 920], "text": "参考答案"},
    ]
    anchors = _rule_anchors(blocks)
    assert [anchor["question_no"] for anchor in anchors] == ["1", "2", "3"]

    manifest = _manifest_from_anchors(anchors, blocks)
    first, second, third = manifest["questions"]
    assert first["parts"] == [{"page_no": 1, "rect": [60.0, 130.0, 700.0, 196.0], "role": "question"}]
    assert second["parts"] == [{"page_no": 1, "rect": [60.0, 200.0, 700.0, 240.0], "role": "question"}]
    # 末题停在正文末行，不把答案区圈进来。
    assert third["parts"] == [{"page_no": 2, "rect": [60.0, 90.0, 700.0, 110.0], "role": "question"}]
    parsed = parse_region_manifest(manifest, page_count=2)
    assert all(question["valid"] for question in parsed["questions"])


def test_confirm_reports_replaced_model_configuration(sessions, tmp_path, monkeypatch):
    """创建后换掉模型配置时，确认必须说明原因而不是让识别中途失败。"""

    with sessions() as session:
        job = _seed(session, tmp_path, monkeypatch)
        run_locating_questions(session, job.id, locator=lambda _pdf: _manifest())
        binding = session.get(
            ModelBinding,
            uuid.UUID(job.stage_inputs["extract_binding"]["binding_id"]),
        )
        binding.config_version += 1
        session.commit()
        with pytest.raises(BusinessError, match="重试"):
            confirm_regions(session, job.id, 1, ["q0002:low_confidence"], ADMIN)


def test_frozen_binding_reason_requires_image_support_for_vision(sessions, tmp_path, monkeypatch):
    """纯文本绑定能用于文本识别，但不能用于视觉识别。"""

    from app.services.imports.recognition import frozen_binding_reason

    with sessions() as session:
        job = _seed(session, tmp_path, monkeypatch)
        snapshot = job.stage_inputs["extract_binding"]
        assert frozen_binding_reason(session, snapshot, images=False) is None
        reason = frozen_binding_reason(session, snapshot, images=True)
        assert reason is not None and "不支持图片" in reason
