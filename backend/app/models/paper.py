"""Canonical shared paper assets."""

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, Integer, SmallInteger, String, desc, func, text
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class Paper(Base):
    """共享试卷资产：按来源外部 id/规范 URL/本地内容哈希去重，标题带三元组检索索引，version 做乐观锁。"""
    __tablename__ = "papers"
    __table_args__ = (
        Index(
            "uq_papers_source_external_id",
            "source_provider",
            "source_external_id",
            unique=True,
            postgresql_where=text("source_external_id IS NOT NULL"),
        ),
        Index(
            "uq_papers_canonical_url",
            "source_provider",
            "canonical_url",
            unique=True,
            postgresql_where=text("canonical_url IS NOT NULL"),
        ),
        Index(
            "uq_papers_local_content_hash",
            "content_hash",
            unique=True,
            postgresql_where=text(
                "source_provider = 'local_upload' AND content_hash IS NOT NULL"
            ),
        ),
        Index(
            "idx_papers_title_trgm",
            "paper_title",
            postgresql_using="gin",
            postgresql_ops={"paper_title": "gin_trgm_ops"},
        ),
        Index("idx_papers_exam_filters", "exam_year", "region", "exam_type"),
        Index("idx_papers_school", "school"),
        Index(
            "idx_papers_published_created",
            desc("created_at"),
            desc("id"),
            postgresql_where=text("current_result_job_id IS NOT NULL"),
        ),
        Index(
            "idx_papers_source_title_trgm",
            "source_title",
            postgresql_using="gin",
            postgresql_ops={"source_title": "gin_trgm_ops"},
            postgresql_where=text("source_title IS NOT NULL"),
        ),
        Index(
            "idx_papers_filename_trgm",
            "original_filename",
            postgresql_using="gin",
            postgresql_ops={"original_filename": "gin_trgm_ops"},
            postgresql_where=text("original_filename IS NOT NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    paper_title: Mapped[str] = mapped_column(String(512), nullable=False)
    source_provider: Mapped[str] = mapped_column(String(64), nullable=False)
    source_external_id: Mapped[str | None] = mapped_column(String(256))
    source_url: Mapped[str | None] = mapped_column(String(2048))
    canonical_url: Mapped[str | None] = mapped_column(String(2048))
    source_title: Mapped[str | None] = mapped_column(String(512))
    source_raw_grade: Mapped[str | None] = mapped_column(String(64))
    source_raw_exam_type: Mapped[str | None] = mapped_column(String(128))
    source_raw_province: Mapped[str | None] = mapped_column(String(128))
    source_info_date: Mapped[str | None] = mapped_column(String(32))
    source_raw_captured_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    original_filename: Mapped[str | None] = mapped_column(String(512))
    standard_file_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("files.id", ondelete="RESTRICT")
    )
    content_hash: Mapped[str | None] = mapped_column(String(64))
    subject: Mapped[str] = mapped_column(
        String(64), nullable=False, server_default="math"
    )
    stage: Mapped[str | None] = mapped_column(String(64))
    grade: Mapped[str | None] = mapped_column(String(64))
    semester: Mapped[str | None] = mapped_column(String(64))
    exam_year: Mapped[int | None] = mapped_column(SmallInteger)
    region: Mapped[str | None] = mapped_column(String(128))
    school: Mapped[str | None] = mapped_column(String(128))
    exam_type: Mapped[str | None] = mapped_column(String(128))
    current_result_job_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey(
            "import_jobs.id",
            name="fk_papers_current_result_job_id",
            ondelete="SET NULL",
            use_alter=True,
        ),
    )
    created_by_job_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey(
            "import_jobs.id",
            name="fk_papers_created_by_job_id",
            ondelete="SET NULL",
            use_alter=True,
        ),
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    __mapper_args__ = {"version_id_col": version}
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )
