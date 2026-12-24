"""难度参考批次 Task 2 迁移契约：0049 非空保全升级与四表约束矩阵。

覆盖：空库/0049 基线升级到唯一 head、旧 questions/papers/paper_questions
全列规范摘要（按 id 排序、全部列 JSON 化后 SHA-256）在升级与降级往返后不变、
显式 ``command.check``，以及四表 CHECK/唯一/FK/部分唯一指纹/NULL/empty 回执矩阵。

Task 2 的四表模型与 0050 迁移尚未落地时本模块应为红；本模块只在显式运行
pytest 时连接本机 PostgreSQL，导入本身不建连接。
"""

import json
import uuid
from datetime import date, datetime
from decimal import Decimal
from hashlib import sha256

import pytest
from alembic import command
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import MetaData, Table, create_engine, func, inspect, select, table, text
from sqlalchemy.exc import IntegrityError, OperationalError

from tests.migration_support import (
    admin_database_url,
    current_migration_head,
    temporary_migration_database,
)

BASELINE_REVISION = "0049_composed_papers"
REFERENCE_REVISION = "0050_difficulty_reference_sets"
REFERENCE_TABLES = {
    "difficulty_reference_requests",
    "difficulty_reference_sets",
    "difficulty_reference_entries",
    "difficulty_reference_labels",
}
LEGACY_TABLES = ("questions", "papers", "paper_questions")
HEX64 = "a" * 64
OTHER_HEX64 = "b" * 64
THIRD_HEX64 = "c" * 64
QUESTION_ID = uuid.UUID("00000000-0000-0000-0000-000000000101")
PAPER_ID = uuid.UUID("00000000-0000-0000-0000-000000000102")
PAPER_QUESTION_ID = uuid.UUID("00000000-0000-0000-0000-000000000103")
_UNSET = object()


@pytest.fixture(scope="module", autouse=True)
def verified_local_admin_database():
    """创建任何临时迁移库前只读核管理连接身份，避免误连应用库或远端库。"""
    url = admin_database_url()
    assert url.host in {"localhost", "127.0.0.1", "::1"}, (
        f"迁移契约仅允许本机管理库，实际 host={url.host!r}"
    )
    assert url.database == "postgres", (
        f"迁移契约管理连接必须指向 postgres，实际 database={url.database!r}"
    )
    engine = create_engine(url)
    try:
        with engine.connect() as connection:
            actual = connection.execute(text("SELECT current_database()")).scalar_one()
    except OperationalError as exc:
        # 不可达是真实条件，如实失败而不是 skip 成绿色。
        pytest.fail(
            "迁移契约需要可达的本机 PostgreSQL 管理库 "
            f"({url.render_as_string(hide_password=True)})：{exc}"
        )
    finally:
        engine.dispose()
    assert actual == "postgres", (
        f"管理连接实际连接到 {actual!r}，拒绝创建临时迁移库"
    )


# ---------------------------------------------------------------------------
# 全列规范摘要与旧数据写入
# ---------------------------------------------------------------------------


def _jsonable(value):
    """把数据库返回值转成稳定可序列化的 JSON 值。"""
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value).hex()
    if isinstance(value, dict):
        return {key: _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    return value


def _table_manifest(engine, table_name, columns=None):
    """按 id 排序、序列化指定列（默认全列）后取 SHA-256，返回 (行数, 摘要)。"""
    reflected = Table(table_name, MetaData(), autoload_with=engine)
    selected_columns = (
        list(columns)
        if columns is not None
        else [column.name for column in reflected.columns]
    )
    with engine.connect() as connection:
        rows = connection.execute(
            select(reflected).order_by(reflected.c.id)
        ).mappings().all()
    payload = [[_jsonable(row[name]) for name in selected_columns] for row in rows]
    digest = sha256(
        json.dumps(
            payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        ).encode("utf-8")
    ).hexdigest()
    return len(rows), digest


def _assert_added_columns_null(engine, baseline_columns):
    """确认升级 head 后在历史表新增的列未对历史行做意外回填。"""
    # 0078 的存储生成列随历史行自动计算，本夹具的选项只有 A. 2。
    generated = {"has_answer_text": True, "has_solution_text": True, "options_search_text": "2"}
    with engine.connect() as connection:
        for table_name, before_cols in baseline_columns.items():
            reflected = Table(table_name, MetaData(), autoload_with=engine)
            after_cols = [column.name for column in reflected.columns]
            assert set(before_cols) <= set(after_cols), f"{table_name} 丢失基线列"
            added_cols = [name for name in after_cols if name not in before_cols]
            if not added_cols:
                continue
            rows = connection.execute(
                select(reflected).order_by(reflected.c.id)
            ).mappings().all()
            for row in rows:
                for col in added_cols:
                    if table_name == "questions" and col in generated:
                        assert reflected.c[col].computed is not None
                        assert row[col] == generated[col]
                    else:
                        assert row[col] is None, f"{table_name}.{col} 不应回填历史行"


def _seed_legacy_rows(engine):
    """用 0049 兼容的显式 SQL 在 0049 临时库写入旧数据，避免受后续新增 ORM 列影响。"""
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO questions ("
                "id, question_type, stem_text, options_json, answer_text, solution_text, "
                "content_fingerprint, subject, stage, grade, quality_status, version"
                ") VALUES ("
                ":id, 'choice', :stem_text, CAST(:options_json AS jsonb), :answer_text, "
                ":solution_text, :content_fingerprint, 'math', 'high_school', 'high_school', "
                "'active', 1)"
            ),
            {
                "id": QUESTION_ID,
                "stem_text": "已知 x=1，求 x+1。",
                "options_json": json.dumps({"options": [{"label": "A", "text": "2"}]}),
                "answer_text": "A",
                "solution_text": "代入得 2。",
                "content_fingerprint": HEX64,
            },
        )
        connection.execute(
            text(
                "INSERT INTO papers ("
                "id, paper_title, source_provider, subject, stage, version"
                ") VALUES ("
                ":id, :paper_title, 'local_upload', 'math', 'high_school', 1)"
            ),
            {
                "id": PAPER_ID,
                "paper_title": "迁移保全测试卷",
            },
        )
        connection.execute(
            text(
                "INSERT INTO paper_questions ("
                "id, paper_id, question_id, source_order, question_no"
                ") VALUES ("
                ":id, :paper_id, :question_id, 1, '1')"
            ),
            {
                "id": PAPER_QUESTION_ID,
                "paper_id": PAPER_ID,
                "question_id": QUESTION_ID,
            },
        )


