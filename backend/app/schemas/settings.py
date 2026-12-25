"""系统设置接口的数据契约。"""

import json
import math
from pathlib import Path
import uuid
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    PlainSerializer,
    StrictInt,
    field_validator,
    model_validator,
)

from app.clients.embedding_constants import EMBEDDING_DIMENSION, EMBEDDING_MODEL
from app.models.ai_concurrency import RECOGNITION_MAX, REVIEW_MAX
from app.services.imports.limits import MAX_LAYOUT_INPUT_CHARS
from app.services.zjw.cookie_renew import MAX_CREDENTIALS_FILE_BYTES, has_control_chars


def _validate_ratio_input(value: object) -> object:
    if isinstance(value, bool):
        raise ValueError("boolean values are not valid review policy ratios")
    if isinstance(value, float):
        if not math.isfinite(value):
            return "non-finite-number"
        return Decimal(str(value))
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, str):
        raise ValueError("string values are not valid review policy ratios")
    return value


PolicyRatio = Annotated[
    Decimal,
    BeforeValidator(_validate_ratio_input),
    Field(
        ge=Decimal("0"),
        le=Decimal("1"),
        max_digits=5,
        decimal_places=4,
        strict=True,
    ),
    PlainSerializer(lambda value: float(value), return_type=float, when_used="json"),
]


