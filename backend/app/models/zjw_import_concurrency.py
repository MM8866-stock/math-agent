"""组卷网整卷导入并发上限的独立单例持久化配置。"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, SmallInteger, func, text
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class ZjwImportConcurrencyConfig(Base):
    """全局唯一的组卷网整卷导入并发上限（默认 2，允许范围 1..4）。"""

    __tablename__ = "zjw_import_concurrency_config"
    __table_args__ = (
        CheckConstraint("id = 1", name="ck_zjw_import_concurrency_singleton"),
        CheckConstraint(
            "max_concurrency >= 1 AND max_concurrency <= 4",
            name="ck_zjw_import_concurrency_range",
        ),
    )

    id: Mapped[int] = mapped_column(
        SmallInteger, primary_key=True, default=1, server_default=text("1")
    )
    max_concurrency: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, default=2, server_default=text("2")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=func.now(),
        server_default=func.now(),
        onupdate=func.now(),
    )