def _require_reference_tables(engine):
    tables = set(inspect(engine).get_table_names())
    missing = REFERENCE_TABLES - tables
    assert not missing, f"迁移缺少参考批次四表：{sorted(missing)}"


def _require_columns(engine, table_name, expected):
    actual = {column["name"] for column in inspect(engine).get_columns(table_name)}
    missing = set(expected) - actual
    assert not missing, f"{table_name} 缺少必需列：{sorted(missing)}"


# ---------------------------------------------------------------------------
# 1. 升级契约：空库、非空旧数据保全、降级往返、唯一 head 与 command.check
# ---------------------------------------------------------------------------


def test_empty_baseline_upgrades_to_single_head_with_reference_schema():
    with temporary_migration_database(
        "reference_contract", target_revision=BASELINE_REVISION
    ) as (config, engine):
        with engine.connect() as connection:
            before = {
                name: connection.execute(
                    select(func.count()).select_from(table(name))
                ).scalar_one()
                for name in LEGACY_TABLES
            }
        assert before == {name: 0 for name in LEGACY_TABLES}

        command.upgrade(config, "head")

        heads = ScriptDirectory.from_config(config).get_heads()
        assert len(heads) == 1, f"迁移图应只有一个 head，实际为 {sorted(heads)}"
        with engine.connect() as connection:
            assert MigrationContext.configure(connection).get_current_heads() == (
                current_migration_head(),
            )
        _require_reference_tables(engine)

        _require_columns(
            engine,
            "difficulty_reference_requests",
            {
                "id",
                "owner_id",
                "request_key",
                "input_hash",
                "seed",
                "result_status",
                "set_id",
                "result_json",
                "created_at",
            },
        )
        _require_columns(
            engine,
            "difficulty_reference_sets",
            {
                "id",
                "owner_id",
                "course_scope",
                "purpose",
                "sampling_version",
                "seed",
                "content_hash",
                "requested_count",
                "available_count",
                "actual_count",
                "shortfall_count",
                "private_coverage",
                "public_coverage",
                "created_at",
            },
        )
        _require_columns(
            engine,
            "difficulty_reference_entries",
            {
                "id",
                "set_id",
                "position",
                "snapshot_id",
                "source_question_id",
                "content_fingerprint",
                "label_version",
            },
        )
        _require_columns(
            engine,
            "difficulty_reference_labels",
            {
                "id",
                "set_id",
                "request_key",
                "entry_id",
                "actor_id",
                "version",
                "phase",
                "grade",
                "reason",
                "contaminated",
                "content_error",
                "solution_conflict",
                "exclusion_reasons",
                "disposition",
                "input_hash",
                "result_json",
                "created_at",
            },
        )

        with engine.connect() as connection:
            after = {
                name: connection.execute(
                    select(func.count()).select_from(table(name))
                ).scalar_one()
                for name in LEGACY_TABLES
            }
            reference_counts = {
                name: connection.execute(
                    select(func.count()).select_from(table(name))
                ).scalar_one()
                for name in REFERENCE_TABLES
            }
        assert after == before
        assert reference_counts == {name: 0 for name in REFERENCE_TABLES}

        command.check(config)


