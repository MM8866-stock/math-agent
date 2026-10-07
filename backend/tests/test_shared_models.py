"""模块职责：后端自动化测试（backend/tests/test_shared_models.py）。"""

import enum
import importlib
import os
from pathlib import Path
import pkgutil
import time
import uuid
import warnings
from datetime import datetime, timezone
from decimal import Decimal

from alembic import command
from alembic.config import Config
from psycopg2 import sql
import pytest
from sqlalchemy import MetaData, Table, create_engine, create_mock_engine, inspect
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

import app.models as registered_models
from app.database import Base
from app.models.audit_event import AuditEvent
from app.models.embedding_rebuild_job import (
    EmbeddingRebuildJob,
    EmbeddingRebuildStatus,
)
from app.models.embedding_refresh_failure import EmbeddingRefreshFailure
from app.models.file import File
from app.models.import_batch import ImportBatch, ImportBatchDiscoveryStatus
from app.models.import_job import ImportJob, ImportJobStage, ImportJobStatus, ImportJobType
from app.models.model_binding import ModelBinding, ModelBindingStatus
from app.models.model_provider import ModelProvider
from app.models.model_provider_revision import ModelProviderRevision
from app.models.paper import Paper
from app.models.paper_question import PaperQuestion
from app.models.processing_artifact import ProcessingArtifact
from app.models.question import Question, QuestionQuality, QuestionType
from app.models.question_candidate import CandidateStatus, QuestionCandidate
from app.models.question_embedding import QuestionEmbedding
from app.models.question_figure_reference import QuestionFigureReference
from app.models.review_policy import ReviewPolicy


BACKEND_ROOT = Path(__file__).resolve().parents[1]
ACTIVE_MODELS = (
    File,
    ImportBatch,
    Paper,
    ImportJob,
    ProcessingArtifact,
    Question,
    QuestionCandidate,
    PaperQuestion,
    QuestionEmbedding,
    AuditEvent,
    ReviewPolicy,
    ModelProvider,
    ModelProviderRevision,
    ModelBinding,
    EmbeddingRebuildJob,
    EmbeddingRefreshFailure,
    QuestionFigureReference,
)

OBSOLETE_MODEL_TABLES = {
    "llm_call_logs",
    "ocr_blocks",
    "parsed_pages",
    "processing_tasks",
    "question_drafts",
    "question_ingestion_issues",
    "question_lineage",
    "question_metadata_suggestions",
    "topics",
    "zjw_import_url_inputs",
    "zjw_paper_renders",
    "zjw_question_draft_links",
    "zjw_source_papers",
    "zjw_source_questions",
    "zjw_split_runs",
}

ACTIVE_MODEL_TABLES = {
    "audit_events",
    "difficulty_dimensions",
    "difficulty_grade_mapping",
    "difficulty_levels",
    "difficulty_rubrics",
    "embedding_rebuild_jobs",
    "embedding_refresh_failures",
    "files",
    "import_batches",
    "import_jobs",
    "model_bindings",
    "model_providers",
    "model_provider_revisions",
    "paper_questions",
    "papers",
    "processing_artifacts",
    "question_candidates",
    "question_embeddings",
    "question_figure_references",
    "questions",
    "review_policies",
}


def _admin_database_url():
    configured_url = os.getenv("MIGRATION_CONTRACT_ADMIN_URL")
    if configured_url:
        admin_url = make_url(configured_url)
    else:
        from app.config import settings

        admin_url = make_url(
            os.getenv("DATABASE_URL_SYNC", settings.DATABASE_URL_SYNC)
        ).set(database="postgres")

    return admin_url.update_query_dict(
        {
            "connect_timeout": os.getenv(
                "MIGRATION_CONTRACT_CONNECT_TIMEOUT_SECONDS", "3"
            )
        }
    )


def _postgres_is_unreachable(error):
    message = str(error).lower()
    return any(
        marker in message
        for marker in (
            "connection refused",
            "connection timed out",
            "timeout expired",
            "could not connect to server",
            "could not translate host name",
            "network is unreachable",
            "no route to host",
        )
    )


