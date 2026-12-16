"""合成两题标准 PDF、MinerU 3.4.4 hybrid 产物，以及只替换外部 HTTP 的网关。"""

from __future__ import annotations

import base64
import hashlib
import json
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
import uuid

import fitz
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.dependencies import Identity, UserRole
from app.clients.embedding_constants import EMBEDDING_DIMENSION, QUESTION_EMBEDDING_PURPOSE
from app.schemas.process_policy import parameter_defaults
from app.clients.split_constants import LAYOUT_PURPOSE, VISION_PURPOSE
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
    QuestionQuality,
    QuestionType,
    ReviewPolicy,
)
from app.pipeline.mineru_client import MinerUResult
from app.services.imports.artifact_versions import STANDARD_PDF_ARTIFACT_VERSION
from app.services.imports.layout_config import mineru_layout_config_v4
from app.services.imports.mineru_snapshot import mineru_config_snapshot
from app.services.imports.question_regions import _V2_PART_KEYS, _V2_QUESTION_KEYS
from app.services.questions.source_review import content_hash_of
from app.services.secrets import encrypt_secret

USER_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")
ADMIN = Identity(user_id=USER_ID, role=UserRole.admin)
PAGE_SIZE = (595, 842)
MARKER = "MINERU-BODY-MARKER-7f3a"
QUESTION_TEXT = ("1. 已知集合 A", "2. 求函数值")


def standard_pdf() -> bytes:
    """595x842 的一页两题，文字落在版面框内。"""

    document = fitz.open()
    page = document.new_page(width=PAGE_SIZE[0], height=PAGE_SIZE[1])
    page.insert_text((72, 120), QUESTION_TEXT[0])
    page.insert_text((72, 460), QUESTION_TEXT[1])
    content = document.tobytes()
    document.close()
    return content


def _span(bbox: list[float], text: str) -> dict:
    return {"bbox": bbox, "content": text, "type": "text"}


def _text_block(bbox: list[float], text: str) -> dict:
    return {"type": "text", "bbox": bbox, "lines": [{"spans": [_span(bbox, text)]}]}


def layout_document() -> dict:
    """页面 point 与标准 PDF 同尺寸，坐标只来自 layout.json。"""

    blocks = [
        _text_block([60, 90, 280, 140], QUESTION_TEXT[0]),
        _text_block([60, 420, 280, 480], QUESTION_TEXT[1]),
    ]
    return {
        "_version_name": "3.4.4",
        "_backend": "hybrid",
        "pdf_info": [
            {
                "page_idx": 0,
                "page_size": [PAGE_SIZE[0], PAGE_SIZE[1]],
                "para_blocks": blocks,
                "discarded_blocks": [],
                "preproc_blocks": blocks,
            }
        ],
    }


def mineru_result(tmp_path: Path) -> MinerUResult:
    """在 tmp_path 下写出 full.md、layout/model JSON 与 PDF，返回对应的 MinerUResult。"""
    root = tmp_path / "mineru-result"
    root.mkdir(parents=True)
    markdown = root / "full.md"
    markdown.write_text(f"# 试卷\n\n公式 $x+1=2\n\n{MARKER}\n", encoding="utf-8")
    content_list = root / "content_list.json"
    content_list.write_text(
        json.dumps([{"page_idx": 0, "type": "text", "text": MARKER}], ensure_ascii=False),
        encoding="utf-8",
    )
    layout = root / "layout.json"
    layout.write_text(json.dumps(layout_document(), ensure_ascii=False), encoding="utf-8")
    model = root / "model.json"
    model.write_text("[]", encoding="utf-8")
    return MinerUResult(
        batch_id="batch-region-v2",
        request_id="request-region-v2",
        markdown_path=markdown,
        content_list_path=content_list,
        asset_dir=root,
        raw_json_paths=(layout, model),
    )