def test_reference_migration_has_single_head_and_preserves_existing_rows():
    with temporary_migration_database(
        "reference_contract", target_revision=BASELINE_REVISION
    ) as (config, engine):
        _seed_legacy_rows(engine)
        with engine.connect() as connection:
            before_counts = {
                name: connection.execute(
                    select(func.count()).select_from(table(name))
                ).scalar_one()
                for name in LEGACY_TABLES
            }
        assert before_counts == {name: 1 for name in LEGACY_TABLES}, (
            "非空升级用例必须真的写入旧 Question/Paper/PaperQuestion"
        )
        baseline_columns = {
            name: [column["name"] for column in inspect(engine).get_columns(name)]
            for name in LEGACY_TABLES
        }
        before = {
            name: _table_manifest(engine, name, baseline_columns[name])
            for name in LEGACY_TABLES
        }
        assert all(count == 1 for count, _ in before.values())

        command.upgrade(config, "head")

        heads = ScriptDirectory.from_config(config).get_heads()
        assert len(heads) == 1, f"迁移图应只有一个 head，实际为 {sorted(heads)}"
        with engine.connect() as connection:
            assert MigrationContext.configure(connection).get_current_heads() == (
                current_migration_head(),
            )
        _require_reference_tables(engine)

        after = {
            name: _table_manifest(engine, name, baseline_columns[name])
            for name in LEGACY_TABLES
        }
        assert after == before, (
            "升级后旧三表基线全列摘要必须逐字节一致，count 相等不算保全"
        )
        _assert_added_columns_null(engine, baseline_columns)

        with engine.connect() as connection:
            question = connection.execute(
                text(
                    "SELECT stem_text, content_fingerprint, version, quality_status, "
                    "question_type, subject, stage "
                    "FROM questions WHERE id = :id"
                ),
                {"id": QUESTION_ID},
            ).one()
            paper = connection.execute(
                text("SELECT paper_title, version FROM papers WHERE id = :id"),
                {"id": PAPER_ID},
            ).one()
            link = connection.execute(
                text(
                    "SELECT paper_id, question_id, source_order "
                    "FROM paper_questions WHERE id = :id"
                ),
                {"id": PAPER_QUESTION_ID},
            ).one()
        assert question.stem_text == "已知 x=1，求 x+1。"
        assert question.content_fingerprint == HEX64
        assert question.version == 1
        assert question.quality_status == "active"
        assert question.question_type == "choice"
        assert question.subject == "math"
        assert question.stage == "high_school"
        assert paper.paper_title == "迁移保全测试卷"
        assert paper.version == 1
        assert link.paper_id == PAPER_ID
        assert link.question_id == QUESTION_ID
        assert link.source_order == 1

        command.check(config)


def test_reference_migration_downgrade_round_trip_keeps_legacy_rows():
    with temporary_migration_database(
        "reference_contract", target_revision=BASELINE_REVISION
    ) as (config, engine):
        _seed_legacy_rows(engine)
        baseline_columns = {
            name: [column["name"] for column in inspect(engine).get_columns(name)]
            for name in LEGACY_TABLES
        }
        before = {
            name: _table_manifest(engine, name, baseline_columns[name])
            for name in LEGACY_TABLES
        }

        # 0053..0060 含不可逆迁移，0050 自身的降级往返验证应锁定在 0050 <-> 0049。
        command.upgrade(config, REFERENCE_REVISION)
        _require_reference_tables(engine)
        assert {
            name: _table_manifest(engine, name, baseline_columns[name])
            for name in LEGACY_TABLES
        } == before

        command.downgrade(config, BASELINE_REVISION)
        assert not (REFERENCE_TABLES & set(inspect(engine).get_table_names())), (
            "降级到 0049 后参考批次四表应被移除"
        )
        assert {
            name: _table_manifest(engine, name, baseline_columns[name])
            for name in LEGACY_TABLES
        } == before

        command.upgrade(config, REFERENCE_REVISION)
        _require_reference_tables(engine)
        assert {
            name: _table_manifest(engine, name, baseline_columns[name])
            for name in LEGACY_TABLES
        } == before

        command.upgrade(config, "head")
        _require_reference_tables(engine)
        assert {
            name: _table_manifest(engine, name, baseline_columns[name])
            for name in LEGACY_TABLES
        } == before
        _assert_added_columns_null(engine, baseline_columns)
        command.check(config)


# ---------------------------------------------------------------------------
# 2. 回执表：唯一键、受控状态、hex 与 empty 回执矩阵
# ---------------------------------------------------------------------------


