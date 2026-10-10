"""先裁题流水线的区域、确认和逐题发布测试。"""

from __future__ import annotations


from datetime import datetime, timezone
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
    """验证定位后等待人工确认，警告未处理完时不允许确认。"""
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


def test_reviewed_low_confidence_question_can_be_confirmed(sessions, tmp_path, monkeypatch):
    """人工核对过的低置信题不再要求二次确认，否则保存一次被重新要求一次。"""

    from app.services.imports.region_review import confirm_regions, region_detail, save_regions

    reviewed = _manifest()
    reviewed["questions"][1]["reviewed"] = True

    with sessions() as session:
        job = _seed(session, tmp_path, monkeypatch)
        run_locating_questions(session, job.id, locator=lambda _pdf: _manifest())
        session.refresh(job)
        detail = region_detail(session, job.id, ADMIN)
        assert detail["low_confidence"] == ["q0002:low_confidence"]

        saved = save_regions(session, job.id, detail["revision"], reviewed, ADMIN)

        # 核对结果跟着清单存下来：重载后仍是已核对，确认不再要令牌。
        assert saved["questions"][1]["reviewed"] is True
        assert saved["low_confidence"] == []
        assert confirm_regions(session, job.id, saved["revision"], [], ADMIN)["confirmed"] is True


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
    """验证过期修订的保存被拒绝，不覆盖更新的版本。"""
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
    """验证确认后逐题抽取，任一题失败则不落任何候选，重试后可全部成功。"""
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
    """验证文本块坐标被归一化到千分制并按阅读顺序排列。"""
    blocks = _page_text_blocks(_text_pdf())
    assert [block["text"] for block in blocks] == ["QUESTION-ONE", "QUESTION-TWO"]
    assert all(block["page_no"] == 1 for block in blocks)
    assert all(block["id"].startswith("p1b") for block in blocks)
    for block in blocks:
        x0, y0, x1, y1 = block["rect"]
        assert 0 <= x0 < x1 <= 1000 and 0 <= y0 < y1 <= 1000
    assert blocks[0]["rect"][1] < blocks[1]["rect"][1]


def test_text_layout_groups_blocks_into_valid_regions():
    """验证文本分块按题聚合成区域，跨页部分识别为续接且清单有效。"""
    blocks = [
        {"id": "p1b1", "page_no": 1, "rect": [50.0, 100.0, 950.0, 200.0], "text": "1."},
        {"id": "p2b1", "page_no": 2, "rect": [50.0, 60.0, 950.0, 160.0], "text": "续"},
        {"id": "p1b2", "page_no": 1, "rect": [50.0, 220.0, 950.0, 320.0], "text": "2."},
    ]
    manifest = _manifest_from_blocks(
        {
            "questions": [
                {"question_no": "1", "block_ids": ["p1b1", "p2b1"], "confidence": 0.9},
                {"question_no": "2", "block_ids": ["p1b2"]},
            ]
        },
        blocks,
    )
    assert manifest["schema_version"] == "question-regions-v1"
    first, second = manifest["questions"]
    assert first["parts"] == [
        {"page_no": 1, "rect": [42.0, 92.0, 970.0, 208.0], "role": "question"},
        {"page_no": 2, "rect": [42.0, 52.0, 970.0, 184.0], "role": "continuation"},
    ]
    assert first["source_order"] == 1 and first["question_key"] == "q0001"
    assert len(second["parts"]) == 1
    parsed = parse_region_manifest(manifest, page_count=2)
    assert all(question["valid"] for question in parsed["questions"])


def test_question_bands_cover_options_and_figures_up_to_the_next_question():
    """完整的块分组必须包括题干、选项与无文字图形，页脚显式排除。"""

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
                {"question_no": "1", "block_ids": ["p1b1", "p1b2", "p1b3", "p1b4"]},
                {"question_no": "2", "block_ids": ["p1b5", "p1b6"]},
            ],
            "excluded_block_ids": ["p1b7"],
        },
        blocks,
    )
    first, second = manifest["questions"]
    assert first["parts"] == [{"page_no": 1, "rect": [42.0, 92.0, 970.0, 324.0], "role": "question"}]
    # 末题不受页脚页码影响：下边界停在正文末行，而不是页面底部。
    assert second["parts"] == [{"page_no": 1, "rect": [42.0, 392.0, 970.0, 544.0], "role": "question"}]


