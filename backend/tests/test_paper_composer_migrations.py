"""组卷迁移契约：空库/0047 基线升级到唯一 head，以及真实数据库约束正负例。

本模块只在显式运行 pytest 时连接本机 PostgreSQL；导入本身不建连接。
"""

import json
import uuid
from datetime import datetime, timezone

import pytest
from alembic import command
from alembic.migration import MigrationContext
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from tests.migration_support import (
    admin_database_url,
    current_migration_head,
    temporary_migration_database,
)


@pytest.fixture(autouse=True)
def require_local_migration_admin():
    """迁移契约只允许本机 postgres 管理库，避免误连应用库。"""
    url = admin_database_url()
    assert url.host in {"localhost", "127.0.0.1", "::1"}, "迁移契约仅允许本机数据库"
    assert url.database == "postgres", "迁移契约管理连接必须指向postgres"


def _uuid():
    return uuid.uuid4()


def _now():
    return datetime.now(timezone.utc)


def _insert_snapshot(connection, *, source_question_id=None, source_version=1, schema_version=1):
    snapshot_id = _uuid()
    connection.execute(
        text(
            "INSERT INTO composer_snapshots "
            "(id, source_question_id, source_version, schema_version, source_hash, payload) "
            "VALUES (:id, :source_question_id, :source_version, :schema_version, :source_hash, CAST(:payload AS jsonb))"
        ),
        {
            "id": snapshot_id,
            "source_question_id": source_question_id or _uuid(),
            "source_version": source_version,
            "schema_version": schema_version,
            "source_hash": "a" * 64,
            "payload": json.dumps({}),
        },
    )
    return snapshot_id


def _insert_resource(connection, *, storage_key=None):
    resource_id = _uuid()
    connection.execute(
        text(
            "INSERT INTO composer_resources (id, storage_key, sha256, mime_type, size_bytes) "
            "VALUES (:id, :storage_key, :sha256, :mime_type, :size_bytes)"
        ),
        {
            "id": resource_id,
            "storage_key": storage_key or f"composer/{uuid.uuid4().hex}",
            "sha256": "b" * 64,
            "mime_type": "image/png",
            "size_bytes": 1,
        },
    )
    return resource_id


def _insert_figure(connection, snapshot_id, resource_id, *, position=0, role="stem"):
    figure_id = _uuid()
    connection.execute(
        text(
            "INSERT INTO composer_snapshot_figures "
            "(id, snapshot_id, position, resource_id, role, option_label) "
            "VALUES (:id, :snapshot_id, :position, :resource_id, :role, NULL)"
        ),
        {
            "id": figure_id,
            "snapshot_id": snapshot_id,
            "position": position,
            "resource_id": resource_id,
            "role": role,
        },
    )
    return figure_id


def _insert_paper(connection, *, owner_id=None):
    paper_id = _uuid()
    connection.execute(
        text(
            "INSERT INTO composed_papers "
            "(id, owner_id, state, result_status, conditions, expanded_scope, seed, "
            " algorithm_version, counts, preview_hash, expires_at) "
            "VALUES (:id, :owner_id, 'preview', 'complete', CAST(:conditions AS jsonb), "
            " CAST(:expanded_scope AS jsonb), 'seed-1', 'composer-v1', CAST(:counts AS jsonb), "
            " :preview_hash, :expires_at)"
        ),
        {
            "id": paper_id,
            "owner_id": owner_id or _uuid(),
            "conditions": json.dumps({}),
            "expanded_scope": json.dumps({}),
            "counts": json.dumps({}),
            "preview_hash": "c" * 64,
            "expires_at": _now(),
        },
    )
    return paper_id


def _insert_item(connection, paper_id, snapshot_id, *, position=1, source_question_id=None, fingerprint=None):
    item_id = _uuid()
    connection.execute(
        text(
            "INSERT INTO composed_paper_items "
            "(id, paper_id, position, snapshot_id, source_question_id, content_fingerprint) "
            "VALUES (:id, :paper_id, :position, :snapshot_id, :source_question_id, :fingerprint)"
        ),
        {
            "id": item_id,
            "paper_id": paper_id,
            "position": position,
            "snapshot_id": snapshot_id,
            "source_question_id": source_question_id or _uuid(),
            "fingerprint": fingerprint,
        },
    )
    return item_id


def _insert_receipt(connection, *, owner_id, request_key, result_status="complete", paper_id=None, expires_at=None):
    receipt_id = _uuid()
    connection.execute(
        text(
            "INSERT INTO composer_generation_requests "
            "(id, owner_id, request_key, payload_hash, result_status, counts, paper_id, expires_at) "
            "VALUES (:id, :owner_id, :request_key, :payload_hash, :result_status, CAST(:counts AS jsonb), "
            " :paper_id, :expires_at)"
        ),
        {
            "id": receipt_id,
            "owner_id": owner_id,
            "request_key": request_key,
            "payload_hash": "d" * 64,
            "result_status": result_status,
            "counts": json.dumps({}),
            "paper_id": paper_id,
            "expires_at": expires_at,
        },
    )
    return receipt_id


COMPOSER_TABLES = {
    "composer_snapshots",
    "composer_resources",
    "composer_snapshot_figures",
    "composer_generation_requests",
    "composed_papers",
    "composed_paper_items",
}


@pytest.mark.parametrize("baseline", [None, "0047_question_processing"])
def test_paper_composer_upgrade_matches_single_head(baseline):
    with temporary_migration_database(
        "composer_contract", target_revision=baseline
    ) as (config, engine):
        command.upgrade(config, "head")
        with engine.connect() as connection:
            assert MigrationContext.configure(connection).get_current_heads() == (
                current_migration_head(),
            )
            versions = connection.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalars().all()
        assert versions == [current_migration_head()]

        command.check(config)

        tables = set(inspect(engine).get_table_names())
        assert COMPOSER_TABLES <= tables


def test_historical_source_ids_have_no_foreign_keys():
    with temporary_migration_database(
        "composer_contract", target_revision=None
    ) as (config, engine):
        command.upgrade(config, "head")
        inspector = inspect(engine)

        for table, column in (
            ("composer_snapshots", "source_question_id"),
            ("composed_paper_items", "source_question_id"),
        ):
            foreign_keys = inspector.get_foreign_keys(table)
            assert not any(column in fk["constrained_columns"] for fk in foreign_keys)

        assert inspector.get_foreign_keys("composer_resources") == []
        assert inspector.get_foreign_keys("composer_generation_requests") == []

        # 不存在的历史源题 ID 可以写入，证明没有指向 questions 的外键。
        with engine.begin() as connection:
            _insert_snapshot(connection, source_question_id=_uuid())


def test_snapshot_resource_and_paper_item_restrict_deletes():
    with temporary_migration_database(
        "composer_contract", target_revision=None
    ) as (config, engine):
        command.upgrade(config, "head")

        with engine.begin() as connection:
            snapshot_id = _insert_snapshot(connection)
            resource_id = _insert_resource(connection)
            _insert_figure(connection, snapshot_id, resource_id)
            paper_id = _insert_paper(connection)
            _insert_item(connection, paper_id, snapshot_id)

        with pytest.raises(IntegrityError):
            with engine.begin() as connection:
                connection.execute(
                    text("DELETE FROM composer_resources WHERE id = :id"), {"id": resource_id}
                )

        with pytest.raises(IntegrityError):
            with engine.begin() as connection:
                connection.execute(
                    text("DELETE FROM composer_snapshots WHERE id = :id"), {"id": snapshot_id}
                )

        # 未被卷引用的快照删除时，图片关联按 CASCADE 清理。
        with engine.begin() as connection:
            loose_snapshot = _insert_snapshot(connection)
            loose_resource = _insert_resource(connection)
            _insert_figure(connection, loose_snapshot, loose_resource)
            connection.execute(
                text("DELETE FROM composer_snapshots WHERE id = :id"), {"id": loose_snapshot}
            )
            remaining = connection.execute(
                text("SELECT count(*) FROM composer_snapshot_figures WHERE snapshot_id = :id"),
                {"id": loose_snapshot},
            ).scalar_one()
        assert remaining == 0