def test_reference_request_receipt_matrix():
    with temporary_migration_database(
        "reference_contract", target_revision=BASELINE_REVISION
    ) as (config, engine):
        command.upgrade(config, "head")
        _require_reference_tables(engine)

        owner_id = uuid.uuid4()
        request_key = uuid.uuid4()
        with engine.begin() as connection:
            # set_id 是历史 UUID、没有外键：不存在的参考集 ID 也能写入。
            _insert_request(
                connection,
                owner_id=owner_id,
                request_key=request_key,
                result_status="complete",
                set_id=uuid.uuid4(),
            )
            _insert_request(
                connection,
                owner_id=owner_id,
                request_key=uuid.uuid4(),
                result_status="partial",
                set_id=uuid.uuid4(),
            )
            _insert_request(
                connection,
                owner_id=owner_id,
                request_key=uuid.uuid4(),
                result_status="empty",
            )
            # 同一 request_key 换 owner 合法：唯一键是 (owner_id, request_key)。
            _insert_request(
                connection,
                owner_id=uuid.uuid4(),
                request_key=request_key,
                result_status="complete",
                set_id=uuid.uuid4(),
            )

        with pytest.raises(IntegrityError):
            with engine.begin() as connection:
                _insert_request(
                    connection,
                    owner_id=owner_id,
                    request_key=request_key,
                    result_status="complete",
                    set_id=uuid.uuid4(),
                )

        with pytest.raises(IntegrityError):
            with engine.begin() as connection:
                _insert_request(
                    connection,
                    owner_id=uuid.uuid4(),
                    request_key=uuid.uuid4(),
                    result_status="pending",
                    set_id=uuid.uuid4(),
                )

        for invalid_hash in ("A" * 64, "a" * 63, "g" * 64):
            with pytest.raises(IntegrityError):
                with engine.begin() as connection:
                    _insert_request(
                        connection,
                        owner_id=uuid.uuid4(),
                        request_key=uuid.uuid4(),
                        input_hash=invalid_hash,
                        set_id=uuid.uuid4(),
                    )

        with pytest.raises(IntegrityError):
            with engine.begin() as connection:
                _insert_request(
                    connection,
                    owner_id=uuid.uuid4(),
                    request_key=uuid.uuid4(),
                    seed="A" * 64,
                    set_id=uuid.uuid4(),
                )

        # empty iff set_id IS NULL。
        with pytest.raises(IntegrityError):
            with engine.begin() as connection:
                _insert_request(
                    connection,
                    owner_id=uuid.uuid4(),
                    request_key=uuid.uuid4(),
                    result_status="empty",
                    set_id=uuid.uuid4(),
                )

        with pytest.raises(IntegrityError):
            with engine.begin() as connection:
                _insert_request(
                    connection,
                    owner_id=uuid.uuid4(),
                    request_key=uuid.uuid4(),
                    result_status="complete",
                    set_id=None,
                )

        # result_json 的基本类型是对象，不是标量。
        with pytest.raises(IntegrityError):
            with engine.begin() as connection:
                _insert_request(
                    connection,
                    owner_id=uuid.uuid4(),
                    request_key=uuid.uuid4(),
                    set_id=uuid.uuid4(),
                    result_json="not-an-object",
                )

        with engine.connect() as connection:
            statuses = set(
                connection.execute(
                    text(
                        "SELECT result_status FROM difficulty_reference_requests "
                        "WHERE owner_id = :owner_id"
                    ),
                    {"owner_id": owner_id},
                ).scalars()
            )
        assert statuses == {"complete", "partial", "empty"}


# ---------------------------------------------------------------------------
# 3. 参考集表：固定口径、计数关系、hex 与覆盖 JSON 类型
# ---------------------------------------------------------------------------


def test_reference_set_count_scope_and_coverage_matrix():
    with temporary_migration_database(
        "reference_contract", target_revision=BASELINE_REVISION
    ) as (config, engine):
        command.upgrade(config, "head")
        _require_reference_tables(engine)

        with engine.begin() as connection:
            _insert_set(
                connection,
                course_scope="hs_required",
                actual_count=20,
                available_count=20,
                shortfall_count=0,
            )
            _insert_set(
                connection,
                course_scope="hs_required_plus_selective",
                actual_count=1,
                available_count=1,
                shortfall_count=19,
            )
            # 候选池可以大于目标量，但 shortfall 仍按 20-actual 计算。
            _insert_set(
                connection,
                actual_count=20,
                available_count=22,
                shortfall_count=0,
            )

        invalid_sets = (
            {"actual_count": 0, "available_count": 20, "shortfall_count": 20},
            {"actual_count": 21, "available_count": 21, "shortfall_count": -1},
            {"actual_count": 20, "available_count": 19, "shortfall_count": 0},
            {"actual_count": 20, "available_count": 20, "shortfall_count": 1},
            {"course_scope": "junior_required"},
            {"purpose": "production"},
            {"sampling_version": "reference-v2"},
            {"requested_count": 19},
            {"requested_count": 21},
            {"seed": "A" * 64},
            {"content_hash": "a" * 63},
            {"private_coverage": [{"axis": "knowledge"}]},
            {"public_coverage": {"summary": []}},
            {"private_coverage": "not-an-object"},
            {"public_coverage": "not-an-array"},
        )
        for overrides in invalid_sets:
            with pytest.raises(IntegrityError):
                with engine.begin() as connection:
                    _insert_set(connection, **overrides)

        with engine.connect() as connection:
            rows = connection.execute(
                text(
                    "SELECT course_scope, requested_count, actual_count, "
                    "available_count, shortfall_count, purpose, sampling_version "
                    "FROM difficulty_reference_sets"
                )
            ).all()
        assert {row.course_scope for row in rows} == {
            "hs_required",
            "hs_required_plus_selective",
        }
        assert {row.purpose for row in rows} == {"development"}
        assert {row.sampling_version for row in rows} == {"reference-v1"}
        assert {row.requested_count for row in rows} == {20}
        assert all(row.shortfall_count == 20 - row.actual_count for row in rows)