def _execute_database_ddl(engine, statement, database_name):
    raw_connection = engine.raw_connection()
    try:
        raw_connection.autocommit = True
        with raw_connection.cursor() as cursor:
            cursor.execute(sql.SQL(statement).format(sql.Identifier(database_name)))
    finally:
        raw_connection.close()


@pytest.fixture(scope="module")
def migrated_engine():
    """模块级夹具：新建临时数据库并升级到最新迁移，结束后强制删除。"""
    admin_url = _admin_database_url()
    admin_engine = create_engine(admin_url, isolation_level="AUTOCOMMIT")
    database_name = f"questionbank_models_{uuid.uuid4().hex}"
    database_url = admin_url.set(database=database_name)
    database_engine = None
    database_created = False

    try:
        try:
            with admin_engine.connect() as connection:
                connection.exec_driver_sql("SELECT 1")
        except OperationalError as exc:
            if _postgres_is_unreachable(exc):
                pytest.skip("PostgreSQL 完全不可连接，跳过共享 ORM 契约测试")
            raise

        _execute_database_ddl(admin_engine, "CREATE DATABASE {}", database_name)
        database_created = True

        alembic_config = Config()
        alembic_config.set_main_option(
            "script_location", str(BACKEND_ROOT / "alembic")
        )
        alembic_config.set_main_option(
            "sqlalchemy.url", database_url.render_as_string(hide_password=False)
        )
        command.upgrade(alembic_config, "head")

        database_engine = create_engine(database_url, pool_pre_ping=True)
        yield database_engine
    finally:
        if database_engine is not None:
            database_engine.dispose()
        if database_created:
            _execute_database_ddl(
                admin_engine, "DROP DATABASE {} WITH (FORCE)", database_name
            )
        admin_engine.dispose()


@pytest.fixture
def db_session(migrated_engine):
    """提供绑定该迁移库的会话，用例结束后回滚。"""
    with Session(migrated_engine, expire_on_commit=False) as session:
        yield session
        session.rollback()


def _create_import_job(db_session):
    batch = ImportBatch(
        created_by=uuid.uuid4(),
        source="local_upload",
        input_payload={"filenames": ["paper.pdf"]},
    )
    paper = Paper(paper_title="测试试卷", source_provider="local_upload")
    db_session.add_all([batch, paper])
    db_session.flush()
    import_job = ImportJob(
        batch_id=batch.id,
        paper_id=paper.id,
        job_type=ImportJobType.initial_import,
    )
    db_session.add(import_job)
    db_session.flush()
    return paper, import_job


def _create_question(db_session, stem_text):
    question = Question(
        question_type=QuestionType.choice,
        stem_text=stem_text,
        content_fingerprint=uuid.uuid4().hex,
        quality_status=QuestionQuality.active,
    )
    db_session.add(question)
    db_session.flush()
    return question


def test_active_models_import_without_legacy_tables():
    """验证导入全部模型模块后元数据不含已废弃表，且包含全部在用表。"""
    for module in pkgutil.iter_modules(
        registered_models.__path__, f"{registered_models.__name__}."
    ):
        importlib.import_module(module.name)

    assert OBSOLETE_MODEL_TABLES.isdisjoint(Base.metadata.tables)
    assert ACTIVE_MODEL_TABLES.issubset(Base.metadata.tables)


def test_registered_models_exclude_obsolete_entities():
    """验证模型包不再暴露已废弃实体，且导出与在用模型一致。"""
    for model_name in (
        "ProcessingTask",
        "QuestionDraft",
        "ZjwImportUrlInput",
        "ZjwSourcePaper",
        "ZjwSourceQuestion",
    ):
        assert not hasattr(registered_models, model_name)

    for model in ACTIVE_MODELS:
        assert getattr(registered_models, model.__name__) is model


def test_active_model_columns_and_types_match_migration(migrated_engine):
    """验证在用模型的列名、可空性与类型编译结果都与迁移后的库一致。"""
    dialect = postgresql.dialect()
    database_metadata = MetaData()

    for model in ACTIVE_MODELS:
        orm_table = model.__table__
        database_table = Table(
            orm_table.name,
            database_metadata,
            autoload_with=migrated_engine,
        )

        assert set(orm_table.columns.keys()) == set(database_table.columns.keys())
        for column_name in orm_table.columns.keys():
            orm_column = orm_table.c[column_name]
            database_column = database_table.c[column_name]
            assert orm_column.nullable == database_column.nullable
            assert orm_column.type.compile(dialect=dialect) == database_column.type.compile(
                dialect=dialect
            )


