"""严格归并归档签发的题图张数差异凭证。"""

from datetime import datetime
import uuid

from sqlalchemy import CHAR, CheckConstraint, DateTime, ForeignKey, Integer, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class ReviewedFigurePairProof(Base):
    __tablename__ = "reviewed_figure_pair_proofs"
    __table_args__ = (
        CheckConstraint("digest ~ '^[0-9a-f]{64}$'", name="ck_reviewed_pair_digest"),
        CheckConstraint("short_question_id <> long_question_id", name="ck_reviewed_pair_questions"),
        CheckConstraint("0 <= short_figure_count AND short_figure_count < long_figure_count",
                        name="ck_reviewed_pair_counts"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    digest: Mapped[str] = mapped_column(CHAR(64), unique=True)
    short_question_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("questions.id", ondelete="CASCADE"))
    long_question_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("questions.id", ondelete="CASCADE"))
    short_figure_count: Mapped[int] = mapped_column(Integer)
    long_figure_count: Mapped[int] = mapped_column(Integer)
    identity_version: Mapped[str] = mapped_column(Text)
    figure_version: Mapped[str] = mapped_column(Text)
    source: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