# ---------------------------------------------------------------------------
# 4. 条目表：顺序、来源/指纹唯一、NULL 指纹、RESTRICT 与无源题/资源外键
# ---------------------------------------------------------------------------


def test_reference_entry_order_source_fingerprint_and_fk_matrix():
    with temporary_migration_database(
        "reference_contract", target_revision=BASELINE_REVISION
    ) as (config, engine):
        command.upgrade(config, "head")
        _require_reference_tables(engine)

        set_a = uuid.uuid4()
        set_b = uuid.uuid4()
        shared_source_id = uuid.uuid4()
        with engine.begin() as connection:
            _insert_set(connection, set_id=set_a)
            _insert_set(connection, set_id=set_b)
            snapshot_id = _insert_snapshot(connection)
            _insert_entry(
                connection,
                set_id=set_a,
                snapshot_id=snapshot_id,
                position=1,
                source_question_id=shared_source_id,
                content_fingerprint="fp-1",
            )
            _insert_entry(
                connection,
                set_id=set_a,
                snapshot_id=snapshot_id,
                position=2,
                source_question_id=uuid.uuid4(),
                content_fingerprint="fp-2",
            )
            # 跨批同来源、同指纹都允许。
            _insert_entry(
                connection,
                set_id=set_b,
                snapshot_id=snapshot_id,
                position=1,
                source_question_id=shared_source_id,
                content_fingerprint="fp-1",
            )

        with pytest.raises(IntegrityError):
            with engine.begin() as connection:
                _insert_entry(
                    connection,
                    set_id=set_a,
                    snapshot_id=snapshot_id,
                    position=1,
                    source_question_id=uuid.uuid4(),
                    content_fingerprint="fp-3",
                )

        with pytest.raises(IntegrityError):
            with engine.begin() as connection:
                _insert_entry(
                    connection,
                    set_id=set_a,
                    snapshot_id=snapshot_id,
                    position=3,
                    source_question_id=shared_source_id,
                    content_fingerprint="fp-3",
                )

        with pytest.raises(IntegrityError):
            with engine.begin() as connection:
                _insert_entry(
                    connection,
                    set_id=set_a,
                    snapshot_id=snapshot_id,
                    position=3,
                    source_question_id=uuid.uuid4(),
                    content_fingerprint="fp-1",
                )

        with pytest.raises(IntegrityError):
            with engine.begin() as connection:
                _insert_entry(
                    connection,
                    set_id=set_a,
                    snapshot_id=snapshot_id,
                    position=4,
                    source_question_id=uuid.uuid4(),
                    content_fingerprint="",
                )

        with pytest.raises(IntegrityError):
            with engine.begin() as connection:
                _insert_entry(
                    connection,
                    set_id=set_a,
                    snapshot_id=snapshot_id,
                    position=0,
                    source_question_id=uuid.uuid4(),
                )

        with pytest.raises(IntegrityError):
            with engine.begin() as connection:
                _insert_entry(
                    connection,
                    set_id=set_a,
                    snapshot_id=snapshot_id,
                    position=4,
                    source_question_id=uuid.uuid4(),
                    label_version=-1,
                )

        # 多条 NULL 指纹互不冲突；空串不是 NULL。
        with engine.begin() as connection:
            _insert_entry(
                connection,
                set_id=set_a,
                snapshot_id=snapshot_id,
                position=3,
                source_question_id=uuid.uuid4(),
                content_fingerprint=None,
            )
            _insert_entry(
                connection,
                set_id=set_a,
                snapshot_id=snapshot_id,
                position=4,
                source_question_id=uuid.uuid4(),
                content_fingerprint=None,
            )

        # label_version 默认 0。
        default_entry_id = uuid.uuid4()
        with engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO difficulty_reference_entries "
                    "(id, set_id, position, snapshot_id, source_question_id) "
                    "VALUES (:id, :set_id, :position, :snapshot_id, :source_question_id)"
                ),
                {
                    "id": default_entry_id,
                    "set_id": set_a,
                    "position": 5,
                    "snapshot_id": snapshot_id,
                    "source_question_id": uuid.uuid4(),
                },
            )
        with engine.connect() as connection:
            assert (
                connection.execute(
                    text(
                        "SELECT label_version FROM difficulty_reference_entries "
                        "WHERE id = :id"
                    ),
                    {"id": default_entry_id},
                ).scalar_one()
                == 0
            )

        # 条目→参考集、条目→快照均为 RESTRICT。
        with pytest.raises(IntegrityError):
            with engine.begin() as connection:
                connection.execute(
                    text("DELETE FROM difficulty_reference_sets WHERE id = :id"),
                    {"id": set_a},
                )
        with pytest.raises(IntegrityError):
            with engine.begin() as connection:
                connection.execute(
                    text("DELETE FROM composer_snapshots WHERE id = :id"),
                    {"id": snapshot_id},
                )

        inspector = inspect(engine)
        entry_fks = inspector.get_foreign_keys("difficulty_reference_entries")
        referred_tables = {fk["referred_table"] for fk in entry_fks}
        assert {"difficulty_reference_sets", "composer_snapshots"} <= referred_tables
        assert "composer_resources" not in referred_tables
        assert not any(
            "source_question_id" in fk["constrained_columns"] for fk in entry_fks
        ), "source_question_id 只能是历史值，不能有源题外键"
        for fk in entry_fks:
            assert fk.get("options", {}).get("ondelete") == "RESTRICT", (
                f"{fk['constrained_columns']} → {fk['referred_table']} 必须 RESTRICT"
            )

        uniques = {
            frozenset(constraint["column_names"])
            for constraint in inspector.get_unique_constraints(
                "difficulty_reference_entries"
            )
        }
        assert frozenset({"set_id", "id"}) in uniques, (
            "标签复合外键需要 (set_id, id) 唯一约束"
        )
        indexes = inspector.get_indexes("difficulty_reference_entries")
        assert any(
            index["unique"]
            and frozenset(index["column_names"]) == {"set_id", "content_fingerprint"}
            for index in indexes
        ), "非 NULL 指纹应建立 (set_id, content_fingerprint) 部分唯一索引"


