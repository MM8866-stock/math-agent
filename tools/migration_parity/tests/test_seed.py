"""固定 PDF 资产与容器样本 seed/readback 的无数据库回归测试。"""

import copy
import hashlib
import json
import os
import re
import tempfile
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from tools.migration_parity import questions_seed as qseed
from tools.migration_parity.env_seed import main, readback, seed
from tools.migration_parity.evidence import validate_fingerprints
from tools.migration_parity.fixtures.build_pdf import build_pdf
from tools.migration_parity.model import ToolError

FIXTURE_ROOT = Path(__file__).resolve().parents[1] / "fixtures"


class CursorSpy:
    """记录 SQL 与返回值的假游标。"""
    def __init__(
        self, *, database="questionbank_parity", fail_paper=False, counts=None
    ):
        self.database = database
        self.fail_paper = fail_paper
        self.counts = counts or {}
        self.calls = []
        self.result = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def execute(self, sql, params=None):
        """记录执行过的语句并返回自身。"""
        self.calls.append((sql, params))
        if sql.strip() == "SELECT current_database()":
            self.result = (self.database,)
        elif sql.strip().startswith("SELECT COUNT(*) FROM"):
            self.result = (self.counts.get(sql.strip().split()[-1], 0),)
        elif "INSERT INTO papers" in sql and self.fail_paper:
            raise RuntimeError("database failed")
        else:
            self.result = None

    def fetchone(self):
        """按顺序返回预置的行。"""
        return self.result


class ConnectionSpy:
    """假连接：提供游标与提交/回滚记录。"""
    def __init__(self, **options):
        self.spy = CursorSpy(**options)
        self.commits = self.rollbacks = 0

    def cursor(self):
        """返回绑定的假游标。"""
        return self.spy

    def commit(self):
        """记录一次提交。"""
        self.commits += 1

    def rollback(self):
        """记录一次回滚。"""
        self.rollbacks += 1


class DatabaseSeedTests(unittest.TestCase):
    """papers 样本 seed 的无数据库回归。"""
    def setUp(self):
        """准备假连接、夹具与临时存储。"""
        self.fixture = json.loads((FIXTURE_ROOT / "papers.json").read_bytes())
        self.temp = tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR"))
        self.addCleanup(self.temp.cleanup)
        self.storage = Path(self.temp.name) / "storage"
        self.storage.mkdir()
        self.db = patch.dict(os.environ, {"PGDATABASE": "questionbank_parity"})
        self.db.start()
        self.addCleanup(self.db.stop)

    def test_seed_binds_injection_title_and_commits_fixed_pdf(self):
        """标题按参数绑定，写入固定 PDF 并提交。"""
        injected = "x'); DROP TABLE papers; --"
        self.fixture["papers"][0]["paper_title"] = injected
        connection = ConnectionSpy()
        result = seed(connection, self.storage, self.fixture)
        self.assertEqual(result, {"status": "ok"})
        self.assertEqual(connection.commits, 1)
        self.assertEqual(connection.rollbacks, 0)
        self.assertEqual((self.storage / "parity/fixed.pdf").read_bytes(), build_pdf())
        statements = connection.spy.calls
        self.assertTrue(any("INSERT INTO files" in sql for sql, _ in statements))
        self.assertEqual(sum("INSERT INTO papers" in sql for sql, _ in statements), 2)
        self.assertFalse(any(injected in sql for sql, _ in statements))
        self.assertTrue(any(injected in params for _, params in statements if params))

    def test_seed_rolls_back_and_removes_only_created_file(self):
        """失败时回滚，并只删除本次创建的文件。"""
        connection = ConnectionSpy(fail_paper=True)
        with self.assertRaises(RuntimeError):
            seed(connection, self.storage, self.fixture)
        self.assertEqual(connection.commits, 0)
        self.assertEqual(connection.rollbacks, 1)
        self.assertFalse((self.storage / "parity/fixed.pdf").exists())

    def test_seed_refuses_wrong_config_or_connected_database_before_writing(self):
        """配置或连接的库不符时，在写入之前拒绝。"""
        for config, actual in (
            ("production", "questionbank_parity"),
            ("questionbank_parity", "production"),
        ):
            with self.subTest(config=config, actual=actual):
                connection = ConnectionSpy(database=actual)
                with patch.dict(os.environ, {"PGDATABASE": config}):
                    with self.assertRaises(ToolError):
                        seed(connection, self.storage, self.fixture)
                self.assertFalse(
                    any("INSERT INTO" in sql for sql, _ in connection.spy.calls)
                )
                self.assertFalse((self.storage / "parity/fixed.pdf").exists())

    def test_seed_rejects_nonempty_tables_and_wrong_sample_date_before_file(self):
        """表非空或样本日期不符时，在建文件之前拒绝。"""
        for table in ("files", "papers", "import_jobs", "audit_events"):
            with self.subTest(table=table):
                connection = ConnectionSpy(counts={table: 1})
                with self.assertRaises(ToolError):
                    seed(connection, self.storage, self.fixture)
                self.assertEqual(connection.commits, 0)
                self.assertEqual(connection.rollbacks, 1)
                self.assertFalse((self.storage / "parity/fixed.pdf").exists())
        self.fixture["created_at"] = "2027-01-01T00:00:00+00:00"
        with self.assertRaises(ToolError):
            seed(ConnectionSpy(), self.storage, self.fixture)