def test_generation_receipt_owner_key_uniqueness_and_status_shape():
    with temporary_migration_database(
        "composer_contract", target_revision=None
    ) as (config, engine):
        command.upgrade(config, "head")

        owner_id = _uuid()
        request_key = _uuid()
        paper_id = _uuid()
        with engine.begin() as connection:
            _insert_receipt(
                connection,
                owner_id=owner_id,
                request_key=request_key,
                paper_id=paper_id,
                expires_at=_now(),
            )

        with pytest.raises(IntegrityError):
            with engine.begin() as connection:
                _insert_receipt(
                    connection,
                    owner_id=owner_id,
                    request_key=request_key,
                    paper_id=paper_id,
                    expires_at=_now(),
                )

        # 同一 request_key 换 owner 合法，owner 之间互不影响。
        with engine.begin() as connection:
            _insert_receipt(
                connection,
                owner_id=_uuid(),
                request_key=request_key,
                paper_id=_uuid(),
                expires_at=_now(),
            )

        with engine.begin() as connection:
            _insert_receipt(
                connection,
                owner_id=_uuid(),
                request_key=_uuid(),
                result_status="empty",
            )

        with pytest.raises(IntegrityError):
            with engine.begin() as connection:
                _insert_receipt(
                    connection,
                    owner_id=_uuid(),
                    request_key=_uuid(),
                    paper_id=_uuid(),
                )

        with pytest.raises(IntegrityError):
            with engine.begin() as connection:
                _insert_receipt(
                    connection,
                    owner_id=_uuid(),
                    request_key=_uuid(),
                    result_status="empty",
                    paper_id=_uuid(),
                    expires_at=_now(),
                )


def test_paper_item_order_source_and_fingerprint_uniqueness():
    with temporary_migration_database(
        "composer_contract", target_revision=None
    ) as (config, engine):
        command.upgrade(config, "head")

        with engine.begin() as connection:
            paper_id = _insert_paper(connection)
            first_snapshot = _insert_snapshot(connection)
            second_snapshot = _insert_snapshot(connection)
            _insert_item(connection, paper_id, first_snapshot, position=1)
            _insert_item(connection, paper_id, second_snapshot, position=2)

        with pytest.raises(IntegrityError):
            with engine.begin() as connection:
                _insert_item(connection, paper_id, _insert_snapshot(connection), position=1)

        with pytest.raises(IntegrityError):
            with engine.begin() as connection:
                duplicate_source = uuid.uuid4()
                _insert_item(connection, paper_id, _insert_snapshot(connection), position=3, source_question_id=duplicate_source)
                _insert_item(connection, paper_id, _insert_snapshot(connection), position=4, source_question_id=duplicate_source)

        with pytest.raises(IntegrityError):
            with engine.begin() as connection:
                _insert_item(connection, paper_id, _insert_snapshot(connection), position=5, fingerprint="same-fingerprint")
                _insert_item(connection, paper_id, _insert_snapshot(connection), position=6, fingerprint="same-fingerprint")

        # 空指纹不是 NULL：数据库拒绝空串，应用层必须归一为 NULL。
        with pytest.raises(IntegrityError):
            with engine.begin() as connection:
                _insert_item(connection, paper_id, _insert_snapshot(connection), position=7, fingerprint="")

        # 多条 NULL 指纹互不冲突（部分唯一索引只约束非 NULL）。
        with engine.begin() as connection:
            _insert_item(connection, paper_id, _insert_snapshot(connection), position=8, fingerprint=None)
            _insert_item(connection, paper_id, _insert_snapshot(connection), position=9, fingerprint=None)

        with pytest.raises(IntegrityError):
            with engine.begin() as connection:
                _insert_item(connection, paper_id, _insert_snapshot(connection), position=0)


def test_composer_check_constraints_reject_invalid_rows():
    with temporary_migration_database(
        "composer_contract", target_revision=None
    ) as (config, engine):
        command.upgrade(config, "head")

        with pytest.raises(IntegrityError):
            with engine.begin() as connection:
                _insert_snapshot(connection, source_version=0)

        with pytest.raises(IntegrityError):
            with engine.begin() as connection:
                _insert_snapshot(connection, schema_version=0)

        with pytest.raises(IntegrityError):
            with engine.begin() as connection:
                connection.execute(
                    text(
                        "INSERT INTO composer_resources (id, storage_key, sha256, mime_type, size_bytes) "
                        "VALUES (:id, :key, :sha, 'image/png', -1)"
                    ),
                    {"id": _uuid(), "key": f"composer/{uuid.uuid4().hex}", "sha": "e" * 64},
                )

        with engine.begin() as connection:
            snapshot_id = _insert_snapshot(connection)
            resource_id = _insert_resource(connection)

        with pytest.raises(IntegrityError):
            with engine.begin() as connection:
                _insert_figure(connection, snapshot_id, resource_id, role="option")

        with pytest.raises(IntegrityError):
            with engine.begin() as connection:
                connection.execute(
                    text(
                        "INSERT INTO composer_snapshot_figures "
                        "(id, snapshot_id, position, resource_id, role, option_label) "
                        "VALUES (:id, :snapshot_id, 1, :resource_id, NULL, 'A')"
                    ),
                    {"id": _uuid(), "snapshot_id": snapshot_id, "resource_id": resource_id},
                )

        with pytest.raises(IntegrityError):
            with engine.begin() as connection:
                _insert_figure(connection, snapshot_id, resource_id, position=-1)

        with pytest.raises(IntegrityError):
            with engine.begin() as connection:
                connection.execute(
                    text(
                        "INSERT INTO composer_snapshot_figures "
                        "(id, snapshot_id, position, resource_id, role, option_label) "
                        "VALUES (:id, :snapshot_id, 1, :resource_id, 'stem', 'Z')"
                    ),
                    {"id": _uuid(), "snapshot_id": snapshot_id, "resource_id": resource_id},
                )

        with pytest.raises(IntegrityError):
            with engine.begin() as connection:
                connection.execute(
                    text(
                        "INSERT INTO composed_papers "
                        "(id, owner_id, state, result_status, conditions, expanded_scope, seed, "
                        "algorithm_version, counts, preview_hash, expires_at) "
                        "VALUES (:id, :owner_id, 'archived', 'complete', '{}'::jsonb, '{}'::jsonb, "
                        "'seed', 'composer-v1', '{}'::jsonb, :hash, now())"
                    ),
                    {"id": _uuid(), "owner_id": _uuid(), "hash": "a" * 64},
                )

        with pytest.raises(IntegrityError):
            with engine.begin() as connection:
                connection.execute(
                    text(
                        "INSERT INTO composed_papers "
                        "(id, owner_id, state, result_status, conditions, expanded_scope, seed, "
                        "algorithm_version, counts, preview_hash, title, expires_at) "
                        "VALUES (:id, :owner_id, 'preview', 'complete', '{}'::jsonb, '{}'::jsonb, "
                        "'seed', 'composer-v1', '{}'::jsonb, :hash, '标题', now())"
                    ),
                    {"id": _uuid(), "owner_id": _uuid(), "hash": "a" * 64},
                )

        with pytest.raises(IntegrityError):
            with engine.begin() as connection:
                connection.execute(
                    text(
                        "INSERT INTO composed_papers "
                        "(id, owner_id, state, result_status, conditions, expanded_scope, seed, "
                        "algorithm_version, counts, preview_hash, title, saved_at) "
                        "VALUES (:id, :owner_id, 'saved', 'complete', '{}'::jsonb, '{}'::jsonb, "
                        "'seed', 'composer-v1', '{}'::jsonb, :hash, ' 标题 ', now())"
                    ),
                    {"id": _uuid(), "owner_id": _uuid(), "hash": "a" * 64},
                )

        with pytest.raises(IntegrityError):
            with engine.begin() as connection:
                connection.execute(
                    text(
                        "INSERT INTO composed_papers "
                        "(id, owner_id, state, result_status, conditions, expanded_scope, seed, "
                        "algorithm_version, counts, preview_hash, expires_at) "
                        "VALUES (:id, :owner_id, 'preview', 'complete', '{}'::jsonb, '{}'::jsonb, "
                        "'seed', 'composer-v1', '{}'::jsonb, :hash, now())"
                    ),
                    {"id": _uuid(), "owner_id": _uuid(), "hash": "Z" * 64},
                )

        with pytest.raises(IntegrityError):
            with engine.begin() as connection:
                connection.execute(
                    text(
                        "INSERT INTO composer_generation_requests "
                        "(id, owner_id, request_key, payload_hash, result_status, counts) "
                        "VALUES (:id, :owner_id, :request_key, :hash, 'empty', '{}'::jsonb)"
                    ),
                    {"id": _uuid(), "owner_id": _uuid(), "request_key": _uuid(), "hash": "A" * 64},
                )

        with pytest.raises(IntegrityError):
            with engine.begin() as connection:
                connection.execute(
                    text(
                        "INSERT INTO composer_generation_requests "
                        "(id, owner_id, request_key, payload_hash, result_status, counts) "
                        "VALUES (:id, :owner_id, :request_key, :hash, 'invalid', '{}'::jsonb)"
                    ),
                    {"id": _uuid(), "owner_id": _uuid(), "request_key": _uuid(), "hash": "a" * 64},
                )


