"""parsed_pages table — MinerU output per page."""

import uuid

from sqlalchemy import ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB, UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class ParsedPage(Base):
    # ParsedPage 是文件页级索引，审核页通过它拿页图、Markdown 和 MinerU 原始 JSON。
    __tablename__ = "parsed_pages"
    __table_args__ = (UniqueConstraint("file_id", "page_no"),)

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    file_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("files.id"), nullable=False
    )
    # 页码统一从 1 开始，和用户看到的文档页码保持一致。
    page_no: Mapped[int] = mapped_column(Integer, nullable=False)  # 1-based
    page_image_path: Mapped[str | None] = mapped_column(String(1024))
    markdown_path: Mapped[str | None] = mapped_column(String(1024))
    json_path: Mapped[str | None] = mapped_column(String(1024))
    model_json_path: Mapped[str | None] = mapped_column(String(1024))
    raw_markdown: Mapped[str | None] = mapped_column(Text)
    raw_json: Mapped[dict | None] = mapped_column(JSONB)