def test_alembic_upgrade_uses_active_model_registry_without_legacy_shims(
    migrated_engine,
):
    """验证迁移后数据库版本号落在预期的最终修订。"""
    with migrated_engine.connect() as connection:
        revision = connection.exec_driver_sql(
            "SELECT version_num FROM alembic_version"
        ).scalar_one()

    assert revision == "0024_candidate_stale_idx"


def test_active_business_models_have_no_tenant_id():
    """验证所有在用业务模型都没有 tenant_id 列。"""
    for model in ACTIVE_MODELS:
        assert "tenant_id" not in model.__table__.columns


def test_status_enums_match_migration_contract():
    """验证各状态枚举的取值与数据库枚举类型名都符合迁移契约。"""
    expected_values = {
        ImportBatchDiscoveryStatus: (
            "pending",
            "running",
            "paused",
            "completed",
            "failed",
            "cancelled",
        ),
        ImportJobType: ("initial_import", "reparse", "resplit"),
        ImportJobStatus: (
            "queued",
            "running",
            "succeeded",
            "failed",
            "cancelled",
            "skipped_duplicate",
            "result_deleted",
        ),
        ImportJobStage: (
            "preparing_pdf",
            "mineru",
            "splitting",
            "embedding",
            "deduplicating",
            "routing",
        ),
        CandidateStatus: (
            "processing",
            "review_required",
            "duplicate",
            "approved",
            "rejected",
            "superseded",
        ),
        QuestionQuality: ("active", "provisional"),
        ModelBindingStatus: (
            "draft",
            "testing",
            "ready",
            "rebuilding",
            "switching",
            "active",
            "failed",
            "retired",
        ),
        EmbeddingRebuildStatus: (
            "queued",
            "running",
            "failed",
            "cancelled",
            "ready_to_switch",
            "completed",
        ),
    }

    for enum_type, values in expected_values.items():
        assert issubclass(enum_type, enum.Enum)
        assert tuple(member.value for member in enum_type) == values

    assert ImportBatch.__table__.c.discovery_status.type.name == (
        "import_batch_discovery_status_enum"
    )
    assert ImportJob.__table__.c.job_type.type.name == "import_job_type_enum"
    assert ImportJob.__table__.c.status.type.name == "import_job_status_enum"
    assert ImportJob.__table__.c.current_stage.type.name == "import_job_stage_enum"
    assert QuestionCandidate.__table__.c.status.type.name == (
        "question_candidate_status_enum"
    )
    assert Question.__table__.c.quality_status.type.name == (
        "question_quality_status_enum"
    )
    assert ModelBinding.__table__.c.status.type.name == "model_binding_status_enum"
    assert EmbeddingRebuildJob.__table__.c.status.type.name == (
        "embedding_rebuild_status_enum"
    )


def test_postgresql_enums_never_create_or_drop_migration_owned_types():
    """验证 ORM 侧枚举列都不负责创建或删除由迁移管理的类型。"""
    enum_columns = (
        ImportBatch.__table__.c.discovery_status,
        ImportJob.__table__.c.job_type,
        ImportJob.__table__.c.status,
        ImportJob.__table__.c.current_stage,
        ProcessingArtifact.__table__.c.stage,
        Question.__table__.c.question_type,
        Question.__table__.c.quality_status,
        QuestionCandidate.__table__.c.question_type,
        QuestionCandidate.__table__.c.status,
        ModelBinding.__table__.c.status,
        EmbeddingRebuildJob.__table__.c.status,
    )

    for column in enum_columns:
        assert isinstance(column.type, postgresql.ENUM)
        assert column.type.create_type is False


