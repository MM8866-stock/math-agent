"""单卷 AI 各阶段并发覆盖值。NULL 表示沿用部署环境。"""

from sqlalchemy import CheckConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base

RECOGNITION_MAX = 12
REVIEW_MAX = 16


class AiConcurrencyConfig(Base):
    __tablename__ = "ai_concurrency_config"
    __table_args__ = (
        CheckConstraint("id = 1", name="ck_ai_concurrency_singleton"),
        CheckConstraint(
            f"recognition_concurrency BETWEEN 1 AND {RECOGNITION_MAX}", name="ck_ai_concurrency_recognition"
        ),
        CheckConstraint(f"review_concurrency BETWEEN 1 AND {REVIEW_MAX}", name="ck_ai_concurrency_review"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    recognition_concurrency: Mapped[int | None]
    review_concurrency: Mapped[int | None]
