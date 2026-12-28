"""Register retained difficulty models and active shared-bank entities."""

from app.models.ai_concurrency import AiConcurrencyConfig
from app.models.audit_event import AuditEvent
from app.models.browser_auth import BrowserSession, User
from app.models.composer_snapshot import ComposerResource, ComposerSnapshot, ComposerSnapshotFigure
from app.models.composed_paper import ComposedPaper, ComposedPaperItem, ComposerGenerationRequest
from app.models.difficulty import (
    DifficultyDimension,
    DifficultyGradeMapping,
    DifficultyLevel,
    DifficultyRubric,
)
from app.models.difficulty_reference import (
    DifficultyReferenceEntry,
    DifficultyReferenceLabel,
    DifficultyReferenceRequest,
    DifficultyReferenceSet,
)
from app.models.diagnostic_budget import DiagnosticBudgetAttempt, DiagnosticBudgetCounter
from app.models.embedding_rebuild_job import (
    EmbeddingRebuildJob,
    EmbeddingRebuildStatus,
)
from app.models.embedding_refresh_failure import EmbeddingRefreshFailure
from app.models.english_vocabulary import (
    EnglishCollocationGrade,
    EnglishCollocationOccurrence,
    EnglishCurriculumOverride,
    EnglishFamilyOverride,
    EnglishQuestionSentence,
    EnglishQuestionVocabularyState,
    EnglishWordOccurrence,
)
from app.models.file import File
from app.models.import_batch import ImportBatch, ImportBatchDiscoveryStatus, ImportBatchExecutionStatus
from app.models.import_batch_item import ImportBatchItem, ImportBatchItemStatus
from app.models.import_job import ImportJob, ImportJobStage, ImportJobStatus, ImportJobType
from app.models.learning import LearningExam, LearningStudent, LearningTask
from app.models.model_binding import ModelBinding, ModelBindingStatus
from app.models.model_binding_fallback import ModelBindingFallback
from app.models.model_binding_reference import ModelBindingReference
from app.models.model_hub_outbox import ModelHubOutbox
from app.models.model_provider import ModelProvider
from app.models.model_provider_model import ModelProviderModel
from app.models.model_provider_revision import ModelProviderRevision
from app.models.model_purpose_control import ModelPurposeControl, ModelPurposeMode
from app.models.model_purpose_operation import ModelPurposeOperation
from app.models.paper import Paper
from app.models.paper_question import PaperQuestion
from app.models.processing_artifact import ProcessingArtifact
from app.models.production_split_budget import (
    ProductionSplitAttempt, ProductionSplitBudgetCounter, ProductionSplitRuntimeReservation,
)
from app.models.import_split_window import ImportSplitWindow as ImportSplitWindow
from app.models.reviewed_figure_pair_proof import ReviewedFigurePairProof
from app.models.question import Question, QuestionQuality, QuestionType
from app.models.question_candidate import CandidateStatus, QuestionCandidate
from app.models.question_embedding import QuestionEmbedding
from app.models.question_processing import QuestionProcessingRun, QuestionProcessingResult, QuestionProcessingIdempotencyKey
from app.models.question_figure_reference import QuestionFigureReference
from app.models.question_solution_source import QuestionSolutionSource
from app.models.question_textbook import QuestionTextbookLink, QuestionTextbookRevision
from app.models.question_metadata import (
    MetadataCallReservation,
    MetadataTaxonomyEntry,
    MetadataTaxonomyVersion,
    QuestionMetadataAssessment,
    QuestionMetadataDecision,
    QuestionMetadataRun,
)
from app.models.review_policy import ReviewPolicy
from app.models.model_call_attempt import ModelCallAttempt
from app.models.process_policy import ProcessPolicy
from app.models.zjw_import_concurrency import ZjwImportConcurrencyConfig
from app.models.zjw_solution_backfill import ZjwSolutionBackfillConfig, ZjwSolutionBackfillRun

__all__ = [
    "AiConcurrencyConfig",
    "AuditEvent",
    "BrowserSession",
    "User",
    "CandidateStatus",
    "ComposedPaper",
    "ComposedPaperItem",
    "ComposerGenerationRequest",
    "ComposerResource",
    "ComposerSnapshot",
    "ComposerSnapshotFigure",
    "DifficultyDimension",
    "DifficultyGradeMapping",
    "DifficultyLevel",
    "DifficultyReferenceEntry",
    "DifficultyReferenceLabel",
    "DifficultyReferenceRequest",
    "DifficultyReferenceSet",
    "DifficultyRubric",
    "DiagnosticBudgetAttempt",
    "DiagnosticBudgetCounter",
    "EmbeddingRebuildJob",
    "EmbeddingRebuildStatus",
    "EmbeddingRefreshFailure",
    "EnglishCollocationGrade",
    "EnglishCollocationOccurrence",
    "EnglishCurriculumOverride",
    "EnglishFamilyOverride",
    "EnglishQuestionSentence",
    "EnglishQuestionVocabularyState",
    "EnglishWordOccurrence",
    "File",
    "ImportBatch",
    "ImportBatchDiscoveryStatus",
    "ImportBatchExecutionStatus",
    "ImportBatchItem",
    "ImportBatchItemStatus",
    "ImportJob",
    "ImportJobStage",
    "ImportJobStatus",
    "ImportJobType",
    "LearningExam",
    "LearningStudent",
    "LearningTask",
    "MetadataCallReservation",
    "MetadataTaxonomyEntry",
    "MetadataTaxonomyVersion",
    "ModelBinding",
    "ModelBindingFallback",
    "ModelBindingReference",
    "ModelHubOutbox",
    "ModelBindingStatus",
    "ModelProvider",
    "ModelProviderModel",
    "ModelProviderRevision",
    "ModelPurposeControl",
    "ModelPurposeMode",
    "ModelPurposeOperation",
    "Paper",
    "PaperQuestion",
    "ProcessingArtifact",
    "ProductionSplitAttempt",
    "ProductionSplitBudgetCounter",
    "ProductionSplitRuntimeReservation",
    "Question",
    "QuestionTextbookLink",
    "QuestionTextbookRevision",
    "QuestionCandidate",
    "QuestionEmbedding",
    "QuestionProcessingRun",
    "QuestionProcessingResult",
    "QuestionProcessingIdempotencyKey",
    "QuestionFigureReference",
    "QuestionSolutionSource",
    "QuestionMetadataAssessment",
    "QuestionMetadataDecision",
    "QuestionMetadataRun",
    "QuestionQuality",
    "QuestionType",
    "ReviewedFigurePairProof",
    "ReviewPolicy",
    "ModelCallAttempt",
    "ProcessPolicy",
    "ZjwImportConcurrencyConfig",
    "ZjwSolutionBackfillConfig",
    "ZjwSolutionBackfillRun",
]

from . import textbook_jobs as textbook_jobs  # 登记教材分类队列的 ORM 表