class SeedTests(unittest.TestCase):
    """固定 PDF 资产与手工夹具定义的回归。"""
    def test_pdf_is_deterministic_and_matches_reviewed_sample(self) -> None:
        """PDF 生成确定，且与已评审样本一致。"""
        first, second = build_pdf(), build_pdf()
        self.assertIsInstance(first, bytes)
        self.assertEqual(first, second)
        self.assertTrue(first.startswith(b"%PDF-1.4\n"))
        self.assertTrue(first.endswith(b"%%EOF\n"))
        # 指纹来自已确认计划的固定 PDF 示例，而非从待测结果生成预期。
        self.assertEqual(len(first), 595)
        self.assertEqual(
            hashlib.sha256(first).hexdigest(),
            "121ecdc06387668ce3bfdbbabefffda9f586824a3ffccb501356b1eb37a0e05b",
        )

    def test_pdf_xref_points_to_every_object(self) -> None:
        """PDF 交叉引用覆盖每个对象。"""
        pdf = build_pdf()
        offset = int(pdf.split(b"startxref\n")[1].splitlines()[0])
        xref_lines = pdf[offset:].splitlines()
        self.assertEqual(xref_lines[:3], [b"xref", b"0 6", b"0000000000 65535 f "])
        self.assertEqual(xref_lines[8:10], [b"trailer", b"<< /Size 6 /Root 1 0 R >>"])
        offsets = []
        for number, row in enumerate(xref_lines[3:8], 1):
            with self.subTest(object_number=number):
                self.assertRegex(row, rb"^[0-9]{10} 00000 n $")
                object_offset = int(row[:10])
                offsets.append(object_offset)
                self.assertLess(object_offset, offset)
                self.assertTrue(
                    pdf[object_offset:].startswith(f"{number} 0 obj\n".encode("ascii"))
                )
        self.assertEqual(len(set(offsets)), 5)
        self.assertEqual(offsets, sorted(offsets))

    def test_pdf_contains_one_fixed_page_and_valid_stream_length(self) -> None:
        """PDF 只有固定一页且流长度合法。"""
        pdf = build_pdf()
        self.assertIn(b"/Type /Pages /Kids [3 0 R] /Count 1", pdf)
        self.assertIn(b"/MediaBox [0 0 200 200]", pdf)
        self.assertIn(b"/BaseFont /Helvetica", pdf)
        stream = re.search(
            rb"<< /Length ([0-9]+) >>\nstream\n(.*?)endstream", pdf, re.S
        )
        self.assertIsNotNone(stream)
        self.assertEqual(int(stream[1]), len(stream[2]))
        self.assertEqual(
            stream[2], b"BT /F1 12 Tf 20 100 Td (Parity sample: 1+1=2) Tj ET\n"
        )

    def test_manual_fixture_definition_is_fixed(self) -> None:
        """手工夹具定义固定不变。"""
        fixture = json.loads((FIXTURE_ROOT / "papers.json").read_bytes())
        self.assertEqual(
            fixture,
            {
                "fixture_set": "papers-v1",
                "created_at": "2026-01-01T00:00:00+00:00",
                "file": {
                    "id": "10000000-0000-0000-0000-000000000001",
                    "storage_key": "parity/fixed.pdf",
                    "filename": "parity-fixed.pdf",
                },
                "papers": [
                    {
                        "id": "20000000-0000-0000-0000-000000000001",
                        "paper_title": "契约样本甲",
                        "with_pdf": True,
                    },
                    {
                        "id": "20000000-0000-0000-0000-000000000002",
                        "paper_title": "契约样本乙",
                        "with_pdf": False,
                    },
                ],
            },
        )


