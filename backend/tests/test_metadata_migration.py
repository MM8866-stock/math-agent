"""0038 题目元数据迁移契约测试。

三条路径各自使用临时隔离数据库（每库一建一删，绝不触碰 questionbank 或
questionbank_test）：
- 空库直接升级到 head；
- 先从 0037 升级、插入含旧元数据与悬空评估 UUID 的题目，再升级到 head，
  断言旧值保留、legacy 记录生成、悬空引用被安全处理、外键建立、分值精度变化；
- 在 head 库上做与 ``alembic check`` 等价的 metadata 对账，并验证隔离库降级。
"""

from contextlib import contextmanager
from decimal import Decimal
import json
import os
from pathlib import Path
import uuid

from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from psycopg2 import sql
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError, OperationalError

import app.models  # noqa: F401 - 注册 ORM 模型以便对账
from app.database import Base

BACKEND_ROOT = Path(__file__).resolve().parents[1]
BASE_REVISION = "0037_model_usage_cost"
METADATA_REVISION = "0038_question_metadata"
BATCH_REVISION = "0038_import_batch_items"
# 0038 双分支的汇合点；它只描述这两条分支如何收敛，不等于当前 head。
MERGE_REVISION = "0039_merge_batch_metadata"


def _script_directory() -> ScriptDirectory:
    """读取 alembic/versions 目录，不需要数据库连接。"""

    config = Config()
    config.set_main_option("script_location", str(BACKEND_ROOT / "alembic"))
    return ScriptDirectory.from_config(config)


def _current_head_revision() -> str:
    """动态解析当前迁移链的唯一 head。

    把 head 写死在测试里会让每新增一个迁移都必须手改本文件，漏改就直接把 CI
    门禁弄红（0039 之后新增 0040/0041 时就是这样）。这里改为从迁移脚本读取，
    同时保留「必须只有一个 head」这条约束，避免双头被静默放过。
    """

    heads = _script_directory().get_heads()
    assert len(heads) == 1, f"迁移链必须只有一个 head，实际为 {heads}"
    return heads[0]


HEAD_REVISION = _current_head_revision()

METADATA_TABLES = {
    "metadata_call_reservations",
    "metadata_taxonomy_entries",
    "metadata_taxonomy_versions",
    "question_metadata_assessments",
    "question_metadata_decisions",
    "question_metadata_runs",
}
QUESTION_PROJECTION_COLUMNS = {
    "current_knowledge_assessment_id",
    "current_difficulty_assessment_id",
    "knowledge_review_status",
    "knowledge_applicability",
    "difficulty_review_status",
    "difficulty_applicability",
}
RUBRIC_COLUMNS = {
    "version_key",
    "source_manifest",
    "content_hash",
    "calibration_status",
    "grade_mapping_status",
    "is_published",
    "published_at",
}
KNOWLEDGE_POINTS = {"schema": "legacy-freeform", "tags": ["函数", "定义域"]}
LEGACY_SCORE = 7
LEGACY_LEVEL_SCORE = 3
LEGACY_LABEL = "hard"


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
                "MIGRATION_CONTRACT_CONNECT_TIMEOUT_SECONDS",
                "3",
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


@contextmanager
def _temporary_database(prefix, upgrade_to=None):
    """在本地 PostgreSQL 建一个临时库；可选先升到指定 revision。"""

    admin_url = _admin_database_url()
    admin_engine = create_engine(admin_url, isolation_level="AUTOCOMMIT")
    database_name = f"questionbank_{prefix}_{uuid.uuid4().hex}"
    database_url = admin_url.set(database=database_name)
    database_engine = None
    database_created = False
    try:
        try:
            with admin_engine.connect() as connection:
                connection.execute(text("SELECT 1"))
        except OperationalError as exc:
            if _postgres_is_unreachable(exc):
                pytest.skip("PostgreSQL 完全不可连接，跳过 0038 迁移契约测试")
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
        if upgrade_to is not None:
            command.upgrade(alembic_config, upgrade_to)
        database_engine = create_engine(database_url, pool_pre_ping=True)
        yield alembic_config, database_engine
    finally:
        if database_engine is not None:
            database_engine.dispose()
        if database_created:
            _execute_database_ddl(
                admin_engine, "DROP DATABASE {} WITH (FORCE)", database_name
            )
        admin_engine.dispose()