def test_foreign_key_ondelete_actions_match_migration():
    """验证全部外键的删除动作与迁移定义一致。"""
    expected_actions = {
        ("embedding_rebuild_jobs", "new_binding_id"): "RESTRICT",
        ("embedding_rebuild_jobs", "old_binding_id"): "RESTRICT",
        ("embedding_refresh_failures", "binding_id"): "RESTRICT",
        ("embedding_refresh_failures", "candidate_id"): "CASCADE",
        ("embedding_refresh_failures", "provider_revision_id"): "RESTRICT",
        ("embedding_refresh_failures", "question_id"): "CASCADE",
        ("import_jobs", "batch_id"): "CASCADE",
        ("import_jobs", "paper_id"): "RESTRICT",
        ("import_jobs", "parent_job_id"): "SET NULL",
        ("model_bindings", "provider_id"): "RESTRICT",
        ("model_provider_revisions", "provider_id"): "CASCADE",
        ("paper_questions", "candidate_id"): "SET NULL",
        ("paper_questions", "linked_by_job_id"): "SET NULL",
        ("paper_questions", "paper_id"): "CASCADE",
        ("paper_questions", "question_id"): "RESTRICT",
        ("papers", "created_by_job_id"): "SET NULL",
        ("papers", "current_result_job_id"): "SET NULL",
        ("papers", "standard_file_id"): "RESTRICT",
        ("processing_artifacts", "file_id"): "RESTRICT",
        ("processing_artifacts", "import_job_id"): "CASCADE",
        ("question_figure_references", "artifact_id"): "RESTRICT",
        ("question_figure_references", "question_id"): "CASCADE",
        ("question_candidates", "duplicate_of_question_id"): "RESTRICT",
        ("question_candidates", "import_job_id"): "CASCADE",
        ("question_embeddings", "candidate_id"): "CASCADE",
        ("question_embeddings", "question_id"): "CASCADE",
        ("questions", "created_by_job_id"): "SET NULL",
        ("questions", "difficulty_rubric_id"): "RESTRICT",
        ("questions", "current_difficulty_assessment_id"): "SET NULL",
        ("questions", "current_knowledge_assessment_id"): "SET NULL",
    }
    actual_actions = {}

    for model in ACTIVE_MODELS:
        for column in model.__table__.columns:
            for foreign_key in column.foreign_keys:
                actual_actions[(model.__tablename__, column.name)] = foreign_key.ondelete

    assert actual_actions == expected_actions


def test_question_numbers_are_table_local_identity(db_session):
    """验证题号由表内自增生成，且初始可空字段保持为空。"""
    first = _create_question(db_session, "题目 A")
    second = _create_question(db_session, "题目 B")

    assert Question.__table__.c.question_number.identity is not None
    assert second.question_number == first.question_number + 1
    assert first.answer_text is None


def test_editable_models_use_optimistic_version_columns():
    """验证可编辑模型启用乐观锁版本列，只读模型不启用。"""
    for model in (
        ImportBatch,
        Paper,
        Question,
        QuestionCandidate,
        ModelProvider,
    ):
        assert model.__mapper__.version_id_col is model.__table__.c.version

    assert ModelBinding.__mapper__.version_id_col is None
    assert ReviewPolicy.__mapper__.version_id_col is None


def test_import_batch_declares_discovery_lease_fields():
    """验证导入批次声明可空的发现租约字段。"""
    assert ImportBatch.__table__.c.discovery_run_token.nullable is True
    assert ImportBatch.__table__.c.discovery_lease_expires_at.nullable is True


def test_mutable_timestamped_models_touch_updated_at_on_update():
    """验证可变模型的 updated_at 都配置了更新时刷新。"""
    for model in (
        ImportBatch,
        Paper,
        ImportJob,
        Question,
        QuestionCandidate,
        ModelProvider,
        ModelBinding,
        EmbeddingRebuildJob,
    ):
        assert model.__table__.c.updated_at.onupdate is not None