class ReadbackSpy(CursorSpy):
    """读回用的假游标与行集合。"""
    def __init__(self, fixture):
        super().__init__()
        pdf = build_pdf()
        digest = hashlib.sha256(pdf).hexdigest()
        created = datetime.fromisoformat(fixture["created_at"])
        file = fixture["file"]
        self.rows = {
            "files": [
                (
                    uuid.UUID(file["id"]),
                    file["storage_key"],
                    file["filename"],
                    "application/pdf",
                    len(pdf),
                    digest,
                    "standard_pdf",
                    created,
                )
            ],
            "papers": [
                (
                    uuid.UUID(paper["id"]),
                    paper["paper_title"],
                    "local_upload",
                    "math",
                    uuid.UUID(file["id"]) if paper["with_pdf"] else None,
                    digest if paper["with_pdf"] else None,
                    1,
                    created,
                    created,
                    *([None] * 13),
                )
                for paper in fixture["papers"]
            ],
            "model_purpose_controls": [
                (purpose, "legacy", 0, 0, None, None)
                for purpose in sorted(
                    ("question_embedding", "llm_analyzer", "llm_auditor", "mineru_ocr")
                )
            ],
            "alembic_version": [("0027_publication_and_outbox",)],
        }
        self.counts = {"import_jobs": 0, "audit_events": 0, "model_providers": 0}

    def execute(self, sql, params=None):
        """记录读回语句并准备结果。"""
        super().execute(sql, params)
        if sql.strip().startswith("SELECT COUNT(*) FROM"):
            table = sql.strip().split()[-1]
            self.result = (self.counts[table],)
        elif sql.strip().startswith("SELECT") and " FROM " in " ".join(sql.split()):
            table = " ".join(sql.split()).split(" FROM ")[1].split()[0]
            self.result = self.rows[table]

    def fetchall(self):
        """返回预置的全部行。"""
        return self.result


class ReadbackConnection(ConnectionSpy):
    """读回用的假连接。"""
    def __init__(self, fixture):
        self.spy = ReadbackSpy(fixture)
        self.commits = self.rollbacks = 0