class FakeMinerUClient:
    """记录调用次数、并在提交与轮询时校验入参的假 MinerU 客户端。"""
    def __init__(self, result: MinerUResult):
        self.result = result
        self.submit_calls = 0
        self.poll_calls = 0
        self.submitted_names: list[str] = []

    async def submit_file(self, file_path, *, content_factory=None, cancel_requested=None):
        """记录提交调用与文件名，校验 PDF 内容后返回固定 batch_id。"""
        self.submit_calls += 1
        self.submitted_names.append(Path(file_path).name)
        if content_factory is None:
            content = Path(file_path).read_bytes()
        else:
            content = b"".join([chunk async for chunk in content_factory()])
        assert content.startswith(b"%PDF")
        assert cancel_requested is None or not cancel_requested()
        return self.result.batch_id

    async def poll_result(self, batch_id, output_dir, *, cancel_requested=None):
        """记录轮询调用，校验 batch_id 与取消状态后返回预置结果。"""
        del output_dir
        self.poll_calls += 1
        assert batch_id == self.result.batch_id
        assert cancel_requested is None or not cancel_requested()
        return self.result


class RecordingGateway:
    """只替代外部模型响应。未识别的调用直接失败，避免悄悄打到网络。"""

    def __init__(self, *, force_label_schema: str | None = None):
        self.force_label_schema = force_label_schema
        self.label_calls = 0
        self.label_instructions: list[str] = []
        self.vision_calls = 0
        self.embed_calls = 0
        self.vision_images: list[list[bytes]] = []
        self.vision_parts: list[list[tuple[str, str]]] = []
        self.embed_inputs: list[list[str]] = []

    async def chat(self, **kwargs):
        """按系统指令区分标签/精识别请求返回预置响应，拒绝携带全卷正文的调用。"""
        messages = kwargs.get("messages") or []
        instruction = _message_text(messages, "system")
        user = _message_text(messages, "user")
        if _is_label_instruction(instruction):
            self.label_calls += 1
            self.label_instructions.append(instruction)
            if MARKER in user or MARKER in instruction:
                raise AssertionError("标签请求带入了整卷 MinerU 正文")
            return _chat_body(_labels_for(user, self.force_label_schema or _requested_label_schema(instruction)))
        if _is_visual_request(messages):
            self.vision_calls += 1
            images, parts = _visual_payload(messages)
            if MARKER in user or any(text in user for text in QUESTION_TEXT):
                raise AssertionError("精识别请求包含全卷正文或逐题 MinerU 文本")
            self.vision_images.append(images)
            self.vision_parts.append(parts)
            return _chat_body(_visual_result(user, parts))
        raise AssertionError(f"意外的模型对话: {instruction[:120] or user[:120]}")

    async def embed(self, **kwargs):
        """记录向量调用，校验维度与输入不含全卷正文后返回固定向量。"""
        self.embed_calls += 1
        inputs = list(kwargs.get("input_texts") or [])
        if kwargs.get("dimensions") != EMBEDDING_DIMENSION:
            raise AssertionError("向量维度与冻结配置不一致")
        if any(MARKER in text or any(piece in text for piece in QUESTION_TEXT) for text in inputs):
            raise AssertionError("向量请求包含全卷或 MinerU 正文")
        self.embed_inputs.append(inputs)
        data = []
        for index, _text in enumerate(inputs):
            vector = [0.0] * EMBEDDING_DIMENSION
            vector[index % EMBEDDING_DIMENSION] = 1.0
            vector[(index + 3) % EMBEDDING_DIMENSION] = 0.25
            data.append({"index": index, "embedding": vector})
        return {"data": data}

    def unexpected(self, *_args, **_kwargs):
        """未预期的外部调用一律直接断言失败。"""
        raise AssertionError("网关出现未允许的外部调用")

    def __getattr__(self, name: str):
        if name.startswith("_"):
            raise AttributeError(name)
        return self.unexpected


def install_gateway(monkeypatch, gateway: RecordingGateway) -> None:
    """把 layout/extract/embed 三个阶段的模型网关替换为 RecordingGateway。"""
    monkeypatch.setattr(
        "app.services.imports.stages.layout.get_model_http_gateway", lambda: gateway
    )
    monkeypatch.setattr(
        "app.services.imports.stages.extract.get_model_http_gateway", lambda: gateway
    )
    monkeypatch.setattr(
        "app.services.imports.stages.embed.get_model_http_gateway", lambda: gateway
    )