def test_existing_0047_records_survive_upgrade_unchanged():
    with temporary_migration_database(
        "composer_contract_baseline", target_revision="0047_question_processing"
    ) as (config, engine):
        question_id = _uuid()
        paper_id = _uuid()
        with engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO questions (id, question_type, stem_text, content_fingerprint) "
                    "VALUES (:id, 'choice', :stem, :fingerprint)"
                ),
                {"id": question_id, "stem": "升级前题目", "fingerprint": "f" * 64},
            )
            connection.execute(
                text(
                    "INSERT INTO papers (id, paper_title, source_provider) "
                    "VALUES (:id, :title, 'migration-contract')"
                ),
                {"id": paper_id, "title": "升级前试卷"},
            )
            connection.execute(
                text(
                    "INSERT INTO paper_questions (id, paper_id, question_id, source_order) "
                    "VALUES (:id, :paper_id, :question_id, 1)"
                ),
                {"id": _uuid(), "paper_id": paper_id, "question_id": question_id},
            )

        def read_existing(connection):
            question = connection.execute(
                text("SELECT * FROM questions WHERE id = :id"),
                {"id": question_id},
            ).mappings().one()
            paper = connection.execute(
                text("SELECT * FROM papers WHERE id = :id"),
                {"id": paper_id},
            ).mappings().one()
            link = connection.execute(
                text("SELECT * FROM paper_questions WHERE paper_id = :paper_id"),
                {"paper_id": paper_id},
            ).mappings().all()
            return dict(question), dict(paper), [dict(row) for row in link]

        with engine.connect() as connection:
            before = read_existing(connection)

        command.upgrade(config, "head")

        with engine.connect() as connection:
            after = read_existing(connection)
            composer_counts = {
                table: connection.execute(text(f"SELECT count(*) FROM {table}")).scalar_one()
                for table in COMPOSER_TABLES
            }

        assert after == before
        assert composer_counts == {table: 0 for table in COMPOSER_TABLES}