class DatabaseReadbackTests(unittest.TestCase):
    """papers 样本 readback 的无数据库回归。"""
    def setUp(self):
        """准备读回假连接与临时存储。"""
        DatabaseSeedTests.setUp(self)
        (self.storage / "parity").mkdir()
        (self.storage / "parity/fixed.pdf").write_bytes(build_pdf())
        self.connection = ReadbackConnection(self.fixture)

    def test_real_rows_versions_and_disk_bytes_form_ticket_compatible_fingerprint(self):
        """真实行、版本与磁盘字节构成票据兼容指纹。"""
        result = readback(self.connection, self.storage, self.fixture)
        self.assertEqual(result["schema_heads"], ["0027_publication_and_outbox"])
        self.assertRegex(result["fixture_sha256"], r"^[0-9a-f]{64}$")
        fingerprints = {
            "contract_revision": "contract-v1",
            "fixture_set": "papers-v1",
            "dependency_profile": "none-v1",
            "case_sha256": "a" * 64,
            "schema_heads": result["schema_heads"],
            "fixture_sha256": result["fixture_sha256"],
        }
        self.assertEqual(validate_fingerprints(fingerprints), fingerprints)
        self.assertEqual(result["readback"]["papers"][0]["paper_title"], "契约样本甲")
        self.assertEqual(result["readback"]["papers"][1]["standard_file_id"], None)
        self.assertEqual(
            result["readback"]["files"][0]["created_at"], "2026-01-01T00:00:00+00:00"
        )
        self.assertEqual(
            result["readback"]["counts"],
            {"import_jobs": 0, "audit_events": 0, "model_providers": 0},
        )
        self.assertEqual(
            result["readback"]["file"]["sha256"],
            "121ecdc06387668ce3bfdbbabefffda9f586824a3ffccb501356b1eb37a0e05b",
        )
        # 自动控制行时间从不 SELECT；等价 UTC 时间不改变指纹，实际控制字段改变会改变指纹。
        row = self.connection.spy.rows["papers"][0]
        instant = datetime(2025, 12, 31, 19, tzinfo=timezone(timedelta(hours=-5)))
        self.connection.spy.rows["papers"][0] = row[:7] + (instant, instant) + row[9:]
        self.assertEqual(
            readback(self.connection, self.storage, self.fixture)["fixture_sha256"],
            result["fixture_sha256"],
        )
        control = self.connection.spy.rows["model_purpose_controls"][0]
        self.connection.spy.rows["model_purpose_controls"][0] = (
            control[:2] + (1,) + control[3:]
        )
        self.assertNotEqual(
            readback(self.connection, self.storage, self.fixture)["fixture_sha256"],
            result["fixture_sha256"],
        )

    def test_mismatched_title_db_hash_disk_hash_or_version_is_rejected(self):
        """标题、库哈希、磁盘哈希或版本不符即拒绝。"""
        cases = [
            ("title", "papers", 0, 1, "changed"),
            ("hash", "files", 0, 5, "0" * 64),
            ("version", "papers", 0, 6, 2),
        ]
        for label, table, index, column, bad in cases:
            with self.subTest(label=label):
                row = self.connection.spy.rows[table][index]
                self.connection.spy.rows[table][index] = (
                    row[:column] + (bad,) + row[column + 1 :]
                )
                with self.assertRaises(ToolError):
                    readback(self.connection, self.storage, self.fixture)
                self.connection.spy.rows[table][index] = row
        path = self.storage / "parity/fixed.pdf"
        path.write_bytes(b"%PDF-1.4\nchanged")
        with self.assertRaises(ToolError):
            readback(self.connection, self.storage, self.fixture)

    def test_rejects_wrong_database_missing_controls_nonempty_tables_and_storage_symlink(
        self,
    ):
        """库不符、缺控制行、表非空或存储为符号链接都拒绝。"""
        self.connection.spy.database = "production"
        with self.assertRaises(ToolError):
            readback(self.connection, self.storage, self.fixture)
        self.connection.spy.database = "questionbank_parity"
        controls = self.connection.spy.rows["model_purpose_controls"]
        self.connection.spy.rows["model_purpose_controls"] = []
        with self.assertRaises(ToolError):
            readback(self.connection, self.storage, self.fixture)
        self.connection.spy.rows["model_purpose_controls"] = controls
        self.connection.spy.counts["model_providers"] = 1
        with self.assertRaises(ToolError):
            readback(self.connection, self.storage, self.fixture)
        self.connection.spy.counts["model_providers"] = 0
        (self.storage / "parity/fixed.pdf").unlink()
        (self.storage / "parity").rmdir()
        outside = Path(self.temp.name) / "outside"
        outside.mkdir()
        (outside / "fixed.pdf").write_bytes(build_pdf())
        (self.storage / "parity").symlink_to(outside, target_is_directory=True)
        with self.assertRaises(ToolError):
            readback(self.connection, self.storage, self.fixture)

    def test_cli_rejects_invalid_args_and_wrong_db_without_importing_driver(self):
        """CLI 参数非法或库不符时拒绝，且不导入数据库驱动。"""
        from contextlib import redirect_stderr, redirect_stdout
        from io import StringIO

        for arguments, env, code in (
            (["other"], {}, "INVALID_ARGUMENTS"),
            (["seed"], {"PGDATABASE": "production"}, "WRONG_DATABASE"),
        ):
            with self.subTest(arguments=arguments):
                stdout, stderr = StringIO(), StringIO()
                with (
                    patch.dict(os.environ, env),
                    redirect_stdout(stdout),
                    redirect_stderr(stderr),
                ):
                    self.assertEqual(main(arguments), 2)
                self.assertEqual(stdout.getvalue(), "")
                self.assertEqual(
                    json.loads(stderr.getvalue()), {"error": {"code": code}}
                )

    def test_cli_success_emits_only_safe_status_and_actual_readback_evidence(self):
        """CLI 成功时只输出安全状态与真实读回证据。"""
        from contextlib import redirect_stderr, redirect_stdout
        from io import StringIO
        from types import SimpleNamespace

        class FakeConnection:
            closed = False

            def close(self):
                self.closed = True

        for command, value in (
            ("seed", {"status": "ok"}),
            ("readback", readback(self.connection, self.storage, self.fixture)),
        ):
            with self.subTest(command=command):
                fake = FakeConnection()
                connect = unittest.mock.Mock(return_value=fake)
                stdout, stderr = StringIO(), StringIO()
                env = {
                    "PGDATABASE": "questionbank_parity",
                    "PGHOST": "db",
                    "PGPORT": "5432",
                    "PGUSER": "postgres",
                    "PGPASSWORD": "NOT_IN_OUTPUT_SECRET",
                }
                with (
                    patch.dict(os.environ, env),
                    patch.dict(
                        "sys.modules", {"psycopg2": SimpleNamespace(connect=connect)}
                    ),
                    patch(
                        "tools.migration_parity.env_seed." + command, return_value=value
                    ),
                    redirect_stdout(stdout),
                    redirect_stderr(stderr),
                ):
                    self.assertEqual(main([command]), 0)
                self.assertTrue(fake.closed)
                self.assertEqual(stderr.getvalue(), "")
                self.assertEqual(json.loads(stdout.getvalue()), value)
                self.assertNotIn("NOT_IN_OUTPUT_SECRET", stdout.getvalue())
                self.assertEqual(
                    connect.call_args.kwargs["dbname"], "questionbank_parity"
                )

    def test_preexisting_sample_is_not_overwritten_and_unsafe_fixture_is_rejected(self):
        """既有样本不被覆盖，不安全夹具被拒绝。"""
        path = self.storage / "parity/fixed.pdf"
        original = path.read_bytes()
        connection = ConnectionSpy()
        with self.assertRaises(FileExistsError):
            seed(connection, self.storage, self.fixture)
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(connection.rollbacks, 1)
        self.fixture["file"]["storage_key"] = "../../daily/file.pdf"
        with self.assertRaises(ToolError):
            seed(ConnectionSpy(), self.storage, self.fixture)
        self.assertEqual(path.read_bytes(), original)


