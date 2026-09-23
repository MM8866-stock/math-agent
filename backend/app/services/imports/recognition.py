"""先裁题流水线的模式、冻结快照和阶段选择。"""

from __future__ import annotations

from typing import Mapping

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    ImportJobStage,
    ModelBinding,
    ModelBindingStatus,
    ModelProvider,
    ModelProviderRevision,
)
from app.clients.split_constants import QUESTION_SPLIT_PURPOSE
from app.services.imports.llm_question_split import SplitModelCall, _decrypt_headers, _decrypt_text
from app.utils.errors import BusinessError, ErrorCode

PIPELINE_REGION = "region-v1"
PIPELINE_LEGACY = "legacy_markdown"
MODE_VISION = "vision_llm"
MODE_MINERU = "mineru_llm"
RECOGNITION_MODES = {MODE_VISION, MODE_MINERU}
LAYOUT_PURPOSE = "question_layout"
VISION_PURPOSE = "question_extract_vision"
TEXT_PURPOSE = "question_extract_text"
RENDER_LIMITS = {
    "dpi": 110,
    "padding": 8,
    "max_questions": 80,
    "max_pages": 40,
    "max_pixels": 3_000_000,
}


def pipeline_version(stage_inputs: Mapping[str, object] | None) -> str:
    """没有新字段的历史任务继续走整卷 Markdown 流水线。"""

    if (stage_inputs or {}).get("pipeline_version") == PIPELINE_REGION:
        return PIPELINE_REGION
    return PIPELINE_LEGACY


def stage_after_prepare(stage_inputs: Mapping[str, object] | None) -> ImportJobStage:
    if pipeline_version(stage_inputs) == PIPELINE_REGION:
        return ImportJobStage.locating_questions
    return ImportJobStage.mineru


def recognition_fields(stage_inputs: Mapping[str, object] | None) -> dict[str, object]:
    """复制到新任务的不可变选择。旧快照不带这些字段。"""

    payload = dict(stage_inputs or {})
    if payload.get("pipeline_version") != PIPELINE_REGION:
        return {}
    mode = payload.get("recognition_mode")
    if mode not in RECOGNITION_MODES:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "导入批次缺少有效的识别路径")
    return {
        "pipeline_version": PIPELINE_REGION,
        "recognition_mode": mode,
        "layout_binding": payload.get("layout_binding"),
        "extract_binding": payload.get("extract_binding"),
        "render_limits": payload.get("render_limits") or RENDER_LIMITS,
    }


async def freeze_region_selection(db: AsyncSession, mode: str | None) -> dict[str, object]:
    """新界面显式选择路径时冻结绑定版本；缺省保持旧流水线。"""

    if mode is None or mode == "":
        return {"pipeline_version": PIPELINE_LEGACY}
    if mode not in RECOGNITION_MODES:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "识别路径不受支持")
    layout = await _freeze_binding(db, LAYOUT_PURPOSE, images=True)
    extract_purpose = VISION_PURPOSE if mode == MODE_VISION else TEXT_PURPOSE
    extract = await _freeze_binding(db, extract_purpose, images=mode == MODE_VISION)
    if mode == MODE_VISION and extract.get("supports_images") is not True:
        raise BusinessError(
            ErrorCode.RECOGNITION_MODEL_UNAVAILABLE,
            "视觉识别需要支持图片的模型；当前可共用的切题模型只支持文本，请改选 MinerU + LLM",
        )
    return {
        "pipeline_version": PIPELINE_REGION,
        "recognition_mode": mode,
        "layout_binding": layout,
        "extract_binding": extract,
        "render_limits": RENDER_LIMITS,
    }