def _seed_legacy_graph(connection):
    """插入旧难度规则、一道含旧元数据的题和一道无元数据的题。"""

    rubric_id = uuid.uuid4()
    dimension_id = uuid.uuid4()
    level_id = uuid.uuid4()
    connection.execute(
        text(
            """
            INSERT INTO difficulty_rubrics
                (id, subject, name, version, total_score, is_active)
            VALUES (:rubric_id, 'math', '迁移契约规则', 'legacy-v1', 100, false)
            """
        ),
        {"rubric_id": rubric_id},
    )
    connection.execute(
        text(
            """
            INSERT INTO difficulty_dimensions
                (id, rubric_id, key, name, max_score, sort_order)
            VALUES (:dimension_id, :rubric_id, 'reasoning', '推理深度', 20, 1)
            """
        ),
        {"dimension_id": dimension_id, "rubric_id": rubric_id},
    )
    connection.execute(
        text(
            """
            INSERT INTO difficulty_levels
                (id, dimension_id, value, label, score, sort_order)
            VALUES (:level_id, :dimension_id, 'L0', 'L0', :level_score, 0)
            """
        ),
        {
            "level_id": level_id,
            "dimension_id": dimension_id,
            "level_score": LEGACY_LEVEL_SCORE,
        },
    )

    legacy_question_id = uuid.uuid4()
    dangling_assessment_id = uuid.uuid4()
    connection.execute(
        text(
            """
            INSERT INTO questions (
                id, question_type, stem_text, content_fingerprint, subject,
                knowledge_points, difficulty_score, difficulty_label,
                difficulty_rubric_id, current_difficulty_assessment_id
            ) VALUES (
                :question_id, 'subjective', '迁移契约旧题', :fingerprint, 'math',
                CAST(:knowledge_points AS jsonb), :score, :label,
                :rubric_id, :dangling_id
            )
            """
        ),
        {
            "question_id": legacy_question_id,
            "fingerprint": uuid.uuid4().hex.ljust(64, "0"),
            "knowledge_points": json.dumps(KNOWLEDGE_POINTS),
            "score": LEGACY_SCORE,
            "label": LEGACY_LABEL,
            "rubric_id": rubric_id,
            "dangling_id": dangling_assessment_id,
        },
    )
    plain_question_id = uuid.uuid4()
    connection.execute(
        text(
            """
            INSERT INTO questions (
                id, question_type, stem_text, content_fingerprint, subject
            ) VALUES (
                :question_id, 'subjective', '迁移契约无元数据题', :fingerprint, 'math'
            )
            """
        ),
        {
            "question_id": plain_question_id,
            "fingerprint": uuid.uuid4().hex.ljust(64, "0"),
        },
    )
    return {
        "rubric_id": rubric_id,
        "level_id": level_id,
        "question_id": legacy_question_id,
        "dangling_assessment_id": dangling_assessment_id,
        "plain_question_id": plain_question_id,
    }


def _question_row(connection, question_id):
    return connection.execute(
        text("SELECT * FROM questions WHERE id = :question_id"),
        {"question_id": question_id},
    ).mappings().one()


def _assessment_rows(connection, question_id):
    return connection.execute(
        text(
            """
            SELECT * FROM question_metadata_assessments
            WHERE question_id = :question_id
            """
        ),
        {"question_id": question_id},
    ).mappings().all()


def _column_type(connection, table_name, column_name):
    return connection.execute(
        text(
            """
            SELECT data_type, numeric_precision, numeric_scale
            FROM information_schema.columns
            WHERE table_schema = 'public'
              AND table_name = :table_name
              AND column_name = :column_name
            """
        ),
        {"table_name": table_name, "column_name": column_name},
    ).mappings().one()


def _public_columns(connection, table_name):
    return set(
        connection.execute(
            text(
                """
                SELECT column_name FROM information_schema.columns
                WHERE table_schema = 'public' AND table_name = :table_name
                """
            ),
            {"table_name": table_name},
        ).scalars()
    )


