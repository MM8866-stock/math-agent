"""ORM models — import all here so Alembic and app can discover them."""

from app.models.import_batch import ImportBatch
from app.models.file import File, FileType, LicenseType, ParseStatus
from app.models.processing_task import (
    PipelineStep,
    ProcessingTask,
    TaskStage,
    TaskStatus,
    TaskType,
    coarse_step,
)
from app.models.parsed_page import ParsedPage
from app.models.ocr_block import BlockType, OcrBlock
from app.models.question_draft import (
    BindingStatus,
    ClassificationStatus,
    ContentStatus,
    LlmStatus,
    MetadataStatus,
    QuestionDraft,
    QuestionType,
    ReviewStatus,
)
from app.models.question import QualityStatus, Question
from app.models.question_metadata_suggestion import (
    MetadataSuggestionStatus,
    QuestionMetadataSuggestion,
)
from app.models.question_ingestion_issue import (
    IngestionIssueSeverity,
    IngestionIssueStatus,
    QuestionIngestionIssue,
)
from app.models.question_lineage import LineageAction, QuestionLineage
from app.models.llm_call_log import LlmCallLog
from app.models.topic import Topic
from app.models.difficulty import (
    DifficultyDimension,
    DifficultyGradeMapping,
    DifficultyLevel,
    DifficultyRubric,
)

__all__ = [
    # Models
    "ImportBatch",
    "File",
    "ProcessingTask",
    "ParsedPage",
    "OcrBlock",
    "QuestionDraft",
    "Question",
    "QuestionMetadataSuggestion",
    "QuestionIngestionIssue",
    "QuestionLineage",
    "LlmCallLog",
    "Topic",
    "DifficultyRubric",
    "DifficultyDimension",
    "DifficultyLevel",
    "DifficultyGradeMapping",
    # Enums
    "FileType",
    "ParseStatus",
    "LicenseType",
    "TaskType",
    "TaskStatus",
    "TaskStage",
    "PipelineStep",
    "BlockType",
    "QuestionType",
    "BindingStatus",
    "LlmStatus",
    "ReviewStatus",
    "ClassificationStatus",
    "ContentStatus",
    "MetadataStatus",
    "QualityStatus",
    "MetadataSuggestionStatus",
    "IngestionIssueSeverity",
    "IngestionIssueStatus",
    "LineageAction",
    "coarse_step",
]