class _StrictSettingsModel(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class ReviewPolicyValues(_StrictSettingsModel):
    """审核策略阈值集合：各比例都在 0-1，自动通过阈值须高于暂定阈值、自动判重阈值须高于候选阈值。"""
    auto_approve_enabled: bool
    auto_approve_min_confidence: PolicyRatio
    provisional_min_confidence: PolicyRatio
    random_sample_rate: PolicyRatio
    duplicate_detection_enabled: bool = Field(default=True, strict=True)
    similar_candidate_threshold: PolicyRatio
    auto_duplicate_threshold: PolicyRatio

    @model_validator(mode="after")
    def validate_threshold_order(self):
        """校验自动通过阈值高于暂定阈值、自动判重阈值高于候选阈值。"""
        if self.auto_approve_min_confidence <= self.provisional_min_confidence:
            raise ValueError(
                "auto_approve_min_confidence must exceed provisional_min_confidence"
            )
        if self.auto_duplicate_threshold <= self.similar_candidate_threshold:
            raise ValueError(
                "auto_duplicate_threshold must exceed similar_candidate_threshold"
            )
        return self


class ReviewPolicyUpdate(ReviewPolicyValues):
    """更新审核策略的请求，带乐观锁 version。

    ``duplicate_detection_enabled`` 允许省略：旧客户端或未刷新的页面不带该字段时，
    服务层继承当前生效值，避免把已关闭的判重开关误改回 ``True``。
    """
    duplicate_detection_enabled: bool | None = Field(default=None, strict=True)
    version: int = Field(ge=1, strict=True)


class ReviewPolicyRestore(_StrictSettingsModel):
    """把审核策略恢复为默认值的请求，带乐观锁 version。"""
    version: int = Field(ge=1, strict=True)


class ReviewPolicyResponse(ReviewPolicyValues):
    """审核策略响应，额外带当前 version。"""
    model_config = ConfigDict(
        extra="forbid",
        allow_inf_nan=False,
        from_attributes=True,
    )

    version: int


def _strip_non_empty(value: str, *, field_name: str) -> str:
    normalized = value.strip()
    if not normalized:
        raise ValueError(f"{field_name} must not be empty")
    return normalized


def _normalize_api_url(value: str) -> str:
    normalized = _strip_non_empty(value, field_name="api_url").rstrip("/")
    parsed = urlsplit(normalized)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        raise ValueError("api_url must be an absolute HTTP or HTTPS URL")
    if parsed.username or parsed.password:
        raise ValueError("api_url must not contain credentials")
    # 业务路径由各绑定的 api_path 追加；带查询串或锚点的基地址拼接后必然是错的。
    if parsed.query or parsed.fragment:
        raise ValueError("api_url must not contain a query string or fragment")
    return normalized


def _normalize_api_key(value: str) -> str:
    normalized = value.strip()
    if len(normalized) < 8:
        raise ValueError("api_key must contain at least 8 characters")
    return normalized


API_STYLES = (
    "chat_completions",
    "responses",
    "anthropic_messages",
    "google_generative_ai",
)
ThinkingLevelLiteral = Literal["off", "minimal", "low", "medium", "high", "xhigh", "max"]
THINKING_LEVELS: tuple[ThinkingLevelLiteral, ...] = (
    "off", "minimal", "low", "medium", "high", "xhigh", "max",
)
_RESERVED_HEADERS = {
    "authorization",
    "proxy-authorization",
    "cookie",
    "set-cookie",
    "host",
    "content-length",
    "transfer-encoding",
    "connection",
}


def _validate_headers(value: dict[str, str] | None) -> dict[str, str] | None:
    if value is None:
        return None
    if len(value) > 64:
        raise ValueError("headers must contain at most 64 entries")
    normalized: dict[str, str] = {}
    for raw_key, raw_value in value.items():
        key = raw_key.strip()
        if not key or any(
            not (char.isalnum() or char in "!#$%&'*+-.^_`|~") for char in key
        ):
            raise ValueError("header names must be valid HTTP field names")
        if key.lower() in _RESERVED_HEADERS:
            raise ValueError(f"header is reserved: {key}")
        if "\r" in raw_value or "\n" in raw_value or len(raw_value) > 4096:
            raise ValueError("header values must not contain newlines and may be at most 4096 characters")
        normalized[key] = raw_value
    return normalized


# 服务商表单与直接 API 写入共用同一规格清单。
_MODEL_DEFAULTS = json.loads((
    Path(__file__).resolve().parents[3] / "frontend/src/features/settings/modelFamilyDefaults.json"
).read_text(encoding="utf-8"))
_THINKING_ORDER = {level: index for index, level in enumerate(THINKING_LEVELS)}


def thinking_levels_up_to(max_level: str, *, allow_off: bool = True) -> list[ThinkingLevelLiteral]:
    """生成从最高思考强度向下兼容到 off（或 minimal）的支持列表。"""
    index = _THINKING_ORDER[max_level]
    start = 0 if allow_off or index == 0 else 1
    return list(THINKING_LEVELS[start : index + 1])


class ModelProviderModelInput(_StrictSettingsModel):
    """A provider-owned model configuration; no catalog data is implied."""

    id: str = Field(max_length=256, strict=True)
    display_name: str | None = Field(default=None, max_length=256, strict=True)
    alias: str | None = Field(default=None, max_length=128, strict=True)
    context_window: int = Field(default=_MODEL_DEFAULTS["chat"]["context_window"], ge=1, le=1_000_000, strict=True)
    max_output_tokens: int = Field(default=_MODEL_DEFAULTS["chat"]["max_output_tokens"], ge=1, le=1_000_000, strict=True)
    thinking_levels: list[ThinkingLevelLiteral] = Field(default_factory=lambda: ["off"])
    default_thinking_level: ThinkingLevelLiteral | None = None
    supports_reasoning: bool = False
    supports_chat: bool = True
    supports_embeddings: bool = False
    supports_images: bool | None = None
    supports_documents: bool | None = None
    supports_tools: bool = False
    supports_structured_output: bool = False
    supports_temperature: bool = True
    available_for_subagents: bool = False
    capabilities: dict[str, object] = Field(default_factory=dict)
    source: Literal["remote", "custom", "legacy"] = "custom"

    @model_validator(mode="before")
    @classmethod
    def fill_missing_specs(cls, data):
        if not isinstance(data, dict) or not isinstance(data.get("id"), str):
            return data
        values = dict(data)
        name = values["id"].strip().lower().rsplit("/", 1)[-1].removeprefix("global:")
        hints_vector = values.get("supports_images") is not True and any(
            marker in name for marker in _MODEL_DEFAULTS["embeddingMarkers"]
        )
        vector = values.get("supports_chat") is not True and values.get("supports_embeddings", hints_vector)
        specs = _MODEL_DEFAULTS["embedding" if vector else "chat"]
        family = {} if vector else next(
            (row for row in _MODEL_DEFAULTS["families"] if name.startswith(tuple(row["prefixes"]))), {}
        )
        for key in ("context_window", "max_output_tokens"):
            values.setdefault(key, family.get(key, specs[key]))
        values.setdefault("supports_chat", not vector)
        values.setdefault("supports_embeddings", bool(vector))
        values.setdefault("supports_images", values["supports_chat"] and family.get("supports_images", True))
        if (
            not vector
            and "max_thinking_level" in family
            and values.get("supports_reasoning", True) is True
            and "thinking_levels" not in values
            and "default_thinking_level" not in values
        ):
            values["supports_reasoning"] = True
            values["thinking_levels"] = thinking_levels_up_to(
                family["max_thinking_level"],
                allow_off=family.get("allow_thinking_off", True),
            )
            values["default_thinking_level"] = None
        return values

    @field_validator("id", "display_name", "alias")
    @classmethod
    def validate_model_strings(cls, value: str | None, info):
        """id/显示名/别名可为空值；非空时去空白且不得只剩空白。"""
        if value is None:
            return None
        return _strip_non_empty(value, field_name=info.field_name)

    @model_validator(mode="after")
    def validate_model_capabilities(self):
        """校验能力自洽：至少支持对话或向量；不支持推理时思考级别固定为 off。"""
        if "supports_json_schema" in self.capabilities and type(self.capabilities["supports_json_schema"]) is not bool:
            raise ValueError("capabilities.supports_json_schema must be a boolean")
        if not self.supports_chat and not self.supports_embeddings:
            raise ValueError("a model must support chat or embeddings")
        if not self.supports_reasoning:
            self.thinking_levels = ["off"]
            self.default_thinking_level = "off"
            return self
        if (
            "thinking_levels" not in self.model_fields_set
            and self.default_thinking_level not in (None, "off")
        ):
            self.thinking_levels = thinking_levels_up_to(self.default_thinking_level)
        else:
            self.thinking_levels = sorted(dict.fromkeys(self.thinking_levels), key=_THINKING_ORDER.__getitem__)
        if (
            self.default_thinking_level is not None
            and self.default_thinking_level not in self.thinking_levels
        ):
            raise ValueError("default_thinking_level must be included in thinking_levels")
        return self


class ModelProviderModelResponse(ModelProviderModelInput):
    """服务商模型的响应形态，source 额外允许 cache。"""
    source: Literal["remote", "cache", "custom", "legacy"] = "custom"



class ModelProviderCreate(_StrictSettingsModel):
    """保存服务商及其模型清单。业务角色在分配入口独立选择。"""

    name: str = Field(max_length=128, strict=True)
    provider_type: str = Field(default="custom", max_length=64, strict=True)
    api_url: str = Field(max_length=2048, strict=True)
    api_key: str = Field(min_length=8, max_length=4096, strict=True)
    enabled: bool = True
    api_style: Literal["chat_completions", "responses", "anthropic_messages", "google_generative_ai"] = "chat_completions"
    headers: dict[str, str] | None = None
    models: list[ModelProviderModelInput] = Field(min_length=1, max_length=500)

    @field_validator("name", "provider_type")
    @classmethod
    def validate_non_empty_strings(cls, value: str, info):
        """name 与 provider_type 去空白且不得为空。"""
        return _strip_non_empty(value, field_name=info.field_name)

    @field_validator("api_url")
    @classmethod
    def validate_api_url(cls, value: str) -> str:
        """规范化 api_url：绝对 HTTP(S) 地址，不带凭据、查询串或锚点。"""
        return _normalize_api_url(value)

    @field_validator("headers")
    @classmethod
    def validate_headers(cls, value):
        """校验并规范化自定义请求头。"""
        return _validate_headers(value)

    @model_validator(mode="after")
    def validate_provider_models(self):
        """模型 id 不得重复，且 responses/anthropic 风格不接受向量模型。"""
        ids = [model.id.casefold() for model in self.models]
        if len(ids) != len(set(ids)):
            raise ValueError("configured model ids must be unique")
        if self.api_style in {"responses", "anthropic_messages"} and any(
            model.supports_embeddings for model in self.models
        ):
            raise ValueError(f"{self.api_style} does not support embeddings")
        return self

class ModelProviderUpdate(_StrictSettingsModel):
    """更新服务商的请求：字段全部可选，用 version 做乐观锁。"""
    version: int = Field(ge=1, strict=True)
    name: str | None = Field(default=None, max_length=128, strict=True)
    api_url: str | None = Field(default=None, max_length=2048, strict=True)
    api_key: str | None = Field(
        default=None,
        min_length=8,
        max_length=4096,
        strict=True,
    )
    replace_api_key: bool = False
    confirm_replace_api_key: bool = False
    confirm_reuse_api_key: bool = Field(default=False, strict=True)
    api_style: Literal["chat_completions", "responses", "anthropic_messages", "google_generative_ai"] | None = None
    headers: dict[str, str] | None = None
    models: list[ModelProviderModelInput] | None = Field(default=None, max_length=500)
    clear_headers: bool = False

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str | None) -> str | None:
        """name 可为空；非空时去空白且不得只剩空白。"""
        if value is None:
            return None
        return _strip_non_empty(value, field_name="name")

    @field_validator("api_url")
    @classmethod
    def validate_api_url(cls, value: str | None) -> str | None:
        """api_url 可为空；非空时按公共规则规范化。"""
        if value is None:
            return None
        return _normalize_api_url(value)

    @field_validator("api_key")
    @classmethod
    def validate_api_key(cls, value: str | None) -> str | None:
        """api_key 可为空；非空时按公共规则规范化。"""
        if value is None:
            return None
        return _normalize_api_key(value)

    @field_validator("headers")
    @classmethod
    def validate_headers(cls, value):
        """校验并规范化自定义请求头。"""
        return _validate_headers(value)

    @model_validator(mode="after")
    def validate_key_replacement(self):
        """校验密钥替换必须显式确认，且本次至少改动一个服务商字段。"""
        if self.replace_api_key:
            if self.api_key is None:
                raise ValueError("api_key must be non-empty when replacing the key")
            if not self.confirm_replace_api_key:
                raise ValueError("confirm_replace_api_key must be true")
        elif self.api_key is not None:
            raise ValueError("api_key requires replace_api_key=true")
        elif self.confirm_replace_api_key:
            raise ValueError("confirm_replace_api_key requires replace_api_key=true")
        if (
            self.name is None
            and self.api_url is None
            and self.api_style is None
            and self.headers is None
            and self.models is None
            and not self.clear_headers
            and not self.replace_api_key
        ):
            raise ValueError("at least one provider field must be changed")
        return self

    @model_validator(mode="after")
    def validate_model_ids(self):
        """models 非空时校验：不能是空列表、id 不重复，且 responses/anthropic 风格不接受向量模型。"""
        if self.models is not None:
            if not self.models:
                raise ValueError("at least one configured model is required")
            ids = [model.id.casefold() for model in self.models]
            if len(ids) != len(set(ids)):
                raise ValueError("configured model ids must be unique")
            if self.api_style in {"responses", "anthropic_messages"} and any(
                model.supports_embeddings for model in self.models
            ):
                raise ValueError(f"{self.api_style} does not support embeddings")
        return self