class SeedCursor:
    """只按 SQL 形状应答，不连数据库。"""

    def __init__(self, *, database="questionbank_parity", user="postgres", counts=None):
        self.database, self.user = database, user
        self.counts = counts or {}
        self.calls = []
        self.result = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def execute(self, sql, params=None):
        """记录语句并按脚本返回结果。"""
        self.calls.append((sql, params))
        text = " ".join(sql.split())
        if text == "SELECT current_database(), current_user":
            self.result = (self.database, self.user)
        elif text.startswith("SELECT count(*) FROM"):
            self.result = (self.counts.get(text.split()[-1], 0),)
        else:
            self.result = None

    def fetchone(self):
        """返回脚本中的下一行。"""
        return self.result


class SeedConnection:
    """seed 流程用的假连接。"""
    def __init__(self, cursor):
        self.spy = cursor
        self.commits = self.rollbacks = 0

    def cursor(self):
        """返回 seed 假游标。"""
        return self.spy

    def commit(self):
        """记录提交。"""
        self.commits += 1

    def rollback(self):
        """记录回滚。"""
        self.rollbacks += 1


class FailingCommitConnection(SeedConnection):
    """提交必失败的假连接，用于回滚回归。"""
    def commit(self):
        """抛出异常以触发回滚路径。"""
        self.commits += 1
        raise RuntimeError("deferred constraint")