# ---------------------------------------------------------------------------
# 5. 标签表：版本历史、父子复合 FK、受控枚举与 JSON/布尔/NULL 矩阵
# ---------------------------------------------------------------------------


def test_reference_label_version_history_and_parent_fk_matrix():
    with temporary_migration_database(
        "reference_contract", target_revision=BASELINE_REVISION
    ) as (config, engine):
        command.upgrade(config, "head")
        _require_reference_tables(engine)

        set_a = uuid.uuid4()
        set_b = uuid.uuid4()
        shared_request_key = uuid.uuid4()
        with engine.begin() as connection:
            _insert_set(connection, set_id=set_a)
            _insert_set(connection, set_id=set_b)
            snapshot_id = _insert_snapshot(connection)
            entry_a = _insert_entry(
                connection,
                set_id=set_a,
                snapshot_id=snapshot_id,
                position=1,
                source_question_id=uuid.uuid4(),
            )
            entry_b = _insert_entry(
                connection,
                set_id=set_b,
                snapshot_id=snapshot_id,
                position=1,
                source_question_id=uuid.uuid4(),
            )

            _insert_label(
                connection,
                set_id=set_a,
                entry_id=entry_a,
                request_key=shared_request_key,
                version=1,
                grade="medium",
            )
            # 四档 grade 与两种 disposition 都是合法受控值。
            for version, grade in ((2, "easy"), (3, "hard"), (4, "uncertain")):
                _insert_label(
                    connection,
                    set_id=set_a,
                    entry_id=entry_a,
                    request_key=uuid.uuid4(),
                    version=version,
                    grade=grade,
                    disposition=(
                        "review_required"
                        if grade == "uncertain"
                        else "usable_development"
                    ),
                )
            # reason 上限 600 个字符。
            _insert_label(
                connection,
                set_id=set_a,
                entry_id=entry_a,
                request_key=uuid.uuid4(),
                version=5,
                reason="理" * 600,
            )
            # 同一 request_key 换参考集合法：唯一键是 (set_id, request_key)。
            _insert_label(
                connection,
                set_id=set_b,
                entry_id=entry_b,
                request_key=shared_request_key,
                version=1,
            )

        invalid_labels = (
            # (entry_id, version) 唯一，历史修订不原地覆盖。
            {"set_id": set_a, "entry_id": entry_a, "version": 1},
            # (set_id, request_key) 唯一。
            {
                "set_id": set_a,
                "entry_id": entry_a,
                "request_key": shared_request_key,
                "version": 6,
            },
            {"set_id": set_a, "entry_id": entry_a, "version": 6, "grade": "very_hard"},
            {"set_id": set_a, "entry_id": entry_a, "version": 6, "phase": "first"},
            {
                "set_id": set_a,
                "entry_id": entry_a,
                "version": 6,
                "disposition": "calibrated",
            },
            {"set_id": set_a, "entry_id": entry_a, "version": 0},
            {
                "set_id": set_a,
                "entry_id": entry_a,
                "version": 6,
                "reason": "理" * 601,
            },
            {
                "set_id": set_a,
                "entry_id": entry_a,
                "version": 6,
                "contaminated": None,
            },
            {
                "set_id": set_a,
                "entry_id": entry_a,
                "version": 6,
                "input_hash": "A" * 64,
            },
            {
                "set_id": set_a,
                "entry_id": entry_a,
                "version": 6,
                "exclusion_reasons": {"reasons": ["uncertain"]},
            },
            {
                "set_id": set_a,
                "entry_id": entry_a,
                "version": 6,
                "result_json": "not-an-object",
            },
            {
                "set_id": set_a,
                "entry_id": entry_a,
                "version": 6,
                "actor_id": None,
            },
            # 复合外键 (set_id, entry_id) → entry(set_id, id)：拼错父子必须拒绝。
            {"set_id": set_b, "entry_id": entry_a, "version": 2},
        )
        for overrides in invalid_labels:
            with pytest.raises(IntegrityError):
                with engine.begin() as connection:
                    _insert_label(connection, **overrides)

        # 有标签的条目不能删除（RESTRICT）。
        with pytest.raises(IntegrityError):
            with engine.begin() as connection:
                connection.execute(
                    text("DELETE FROM difficulty_reference_entries WHERE id = :id"),
                    {"id": entry_a},
                )

        inspector = inspect(engine)
        label_fks = inspector.get_foreign_keys("difficulty_reference_labels")
        composite = next(
            (
                fk
                for fk in label_fks
                if set(fk["constrained_columns"]) == {"set_id", "entry_id"}
            ),
            None,
        )
        assert composite is not None, "标签必须建立 (set_id, entry_id) 复合外键"
        assert composite["referred_table"] == "difficulty_reference_entries"
        assert dict(
            zip(composite["constrained_columns"], composite["referred_columns"])
        ) == {"set_id": "set_id", "entry_id": "id"}
        assert composite.get("options", {}).get("ondelete") == "RESTRICT"

        label_uniques = {
            frozenset(constraint["column_names"])
            for constraint in inspector.get_unique_constraints(
                "difficulty_reference_labels"
            )
        }
        assert frozenset({"entry_id", "version"}) in label_uniques
        assert frozenset({"set_id", "request_key"}) in label_uniques

        with engine.connect() as connection:
            grades = set(
                connection.execute(
                    text(
                        "SELECT grade FROM difficulty_reference_labels "
                        "WHERE entry_id = :entry_id"
                    ),
                    {"entry_id": entry_a},
                ).scalars()
            )
            dispositions = set(
                connection.execute(
                    text(
                        "SELECT disposition FROM difficulty_reference_labels "
                        "WHERE entry_id = :entry_id"
                    ),
                    {"entry_id": entry_a},
                ).scalars()
            )
            versions = connection.execute(
                text(
                    "SELECT version FROM difficulty_reference_labels "
                    "WHERE entry_id = :entry_id ORDER BY version"
                ),
                {"entry_id": entry_a},
            ).scalars().all()
        assert grades == {"easy", "medium", "hard", "uncertain"}
        assert dispositions <= {"review_required", "usable_development"}
        assert versions == [1, 2, 3, 4, 5]