class ModelProviderVersionRequest(_StrictSettingsModel):
    """只带乐观锁 version 的请求体。"""
    version: int = Field(ge=1, strict=True)


class ModelBindingActivateRequest(ModelProviderVersionRequest):
    confirm_rebuild: bool = Field(default=False, strict=True)


class ModelProviderTestRequest(ModelProviderVersionRequest):
    """测试服务商连通性的请求体：支持可选指定已配置的单个模型。"""
    model_name: str | None = Field(default=None, max_length=256, strict=True)

    @field_validator("model_name")
    @classmethod
    def validate_model_name(cls, value: str | None) -> str | None:
        """model_name 可为空；非空时去空白且不得只剩空白。"""
        if value is None:
            return None
        return _strip_non_empty(value, field_name="model_name")


class ModelProviderResponse(_StrictSettingsModel):
    """服务商详情响应：不含明文密钥，只给掩码与请求头名称。"""
    id: uuid.UUID
    name: str
    provider_type: str
    api_url: str
    enabled: bool
    has_api_key: bool
    key_mask: str
    connection_status: str | None
    last_connection_tested_at: datetime | None
    version: int
    created_at: datetime
    updated_at: datetime
    api_style: str
    models: list[ModelProviderModelResponse]
    header_names: list[str]
    header_masks: dict[str, str]