def test_metadata_and_batch_branches_converge_without_rewriting_revisions():
    config = Config()
    config.set_main_option("script_location", str(BACKEND_ROOT / "alembic"))
    scripts = ScriptDirectory.from_config(config)
    assert scripts.get_heads() == [HEAD_REVISION]
    assert scripts.get_revision(METADATA_REVISION).down_revision == BASE_REVISION
    assert scripts.get_revision(BATCH_REVISION).down_revision == BASE_REVISION
    assert set(scripts.get_revision(MERGE_REVISION).down_revision) == {
        METADATA_REVISION, BATCH_REVISION,
    }
    # 0039 之后新增的迁移必须继续串在这条合并链上，而不是另起一个 head。
    assert MERGE_REVISION in {
        script.revision
        for script in scripts.iterate_revisions(HEAD_REVISION, "base")
    }


def test_0038_upgrades_empty_database_to_head():
    with _temporary_database("metadata_empty") as (alembic_config, engine):
        command.upgrade(alembic_config, "head")
        with engine.connect() as connection:
            revision = connection.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar_one()
            tables = set(
                connection.execute(
                    text(
                        "SELECT tablename FROM pg_tables "
                        "WHERE schemaname = 'public'"
                    )
                ).scalars()
            )
            question_columns = _public_columns(connection, "questions")
            rubric_columns = _public_columns(connection, "difficulty_rubrics")
            score_column = _column_type(connection, "difficulty_levels", "score")

    assert revision == HEAD_REVISION
    assert ScriptDirectory.from_config(alembic_config).get_heads() == [
        HEAD_REVISION
    ]
    assert METADATA_TABLES <= tables
    assert QUESTION_PROJECTION_COLUMNS <= question_columns
    assert RUBRIC_COLUMNS <= rubric_columns
    assert score_column == {
        "data_type": "numeric",
        "numeric_precision": 8,
        "numeric_scale": 4,
    }


@pytest.mark.parametrize("start_revision", [BASE_REVISION, BATCH_REVISION])
def test_0038_upgrade_keeps_legacy_values_and_links_dangling_assessment(start_revision):
    with _temporary_database(
        "metadata_legacy", upgrade_to=start_revision
    ) as (alembic_config, engine):
        with engine.begin() as connection:
            seeded = _seed_legacy_graph(connection)

        command.upgrade(alembic_config, "head")

        with engine.connect() as connection:
            revision = connection.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar_one()
            legacy_question = _question_row(connection, seeded["question_id"])
            plain_question = _question_row(connection, seeded["plain_question_id"])
            legacy_assessments = _assessment_rows(
                connection, seeded["question_id"]
            )
            plain_assessments = _assessment_rows(
                connection, seeded["plain_question_id"]
            )
            level_score = connection.execute(
                text("SELECT score FROM difficulty_levels WHERE id = :level_id"),
                {"level_id": seeded["level_id"]},
            ).scalar_one()

        assert revision == HEAD_REVISION
        # 旧投影字段一个都不能被覆盖，版本号也不因迁移而改变。
        assert legacy_question["knowledge_points"] == KNOWLEDGE_POINTS
        assert legacy_question["difficulty_score"] == LEGACY_SCORE
        assert legacy_question["difficulty_label"] == LEGACY_LABEL
        assert legacy_question["difficulty_rubric_id"] == seeded["rubric_id"]
        assert legacy_question["version"] == 1

        assert len(legacy_assessments) == 1
        assessment = legacy_assessments[0]
        assert assessment["source"] == "legacy"
        assert assessment["run_id"] is None
        assert assessment["knowledge_result"] == KNOWLEDGE_POINTS
        assert assessment["difficulty_total_score"] == Decimal(LEGACY_SCORE)
        assert assessment["difficulty_final_score"] == LEGACY_SCORE
        assert assessment["difficulty_label"] == LEGACY_LABEL
        assert assessment["rubric_version_id"] == seeded["rubric_id"]
        assert assessment["calibration_status"] is None
        assert assessment["legacy_reference_id"] == seeded["dangling_assessment_id"]
        # 悬空指针被搬进可验证的 legacy 记录，不再指向不存在的评估。
        assert (
            legacy_question["current_difficulty_assessment_id"]
            == assessment["id"]
        )
        assert legacy_question["current_knowledge_assessment_id"] == assessment["id"]
        assert legacy_question["knowledge_review_status"] is None
        assert legacy_question["difficulty_review_status"] is None
        assert legacy_question["knowledge_applicability"] is None
        assert legacy_question["difficulty_applicability"] is None

        # 没有旧元数据的题目不生成任何兼容记录。
        assert plain_assessments == []
        assert plain_question["current_knowledge_assessment_id"] is None
        assert plain_question["current_difficulty_assessment_id"] is None
        assert plain_question["knowledge_points"] is None
        assert plain_question["difficulty_score"] is None
        assert plain_question["version"] == 1

        # 旧整数分值无损迁移为 numeric(8, 4)。
        assert level_score == Decimal(LEGACY_LEVEL_SCORE)
        with engine.connect() as connection:
            score_column = _column_type(connection, "difficulty_levels", "score")
        assert score_column["data_type"] == "numeric"

        # 外键已建立：写入不存在的评估会被拒绝。
        with pytest.raises(IntegrityError):
            with engine.begin() as connection:
                connection.execute(
                    text(
                        "UPDATE questions SET current_knowledge_assessment_id = "
                        ":missing WHERE id = :question_id"
                    ),
                    {
                        "missing": uuid.uuid4(),
                        "question_id": seeded["question_id"],
                    },
                )
        with pytest.raises(IntegrityError):
            with engine.begin() as connection:
                connection.execute(
                    text(
                        "UPDATE questions SET current_difficulty_assessment_id = "
                        ":missing WHERE id = :question_id"
                    ),
                    {
                        "missing": uuid.uuid4(),
                        "question_id": seeded["question_id"],
                    },
                )