def test_layout_json_parser_tolerates_code_fences_and_prose():
    """验证版面 JSON 解析容忍代码围栏与前后说明文字。"""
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
    assert first["parts"] == [{"page_no": 1, "rect": [52.0, 122.0, 720.0, 188.0], "role": "question"}]
    assert second["parts"] == [{"page_no": 1, "rect": [52.0, 192.0, 720.0, 264.0], "role": "question"}]
    # 末题停在正文末行，不把答案区圈进来。
    assert third["parts"] == [{"page_no": 2, "rect": [52.0, 82.0, 720.0, 134.0], "role": "question"}]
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
        assert reason is not None and "图片能力" in reason


def _numbered_text_pdf() -> bytes:
    """带题号锚点的文本层 PDF：用来区分规则路径与图片路径。"""

    stream = b"BT /F1 12 Tf 40 360 Td (1. first) Tj 0 -60 Td (2. second) Tj 0 -60 Td (3. third) Tj ET\n"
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


def _use_numbered_pdf(
    session, job, tmp_path, binding: ModelBinding | None = None
) -> None:
    """把任务的定位输入换成带题号锚点的 PDF，可选带上冻结的布局绑定。"""

    content = _numbered_text_pdf()
    name = f"{uuid.uuid4()}.pdf"
    (tmp_path / "uploads").mkdir(exist_ok=True)
    (tmp_path / "uploads" / name).write_bytes(content)
    file_rec = File(
        storage_key=f"uploads/{name}",
        original_filename="numbered.pdf",
        mime_type="application/pdf",
        size_bytes=len(content),
        sha256=hashlib.sha256(content).hexdigest(),
        file_type="standard_pdf",
    )
    session.add(file_rec)
    session.flush()
    artifact = ProcessingArtifact(
        import_job_id=job.id,
        file_id=file_rec.id,
        stage=ImportJobStage.preparing_pdf,
        artifact_type="standard_pdf",
        artifact_version="test-numbered",
        checksum=file_rec.sha256,
    )
    session.add(artifact)
    session.flush()
    outputs = dict(job.stage_outputs or {})
    outputs["preparing_pdf"] = {"artifact_id": str(artifact.id)}
    job.stage_outputs = outputs
    if binding is not None:
        job.stage_inputs = {
            **job.stage_inputs,
            "layout_binding": {
                "binding_id": str(binding.id),
                "config_version": binding.config_version,
                "purpose": binding.purpose,
                "model_name": binding.model_name,
                "supports_images": bool((binding.parameters or {}).get("supports_images")),
                "shared_from": None,
            },
        }
    session.commit()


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


def test_block_labels_become_regions_with_computed_geometry():
    """模型只给标签，坐标由文本层算：内容外沿加裁剪边距，题号照抄卷面。"""

    from app.services.imports.stages.layout import _manifest_from_labels

    blocks = [
        {"id": "p1b0", "page_no": 1, "rect": [40.0, 18.0, 680.0, 31.0], "text": "2026/8/31 试卷"},
        {"id": "p1b1", "page_no": 1, "rect": [60.0, 100.0, 700.0, 140.0], "text": "1. 甲"},
        {"id": "p1b2", "page_no": 1, "rect": [70.0, 140.0, 400.0, 160.0], "text": "A. 选项一"},
        {"id": "p1b3", "page_no": 1, "rect": [60.0, 200.0, 700.0, 240.0], "text": "12. 乙"},
        {"id": "p1b4", "page_no": 1, "rect": [60.0, 300.0, 700.0, 340.0], "text": "一、解答题"},
    ]
    payload = {
        "blocks": [
            {"block_id": "p1b0", "question": None, "role": "page_furniture"},
            {"block_id": "p1b1", "question": 1, "role": "question_start", "question_no": "1"},
            {"block_id": "p1b2", "question": 1, "role": "option"},
            {"block_id": "p1b3", "question": 2, "role": "question_start", "question_no": "12."},
            {"block_id": "p1b4", "question": None, "role": "structure"},
        ]
    }
    stats: dict = {}

    manifest = _manifest_from_labels(payload, blocks, stats)

    assert manifest is not None
    first, second = manifest["questions"]
    # 同一道题的题干与选项合成一条，矩形是这些块的外沿加固定边距。
    assert first["parts"] == [
        {"page_no": 1, "rect": [52.0, 92.0, 720.0, 184.0], "role": "question"}
    ]
    # 卷面题号照抄并去掉尾部标点；分组标题和页眉都没进任何区域。
    assert [question["question_no"] for question in manifest["questions"]] == ["1", "12"]
    assert second["parts"][0]["rect"][1] == 192.0
    assert [question["source_order"] for question in manifest["questions"]] == [1, 2]
    assert stats["labelled_questions"] == 2
    assert stats["skipped_blocks"] == 2
    assert all(question["valid"] for question in parse_region_manifest(manifest, page_count=1)["questions"])