# ---------------------------------------------------------------------------
# 6. 四表不引入源题/资源外键（历史值与授权顺序由服务层负责）
# ---------------------------------------------------------------------------


def test_reference_tables_have_no_question_or_resource_foreign_keys():
    with temporary_migration_database(
        "reference_contract", target_revision=BASELINE_REVISION
    ) as (config, engine):
        command.upgrade(config, "head")
        _require_reference_tables(engine)

        inspector = inspect(engine)
        for table_name in REFERENCE_TABLES:
            foreign_keys = inspector.get_foreign_keys(table_name)
            referred = {fk["referred_table"] for fk in foreign_keys}
            assert "questions" not in referred, (
                f"{table_name} 不应有指向 questions 的外键"
            )
            assert "composer_resources" not in referred, (
                f"{table_name} 不应直连 composer_resources"
            )
            assert not any(
                "source_question_id" in fk["constrained_columns"]
                for fk in foreign_keys
            )


# ---------------------------------------------------------------------------
# 插入辅助：字段与 Task 2 brief 的物理表一致
# ---------------------------------------------------------------------------


def _insert_request(
    connection,
    *,
    owner_id,
    request_key,
    result_status="complete",
    set_id=None,
    input_hash=HEX64,
    seed=OTHER_HEX64,
    result_json=None,
):
    connection.execute(
        text(
            "INSERT INTO difficulty_reference_requests "
            "(id, owner_id, request_key, input_hash, seed, result_status, set_id, result_json) "
            "VALUES (:id, :owner_id, :request_key, :input_hash, :seed, :result_status, "
            " :set_id, CAST(:result_json AS jsonb))"
        ),
        {
            "id": uuid.uuid4(),
            "owner_id": owner_id,
            "request_key": request_key,
            "input_hash": input_hash,
            "seed": seed,
            "result_status": result_status,
            "set_id": set_id,
            "result_json": json.dumps(
                {} if result_json is None else result_json, ensure_ascii=False
            ),
        },
    )