def seed_region_job(session: Session, storage_root: Path) -> dict:
    """写入标准 PDF、文件与裁剪任务等数据，返回后续断言所需的关键 ID。"""
    content = standard_pdf()
    file_id = uuid.uuid4()
    storage_key = f"uploads/{file_id}.pdf"
    path = storage_root / storage_key
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    digest = hashlib.sha256(content).hexdigest()
    file_rec = File(
        id=file_id,
        storage_key=storage_key,
        original_filename="paper.pdf",
        mime_type="application/pdf",
        size_bytes=len(content),
        sha256=digest,
        file_type="standard_pdf",
    )
    batch = ImportBatch(created_by=USER_ID, source="local_upload", input_payload={})
    paper = Paper(
        paper_title="旧正式卷", source_provider="local_upload", content_hash=uuid.uuid4().hex
    )
    provider = _provider()
    session.add_all([file_rec, batch, paper, provider])
    session.flush()
    # 模型容量按调用热读取（见 94388fed/6543fa4f）：绑定引用的模型必须存在于提供方模型表，
    # 否则定位与识别阶段会以 MODEL_NOT_CONFIGURED 失败关闭。
    for model_name, images in (
        (f"test/{VISION_PURPOSE}", True),
        (f"test/{QUESTION_EMBEDDING_PURPOSE}", None),
    ):
        ensure_provider_model(session, provider, model_name, supports_images=images)
    session.flush()
    revision = ModelProviderRevision(
        provider_id=provider.id,
        provider_version=provider.version,
        provider_type=provider.provider_type,
        api_base_url=provider.api_base_url,
        api_key_ciphertext=provider.api_key_ciphertext,
        api_key_mask=provider.api_key_mask,
        model_configs=[{"id": f"test/{purpose}", "supports_images": True, "supports_chat": True, "max_output_tokens": 32768} for purpose in (VISION_PURPOSE,)],
        created_by=USER_ID,
    )
    session.add(revision)
    session.flush()
    vision = _binding(provider, revision, VISION_PURPOSE, 3102, images=True)
    embedding = _binding(provider, revision, QUESTION_EMBEDDING_PURPOSE, 3103, images=False)
    embedding.parameters = {
        "dimension": EMBEDDING_DIMENSION,
        "encoding_format": "float",
        "vector_text_version": "question-v1",
        "api_path": "/embeddings",
        "max_input_tokens": 8192,
        "batch_token_budget": 16384,
        "batch_size": 16,
        "max_concurrency": 1,
        "timeout_seconds": 30,
        "max_attempts": 1,
    }
    embedding.embedding_version = f"question-v1:test:{uuid.uuid4()}"
    old_questions = [
        Question(
            question_type=QuestionType.subjective,
            stem_text=f"旧正式题{index}",
            content_fingerprint=hashlib.sha256(f"old-{index}".encode()).hexdigest(),
            quality_status=QuestionQuality.active,
        )
        for index in (1, 2)
    ]
    session.add_all([vision, embedding, *old_questions])
    session.flush()
    old_job = ImportJob(
        batch_id=batch.id,
        paper_id=paper.id,
        job_type=ImportJobType.initial_import,
        status=ImportJobStatus.succeeded,
        current_stage=ImportJobStage.routing,
        stage_states={"routing": {"status": "succeeded"}},
        stage_inputs={},
        stage_outputs={"question_review": {"status": "finalized"}},
    )
    session.add(old_job)
    session.flush()
    paper.created_by_job_id = old_job.id
    paper.current_result_job_id = old_job.id
    for index, question in enumerate(old_questions, start=1):
        session.add(
            PaperQuestion(
                paper_id=paper.id,
                question_id=question.id,
                source_order=index,
                question_no=str(index),
                linked_by_job_id=old_job.id,
            )
        )
    session.add(
        ReviewPolicy(
            version=1,
            auto_approve_enabled=True,
            auto_approve_min_confidence=Decimal("0.9900"),
            provisional_min_confidence=Decimal("0.8000"),
            random_sample_rate=Decimal("0"),
            similar_candidate_threshold=Decimal("0.9000"),
            auto_duplicate_threshold=Decimal("0.9800"),
            is_current=True,
            created_by=USER_ID,
        )
    )
    job = ImportJob(
        batch_id=batch.id,
        paper_id=paper.id,
        job_type=ImportJobType.reparse,
        status=ImportJobStatus.running,
        current_stage=ImportJobStage.mineru,
        stage_states={"preparing_pdf": {"status": "succeeded"}},
        stage_inputs={
            "review_policy_snapshot": {"version": 1, "auto_approve_enabled": True,
                "auto_approve_min_confidence": 0.99, "provisional_min_confidence": 0.8,
                "random_sample_rate": 0, "similar_candidate_threshold": 0.9, "auto_duplicate_threshold": 0.98},
            "pipeline_version": "mineru-region-v1",
            "recognition_mode": "vision_llm",
            "review_policy": "two-human-gates-v1",
            "mineru_config": mineru_config_snapshot(),
            # 历史回归夹具：只模拟 v4 冻结任务，current v5 由专门的新纵切覆盖。
            "layout_config": mineru_layout_config_v4(),
            "layout_binding": _snapshot(vision, operation=LAYOUT_PURPOSE, images=True),
            "extract_binding": _snapshot(vision, operation=VISION_PURPOSE, images=True),
        },
        stage_outputs={},
    )
    session.add(job)
    session.flush()
    artifact = ProcessingArtifact(
        import_job_id=job.id,
        file_id=file_id,
        stage=ImportJobStage.preparing_pdf,
        artifact_type="standard_pdf",
        artifact_version=STANDARD_PDF_ARTIFACT_VERSION,
        checksum=digest,
        artifact_metadata={"page_count": 1},
    )
    session.add(artifact)
    session.flush()
    job.stage_outputs = {
        "preparing_pdf": {
            "artifact_id": str(artifact.id),
            "file_id": str(file_id),
            "artifact_version": artifact.artifact_version,
            "checksum": digest,
        }
    }
    session.commit()
    return {
        "job_id": job.id,
        "paper_id": paper.id,
        "old_job_id": old_job.id,
        "old_question_ids": [question.id for question in old_questions],
    }