def test_editable_model_updates_increment_version_and_touch_updated_at(db_session):
    """验证提交修改会递增版本号并推进更新时间。"""
    paper, import_job = _create_import_job(db_session)
    batch = db_session.get(ImportBatch, import_job.batch_id)
    question = _create_question(db_session, "待更新正式题")
    candidate = QuestionCandidate(
        import_job_id=import_job.id,
        source_order=1,
        question_type=QuestionType.choice,
        stem_text="待更新候选题",
        content_fingerprint=uuid.uuid4().hex,
    )
    provider = ModelProvider(
        display_name=f"测试供应商-{uuid.uuid4()}",
        provider_type="openai_compatible",
        api_base_url="https://example.invalid/v1",
        api_key_ciphertext=b"ciphertext",
        api_key_mask="sk-***test",
        created_by=uuid.uuid4(),
        updated_by=uuid.uuid4(),
    )
    db_session.add_all([candidate, provider])
    db_session.commit()

    versioned_models = (batch, paper, question, candidate, provider)
    updated_models = (batch, paper, question, candidate, provider)
    original_versions = {model: model.version for model in versioned_models}
    original_updated_at = {model: model.updated_at for model in updated_models}

    time.sleep(0.02)
    batch.pages_scanned = 1
    paper.paper_title = "已更新测试试卷"
    question.stem_text = "已更新正式题"
    candidate.stem_text = "已更新候选题"
    provider.connection_status = "succeeded"
    db_session.commit()

    for model in versioned_models:
        db_session.refresh(model)
        assert model.version == original_versions[model] + 1
    for model in updated_models:
        assert model.updated_at > original_updated_at[model]


def test_review_policy_preserves_explicit_business_version_when_retired(db_session):
    """验证审核策略退场时保留显式业务版本号，下一版本号继续递增。"""
    def create_policy(version):
        return ReviewPolicy(
            version=version,
            auto_approve_enabled=True,
            auto_approve_min_confidence=Decimal("0.9500"),
            provisional_min_confidence=Decimal("0.8000"),
            random_sample_rate=Decimal("0.1000"),
            similar_candidate_threshold=Decimal("0.9200"),
            auto_duplicate_threshold=Decimal("0.9800"),
            created_by=uuid.uuid4(),
        )

    retired_policy = create_policy(version=7)
    db_session.add(retired_policy)
    db_session.commit()
    db_session.refresh(retired_policy)

    assert retired_policy.version == 7

    retired_policy.is_current = False
    retired_policy.retired_at = datetime.now(timezone.utc)
    db_session.commit()
    db_session.refresh(retired_policy)

    assert retired_policy.version == 7
    assert retired_policy.is_current is False
    assert retired_policy.retired_at is not None

    next_policy = create_policy(version=8)
    db_session.add(next_policy)
    db_session.commit()
    db_session.refresh(next_policy)

    assert next_policy.version == 8


def test_candidate_source_order_is_unique_per_job(db_session):
    """验证同一任务内的候选序号唯一，重复即违反完整性约束。"""
    _, import_job = _create_import_job(db_session)
    db_session.add_all(
        [
            QuestionCandidate(
                import_job_id=import_job.id,
                source_order=1,
                question_type=QuestionType.choice,
                stem_text="题目 A",
                content_fingerprint=uuid.uuid4().hex,
                status=CandidateStatus.processing,
            ),
            QuestionCandidate(
                import_job_id=import_job.id,
                source_order=1,
                question_type=QuestionType.choice,
                stem_text="题目 B",
                content_fingerprint=uuid.uuid4().hex,
                status=CandidateStatus.processing,
            ),
        ]
    )

    with pytest.raises(IntegrityError):
        db_session.flush()


def test_paper_question_is_unique_only_by_paper_source_order(db_session):
    """验证试卷题目只在试卷加序号上唯一，同题可在同卷重复出现。"""
    paper, import_job = _create_import_job(db_session)
    question = _create_question(db_session, "同题可在同卷重复出现")
    first = PaperQuestion(
        paper_id=paper.id,
        question_id=question.id,
        source_order=1,
        linked_by_job_id=import_job.id,
    )
    repeated = PaperQuestion(
        paper_id=paper.id,
        question_id=question.id,
        source_order=2,
        linked_by_job_id=import_job.id,
    )
    db_session.add_all([first, repeated])
    db_session.flush()

    db_session.add(
        PaperQuestion(
            paper_id=paper.id,
            question_id=_create_question(db_session, "冲突题目").id,
            source_order=2,
        )
    )
    with pytest.raises(IntegrityError):
        db_session.flush()


