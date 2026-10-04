"""显式初始化命令：只校验不写库、发布幂等、拒绝覆盖与 --status 真实计数。

命令一律通过 `--database-url` 指向 conftest 派生的 questionbank_test。
"""

import importlib.util
import json
import uuid
from dataclasses import replace
from pathlib import Path

import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from app.models import (
    DifficultyDimension,
    DifficultyLevel,
    DifficultyRubric,
    MetadataTaxonomyEntry,
    MetadataTaxonomyVersion,
)
from app.services.metadata.catalog import load_catalog_seed, load_rubric_seed
from app.services.metadata.publishing import publish_rubric_seed, publish_taxonomy_seed
from app.utils.errors import BusinessError, ErrorCode
from tests.conftest import TEST_DB_SYNC_URL

BACKEND_ROOT = Path(__file__).resolve().parents[1]
CATALOG_KEY = load_catalog_seed().version_key
RUBRIC_KEY = load_rubric_seed().version_key
ACTOR_ID = "00000000-0000-0000-0000-000000000001"


def _load_command_module():
    path = BACKEND_ROOT / "scripts/initialize_question_metadata.py"
    spec = importlib.util.spec_from_file_location("initialize_question_metadata", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def command():
    return _load_command_module()


@pytest.fixture
def sync_session():
    assert "questionbank_test" in TEST_DB_SYNC_URL
    engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    try:
        yield factory
    finally:
        engine.dispose()


def test_check_only_reports_structure_without_touching_database(
    command, capsys, clean_business_tables
):
    assert command.main(["--check-only"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "ok"
    assert payload["taxonomy"]["version_key"] == CATALOG_KEY
    assert payload["taxonomy"]["entry_count"] == len(load_catalog_seed().entries)
    assert payload["rubric"]["dimension_count"] == len(load_rubric_seed().dimensions)
    assert payload["review_required"] is True

    engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
    try:
        with sessionmaker(bind=engine)() as session:
            assert session.scalar(select(func.count(MetadataTaxonomyVersion.id))) == 0
            assert session.scalar(select(func.count(DifficultyRubric.id))) == 0
    finally:
        engine.dispose()


def test_publish_cli_writes_both_seeds_and_is_idempotent(
    command, capsys, clean_business_tables, sync_session
):
    seed = load_catalog_seed()
    rubric_seed = load_rubric_seed()

    first = command.main(
        [
            "--publish",
            "--version",
            CATALOG_KEY,
            "--database-url",
            TEST_DB_SYNC_URL,
            "--actor-id",
            ACTOR_ID,
        ]
    )
    assert first == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["taxonomy"]["status"] == "published"
    assert payload["taxonomy"]["created"] is True
    assert payload["taxonomy"]["entry_count"] == len(seed.entries)
    assert payload["taxonomy"]["content_hash"] == seed.content_hash

    with sync_session() as session:
        version = session.scalar(
            select(MetadataTaxonomyVersion).where(
                MetadataTaxonomyVersion.version_key == CATALOG_KEY
            )
        )
        assert version is not None and version.status == "published"
        assert version.published_at is not None
        assert (
            session.scalar(
                select(func.count(MetadataTaxonomyEntry.id)).where(
                    MetadataTaxonomyEntry.taxonomy_version_id == version.id
                )
            )
            == len(seed.entries)
        )

    # 重复发布同版本同 hash：幂等，不新增条目。
    again = command.main(
        [
            "--publish",
            "--version",
            CATALOG_KEY,
            "--database-url",
            TEST_DB_SYNC_URL,
            "--actor-id",
            ACTOR_ID,
        ]
    )
    assert again == 0
    repeated = json.loads(capsys.readouterr().out)
    assert repeated["taxonomy"]["created"] is False
    with sync_session() as session:
        assert (
            session.scalar(select(func.count(MetadataTaxonomyVersion.id))) == 1
        )
        assert session.scalar(select(func.count(MetadataTaxonomyEntry.id))) == len(
            seed.entries
        )

    # 规则种子（含维度与五级分值）单独发布；两个 key 也可一次给出。
    rubric = command.main(
        [
            "--publish",
            "--version",
            f"{RUBRIC_KEY},{CATALOG_KEY}",
            "--database-url",
            TEST_DB_SYNC_URL,
            "--actor-id",
            ACTOR_ID,
        ]
    )
    assert rubric == 0
    rubric_payload = json.loads(capsys.readouterr().out)
    assert rubric_payload["rubric"]["calibration_status"] == "uncalibrated"
    assert rubric_payload["rubric"]["dimension_count"] == len(rubric_seed.dimensions)
    assert rubric_payload["rubric"]["created"] is True
    with sync_session() as session:
        published_rubric = session.scalar(
            select(DifficultyRubric).where(DifficultyRubric.version_key == RUBRIC_KEY)
        )
        assert published_rubric is not None and published_rubric.is_published is True
        levels = session.scalar(
            select(func.count(DifficultyLevel.id))
            .join(DifficultyDimension, DifficultyDimension.id == DifficultyLevel.dimension_id)
            .where(DifficultyDimension.rubric_id == published_rubric.id)
        )
        assert levels == sum(len(item.levels) for item in rubric_seed.dimensions)

    # --status 报真实计数。
    status = command.main(["--status", "--database-url", TEST_DB_SYNC_URL])
    assert status == 0
    status_payload = json.loads(capsys.readouterr().out)
    assert status_payload["taxonomies"][0]["status"] == "published"
    assert status_payload["taxonomies"][0]["entry_count"] == len(seed.entries)


def test_publish_rejects_unknown_version_and_hash_drift(
    command, capsys, clean_business_tables, sync_session
):
    unknown = command.main(
        [
            "--publish",
            "--version",
            "hs_not_a_seed",
            "--database-url",
            TEST_DB_SYNC_URL,
            "--actor-id",
            ACTOR_ID,
        ]
    )
    assert unknown != 0
    failed = json.loads(capsys.readouterr().out)
    assert failed["status"] == "failed"
    assert failed["error"]["code"] == ErrorCode.METADATA_CATALOG_INVALID.value

    published = command.main(
        [
            "--publish",
            "--version",
            CATALOG_KEY,
            "--database-url",
            TEST_DB_SYNC_URL,
            "--actor-id",
            ACTOR_ID,
        ]
    )
    assert published == 0
    capsys.readouterr()

    # 同 key 不同 hash：拒绝覆盖已登记版本。
    drifted = replace(load_catalog_seed(), content_hash="0" * 64)
    with sync_session() as session:
        with pytest.raises(BusinessError) as caught:
            publish_taxonomy_seed(
                session, version_key=CATALOG_KEY, actor_id=uuid.UUID(ACTOR_ID), seed=drifted
            )
        session.rollback()
    assert caught.value.code is ErrorCode.METADATA_CATALOG_INVALID

    with sync_session() as session:
        publish_rubric_seed(
            session, version_key=RUBRIC_KEY, actor_id=uuid.UUID(ACTOR_ID)
        )
        session.commit()

    drifted_rubric = replace(load_rubric_seed(), content_hash="1" * 64)
    with sync_session() as session:
        with pytest.raises(BusinessError) as caught_rubric:
            publish_rubric_seed(
                session,
                version_key=RUBRIC_KEY,
                actor_id=uuid.UUID(ACTOR_ID),
                seed=drifted_rubric,
            )
        session.rollback()
    assert caught_rubric.value.code is ErrorCode.METADATA_CATALOG_INVALID