class ModelProviderTestResponse(_StrictSettingsModel):
    """连接测试结果；probe_kind 说明实际验证了哪种能力。

    provider 级测试没有固定口径：有向量绑定就测 /embeddings，只有切题绑定就测
    /chat/completions，完全没有绑定时退到 /models 通用发现。调用方需要知道这次
    到底测了什么，才能把失败原因解释清楚。
    """

    probe_kind: Literal["embedding", "chat", "models"]
    purpose: str | None = None
    model_name: str | None = None
    failure_reason: str | None = None
    status: str
    latency_ms: int = Field(ge=0)
    tested_at: datetime
    version: int = Field(ge=1)


class ModelProviderProbeRequest(_StrictSettingsModel):
    """保存前试探测：不落库，直接拿表单里的地址、密钥、协议、请求头和模型名发起真实请求。"""

    api_url: str = Field(max_length=2048, strict=True)
    api_key: str | None = Field(default=None, max_length=4096, strict=True)
    confirm_reuse_api_key: bool = Field(default=False, strict=True)
    model_name: str = Field(max_length=256, strict=True)
    probe_kind: Literal["embedding", "chat"] = "embedding"
    api_style: Literal["chat_completions", "responses", "anthropic_messages", "google_generative_ai"] = "chat_completions"
    headers: dict[str, str] | None = None
    provider_id: uuid.UUID | None = None

    @field_validator("api_key")
    @classmethod
    def validate_api_key(cls, value: str | None) -> str | None:
        """密钥非空时规范化并校验最小长度。"""
        if value is None or not value.strip():
            return None
        return _normalize_api_key(value)

    @field_validator("headers")
    @classmethod
    def validate_headers(cls, value):
        """校验并规范化自定义请求头。"""
        return _validate_headers(value)

    @field_validator("api_url")
    @classmethod
    def validate_api_url(cls, value: str) -> str:
        """规范化 api_url：绝对 HTTP(S) 地址，不带凭据、查询串或锚点。"""
        return _normalize_api_url(value)

    @field_validator("model_name")
    @classmethod
    def validate_model_name(cls, value: str) -> str:
        """model_name 去空白且不得为空。"""
        return _strip_non_empty(value, field_name="model_name")

    @model_validator(mode="after")
    def validate_credentials(self):
        """新建服务商草稿探测时必须提供 API Key；已有服务商探测时可复用已保存密钥。"""
        if self.provider_id is None and not self.api_key:
            raise ValueError("api_key must contain at least 8 characters")
        if self.probe_kind == "embedding" and self.api_style in {"responses", "anthropic_messages"}:
            raise ValueError(f"{self.api_style} does not support embeddings")
        return self


class ModelProviderProbeResponse(_StrictSettingsModel):
    """保存前试探测的结果：状态、耗时、探测类型、期望与实际维度以及失败原因。"""
    probe_kind: Literal["embedding", "chat"] = "embedding"
    status: str
    latency_ms: int = Field(ge=0)
    tested_at: datetime
    expected_dimension: int = Field(ge=1)
    response_dimension: int | None = None
    response_model: str | None = None
    failure_reason: str | None = None