def test_question_embedding_requires_exactly_one_owner(db_session):
    """验证嵌入必须恰好属于一个题或候选，缺少归属即违反约束。"""
    db_session.add(
        QuestionEmbedding(
            embedding_model="test-embedding",
            embedding_dimension=1024,
            output_dtype="float32",
            embedding_version="test-embedding:v1",
            content_hash=uuid.uuid4().hex,
            embedding=[0.0] * 1024,
        )
    )

    with pytest.raises(IntegrityError):
        db_session.flush()


def test_embedding_partial_uniques_and_hnsw_index_are_registered():
    """验证嵌入的部分唯一索引与 HNSW 向量索引都按预期注册。"""
    table = QuestionEmbedding.__table__
    index_by_name = {index.name: index for index in table.indexes}

    assert index_by_name[
        "uq_question_embeddings_question_version"
    ].dialect_options["postgresql"]["where"].text == "question_id IS NOT NULL"
    assert index_by_name[
        "uq_question_embeddings_candidate_version"
    ].dialect_options["postgresql"]["where"].text == "candidate_id IS NOT NULL"
    hnsw_index = index_by_name["idx_question_embeddings_question_hnsw"]
    assert hnsw_index.dialect_options["postgresql"]["using"] == "hnsw"
    assert hnsw_index.dialect_options["postgresql"]["ops"] == {
        "embedding": "vector_cosine_ops"
    }
    assert hnsw_index.dialect_options["postgresql"]["where"].text == (
        "question_id IS NOT NULL"
    )


def test_question_trgm_indexes_are_registered_in_orm_metadata():
    """验证题目的三元组检索索引以 gin 与 gin_trgm_ops 注册。"""
    index_by_name = {index.name: index for index in Question.__table__.indexes}
    expected_columns = {
        "idx_questions_stem_trgm": "stem_text",
        "idx_questions_answer_trgm": "answer_text",
    }

    assert expected_columns.keys() <= index_by_name.keys()
    for name, column_name in expected_columns.items():
        index = index_by_name[name]
        assert tuple(column.name for column in index.columns) == (column_name,)
        assert index.dialect_options["postgresql"]["using"] == "gin"
        assert index.dialect_options["postgresql"]["ops"] == {
            column_name: "gin_trgm_ops"
        }


def test_candidate_stale_partial_index_is_registered_in_orm_metadata():
    """验证候选的过期嵌入部分索引按条件注册。"""
    index_by_name = {
        index.name: index for index in QuestionCandidate.__table__.indexes
    }

    index = index_by_name["idx_question_candidates_embedding_stale"]
    assert tuple(column.name for column in index.columns) == ("id",)
    assert index.dialect_options["postgresql"]["where"].text == (
        "embedding_status = 'stale'"
    )


def test_database_indexes_include_orm_registered_indexes(migrated_engine):
    """验证迁移后的库包含 ORM 声明的全部索引。"""
    database_inspector = inspect(migrated_engine)

    for model in ACTIVE_MODELS:
        database_indexes = {
            index["name"] for index in database_inspector.get_indexes(model.__tablename__)
        }
        orm_indexes = {index.name for index in model.__table__.indexes}
        assert orm_indexes <= database_indexes


def test_metadata_sort_and_ddl_have_no_unresolved_cycle_warning():
    """验证元数据排序与建删表过程没有循环依赖警告，也不创建枚举类型。"""
    statements = []
    mock_engine = create_mock_engine(
        "postgresql+psycopg2://",
        lambda statement, *args, **kwargs: statements.append(
            str(statement.compile(dialect=postgresql.dialect()))
        ),
    )

    with warnings.catch_warnings(record=True) as caught_warnings:
        warnings.simplefilter("always")
        list(registered_models.Paper.metadata.sorted_tables)
        registered_models.Paper.metadata.create_all(mock_engine)
        registered_models.Paper.metadata.drop_all(mock_engine)

    cycle_warnings = [
        warning
        for warning in caught_warnings
        if "unresolvable cycles" in str(warning.message).lower()
    ]
    assert not cycle_warnings
    assert not any("CREATE TYPE" in statement for statement in statements)