def test_block_labels_close_each_region_before_the_next_question():
    """下沿收在同页下一题开始之前：裁剪边距不会把下一题的题干带进来。"""

    from app.services.imports.stages.layout import _manifest_from_labels

    blocks = [
        {"id": "p1b1", "page_no": 1, "rect": [60.0, 100.0, 700.0, 120.0], "text": "1. 甲"},
        {"id": "p1b2", "page_no": 1, "rect": [60.0, 130.0, 700.0, 150.0], "text": "2. 乙"},
    ]
    payload = {
        "blocks": [
            {"block_id": "p1b1", "question": 1, "role": "question_start", "question_no": "1"},
            {"block_id": "p1b2", "question": 2, "role": "question_start", "question_no": "2"},
        ]
    }

    manifest = _manifest_from_labels(payload, blocks)

    assert manifest is not None
    first, second = manifest["questions"]
    # 第 1 题内容下沿 120，加 24 的边距本会盖到第 2 题的题号行，被收在它上方。
    assert first["parts"][0]["rect"][3] == round(second["parts"][0]["rect"][1] - 4.0, 1)
    assert first["parts"][0]["rect"][3] < 130.0


def test_block_labels_span_pages_as_continuation_parts():
    """跨页题按页拆成 parts，第二段起 role 是 continuation。"""

    from app.services.imports.stages.layout import _manifest_from_labels

    blocks = [
        {"id": "p1b1", "page_no": 1, "rect": [60.0, 800.0, 700.0, 860.0], "text": "5. 甲"},
        {"id": "p2b1", "page_no": 2, "rect": [60.0, 100.0, 700.0, 200.0], "text": "（接续）"},
        {"id": "p2b2", "page_no": 2, "rect": [60.0, 300.0, 700.0, 340.0], "text": "6. 乙"},
    ]
    payload = {
        "blocks": [
            {"block_id": "p1b1", "question": 1, "role": "question_start", "question_no": "5"},
            {"block_id": "p2b1", "question": 1, "role": "question_body"},
            {"block_id": "p2b2", "question": 2, "role": "question_start", "question_no": "6"},
        ]
    }

    manifest = _manifest_from_labels(payload, blocks)

    assert manifest is not None
    first = manifest["questions"][0]
    assert [part["page_no"] for part in first["parts"]] == [1, 2]
    assert [part["role"] for part in first["parts"]] == ["question", "continuation"]


def test_block_labels_are_rejected_when_they_cannot_be_used():
    """标注用不了时返回 None，让定位换下一条路，而不是硬凑出区域。"""

    from app.services.imports.stages.layout import _manifest_from_labels

    blocks = [
        {"id": "p1b1", "page_no": 1, "rect": [60.0, 100.0, 700.0, 120.0], "text": "1. 甲"},
        {"id": "p1b2", "page_no": 1, "rect": [60.0, 200.0, 700.0, 220.0], "text": "2. 乙"},
    ]

    # 漏标了第二个输入块，不能以不完整标签发布成功。
    assert _manifest_from_labels(
        {"blocks": [{"block_id": "p1b1", "question": 1, "role": "question_start"}]}, blocks
    ) is None
    # 块编号全是模型编的，对不上文本层。
    assert _manifest_from_labels(
        {
            "blocks": [
                {"block_id": "x9", "question": 1, "role": "question_start"},
                {"block_id": "x8", "question": 2, "role": "question_start"},
            ]
        },
        blocks,
    ) is None
    # 全是页眉页脚与分组标题：没有题目。
    assert _manifest_from_labels(
        {
            "blocks": [
                {"block_id": "p1b1", "question": None, "role": "page_furniture"},
                {"block_id": "p1b2", "question": None, "role": "structure"},
            ]
        },
        blocks,
    ) is None
    assert _manifest_from_labels({"blocks": []}, blocks) is None