class QuestionsFixtureSeedTests(unittest.TestCase):
    """S2-01.1：questions-v1 样本在空库按事务入库，失败只撤销自己的行与文件。"""

    def setUp(self):
        """准备 questions 夹具的 seed 测试环境。"""
        self.fixture = json.loads((FIXTURE_ROOT / "questions.json").read_bytes())
        self.temp = tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR"))
        self.addCleanup(self.temp.cleanup)
        self.storage = Path(self.temp.name) / "storage"
        self.storage.mkdir()

    def statements(self, connection):
        """返回记录到的 SQL 语句列表。"""
        return [statement for statement, _ in connection.spy.calls]

    def test_seed_writes_fixed_pdf_and_inserts_in_foreign_key_order(self):
        """写出固定 PDF 并按外键顺序插入。"""
        connection = SeedConnection(SeedCursor())
        self.assertEqual(qseed.seed(connection, self.storage, self.fixture), {"status": "ok"})
        self.assertEqual((connection.commits, connection.rollbacks), (1, 0))
        self.assertEqual((self.storage / "parity/fixed.pdf").read_bytes(), build_pdf())
        statements = self.statements(connection)
        markers = ("INSERT INTO files", "INSERT INTO import_batches", "INSERT INTO papers",
                   "INSERT INTO import_jobs", "UPDATE papers", "INSERT INTO questions",
                   "INSERT INTO paper_questions", "INSERT INTO processing_artifacts",
                   "INSERT INTO question_figure_references", "INSERT INTO audit_events")
        positions = [next(index for index, sql in enumerate(statements) if marker in sql)
                     for marker in markers]
        self.assertEqual(positions, sorted(positions))
        self.assertEqual(sum("INSERT INTO questions" in sql for sql in statements), 2)
        self.assertEqual(sum("INSERT INTO paper_questions" in sql for sql in statements), 3)
        self.assertEqual(sum("INSERT INTO question_figure_references" in sql for sql in statements), 3)
        self.assertEqual(sum("INSERT INTO audit_events" in sql for sql in statements), 2)

    def test_seed_binds_jsonb_nulls_and_empty_containers_explicitly(self):
        """JSONB 的 NULL 与空容器显式绑定。"""
        connection = SeedConnection(SeedCursor())
        qseed.seed(connection, self.storage, self.fixture)
        rows = [params for statement, params in connection.spy.calls
                if "INSERT INTO questions" in statement]
        self.assertIsNone(rows[0][3])
        self.assertEqual(rows[1][3], "[]")
        self.assertEqual(rows[0][12], "{}")
        self.assertIsNone(rows[1][12])
        events = [params for statement, params in connection.spy.calls
                  if "INSERT INTO audit_events" in statement]
        self.assertEqual(events[0][10], '{"paper_count": {"from": 2, "to": 3}}')
        self.assertIsNone(events[1][10])
        self.assertEqual(events[0][20], events[1][20])
        self.assertNotEqual(events[0][0], events[1][0])

    def test_seed_rejects_wrong_identity_and_nonempty_tables_without_writing(self):
        """身份不符或表非空时不写入任何内容。"""
        for table in qseed.EMPTY_TABLES:
            with self.subTest(table=table):
                connection = SeedConnection(SeedCursor(counts={table: 1}))
                with self.assertRaises(ToolError) as error:
                    qseed.seed(connection, self.storage, self.fixture)
                self.assertEqual(error.exception.code, "DATABASE_NOT_EMPTY")
                self.assertEqual((connection.commits, connection.rollbacks), (0, 1))
                self.assertFalse((self.storage / "parity/fixed.pdf").exists())
                self.assertFalse(any("INSERT INTO" in sql for sql in self.statements(connection)))
        for database, user in (("production", "postgres"), ("questionbank_parity", "owner")):
            with self.subTest(database=database, user=user):
                connection = SeedConnection(SeedCursor(database=database, user=user))
                with self.assertRaises(ToolError) as error:
                    qseed.seed(connection, self.storage, self.fixture)
                self.assertEqual(error.exception.code, "WRONG_DATABASE")
                self.assertFalse((self.storage / "parity/fixed.pdf").exists())

    def test_seed_rolls_back_and_removes_only_the_created_file(self):
        """失败时回滚并只删除本次创建的文件。"""
        connection = FailingCommitConnection(SeedCursor())
        with self.assertRaises(RuntimeError):
            qseed.seed(connection, self.storage, self.fixture)
        self.assertEqual((connection.commits, connection.rollbacks), (1, 1))
        self.assertFalse((self.storage / "parity/fixed.pdf").exists())
        existing = self.storage / "parity/fixed.pdf"
        existing.write_bytes(b"previous")
        connection = FailingCommitConnection(SeedCursor())
        with self.assertRaises(FileExistsError):
            qseed.seed(connection, self.storage, self.fixture)
        self.assertEqual(existing.read_bytes(), b"previous")
        self.assertEqual(connection.rollbacks, 1)

    def test_fixture_keeps_the_reviewed_sample_values(self):
        """夹具保留已评审的样本取值。"""
        fixture = self.fixture
        self.assertEqual(fixture["fixture_set"], qseed.PROFILE)
        # checked 返回文件自身的解析结果（调用方可能用 loads_strict 得到 Decimal），因此比较内容而非对象身份。
        self.assertEqual(qseed.checked(fixture), fixture)
        mutations = (
            lambda value: value["papers"][2].__setitem__("exam_year", 2025),
            lambda value: value["figure_references"][2].__setitem__("role", "stem"),
            lambda value: value["questions"][0].__setitem__("version", 2),
            lambda value: value["audit_events"][1].__setitem__("id", value["audit_events"][0]["id"]),
            lambda value: value.__setitem__("extra", 1),
        )
        for mutate in mutations:
            value = copy.deepcopy(fixture)
            mutate(value)
            with self.subTest(mutate=mutate), self.assertRaises(ToolError):
                qseed.checked(value)


