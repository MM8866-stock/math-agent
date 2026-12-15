"""高频 JSONB 边界的 Pydantic v2 强类型契约与安全读取适配器。

覆盖已接入生产路径的两类高频 JSONB 子结构：
1. ``QuestionCandidate.split_evidence["human_approval"]``（人工审批凭证）
2. ``QuestionCandidate.split_evidence["ai_review"]``（单条 AI 审核记录摘要、多版本结果头与二轮复核）

解析原则：
- 绝不把外层 ``split_evidence`` 误当作内层 ``ai_review``；调用方须显式传入 ``evidence.get("ai_review")``。
- 无关元数据损坏不得让已确认的 ``status`` / ``content_hash`` 或独立统计指标失效。
- 兼容历史 v1/v3/v4/v5/v6 多版本审核结果，不破坏历史重放与离线审计口径。
"""
from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError, field_validator


class _FlexModel(BaseModel):
    """允许历史/阶段扩展字段透传，但对已声明核心字段执行严格类型校验。"""

    model_config = ConfigDict(extra="allow", frozen=True)


class HumanApprovalRecord(_FlexModel):
    actor_user_id: str = Field(min_length=1)
    decision: Literal["approve", "reject", "duplicate"]
    bundle_hash: str = Field(min_length=1)
    content_hash: str = Field(min_length=1)

    @field_validator("actor_user_id", mode="before")
    @classmethod
    def normalize_actor_user_id(cls, value: object) -> str:
        # 兼容历史 UUID 对象或数字 ID，保持与旧版 str(value or "") 一致的归一化语义。
        actor = str(value or "")
        if actor in {"", "system", "None"}:
            raise ValueError("actor_user_id must be a real user identifier")
        return actor


class TranscriptionLegacyHeader(_FlexModel):
    schema_version: Literal["question-ai-review-transcription-v1"]
    applied_corrections: list[dict[str, object]] = Field(default_factory=list)


class TranscriptionV3Header(_FlexModel):
    schema_version: Literal["question-ai-review-transcription-v3"]
    applied_corrections: list[dict[str, object]] = Field(default_factory=list)


class TranscriptionV4Header(_FlexModel):
    schema_version: Literal["question-ai-review-transcription-v4"]
    applied_corrections: list[dict[str, object]] = Field(default_factory=list)


class TranscriptionV5Header(_FlexModel):
    schema_version: Literal["question-ai-review-transcription-v5"]
    applied_corrections: list[dict[str, object]] = Field(default_factory=list)


class TranscriptionV6Header(_FlexModel):
    schema_version: Literal["question-ai-review-transcription-v6"]
    applied_corrections: list[dict[str, object]] = Field(default_factory=list)


class TranscriptionV7Header(_FlexModel):
    schema_version: Literal["question-ai-review-transcription-v7"]
    applied_corrections: list[dict[str, object]] = Field(default_factory=list)


TranscriptionResultHeader = Annotated[
    TranscriptionLegacyHeader
    | TranscriptionV3Header
    | TranscriptionV4Header
    | TranscriptionV5Header
    | TranscriptionV6Header
    | TranscriptionV7Header,
    Field(discriminator="schema_version"),
]

_RESULT_HEADER_ADAPTER: TypeAdapter[TranscriptionResultHeader] = TypeAdapter(
    TranscriptionResultHeader
)


class AiReviewIssueRecord(_FlexModel):
    code: str = Field(min_length=1)
    message: str = ""


class AiReviewAttemptRecord(_FlexModel):
    number: int | None = None
    status: str | None = None
    code: str | None = None
    phase: str | None = None


class PostRepairVerificationRecord(_FlexModel):
    triggered: bool = False
    verified: bool = False
    reasons: list[str] = Field(default_factory=list)
    thinking_level: str | None = None
    failure_code: str | None = None
    failure_kind: str | None = None
    skip_reason: str | None = None
    issues: list[dict[str, str]] = Field(default_factory=list)


class AiReviewSummaryRecord(_FlexModel):
    status: str | None = None
    schema_name: str | None = Field(default=None, alias="schema")
    response_schema: str | None = None
    bundle_hash: str | None = None
    content_hash: str | None = None
    issues: list[AiReviewIssueRecord] = Field(default_factory=list)
    post_repair_verification: PostRepairVerificationRecord | None = None
    attempts: list[AiReviewAttemptRecord] = Field(default_factory=list)
    result_header: TranscriptionResultHeader | None = None
    repaired_fields: list[str] = Field(default_factory=list)

    def applied_correction_fields(self) -> list[str]:
        return list(self.repaired_fields)