class ModelProviderModelDiscoveryRequest(_StrictSettingsModel):
    """按表单里的地址与密钥拉取上游模型列表；不落库。"""

    api_url: str = Field(max_length=2048, strict=True)
    api_key: str | None = Field(default=None, max_length=4096, strict=True)
    confirm_reuse_api_key: bool = Field(default=False, strict=True)
    api_style: Literal["chat_completions", "responses", "anthropic_messages", "google_generative_ai"] = "chat_completions"
    headers: dict[str, str] | None = None
    provider_id: uuid.UUID | None = None

    @field_validator("api_key")
    @classmethod
    def validate_api_key(cls, value: str | None) -> str | None:
        """密钥可为空；非空时按公共规则规范化。"""
        return _normalize_api_key(value) if value is not None and value.strip() else None

    @field_validator("headers")
    @classmethod
    def validate_headers(cls, value):
        """校验并规范化自定义请求头。"""
        return _validate_headers(value)

    @field_validator("api_url")
    @classmethod
    def validate_api_url(cls, value: str) -> str:
        """规范化 api_url：绝对 HTTP(S) 地址，不带凭据、查询串或锚点。"""
        return _normalize_api_url(value)


class ModelProviderModelItem(_StrictSettingsModel):
    """公开的模型发现项；不包含任何密钥或敏感请求头。"""

    id: str
    owned_by: str | None = None
    display_name: str | None = None
    alias: str | None = None
    context_window: int | None = None
    max_output_tokens: int | None = None
    thinking_levels: list[str] | None = None
    default_thinking_level: str | None = None
    supports_reasoning: bool | None = None
    supports_chat: bool | None = None
    supports_embeddings: bool | None = None
    supports_images: bool | None = None
    supports_documents: bool | None = None
    supports_tools: bool = False
    supports_structured_output: bool = False
    supports_temperature: bool = True
    available_for_subagents: bool = False
    capabilities: dict[str, object] = Field(default_factory=dict)
    source: Literal["remote", "cache", "custom", "legacy"] = "remote"

class ModelProviderModelsResponse(_StrictSettingsModel):
    """模型发现响应：状态、耗时、模型列表、是否被截断与失败原因。"""
    status: Literal["success", "failed"]
    latency_ms: int = Field(ge=0)
    fetched_at: datetime
    models: list[ModelProviderModelItem] = Field(default_factory=list)
    truncated: bool = False
    failure_reason: str | None = None


