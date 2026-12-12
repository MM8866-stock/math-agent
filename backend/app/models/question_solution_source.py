"""正式题在组卷网解析版中的一次已发布来源。"""

import uuid

from sqlalchemy import CheckConstraint, ForeignKey, Index, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class QuestionSolutionSource(Base):
    """候选唯一标识一次出现，重复题可保留多份独立原图。"""

    __tablename__ = "question_solution_sources"
    __table_args__ = (
        UniqueConstraint("candidate_id", name="uq_question_solution_sources_candidate"),
        Index("idx_question_solution_sources_question", "question_id"),
        Index("idx_question_solution_sources_artifact", "artifact_id"),
        CheckConstraint(
            "bundle_hash ~ '^[0-9a-f]{64}$' AND image_sha256 ~ '^[0-9a-f]{64}$'",
            name="ck_question_solution_sources_hashes",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    question_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("questions.id", ondelete="CASCADE", name="fk_question_solution_sources_question")
    )
    candidate_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("question_candidates.id", ondelete="RESTRICT", name="fk_question_solution_sources_candidate")
    )
    artifact_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("processing_artifacts.id", ondelete="RESTRICT", name="fk_question_solution_sources_artifact")
    )
    question_key: Mapped[str] = mapped_column(String(64))
    bundle_hash: Mapped[str] = mapped_column(String(64))
    image_sha256: Mapped[str] = mapped_column(String(64))