class ReadbackCursor(SeedCursor):
    """按 readback 的 SELECT 形状返回样本声明的行。"""

    def __init__(self, expected, **options):
        super().__init__(database=options.get("database", "questionbank_parity"),
                         user=options.get("user", "postgres"))
        self.expected = expected
        self.counts = {name: len(expected[name]) for name in qseed.EMPTY_TABLES}
        self.counts.update({name: 0 for name in qseed.SIDE_EFFECT_TABLES})
        self.heads = options.get("heads", ("0036_question_figure_role",))
        self.stem_tsv_nulls = options.get("stem_tsv_nulls", 0)
        self.rows = []

    def execute(self, sql, params=None):
        """记录读回语句并准备行。"""
        self.calls.append((sql, params))
        text = " ".join(sql.split())
        self.result, self.rows = None, []
        if text == "SELECT current_database(), current_user":
            self.result = (self.database, self.user)
        elif text.startswith("SELECT version_num FROM alembic_version"):
            self.rows = [(head,) for head in self.heads]
        elif text.startswith("SELECT count(*) FROM questions WHERE stem_tsv IS NULL"):
            self.result = (self.stem_tsv_nulls,)
        elif text.startswith("SELECT count(*) FROM"):
            self.result = (self.counts[text.split()[-1]],)
        elif text.startswith("SELECT") and " FROM " in text:
            self.rows = self._rows(text.split(" FROM ")[1].split()[0])

    def _rows(self, table):
        _sql, keys, times = qseed._SELECTS[table]
        return [tuple(datetime.fromisoformat(row[key]) if key in times and row[key] is not None
                      else row[key] for key in keys) for row in self.expected[table]]

    def fetchall(self):
        """返回预置行。"""
        return self.rows