def manifest_payload(detail: dict, *, manual_regions: list[dict] | None = None) -> dict:
    """由任务详情组装裁剪清单请求体（逐题条目加人工区域）。"""
    questions = []
    for question in detail["questions"]:
        item = {
            key: question[key]
            for key in question
            if key in _V2_QUESTION_KEYS and key != "parts"
        }
        item["parts"] = [
            {key: part[key] for key in part if key in _V2_PART_KEYS}
            for part in question.get("parts") or []
        ]
        questions.append(item)
    shared = []
    for material in detail.get("shared_materials") or []:
        shared.append(
            {
                "material_key": material.get("material_key"),
                "question_keys": list(material.get("question_keys") or []),
                "parts": [
                    {key: part[key] for key in part if key in _V2_PART_KEYS}
                    for part in material.get("parts") or []
                ],
            }
        )
    regions = detail.get("manual_regions") or [] if manual_regions is None else manual_regions
    return {
        "schema_version": "question-regions-v2",
        "questions": questions,
        "shared_materials": shared,
        "block_overrides": detail.get("block_overrides") or [],
        "manual_regions": regions,
    }


def confirm_kwargs(detail: dict) -> dict:
    """由任务详情派生确认接口所需的证据哈希、复核页与告警确认参数。"""
    tokens = list(detail.get("warning_tokens") or [])
    return {
        "evidence_hash": detail["evidence_hash"],
        "page_reviewed": list(detail.get("coverage_pages") or []),
        "accepted_warning_reasons": {token: "已核对原页" for token in tokens},
        "bundle_hashes": dict(detail.get("draft_bundle_hashes") or {}),
    }


def _provider() -> ModelProvider:
    return ModelProvider(
        display_name=f"region-gateway-{uuid.uuid4()}",
        provider_type="custom",
        api_base_url="https://models.example.invalid/v1",
        api_key_ciphertext=encrypt_secret("sk-test-not-sent"),
        api_key_mask="***-test",
        is_enabled=True,
        version=1,
        created_by=USER_ID,
        updated_by=USER_ID,
    )


def ensure_provider_model(
    session: Session,
    provider: ModelProvider,
    model_name: str,
    *,
    supports_images: bool | None = None,
    supports_embeddings: bool = False,
) -> ModelProviderModel:
    """登记提供方模型条目（热读取容量的唯一来源）；已存在时原样复用。"""

    row = session.scalar(
        select(ModelProviderModel).where(
            ModelProviderModel.provider_id == provider.id,
            ModelProviderModel.model_id == model_name,
        )
    )
    if row is None:
        row = ModelProviderModel(
            provider_id=provider.id,
            model_id=model_name,
            display_name=model_name,
            context_window=128000,
            max_output_tokens=32768,
            supports_chat=not supports_embeddings,
            supports_embeddings=supports_embeddings,
            supports_images=supports_images,
            is_configured=True,
        )
        session.add(row)
        session.flush()
    return row