class QuestionEmbeddingParameters(_StrictSettingsModel):
    """题目向量用途参数：维度固定、批次与并发受限，api_path 必须是相对路径。"""
    dimension: int = Field(
        default=EMBEDDING_DIMENSION,
        ge=EMBEDDING_DIMENSION,
        le=EMBEDDING_DIMENSION,
        strict=True,
    )
    encoding_format: Literal["float"] = "float"
    batch_size: int = Field(default=16, ge=1, le=64, strict=True)
    max_concurrency: int = Field(default=4, ge=1, le=8, strict=True)
    timeout_seconds: int = Field(default=30, ge=1, le=300, strict=True)
    max_attempts: int = Field(default=3, ge=1, le=5, strict=True)
    max_input_tokens: int = Field(default=8192, ge=256, le=32768, strict=True)
    batch_token_budget: int = Field(default=16384, ge=256, le=131072, strict=True)
    vector_text_version: Literal["question-v1"] = "question-v1"
    api_path: str = Field(default="/embeddings", max_length=128, strict=True)

    @model_validator(mode="after")
    def validate_token_budget(self) -> "QuestionEmbeddingParameters":
        """批量 token 预算不得小于单条输入上限。"""
        if self.batch_token_budget < self.max_input_tokens:
            raise ValueError("batch_token_budget must be at least max_input_tokens")
        return self

    @field_validator("api_path")
    @classmethod
    def validate_api_path(cls, value: str) -> str:
        """api_path 必须是以 / 开头的相对路径，不含 scheme、host、查询串或锚点。"""
        parsed = urlsplit(value)
        if (
            not value.startswith("/")
            or value.startswith("//")
            or parsed.scheme
            or parsed.netloc
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError(
                "api_path must be a relative path without query or fragment"
            )
        return value.rstrip("/") or "/"


class QuestionEmbeddingDraftCreate(_StrictSettingsModel):
    """题目向量草稿绑定创建请求：提供方、模型名与向量参数。"""
    provider_id: uuid.UUID
    model_name: str = Field(
        default=EMBEDDING_MODEL,
        max_length=256,
        strict=True,
    )
    parameters: QuestionEmbeddingParameters = Field(
        default_factory=QuestionEmbeddingParameters
    )

    @field_validator("model_name")
    @classmethod
    def validate_model_name(cls, value: str) -> str:
        """model_name 去空白且不得为空。"""
        # 模型名不再锁定为单一常量；维度一致性由 binding 测试与向量长度校验兜底。
        return _strip_non_empty(value, field_name="model_name")


PolicyThinkingLevel = Literal["inherit", "off", "minimal", "low", "medium", "high", "xhigh", "max"]


class _QuestionChatParameters(_StrictSettingsModel):
    """题目相关对话的共用请求预算和连接路径。"""

    temperature: float = Field(default=0.0, ge=0.0, le=2.0, strict=True)
    top_p: float = Field(default=1.0, gt=0.0, le=1.0, strict=True)
    # 保留绑定/历史快照字段兼容；实际输出上限由服务商模型配置决定。
    max_output_tokens: int = Field(default=4096, ge=1, le=1_000_000, strict=True)
    timeout_seconds: int = Field(default=120, ge=5, le=600, strict=True)
    max_attempts: int = Field(default=2, ge=1, le=5, strict=True)
    max_input_chars: int = Field(default=24000, ge=1000, le=200000, strict=True)
    response_format: Literal["json_object", "text"] = "json_object"
    prompt_version: Literal["split-v1"] = "split-v1"
    api_path: str = Field(default="/chat/completions", max_length=128, strict=True)

    @field_validator("api_path")
    @classmethod
    def validate_split_api_path(cls, value: str) -> str:
        """api_path 必须是以 / 开头的相对路径，不含 scheme、host、查询串或锚点。"""
        parsed = urlsplit(value)
        if (
            not value.startswith("/")
            or value.startswith("//")
            or parsed.scheme
            or parsed.netloc
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError(
                "api_path must be a relative path without query or fragment"
            )
        return value.rstrip("/") or "/"


class QuestionSplitParameters(_QuestionChatParameters):
    """切题大模型调用参数；思考强度按用途配置。"""

    thinking_level: PolicyThinkingLevel = "inherit"


class QuestionLayoutParameters(QuestionSplitParameters):
    """定位完整叶块清单；不改变切题与其他识别用途的默认容量。"""

    max_input_chars: int = Field(
        default=MAX_LAYOUT_INPUT_CHARS, ge=1000, le=MAX_LAYOUT_INPUT_CHARS, strict=True
    )


class QuestionReviewParameters(_QuestionChatParameters):
    """统一图片审核的流程默认值；输出容量仍由服务商模型配置决定。"""

    max_input_chars: int = Field(default=64000, ge=1000, le=200000, strict=True)
    max_attempts: int = Field(default=5, ge=1, le=5, strict=True)
    retry_delay_seconds: int = Field(default=10, ge=0, le=60, strict=True)
    pdf_thinking_level: PolicyThinkingLevel = "minimal"
    pdf_dynamic_thinking: bool = Field(default=False, strict=True)
    zjw_thinking_level: PolicyThinkingLevel = "off"
    response_format: Literal["json_object"] = "json_object"
    prompt_version: Literal["question-ai-review-v1"] = "question-ai-review-v1"


class MetadataChatParameters(QuestionSplitParameters):
    """元数据分析用途参数：输出格式固定为 json_object，提示词口径独立版本化。"""

    response_format: Literal["json_object"] = "json_object"
    prompt_version: Literal["metadata-v1"] = "metadata-v1"
    # 首版完整高中目录约 3.2 万字符；上限不足时必须显式失败，所以默认留出余量。
    max_input_chars: int = Field(default=64000, ge=1000, le=200000, strict=True)


class SecondaryReviewParameters(MetadataChatParameters):
    """二次审核角色参数：增加与模型启停解耦的导入自动二审开关。"""

    import_secondary_review_enabled: bool = Field(default=True, strict=True)


class QuestionSplitDraftCreate(_StrictSettingsModel):
    """切题草稿绑定创建请求：提供方、模型名与切题参数。"""
    provider_id: uuid.UUID
    model_name: str = Field(max_length=256, strict=True)
    parameters: QuestionSplitParameters = Field(
        default_factory=QuestionSplitParameters
    )

    @field_validator("model_name")
    @classmethod
    def validate_split_model_name(cls, value: str) -> str:
        """model_name 去空白且不得为空。"""
        return _strip_non_empty(value, field_name="model_name")


class ModelBindingTestRequest(_StrictSettingsModel):
    """绑定测试请求，只带乐观锁 version。"""
    version: int = Field(ge=1, strict=True)


class ModelBindingFallbackUpsert(_StrictSettingsModel):
    """设置或更新对话绑定的已审批备用降级模型。"""
    version: int = Field(ge=1, strict=True)
    expected_approved_at: datetime | None
    provider_id: uuid.UUID
    model_name: str = Field(max_length=256, strict=True)

    @field_validator("model_name")
    @classmethod
    def validate_model_name(cls, value: str) -> str:
        return _strip_non_empty(value, field_name="model_name")


class ModelBindingFallbackResponse(_StrictSettingsModel):
    """对话绑定的已审批备用降级模型摘要。"""
    binding_id: uuid.UUID
    provider_id: uuid.UUID
    provider_name: str
    model_name: str
    approved_at: datetime


class ModelBindingResponse(_StrictSettingsModel):
    """绑定详情响应：用途、提供方、模型、参数、状态与时间戳。"""
    id: uuid.UUID
    purpose: Literal[
        "question_extract_vision",
        "question_review",
        "question_embedding",
        "question_secondary_review",
        "question_solution_generation",
        "english_collocation_grading",
    ]
    provider_id: uuid.UUID
    model_name: str
    parameters: QuestionEmbeddingParameters | QuestionSplitParameters
    config_version: int = Field(ge=1)
    status: str
    namespace_state: Literal["trusted", "quarantined"]
    enabled: bool
    created_at: datetime
    updated_at: datetime
    fallback: ModelBindingFallbackResponse | None = None

    @model_validator(mode="before")
    @classmethod
    def purpose_parameters(cls, values):
        if isinstance(values, dict):
            values = dict(values)
            purpose = values.get("purpose", "")
            schema = QuestionEmbeddingParameters if purpose == "question_embedding" else QuestionSplitParameters
            raw = values.get("parameters", {})
            if isinstance(raw, BaseModel):
                raw = raw.model_dump()
            values["parameters"] = schema.model_validate(raw)
        return values


class ModelBindingTestResponse(ModelBindingResponse):
    """绑定测试响应，额外带本次测试的失败原因。"""
    # 仅本次测试的安全诊断信息；不写入绑定配置或改变列表响应契约。
    failure_reason: str | None = None


class EmbeddingRebuildResponse(_StrictSettingsModel):
    """向量重建任务的状态响应：进度计数、错误信息与时间戳。"""
    id: uuid.UUID
    trace_id: str | None = None
    old_binding_id: uuid.UUID
    new_binding_id: uuid.UUID
    status: str
    total_count: int = Field(ge=0)
    processed_count: int = Field(ge=0)
    failed_count: int = Field(ge=0)
    progress: float = Field(ge=0, le=1)
    current_error: str | None
    cancel_requested: bool
    retry_count: int = Field(ge=0)
    started_at: datetime | None
    completed_at: datetime | None


class ModelBindingPurposeResponse(_StrictSettingsModel):
    """按用途返回的绑定视图：生效/就绪/草稿、历史版本与最近一次重建。"""
    purpose: str
    active: ModelBindingResponse | None
    ready: ModelBindingResponse | None
    draft: ModelBindingResponse | None
    versions: list[ModelBindingResponse]
    latest_rebuild: EmbeddingRebuildResponse | None


class ZjwCredentialsUpsert(_StrictSettingsModel):
    """本机组卷网账密配置入参；严格校验类型、控制字符与持久化字节上限。"""

    username: str = Field(min_length=1, max_length=512, strict=True, repr=False)
    password: str = Field(min_length=1, max_length=1024, strict=True, repr=False)

    @field_validator("username")
    @classmethod
    def validate_username(cls, value: str) -> str:
        if has_control_chars(value):
            raise ValueError("username must not contain control characters")
        normalized = value.strip()
        if not normalized:
            raise ValueError("username must not be empty")
        try:
            normalized.encode("utf-8")
        except UnicodeEncodeError:
            raise ValueError("username must be valid UTF-8") from None
        return normalized

    @field_validator("password")
    @classmethod
    def validate_password(cls, value: str) -> str:
        if has_control_chars(value):
            raise ValueError("password must not contain control characters")
        if not value.strip():
            raise ValueError("password must not be empty")
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            raise ValueError("password must be valid UTF-8") from None
        return value

    @model_validator(mode="after")
    def validate_serialized_size(self):
        payload_bytes = (
            json.dumps(
                {"username": self.username, "password": self.password},
                ensure_ascii=False,
                separators=(",", ":"),
            )
            + "\n"
        ).encode("utf-8")
        if len(payload_bytes) > MAX_CREDENTIALS_FILE_BYTES:
            raise ValueError("credentials payload exceeds maximum size")
        return self


ALLOWED_LOGIN_STREAM_KEYS = frozenset({
    "Enter",
    "Backspace",
    "Delete",
    "Tab",
    "Escape",
    "ArrowUp",
    "ArrowDown",
    "ArrowLeft",
    "ArrowRight",
    "Home",
    "End",
    "PageUp",
    "PageDown",
    " ",
})


class ZjwLoginInputEvent(_StrictSettingsModel):
    """组卷网内嵌登录画布的单条交互输入事件；严禁打印或持久化 text 明文。"""

    type: Literal[
        "mouse_move",
        "mouse_down",
        "mouse_up",
        "wheel",
        "key_press",
        "insert_text",
        "select_all",
        "reload",
    ]
    x: float | None = Field(default=None, ge=0.0, le=1024.0)
    y: float | None = Field(default=None, ge=0.0, le=700.0)
    button: Literal["left", "middle", "right"] | None = None
    delta_x: float | None = Field(default=None, ge=-2000.0, le=2000.0)
    delta_y: float | None = Field(default=None, ge=-2000.0, le=2000.0)
    key: str | None = Field(default=None, min_length=1, max_length=32)
    text: str | None = Field(default=None, min_length=1, max_length=256, repr=False)

    @field_validator("key")
    @classmethod
    def validate_stream_key(cls, value: str | None) -> str | None:
        if value is not None and value not in ALLOWED_LOGIN_STREAM_KEYS:
            raise ValueError("unsupported key")
        return value

    @field_validator("text")
    @classmethod
    def validate_stream_text(cls, value: str | None) -> str | None:
        if value is not None:
            if has_control_chars(value):
                raise ValueError("text must not contain control characters")
            try:
                value.encode("utf-8")
            except UnicodeEncodeError:
                raise ValueError("text must be valid UTF-8") from None
        return value

    @model_validator(mode="after")
    def validate_event_shape(self):
        if self.type in {"mouse_move", "mouse_down", "mouse_up"}:
            if self.x is None or self.y is None:
                raise ValueError("mouse coordinates required")
        elif self.type == "key_press":
            if self.key is None:
                raise ValueError("key required")
        elif self.type == "insert_text":
            if self.text is None:
                raise ValueError("text required")
        return self


class ZjwLoginInputBatch(_StrictSettingsModel):
    """批量转发至组卷网受控浏览器登录页的交互事件。"""

    events: list[ZjwLoginInputEvent] = Field(min_length=1, max_length=32)


class ZjwSolutionBackfillConfigPatch(_StrictSettingsModel):
    """组卷网自动慢补解析设置的局部更新载荷；仅提交需修改的字段。"""

    enabled: bool | None = None
    daily_limit: int | None = Field(default=None, ge=1, le=1000, strict=True)
    min_interval_seconds: int | None = Field(default=None, ge=5, le=600, strict=True)
    max_interval_seconds: int | None = Field(default=None, ge=5, le=900, strict=True)
    cooldown_hours: int | None = Field(default=None, ge=1, le=72, strict=True)

    @model_validator(mode="after")
    def validate_intervals_and_non_empty(self):
        if (
            self.min_interval_seconds is not None
            and self.max_interval_seconds is not None
            and self.max_interval_seconds < self.min_interval_seconds
        ):
            raise ValueError("max_interval_seconds must be greater than or equal to min_interval_seconds")
        if (
            self.enabled is None
            and self.daily_limit is None
            and self.min_interval_seconds is None
            and self.max_interval_seconds is None
            and self.cooldown_hours is None
        ):
            raise ValueError("at least one field must be provided")
        return self


class ZjwSolutionBackfillBacklogDto(BaseModel):
    total_questions: int
    total_papers: int
    rate_limited_questions: int
    student_questions: int


class ZjwSolutionBackfillRunDto(BaseModel):
    id: str
    candidate_id: str
    import_job_id: str
    paper_title: str
    question_no: str | None = None
    question_key: str
    status: str
    error_code: str | None = None
    error_message: str | None = None
    counted_against_quota: bool
    started_at: str | None = None
    finished_at: str | None = None


class ZjwSolutionBackfillStatusResponse(BaseModel):
    enabled: bool
    daily_limit: int
    min_interval_seconds: int
    max_interval_seconds: int
    cooldown_hours: int
    circuit_state: Literal["closed", "open_rate_limited", "open_auth_required"]
    circuit_opened_at: str | None = None
    circuit_until: str | None = None
    circuit_reason: str | None = None
    last_fetch_at: str | None = None
    updated_at: str | None = None
    today_quota_date: str
    today_used: int
    today_succeeded: int
    today_failed: int
    backlog: ZjwSolutionBackfillBacklogDto
    recent_runs: list[ZjwSolutionBackfillRunDto]


class ZjwSolutionBackfillRunOnceResponse(BaseModel):
    result: dict[str, Any]
    status: ZjwSolutionBackfillStatusResponse


class AiConcurrencyUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    recognition_concurrency: StrictInt | None = Field(default=None, ge=1, le=RECOGNITION_MAX)
    review_concurrency: StrictInt | None = Field(default=None, ge=1, le=REVIEW_MAX)

    @model_validator(mode="after")
    def validate_patch(self) -> "AiConcurrencyUpdateRequest":
        if not self.model_fields_set or None in self.model_dump(exclude_unset=True).values():
            raise ValueError("请提供至少一项并发数，且不能为 null")
        return self


class AiConcurrencyResponse(BaseModel):
    recognition_concurrency: int
    review_concurrency: int
    recognition_max: int = RECOGNITION_MAX
    review_max: int = REVIEW_MAX


class ZjwImportConcurrencyUpdateRequest(BaseModel):
    max_concurrency: StrictInt = Field(..., ge=1, le=4)


class ZjwImportConcurrencyResponse(BaseModel):
    max_concurrency: int
    min_concurrency: int
    max_allowed_concurrency: int
    default_concurrency: int
    active_running_count: int
    active_queued_count: int
    updated_at: str | None = None