def _opt_str(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _opt_int(value: object) -> int | None:
    return value if type(value) is int else None


def parse_human_approval(evidence: object) -> HumanApprovalRecord | None:
    """从 ``split_evidence`` 安全解析人工审批凭证；非法或非真实操作人返回 ``None``。"""
    if not isinstance(evidence, dict):
        return None
    raw = evidence.get("human_approval")
    if not isinstance(raw, dict):
        return None
    try:
        return HumanApprovalRecord.model_validate(raw)
    except (ValidationError, TypeError, ValueError):
        return None


def parse_ai_review_record(record: object) -> AiReviewSummaryRecord | None:
    """安全解析单条 ``ai_review`` 记录字典（不接受外层 ``split_evidence``）。

    按子字段独立降级解析：单个无关元数据字段损坏不会使 ``status``、``content_hash``
    或其他有效统计指标丢失。
    """
    if not isinstance(record, dict) or not record:
        return None

    parsed_issues: list[AiReviewIssueRecord] = []
    raw_issues = record.get("issues")
    if isinstance(raw_issues, list):
        for item in raw_issues:
            if isinstance(item, dict):
                code = _opt_str(item.get("code"))
                if code:
                    message = _opt_str(item.get("message")) or ""
                    parsed_issues.append(AiReviewIssueRecord(code=code, message=message))

    parsed_attempts: list[AiReviewAttemptRecord] = []
    raw_attempts = record.get("_attempts")
    if isinstance(raw_attempts, list):
        for item in raw_attempts:
            if isinstance(item, dict):
                parsed_attempts.append(
                    AiReviewAttemptRecord(
                        number=_opt_int(item.get("number")),
                        status=_opt_str(item.get("status")),
                        code=_opt_str(item.get("code")),
                        phase=_opt_str(item.get("phase")),
                    )
                )

    parsed_verify: PostRepairVerificationRecord | None = None
    raw_verify = record.get("post_repair_verification")
    if isinstance(raw_verify, dict):
        raw_reasons = raw_verify.get("reasons")
        reasons = [str(r) for r in raw_reasons if r] if isinstance(raw_reasons, list) else []
        raw_v_issues = raw_verify.get("issues")
        v_issues: list[dict[str, str]] = []
        if isinstance(raw_v_issues, list):
            for v_item in raw_v_issues:
                if isinstance(v_item, dict):
                    v_issues.append(
                        {
                            str(k): str(v)
                            for k, v in v_item.items()
                            if isinstance(k, str) and isinstance(v, str)
                        }
                    )
        parsed_verify = PostRepairVerificationRecord(
            triggered=bool(raw_verify.get("triggered")),
            verified=bool(raw_verify.get("verified")),
            reasons=reasons,
            thinking_level=_opt_str(raw_verify.get("thinking_level")),
            failure_code=_opt_str(raw_verify.get("failure_code")),
            failure_kind=_opt_str(raw_verify.get("failure_kind")),
            skip_reason=_opt_str(raw_verify.get("skip_reason")),
            issues=v_issues,
        )

    parsed_header: TranscriptionResultHeader | None = None
    repaired_fields: list[str] = []
    raw_result = record.get("result")
    if isinstance(raw_result, dict):
        if isinstance(raw_result.get("schema_version"), str):
            try:
                parsed_header = _RESULT_HEADER_ADAPTER.validate_python(raw_result)
            except (ValidationError, TypeError, ValueError):
                parsed_header = None
        raw_applied = raw_result.get("applied_corrections")
        if isinstance(raw_applied, list):
            for entry in raw_applied:
                if isinstance(entry, dict):
                    field = _opt_str(entry.get("field"))
                    if field:
                        repaired_fields.append(field)

    raw_status = record.get("status")
    status = raw_status if isinstance(raw_status, str) and raw_status else None

    return AiReviewSummaryRecord(
        status=status,
        schema=_opt_str(record.get("schema")),
        response_schema=_opt_str(record.get("response_schema")),
        bundle_hash=_opt_str(record.get("bundle_hash")),
        content_hash=_opt_str(record.get("content_hash")),
        issues=parsed_issues,
        post_repair_verification=parsed_verify,
        attempts=parsed_attempts,
        result_header=parsed_header,
        repaired_fields=repaired_fields,
    )