def _binding(provider, revision, purpose: str, config_version: int, *, images: bool) -> ModelBinding:
    return ModelBinding(
        purpose=purpose,
        provider_id=provider.id,
        provider_revision_id=revision.id,
        model_name=f"test/{purpose}",
        parameters={
            "timeout_seconds": 30,
            "supports_images": images,
            "max_output_tokens": 4096,
        },
        embedding_version=f"none:{purpose}:{uuid.uuid4()}",
        config_version=config_version,
        status=ModelBindingStatus.active,
        is_enabled=True,
        created_by=USER_ID,
        updated_by=USER_ID,
    )


def _snapshot(binding: ModelBinding, *, operation: str, images: bool) -> dict:
    return {
        "binding_id": str(binding.id),
        "config_version": binding.config_version,
        "purpose": binding.purpose,
        "requested_purpose": operation,
        "provider_id": str(binding.provider_id),
        "process_policy_version": 1,
        "request_parameters": {**parameter_defaults(operation), "api_path": "/chat/completions"},
        "model_name": binding.model_name,
        "supports_images": images,
        "provider_version": 1,
    }


def _chat_body(payload: dict) -> dict:
    return {"choices": [{"message": {"content": json.dumps(payload, ensure_ascii=False)}}]}


def _message_text(messages: list, role: str) -> str:
    chunks = []
    for message in messages:
        if not isinstance(message, dict) or message.get("role") != role:
            continue
        chunks.append(_content_text(message.get("content")))
    return "\n".join(chunks)


def _content_text(content) -> str:
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    return "\n".join(
        item.get("text", "")
        for item in content
        if isinstance(item, dict) and item.get("type") == "text"
    )


def _is_label_instruction(instruction: str) -> bool:
    """标签请求（只有 v4 可执行）的识别依据。"""

    return "question-block-labels-v4" in instruction


def _requested_label_schema(instruction: str) -> str:
    """夹具只按请求里写明的协议回答，不替调用方选择，也不放宽任何一端。"""

    if "question-block-labels-v4" in instruction:
        return "question-block-labels-v4"
    raise AssertionError("标签请求没有可识别的协议")


def _labels_for(user_text: str, schema: str = "question-block-labels-v4") -> dict:
    """按请求里的块清单生成一份归属；schema 只用于故意返回错版响应的负例。"""

    blocks = _blocks_from_label_input(user_text)
    ordered = sorted(blocks, key=lambda item: (item.get("reading_order", 0), item["rect"][1]))
    if len(ordered) < 2:
        raise AssertionError(f"标签输入不是两道题的块: {len(ordered)}")
    midpoint = (ordered[0]["rect"][1] + ordered[-1]["rect"][1]) / 2
    rows = []
    seen_start: set[str] = set()
    for block in ordered:
        key = "q0001" if block["rect"][1] <= midpoint else "q0002"
        role = "question_start" if key not in seen_start else "question_body"
        seen_start.add(key)
        rows.append((block["id"], key, role))
    if schema == "question-block-labels-v4":
        return _grouped_labels(rows)
    # 只给负例用：故意返回已退役的逐块 v3 线协议，验证错版响应一律被拒绝。
    return {
        "schema_version": "question-block-labels-v3",
        "questions": [
            {"question_key": "q0001", "question_no": "1", "section_key": "s1"},
            {"question_key": "q0002", "question_no": "2", "section_key": "s1"},
        ],
        "shared_materials": [],
        "blocks": [
            {"block_id": block_id, "owner_type": "question", "owner_key": owner_key, "role": role}
            for block_id, owner_key, role in rows
        ],
    }