def load_frozen_model(db, snapshot: object, *, images: bool) -> SplitModelCall:
    """按任务创建时的绑定版本读取凭证，不跟随后来切换的当前绑定。"""

    if not isinstance(snapshot, dict):
        raise BusinessError(ErrorCode.MODEL_NOT_CONFIGURED, "区域识别模型快照无效")
    try:
        binding_id = uuid.UUID(str(snapshot["binding_id"]))
        config_version = int(snapshot["config_version"])
    except (KeyError, TypeError, ValueError) as exc:
        raise BusinessError(ErrorCode.MODEL_NOT_CONFIGURED, "区域识别模型快照无效") from exc
    binding = db.get(ModelBinding, binding_id)
    if binding is None or binding.config_version != config_version:
        raise BusinessError(ErrorCode.MODEL_NOT_CONFIGURED, "任务冻结的模型版本已不存在")
    parameters = binding.parameters if isinstance(binding.parameters, dict) else {}
    shared = snapshot.get("shared_from") == QUESTION_SPLIT_PURPOSE
    if images and not shared and parameters.get("supports_images") is not True:
        raise BusinessError(ErrorCode.MODEL_NOT_CONFIGURED, "冻结的模型不能接收图片")
    provider = db.get(ModelProvider, binding.provider_id)
    if provider is None:
        raise BusinessError(ErrorCode.MODEL_NOT_CONFIGURED, "冻结的模型服务商不存在")
    revision = db.scalar(
        select(ModelProviderRevision).where(
            ModelProviderRevision.provider_id == provider.id,
            ModelProviderRevision.provider_version == provider.version,
        )
    )
    if revision is None or not revision.api_key_ciphertext or not revision.api_base_url:
        raise BusinessError(ErrorCode.MODEL_NOT_CONFIGURED, "冻结的模型凭证不可用")
    return SplitModelCall(
        binding_id=binding.id,
        config_version=binding.config_version,
        api_url=revision.api_base_url,
        api_key=_decrypt_text(revision.api_key_ciphertext),
        api_style=revision.api_style or "chat_completions",
        custom_headers=_decrypt_headers(revision.headers_ciphertext),
        model_name=binding.model_name,
        temperature=0,
        top_p=1,
        max_output_tokens=4096,
        timeout_seconds=float(parameters.get("timeout_seconds") or 120),
        max_attempts=1,
        max_input_chars=24000,
        response_format="json_object",
        api_path=str(parameters.get("api_path") or "/chat/completions"),
    )


async def _freeze_binding(db: AsyncSession, purpose: str, *, images: bool) -> dict[str, object]:
    binding = await _active_binding(db, purpose)
    shared = False
    if binding is None:
        binding = await _active_binding(db, QUESTION_SPLIT_PURPOSE)
        shared = binding is not None
    if binding is None:
        raise _recognition_unavailable(purpose, "尚未启用")
    parameters = binding.parameters if isinstance(binding.parameters, dict) else {}
    images_ok = parameters.get("supports_images") is True
    if images and not images_ok and not shared:
        raise _recognition_unavailable(purpose, "尚未通过图片输入校验")
    provider = await db.get(ModelProvider, binding.provider_id)
    if provider is None or not provider.is_enabled:
        raise _recognition_unavailable(purpose, "的服务商已停用")
    return {
        "binding_id": str(binding.id),
        "config_version": binding.config_version,
        "purpose": binding.purpose,
        "model_name": binding.model_name,
        "supports_images": bool(images_ok),
        "shared_from": QUESTION_SPLIT_PURPOSE if shared else None,
    }


async def _active_binding(db: AsyncSession, purpose: str) -> ModelBinding | None:
    binding = await db.scalar(
        select(ModelBinding).where(
            ModelBinding.purpose == purpose,
            ModelBinding.status == ModelBindingStatus.active,
        )
    )
    if binding is None or not binding.is_enabled:
        return None
    return binding


_PURPOSE_LABELS = {
    "question_layout": "题目定位模型",
    "question_extract_vision": "视觉识别模型",
    "question_extract_text": "逐题文本识别模型",
}


def _recognition_unavailable(purpose: str, reason: str) -> BusinessError:
    label = _PURPOSE_LABELS.get(purpose, "所选识别模型")
    return BusinessError(ErrorCode.RECOGNITION_MODEL_UNAVAILABLE, f"{label}{reason}")