def test_scanned_pdf_keeps_the_vision_rectangles_as_given():
    """没有文本层时坐标只能来自模型：原样收下，只做结构校验。"""

    from app.services.imports.stages.layout import _normalize_vision_manifest

    usable = {
        "schema_version": "question-regions-v1",
        "questions": [
            {"question_no": "1", "confidence": 0.9, "parts": [{"page_no": 1, "rect": [60, 100, 700, 120], "role": "question"}]},
            {"question_no": "2", "confidence": 0.9, "parts": [{"page_no": 1, "rect": [60, 200, 700, 220], "role": "question"}]},
        ],
    }
    only_one = {
        "schema_version": "question-regions-v1",
        "questions": [
            {"question_no": "1", "parts": [{"page_no": 1, "rect": [60, 100, 700, 120], "role": "question"}]},
        ],
    }
    bad_rect = {
        "schema_version": "question-regions-v1",
        "questions": [
            {"question_no": "1", "parts": [{"page_no": 1, "rect": [60, 100, 700, 120], "role": "question"}]},
            {"question_no": "2", "parts": [{"page_no": 1, "rect": [700, 120, 60, 100], "role": "question"}]},
        ],
    }
    wrong_schema = {
        "schema_version": "question-regions-v2",
        "questions": [
            {"question_no": "1", "parts": [{"page_no": 1, "rect": [60, 100, 700, 120], "role": "question"}]},
            {"question_no": "2", "parts": [{"page_no": 1, "rect": [60, 200, 700, 220], "role": "question"}]},
        ],
    }

    normalized = _normalize_vision_manifest(usable)
    assert normalized is not None
    assert normalized["questions"][0]["parts"] == [
        {"page_no": 1, "rect": [60.0, 100.0, 700.0, 120.0], "role": "question"}
    ]
    assert _normalize_vision_manifest(only_one) is not None
    assert _normalize_vision_manifest(bad_rect) is None
    assert _normalize_vision_manifest(wrong_schema) is None


def test_running_header_and_footer_are_kept_out_of_question_bands():
    """跨页重复出现在同一位置的页眉页脚不算正文：条带不伸到页脚，续段不从页眉开始。"""

    from app.services.imports.stages.layout import (
        _edge_block_ids,
        _manifest_from_anchors,
        _rule_anchors,
    )

    blocks = [
        {"id": "p1head", "page_no": 1, "rect": [40.0, 18.0, 680.0, 31.0], "text": "2026/8/31 17:26 试卷 -学生版"},
        {"id": "p1b1", "page_no": 1, "rect": [60.0, 100.0, 700.0, 140.0], "text": "1. 甲"},
        {"id": "p1b2", "page_no": 1, "rect": [60.0, 600.0, 700.0, 640.0], "text": "2. 乙"},
        {"id": "p1foot", "page_no": 1, "rect": [40.0, 972.0, 960.0, 982.0], "text": "about:blank 1/2"},
        {"id": "p2head", "page_no": 2, "rect": [40.0, 18.0, 680.0, 31.0], "text": "2026/8/31 17:26 试卷 -学生版"},
        {"id": "p2b1", "page_no": 2, "rect": [60.0, 100.0, 700.0, 300.0], "text": "（第 2 题的接续内容）"},
        {"id": "p2b2", "page_no": 2, "rect": [60.0, 400.0, 700.0, 440.0], "text": "3. 丙"},
        {"id": "p2foot", "page_no": 2, "rect": [40.0, 972.0, 960.0, 982.0], "text": "about:blank 2/2"},
    ]

    assert _edge_block_ids(blocks) == {"p1head", "p1foot", "p2head", "p2foot"}
    questions = _manifest_from_anchors(_rule_anchors(blocks), blocks)["questions"]

    second = questions[1]
    assert second["parts"][0]["rect"] == [52.0, 592.0, 720.0, 664.0]
    assert second["parts"][0]["rect"][3] < 972.0  # 不跟页脚连成一片
    assert second["parts"][1]["page_no"] == 2
    assert second["parts"][1]["rect"] == [52.0, 92.0, 720.0, 324.0]  # 从正文开始，不含页眉
    assert all(part["rect"][3] <= 900.0 for q in questions for part in q["parts"])

