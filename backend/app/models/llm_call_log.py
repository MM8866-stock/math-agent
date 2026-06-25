"""llm_call_logs table - per-call LLM usage and latency metrics."""

import uuid
from datetime import datetime

from sqlalchemy import DateTime, Float, ForeignKey, Index, Integer, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB, UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class LlmCallLog(Base):
    """LLM 调用审计和费用指标记录。

    字段说明:
        file_id/task_id/page_no/stage: 调用归属和业务阶段。
        prompt_hash/usage_json/error_message: 复现、成本统计和失败排查信息。
    """

    # 每次切题/分类 LLM 调用都落一行，便于按文件、页码和阶段追踪成本与失败。
    __tablename__ = "llm_call_logs"
    __table_args__ = (
        Index("idx_llm_call_logs_file_stage", "file_id", "stage", "created_at"),
        Index("idx_llm_call_logs_task", "task_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    file_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("files.id")
    )
    task_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("processing_tasks.id")
    )
    page_no: Mapped[int | None] = mapped_column(Integer)
    stage: Mapped[str] = mapped_column(String(64), nullable=False)
    model: Mapped[str | None] = mapped_column(String(128))
    prompt_version: Mapped[str | None] = mapped_column(String(64))
    provider_request_id: Mapped[str | None] = mapped_column(String(128))
    # prompt_hash 用于定位同一输入的复现和去重排查，不保存完整 prompt。
    prompt_hash: Mapped[str | None] = mapped_column(String(64))
    prompt_chars: Mapped[int | None] = mapped_column(Integer)
    status_code: Mapped[int | None] = mapped_column(Integer)
    duration_ms: Mapped[float | None] = mapped_column(Float)
    prompt_tokens: Mapped[int | None] = mapped_column(Integer)
    completion_tokens: Mapped[int | None] = mapped_column(Integer)
    total_tokens: Mapped[int | None] = mapped_column(Integer)
    cached_tokens: Mapped[int | None] = mapped_column(Integer)
    usage_json: Mapped[dict | None] = mapped_column(JSONB)
    error_message: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
