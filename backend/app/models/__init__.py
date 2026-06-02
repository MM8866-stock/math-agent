"""ORM models — import all here so Alembic and app can discover them."""

from app.models.file import File, FileType, LicenseType, ParseStatus
from app.models.processing_task import ProcessingTask, TaskStage, TaskStatus, TaskType
from app.models.parsed_page import ParsedPage
from app.models.ocr_block import BlockType, OcrBlock
from app.models.question_draft import (
    BindingStatus,
    LlmStatus,
    QuestionDraft,
    QuestionType,
    ReviewStatus,
)
from app.models.question import QualityStatus, Question
from app.models.question_lineage import LineageAction, QuestionLineage

__all__ = [
    # Models
    "File",
    "ProcessingTask",
    "ParsedPage",
    "OcrBlock",
    "QuestionDraft",
    "Question",
    "QuestionLineage",
    # Enums
    "FileType",
    "ParseStatus",
    "LicenseType",
    "TaskType",
    "TaskStatus",
    "TaskStage",
    "BlockType",
    "QuestionType",
    "BindingStatus",
    "LlmStatus",
    "ReviewStatus",
    "QualityStatus",
    "LineageAction",
]