def test_layout_records_the_route_and_why_it_skipped_images(sessions, tmp_path, monkeypatch):
    """不能用图片时仍然走标签路径，并把不能用图片的原因写进任务状态。"""

    from app.services.imports.stages import layout as layout_module

    async def fake_labels(_model, blocks, pages):
        # 不能用图片时不该渲染整页预览。
        assert pages == []
        return {
            "blocks": [
                {
                    "block_id": block["id"],
                    "question": index,
                    "role": "question_start",
                    "question_no": str(index),
                }
                for index, block in enumerate(blocks, start=1)
            ]
        }

    with sessions() as session:
        job = _seed(session, tmp_path, monkeypatch)
        binding = _layout_binding(session, supports_images=False)
        _use_numbered_pdf(session, job, tmp_path, binding)
        # 凭证与网络不在本用例范围内：这里只看门禁判定与路由记录。
        monkeypatch.setattr(layout_module, "load_frozen_model", lambda *_args, **_kwargs: object())
        monkeypatch.setattr(layout_module, "_request_block_labels", fake_labels)

        run_locating_questions(session, job.id)
        session.refresh(job)

        assert job.status is ImportJobStatus.awaiting_region_review, (job.error_code, job.error_detail)
        state = job.stage_states["locating_questions"]
        regions = job.stage_outputs["regions"]
        assert state["route"] == "text_labels"
        assert regions["route"] == "text_labels"
        assert "图片" in state["fallback"]
        assert regions["route_reason"] == state["fallback"]
        assert len(regions["original_manifest"]["questions"]) == 3


def test_layout_falls_back_to_anchor_rules_when_labelling_fails(sessions, tmp_path, monkeypatch):
    """标注这条路走不通时退回题号锚点规则，并留下原因，不静默换路。"""

    from app.services.imports.stages import layout as layout_module

    async def broken_labels(_model, _blocks, _pages):
        raise RuntimeError("endpoint refused")

    with sessions() as session:
        job = _seed(session, tmp_path, monkeypatch)
        binding = _layout_binding(session, supports_images=False)
        _use_numbered_pdf(session, job, tmp_path, binding)
        monkeypatch.setattr(layout_module, "load_frozen_model", lambda *_args, **_kwargs: object())
        monkeypatch.setattr(layout_module, "_request_block_labels", broken_labels)

        run_locating_questions(session, job.id)
        session.refresh(job)

        assert job.status is ImportJobStatus.awaiting_region_review, (job.error_code, job.error_detail)
        state = job.stage_states["locating_questions"]
        assert state["route"] == "text_anchor_rules"
        assert "RuntimeError" in state["fallback"]
        assert len(job.stage_outputs["regions"]["original_manifest"]["questions"]) == 3


def test_layout_uses_the_vision_labels_route_when_the_binding_can_take_images(
    sessions, tmp_path, monkeypatch
):
    """绑定能收图片时把整页图一起送去标注，route 记成 vision_labels。

    图片只是版面参考：坐标仍然由文本层算，模型在这条路上不给矩形。
    """

    from app.services.imports.stages import layout as layout_module

    async def fake_labels(_model, blocks, pages):
        assert pages
        return {
            "blocks": [
                {
                    "block_id": block["id"],
                    "question": index,
                    "role": "question_start",
                    "question_no": str(index),
                }
                for index, block in enumerate(blocks, start=1)
            ]
        }

    with sessions() as session:
        job = _seed(session, tmp_path, monkeypatch)
        binding = _layout_binding(session, supports_images=True)
        _use_numbered_pdf(session, job, tmp_path, binding)
        monkeypatch.setattr(layout_module, "load_frozen_model", lambda *_args, **_kwargs: object())
        monkeypatch.setattr(layout_module, "_request_block_labels", fake_labels)

        run_locating_questions(session, job.id)
        session.refresh(job)

        state = job.stage_states["locating_questions"]
        assert state["route"] == "vision_labels"
        assert "fallback" not in state
        manifest = job.stage_outputs["regions"]["original_manifest"]
        assert len(manifest["questions"]) == 3
        # 坐标来自文本层，不是模型：每条都贴着自己的块外沿加边距。
        assert all(part["rect"][2] <= 1000.0 for q in manifest["questions"] for part in q["parts"])