def _grouped_labels(rows: list[tuple[str, str, str]]) -> dict:
    """把逐块归属聚成 v4 的角色分组；每题一个 blocks 映射，空集合显式表达。"""

    groups: dict[str, dict[str, list[str]]] = {}
    order: list[str] = []
    for block_id, owner_key, role in rows:
        if owner_key not in groups:
            groups[owner_key] = {}
            order.append(owner_key)
        groups[owner_key].setdefault(role, []).append(block_id)
    return {
        "schema_version": "question-block-labels-v4",
        "questions": [
            {"question_key": key, "question_no": str(index), "section_key": "s1", "blocks": groups[key]}
            for index, key in enumerate(order, 1)
        ],
        "shared_materials": [],
        "excluded": [],
        "unresolved": [],
    }


def _blocks_from_label_input(user_text: str) -> list[dict]:
    start = user_text.find("{")
    end = user_text.rfind("}")
    if start < 0 or end <= start:
        raise AssertionError("标签请求没有块 JSON")
    payload = json.loads(user_text[start : end + 1])
    rows = payload.get("blocks")
    if not isinstance(rows, list) or not rows:
        raise AssertionError("标签请求没有块")
    if isinstance(rows[0], dict):
        return rows
    columns = payload.get("columns")
    if not isinstance(columns, list):
        raise AssertionError("列式标签请求缺少 columns")
    return [dict(zip(columns, row, strict=True)) for row in rows]


def _is_visual_request(messages: list) -> bool:
    for message in messages:
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, list):
            continue
        has_image = any(isinstance(item, dict) and item.get("type") == "image_url" for item in content)
        if has_image and "part_id:" in _content_text(content):
            return True
    return False


def _visual_payload(messages: list) -> tuple[list[bytes], list[tuple[str, str]]]:
    content = next(
        message.get("content")
        for message in messages
        if isinstance(message, dict) and isinstance(message.get("content"), list)
    )
    text = _content_text(content)
    parts = []
    for line in text.splitlines():
        if not line.startswith("part_id:"):
            continue
        tokens = line.split()
        # part_id: <id> role: <role> page: <n> rect: [...]（页码与坐标是图像选项身份证据）
        if len(tokens) < 4 or tokens[0] != "part_id:" or tokens[2] != "role:":
            raise AssertionError(f"精识别片段行无法识别: {line}")
        parts.append((tokens[1], tokens[3]))
    images = []
    for item in content:
        if not isinstance(item, dict) or item.get("type") != "image_url":
            continue
        url = item["image_url"]["url"]
        if not url.startswith("data:image/png;base64,"):
            raise AssertionError("精识别图片不是确认 PNG")
        images.append(base64.b64decode(url.removeprefix("data:image/png;base64,")))
    if not parts or len(images) != len(parts):
        raise AssertionError("精识别图片数量与 part 不一致")
    return images, parts

def _visual_result(user_text: str, parts: list[tuple[str, str]]) -> dict:
    key = "q0002" if "q0002" in user_text else "q0001"
    return {
        "question_key": key,
        "question_no": "2" if key == "q0002" else "1",
        "stem_markdown": "第二题题干" if key == "q0002" else "第一题题干",
        "options": [],
        "answer": "",
        "solution": "",
        "formulas": [],
        "figure_refs": [],
        "source_refs": {
            "stem_markdown": [part_id for part_id, _role in parts],
            "answer": [],
            "solution": [],
        },
        "problems": [],
    }


def candidate() -> SimpleNamespace:
    """构造一个带图片引用与内容哈希的审核候选行。"""
    figure = {"artifact_id": str(uuid.uuid4()), "path": "/figure", "role": None}
    row = SimpleNamespace(
        id=uuid.uuid4(),
        import_job_id=uuid.uuid4(),
        status=CandidateStatus.approved,
        question_type=QuestionType.subjective,
        stem_text="题干",
        options_json=None,
        answer_text="答案",
        solution_text="解析",
        formulas=None,
        figures=[figure],
        content_fingerprint="original-fingerprint",
        embedding_status="succeeded",
        split_evidence={
            "pipeline_version": "mineru-region-v1",
            "bundle_hash": "a" * 64,
            "human_approval": {"decision": "approve"},
            "published_question_id": str(uuid.uuid4()),
            "figure_refs": [],
        },
        reviewed_by=uuid.uuid4(),
        reviewed_at="previous",
        duplicate_of_question_id=None,
        duplicate_similarity=None,
        duplicate_evidence=None,
        hard_gate_failed=False,
    )
    row.split_evidence["content_hash"] = content_hash_of(row)
    return row
