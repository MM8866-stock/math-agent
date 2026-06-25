"""ocr_blocks table — normalized OCR blocks from MinerU content_list_v2."""

import enum
import uuid

from sqlalchemy import Enum, Float, ForeignKey, Index, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB, UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class BlockType(str, enum.Enum):
    """归一化后的 OCR 块类型。

    用途:
        区分文本、公式、图片、表格等来源块，供切题绑定和审核展示使用。
    """

    # MinerU block 类型归一化后进入这里，绑定和审核展示都按这些类型分支。
    text = "text"
    formula = "formula"
    image = "image"
    table = "table"
    title = "title"
    header = "header"
    footer = "footer"
    unknown = "unknown"


class OcrBlock(Base):
    """MinerU 内容块的归一化记录。

    字段说明:
        file_id/page_no/reading_order: 来源文件和页内阅读顺序。
        text/markdown_text/bbox/asset_path: 绑定、渲染和源定位需要的原始信息。
    """

    # OcrBlock 是草稿来源定位的最小单元，保留阅读顺序、bbox 和图片/公式路径。
    __tablename__ = "ocr_blocks"
    __table_args__ = (
        Index("idx_ocr_blocks_file_page", "file_id", "page_no", "reading_order"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    file_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("files.id"), nullable=False
    )
    page_no: Mapped[int] = mapped_column(Integer, nullable=False)
    source_block_id: Mapped[str | None] = mapped_column(String(128))
    block_type: Mapped[BlockType] = mapped_column(
        Enum(BlockType, name="block_type_enum"), nullable=False
    )
    text: Mapped[str | None] = mapped_column(Text)
    markdown_text: Mapped[str | None] = mapped_column(Text)
    bbox: Mapped[dict | None] = mapped_column(JSONB)  # {"x1":int,"y1":int,"x2":int,"y2":int}
    reading_order: Mapped[int | None] = mapped_column(Integer)
    confidence: Mapped[float | None] = mapped_column(Float)
    asset_path: Mapped[str | None] = mapped_column(String(1024))