def test_relocating_refreshes_the_manifest_the_review_reads(sessions, tmp_path, monkeypatch):
    """同一修订上重新定位后，校对页必须读到新的区域清单，不能复用旧产物。"""

    from app.services.imports.region_review import region_detail

    updated = _manifest()
    updated["questions"][0]["parts"] = [{"page_no": 1, "rect": [0, 0, 1000, 500], "role": "question"}]

    with sessions() as session:
        job = _seed(session, tmp_path, monkeypatch)
        run_locating_questions(session, job.id, locator=lambda _pdf: _manifest())
        assert region_detail(session, job.id, ADMIN)["questions"][0]["parts"][0]["rect"] == [
            0.0,
            0.0,
            1000.0,
            400.0,
        ]

        job.current_stage = ImportJobStage.locating_questions
        job.status = ImportJobStatus.queued
        session.commit()
        run_locating_questions(session, job.id, locator=lambda _pdf: updated)

        assert region_detail(session, job.id, ADMIN)["questions"][0]["parts"][0]["rect"] == [
            0.0,
            0.0,
            1000.0,
            500.0,
        ]

def test_running_extraction_holds_a_lease_so_reconcile_keeps_hands_off(
    sessions, tmp_path, monkeypatch
):
    """识别是分钟级长阶段：必须写下租约，否则对账会把它当卡死任务反复并发重派。"""

    from app.services.imports.stages import extract as extract_module
    from app.tasks.parse_tasks import _job_requires_dispatch

    with sessions() as session:
        job = _seed(session, tmp_path, monkeypatch)
        run_locating_questions(session, job.id, locator=lambda _pdf: _manifest())
        session.refresh(job)
        confirm_regions(session, job.id, 1, ["q0002:low_confidence"], ADMIN)
        session.refresh(job)

        attempt = extract_module._claim(session, job.id)
        session.refresh(job)

        state = job.stage_states["extracting_questions"]
        assert state["status"] == "running"
        assert state["attempt_token"] == attempt["token"]
        assert state["attempt_expires_at"]
        assert _job_requires_dispatch(job, now=datetime.now(timezone.utc)) is False


def test_extraction_marks_candidates_ready_for_the_embedding_stage(
    sessions, tmp_path, monkeypatch
):
    """识别发布候选题后，向量阶段必须认为候选题已就绪（先裁题流水线看 extracting_questions）。"""

    from app.services.imports.stages.embed import candidates_ready
    from app.services.imports.stages.extract import run_extracting_questions

    def extractor(question, _images, _pdf, _mode):
        return {
            "question_no": question.get("question_no"),
            "stem_markdown": f"题干 {question['question_key']}",
            "options": [],
        }

    with sessions() as session:
        job = _seed(session, tmp_path, monkeypatch)
        run_locating_questions(session, job.id, locator=lambda _pdf: _manifest())
        session.refresh(job)
        confirm_regions(session, job.id, 1, ["q0002:low_confidence"], ADMIN)
        session.refresh(job)

        run_extracting_questions(session, job.id, extractor=extractor)
        session.refresh(job)

        states = job.stage_states
        assert states["extracting_questions"]["status"] == "succeeded"
        assert states["extracting_questions"]["finished_count"] == 2
        # 先裁题流水线不伪造旧流水线的 splitting 状态，就绪判定按流水线版本分流。
        assert "splitting" not in states
        assert candidates_ready(job) is True
        assert job.current_stage is ImportJobStage.embedding
        assert job.status is ImportJobStatus.running
        assert job.error_code is None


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


def test_extraction_fails_when_no_question_yields_a_stem(sessions, tmp_path, monkeypatch):
    """整份都识别不出题干时必须失败：把空壳候选题发布成成功会让整份导入白跑。"""

    def extractor(question, _images, _pdf, _mode):
        return {
            "question_no": question.get("question_no"),
            "stem_markdown": "",
            "options": [],
        }

    with sessions() as session:
        job = _seed(session, tmp_path, monkeypatch)
        run_locating_questions(session, job.id, locator=lambda _pdf: _manifest())
        session.refresh(job)
        confirm_regions(session, job.id, 1, ["q0002:low_confidence"], ADMIN)
        session.refresh(job)

        run_extracting_questions(session, job.id, extractor=extractor)
        session.refresh(job)

        assert job.status is ImportJobStatus.failed
        assert job.error_code == "QUESTION_EXTRACT_EMPTY"
        assert job.current_stage is ImportJobStage.extracting_questions
        remaining = session.scalars(
            select(QuestionCandidate).where(QuestionCandidate.import_job_id == job.id)
        ).all()
        assert remaining == []