def test_0038_models_match_migrated_schema():
    with _temporary_database("metadata_compare") as (alembic_config, engine):
        command.upgrade(alembic_config, "head")
        with engine.connect() as connection:
            migration_context = MigrationContext.configure(
                connection, opts={"compare_type": True}
            )
            diffs = compare_metadata(migration_context, Base.metadata)

    assert diffs == []


def test_0038_downgrade_restores_legacy_pointer_and_removes_new_structure():
    with _temporary_database(
        "metadata_downgrade", upgrade_to=BASE_REVISION
    ) as (alembic_config, engine):
        with engine.begin() as connection:
            seeded = _seed_legacy_graph(connection)

        # 此处验证的是 0038 指针还原，不能从已经永久清理配置的后续版本回退。
        # 本文件的空库/存量升级测试仍覆盖 head；不可逆的价目切换另有真实库契约。
        command.upgrade(alembic_config, METADATA_REVISION)
        command.downgrade(alembic_config, BASE_REVISION)

        with engine.connect() as connection:
            revision = connection.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar_one()
            tables = set(
                connection.execute(
                    text(
                        "SELECT tablename FROM pg_tables "
                        "WHERE schemaname = 'public'"
                    )
                ).scalars()
            )
            question_columns = _public_columns(connection, "questions")
            rubric_columns = _public_columns(connection, "difficulty_rubrics")
            score_column = _column_type(connection, "difficulty_levels", "score")
            legacy_question = _question_row(connection, seeded["question_id"])
    assert revision == BASE_REVISION
    assert not METADATA_TABLES & tables
    # current_difficulty_assessment_id 在 0037 已存在，降级只还原它的取值。
    assert not (
        QUESTION_PROJECTION_COLUMNS - {"current_difficulty_assessment_id"}
    ) & question_columns
    assert not RUBRIC_COLUMNS & rubric_columns
    assert score_column["data_type"] == "integer"
    # 降级把无法验证的历史指针原样还回 questions。
    assert (
        legacy_question["current_difficulty_assessment_id"]
        == seeded["dangling_assessment_id"]
    )
    assert legacy_question["knowledge_points"] == KNOWLEDGE_POINTS
    assert legacy_question["difficulty_score"] == LEGACY_SCORE
    assert legacy_question["difficulty_label"] == LEGACY_LABEL