class QuestionsReadbackTests(unittest.TestCase):
    """S2-01.1：readback 与样本声明逐行比较，原文/版本/角色/行数漂移一律拒绝。"""

    def setUp(self):
        """准备 questions 读回环境。"""
        self.fixture = json.loads((FIXTURE_ROOT / "questions.json").read_bytes())
        # 模拟数据库当前内容：初始等于样本声明的行，漂移由下面的用例注入。
        self.expected = qseed._expected(self.fixture)
        self.temp = tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR"))
        self.addCleanup(self.temp.cleanup)
        self.storage = Path(self.temp.name) / "storage"
        (self.storage / "parity").mkdir(parents=True)
        (self.storage / "parity/fixed.pdf").write_bytes(build_pdf())
        self.connection = SeedConnection(ReadbackCursor(self.expected))

    def readback(self):
        """调用被测的读回函数。"""
        return qseed.readback(self.connection, self.storage, self.fixture)

    def test_readback_returns_declared_rows_versions_and_generated_column(self):
        """读回返回声明的行、版本与生成列。"""
        result = self.readback()
        self.assertEqual(result["schema_heads"], ["0036_question_figure_role"])
        self.assertRegex(result["fixture_sha256"], r"^[0-9a-f]{64}$")
        tables = result["readback"]["tables"]
        self.assertEqual(tables["questions"][0]["stem_text"], "3. 已知 a、b 为实数，求 a+b 的值。")
        self.assertEqual([row["question_number"] for row in tables["questions"]], [1, 2])
        self.assertEqual([row["version"] for row in tables["questions"]], [1, 1])
        self.assertEqual(tables["questions"][1]["options_json"], [])
        self.assertEqual(tables["questions"][0]["knowledge_points"], {})
        self.assertEqual(tables["questions"][1]["figures"], [])
        self.assertEqual([row["role"] for row in tables["question_figure_references"]],
                         ["stem", "solution", None])
        self.assertEqual(len(tables["paper_questions"]), 3)
        self.assertEqual(len({row["question_id"] for row in tables["paper_questions"]}), 1)
        self.assertEqual(len({row["created_at"] for row in tables["audit_events"]}), 1)
        self.assertEqual(len({row["id"] for row in tables["audit_events"]}), 2)
        self.assertEqual(result["readback"]["counts"]["question_figure_references"], 3)
        self.assertEqual(result["readback"]["counts"]["question_embeddings"], 0)
        self.assertEqual(result["readback"]["counts"]["question_candidates"], 0)
        self.assertEqual(result["readback"]["generated_stem_tsv"], 0)
        self.assertEqual(result["readback"]["file"]["sha256"],
                         hashlib.sha256(build_pdf()).hexdigest())

    def test_mismatched_raw_text_version_role_or_count_is_rejected(self):
        """原文、版本、角色或计数不符即拒绝。"""
        mutations = (
            ("raw-text", lambda value: value["questions"][0].__setitem__(
                "stem_text", "已知 a、b 为实数，求 a+b 的值。")),
            ("version", lambda value: value["questions"][0].__setitem__("version", 2)),
            ("role", lambda value: value["question_figure_references"][2].__setitem__("role", "stem")),
            ("row-count", lambda value: value["paper_questions"].pop()),
            ("audit-time", lambda value: value["audit_events"][1].__setitem__(
                "created_at", "2026-03-05T12:00:01+00:00")),
        )
        for label, mutate in mutations:
            with self.subTest(label=label):
                original = copy.deepcopy(self.expected)
                mutate(self.expected)
                with self.assertRaises(ToolError) as error:
                    self.readback()
                self.assertEqual(error.exception.code, "SAMPLE_MISMATCH")
                self.expected.clear()
                self.expected.update(original)

    def test_rejects_wrong_identity_side_effects_and_unreadable_file(self):
        """身份不符、有副作用或文件不可读都拒绝。"""
        self.connection.spy.database = "production"
        with self.assertRaises(ToolError) as error:
            self.readback()
        self.assertEqual(error.exception.code, "WRONG_DATABASE")
        self.connection.spy.database = "questionbank_parity"
        self.connection.spy.counts["question_embeddings"] = 1
        with self.assertRaises(ToolError) as error:
            self.readback()
        self.assertEqual(error.exception.code, "SAMPLE_MISMATCH")
        self.connection.spy.counts["question_embeddings"] = 0
        self.connection.spy.stem_tsv_nulls = 1
        with self.assertRaises(ToolError) as error:
            self.readback()
        self.assertEqual(error.exception.code, "SAMPLE_MISMATCH")
        self.connection.spy.stem_tsv_nulls = 0
        self.connection.spy.heads = ()
        with self.assertRaises(ToolError) as error:
            self.readback()
        self.assertEqual(error.exception.code, "INVALID_SCHEMA_HEADS")
        self.connection.spy.heads = ("0036_question_figure_role",)
        (self.storage / "parity/fixed.pdf").write_bytes(b"%PDF-1.4\nchanged")
        with self.assertRaises(ToolError) as error:
            self.readback()
        self.assertEqual(error.exception.code, "SAMPLE_MISMATCH")