def test_republishing_candidates_invalidates_downstream_stage_states(
    sessions, tmp_path, monkeypatch
):
    """候选题重新发布后旧的向量/去重/分流状态必须作废，否则分流会跳过新候选题。"""

    def extractor(question, _images, _pdf, _mode):
        return {
            "question_no": question.get("question_no"),
            "stem_markdown": f"题干 {question['question_key']}",
            "options": [],
        }

    with sessions() as session:
        job = _seed(session, tmp_path, monkeypatch)
        run_locating_questions(session, job.id, locator=lambda _pdf: _manifest())
        session.refresh(job)
        confirm_regions(session, job.id, 1, ["q0002:low_confidence"], ADMIN)
        session.refresh(job)
        # 模拟这份任务此前已经跑完向量、去重与分流。
        states = dict(job.stage_states or {})
        states.update(
            {
                "embedding": {"status": "succeeded"},
                "deduplicating": {"status": "succeeded"},
                "routing": {"status": "succeeded"},
            }
        )
        job.stage_states = states
        session.commit()

        run_extracting_questions(session, job.id, extractor=extractor)
        session.refresh(job)

        assert "embedding" not in job.stage_states
        assert "deduplicating" not in job.stage_states
        assert "routing" not in job.stage_states
        assert job.current_stage is ImportJobStage.embedding


def test_candidate_with_figure_references_waits_for_a_real_figure_asset(
    sessions, tmp_path, monkeypatch
):
    """带图形的题不能拿整题裁剪图冒充图形：标问题进人工审核，图形线索留在证据里。"""

    from app.models import CandidateStatus

    def extractor(question, _images, _pdf, _mode):
        return {
            "question_no": question.get("question_no"),
            "stem_markdown": f"题干 {question['question_key']}",
            "options": [{"label": "A", "text": "1"}],
            "figure_refs": ["图中的三角形"],
        }

    with sessions() as session:
        job = _seed(session, tmp_path, monkeypatch)
        run_locating_questions(session, job.id, locator=lambda _pdf: _manifest())
        session.refresh(job)
        confirm_regions(session, job.id, 1, ["q0002:low_confidence"], ADMIN)
        session.refresh(job)

        run_extracting_questions(session, job.id, extractor=extractor)
        session.refresh(job)

        candidates = session.scalars(
            select(QuestionCandidate)
            .where(QuestionCandidate.import_job_id == job.id)
            .order_by(QuestionCandidate.source_order)
        ).all()
        assert len(candidates) == 2
        first = candidates[0]
        assert first.figures is None
        assert first.hard_gate_failed is True
        assert first.status is CandidateStatus.review_required
        assert "figure_asset_missing" in (first.splitting_metrics or {})["problems"]
        assert first.split_evidence["figure_refs"] == ["图中的三角形"]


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


def test_old_region_save_keeps_legacy_crop_profile(sessions, tmp_path, monkeypatch):
    """验证旧任务保存区域时沿用历史裁剪配置，未改动题目的裁剪保持不变。"""
    from app.services.imports.layout_config import CROP_PROFILE, LEGACY_CROP_PROFILE
    from app.services.imports.region_review import region_detail
    from app.services.imports.stages.extract import _artifact_bytes
    from app.services.imports.stages.layout import _store_question

    with sessions() as session:
        job = _seed(session, tmp_path, monkeypatch)
        run_locating_questions(session, job.id, locator=lambda _pdf: _manifest())
        assert region_detail(session, job.id, ADMIN)["crop_profile"] == CROP_PROFILE
        regions = dict(job.stage_outputs["regions"])
        old_crops = {}
        for question in _manifest()["questions"]:
            pdf, images = crop_question(_colored_pdf(), question["parts"], profile=LEGACY_CROP_PROFILE)
            old_crops[question["question_key"]] = _store_question(session, job, question, pdf, images, regions["source_sha256"], 1, crop_profile=LEGACY_CROP_PROFILE)
        regions.update(crops=old_crops)
        regions.pop("crop_profile")
        regions.pop("layout_config")
        job.stage_outputs = {**job.stage_outputs, "regions": regions}
        session.commit()
        updated = _manifest()
        updated["questions"][0]["parts"][0]["rect"] = [0, 0, 1000, 350]
        saved = save_regions(session, job.id, 1, updated, ADMIN)
        assert saved["crop_profile"] == LEGACY_CROP_PROFILE
        assert job.stage_outputs["regions"]["crops"]["q0002"] == old_crops["q0002"]
        crop = job.stage_outputs["regions"]["crops"]["q0001"]
        assert crop["crop_profile"] == LEGACY_CROP_PROFILE
        actual = _artifact_bytes(session, crop["preview_artifact_ids"][0])
        _, expected = crop_question(_colored_pdf(), updated["questions"][0]["parts"], profile=LEGACY_CROP_PROFILE)
        assert actual == expected[0]