def _insert_set(
    connection,
    *,
    set_id=None,
    owner_id=None,
    course_scope="hs_required",
    purpose="development",
    sampling_version="reference-v1",
    seed=HEX64,
    content_hash=OTHER_HEX64,
    requested_count=20,
    available_count=20,
    actual_count=20,
    shortfall_count=0,
    private_coverage=None,
    public_coverage=None,
):
    set_id = set_id or uuid.uuid4()
    connection.execute(
        text(
            "INSERT INTO difficulty_reference_sets "
            "(id, owner_id, course_scope, purpose, sampling_version, seed, content_hash, "
            " requested_count, available_count, actual_count, shortfall_count, "
            " private_coverage, public_coverage) "
            "VALUES (:id, :owner_id, :course_scope, :purpose, :sampling_version, :seed, "
            " :content_hash, :requested_count, :available_count, :actual_count, "
            " :shortfall_count, CAST(:private_coverage AS jsonb), "
            " CAST(:public_coverage AS jsonb))"
        ),
        {
            "id": set_id,
            "owner_id": owner_id or uuid.uuid4(),
            "course_scope": course_scope,
            "purpose": purpose,
            "sampling_version": sampling_version,
            "seed": seed,
            "content_hash": content_hash,
            "requested_count": requested_count,
            "available_count": available_count,
            "actual_count": actual_count,
            "shortfall_count": shortfall_count,
            "private_coverage": json.dumps(
                {} if private_coverage is None else private_coverage,
                ensure_ascii=False,
            ),
            "public_coverage": json.dumps(
                [] if public_coverage is None else public_coverage,
                ensure_ascii=False,
            ),
        },
    )
    return set_id


def _insert_snapshot(connection):
    snapshot_id = uuid.uuid4()
    connection.execute(
        text(
            "INSERT INTO composer_snapshots "
            "(id, source_question_id, source_version, schema_version, source_hash, payload) "
            "VALUES (:id, :source_question_id, 1, 1, :source_hash, CAST(:payload AS jsonb))"
        ),
        {
            "id": snapshot_id,
            "source_question_id": uuid.uuid4(),
            "source_hash": THIRD_HEX64,
            "payload": json.dumps({}),
        },
    )
    return snapshot_id


def _insert_entry(
    connection,
    *,
    set_id,
    snapshot_id,
    position=1,
    source_question_id=None,
    content_fingerprint=None,
    label_version=0,
):
    entry_id = uuid.uuid4()
    connection.execute(
        text(
            "INSERT INTO difficulty_reference_entries "
            "(id, set_id, position, snapshot_id, source_question_id, "
            " content_fingerprint, label_version) "
            "VALUES (:id, :set_id, :position, :snapshot_id, :source_question_id, "
            " :content_fingerprint, :label_version)"
        ),
        {
            "id": entry_id,
            "set_id": set_id,
            "position": position,
            "snapshot_id": snapshot_id,
            "source_question_id": source_question_id or uuid.uuid4(),
            "content_fingerprint": content_fingerprint,
            "label_version": label_version,
        },
    )
    return entry_id


def _insert_label(
    connection,
    *,
    set_id,
    entry_id,
    request_key=None,
    actor_id=_UNSET,
    version=1,
    phase="blind",
    grade="medium",
    reason="",
    contaminated=False,
    content_error=False,
    solution_conflict=False,
    exclusion_reasons=None,
    disposition="usable_development",
    input_hash=HEX64,
    result_json=None,
):
    connection.execute(
        text(
            "INSERT INTO difficulty_reference_labels "
            "(id, set_id, request_key, entry_id, actor_id, version, phase, grade, "
            " reason, contaminated, content_error, solution_conflict, "
            " exclusion_reasons, disposition, input_hash, result_json) "
            "VALUES (:id, :set_id, :request_key, :entry_id, :actor_id, :version, "
            " :phase, :grade, :reason, :contaminated, :content_error, "
            " :solution_conflict, CAST(:exclusion_reasons AS jsonb), :disposition, "
            " :input_hash, CAST(:result_json AS jsonb))"
        ),
        {
            "id": uuid.uuid4(),
            "set_id": set_id,
            "request_key": request_key or uuid.uuid4(),
            "entry_id": entry_id,
            "actor_id": uuid.uuid4() if actor_id is _UNSET else actor_id,
            "version": version,
            "phase": phase,
            "grade": grade,
            "reason": reason,
            "contaminated": contaminated,
            "content_error": content_error,
            "solution_conflict": solution_conflict,
            "exclusion_reasons": json.dumps(
                [] if exclusion_reasons is None else exclusion_reasons,
                ensure_ascii=False,
            ),
            "disposition": disposition,
            "input_hash": input_hash,
            "result_json": json.dumps(
                {} if result_json is None else result_json, ensure_ascii=False
            ),
        },
    )