def test_unassigned_content_requires_revision_specific_acceptance_even_if_reviewed(sessions, tmp_path, monkeypatch):
    """验证未归属内容即使已复核也需按当前修订的令牌逐次确认。"""
    with sessions() as session:
        job = _seed(session, tmp_path, monkeypatch)
        run_locating_questions(session, job.id, locator=lambda _pdf: _manifest())
        regions = dict(job.stage_outputs["regions"])
        regions["block_evidence"] = [{"block_id": "p1g1", "page_no": 1, "rect": [100, 450, 400, 550], "disposition": "unassigned", "question_key": None}]
        job.stage_outputs = {**job.stage_outputs, "regions": regions}
        session.commit()
        reviewed = _manifest()
        for question in reviewed["questions"]:
            question["reviewed"] = True
        first = save_regions(session, job.id, 1, reviewed, ADMIN)
        assert first["diagnostics"][0]["code"] == "unassigned_content"
        old_token = first["diagnostics"][0]["token"]
        with pytest.raises(BusinessError, match="未归属"):
            confirm_regions(session, job.id, first["revision"], [], ADMIN)
        second = save_regions(session, job.id, first["revision"], reviewed, ADMIN)
        token = second["diagnostics"][0]["token"]
        assert token != old_token
        with pytest.raises(BusinessError, match="未归属"):
            confirm_regions(session, job.id, second["revision"], [old_token], ADMIN)
        assert confirm_regions(session, job.id, second["revision"], [token], ADMIN)["confirmed"]


def test_owned_content_cut_is_invalid_until_the_saved_frame_is_fixed(sessions, tmp_path, monkeypatch):
    """验证切到已归属内容的框判为无效，修正裁剪框重新保存后才可确认。"""
    with sessions() as session:
        job = _seed(session, tmp_path, monkeypatch)
        run_locating_questions(session, job.id, locator=lambda _pdf: _manifest())
        regions = dict(job.stage_outputs["regions"])
        regions["block_evidence"] = [{"block_id": "p1g1", "page_no": 1, "rect": [100, 350, 400, 450], "disposition": "assigned", "question_key": "q0001"}]
        job.stage_outputs = {**job.stage_outputs, "regions": regions}
        session.commit()
        reviewed = _manifest()
        for question in reviewed["questions"]:
            question["reviewed"] = True
        saved = save_regions(session, job.id, 1, reviewed, ADMIN)
        assert saved["questions"][0]["valid"] is False
        assert "content_cut" in saved["questions"][0]["errors"]
        assert "q0001" not in job.stage_outputs["regions"]["crops"]
        with pytest.raises(BusinessError, match="无效"):
            confirm_regions(session, job.id, saved["revision"], [item["token"] for item in saved["diagnostics"]], ADMIN)
        reviewed["questions"][0]["parts"][0]["rect"][3] = 500
        fixed = save_regions(session, job.id, saved["revision"], reviewed, ADMIN)
        assert fixed["questions"][0]["valid"] is True
        assert fixed["diagnostics"] == []
        assert confirm_regions(session, job.id, fixed["revision"], [], ADMIN)["confirmed"]


def test_confirmed_region_cannot_be_relocated(sessions, tmp_path, monkeypatch):
    """验证已确认的区域不能再被重新定位，原输出保持不变。"""
    from copy import deepcopy
    from app.services.imports.stages.prepare_pdf import ImportStageSuperseded

    with sessions() as session:
        job = _seed(session, tmp_path, monkeypatch)
        run_locating_questions(session, job.id, locator=lambda _pdf: _manifest())
        confirm_regions(session, job.id, 1, ["q0002:low_confidence"], ADMIN)
        job.current_stage = ImportJobStage.locating_questions
        session.commit()
        before = deepcopy(job.stage_outputs["regions"])
        with pytest.raises(ImportStageSuperseded):
            run_locating_questions(session, job.id, locator=lambda _pdf: _manifest())
        assert job.stage_outputs["regions"] == before
