"""S2-02.1：审核读取夹具、scope 注册与 seed 前态的无资源回归。"""

import json
import re
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock, patch

from tools.migration_parity import (env_seed, environment, java_environment, java_seed,
                                    review_seed, security, test_build_identity, test_env_policy)
from tools.migration_parity.format import load_suite, loads_strict
from tools.migration_parity.model import ToolError
from tools.migration_parity.tests.test_seed import SeedConnection, SeedCursor

BACKEND_ROOT = Path(__file__).resolve().parents[3] / "backend"
REQUESTS = Path(__file__).resolve().parents[1] / "requests"
FIXTURE_ROOT = Path(__file__).resolve().parents[1] / "fixtures"
SUITES = {
    "stage2-review-read-v1": "stage2-review-read.json",
    "stage2-review-quarantine-v1": "stage2-review-quarantine.json",
    "stage2-review-unbound-v1": "stage2-review-unbound.json",
    "stage2-review-write-v1": "stage2-review-write.json",
}


class ReviewFixtureTests(unittest.TestCase):
    """三份夹具集只按绑定前态区分，结构都通过版本化校验。"""

    def test_all_profiles_pass_checked_validation(self):
        """三份夹具都能通过 checked，且默认集是 trusted 那份。"""
        self.assertEqual(review_seed.PROFILE, "stage2-review-read-v1")
        for profile in review_seed.PROFILES:
            with self.subTest(profile=profile):
                value = review_seed.fixture(profile)
                self.assertEqual(review_seed.checked(value), value)
                self.assertEqual(value["fixture_set"], profile)

    def test_strict_decimal_parsed_fixture_passes_checked_validation(self):
        """parity 路径用 loads_strict 解析同一文件（Decimal），checked 必须同样接受。"""
        trusted = "stage2-review-read-v1"
        strict = loads_strict((FIXTURE_ROOT / SUITES[trusted]).read_bytes())
        # 前提：严格解析把 0.93 解析为 Decimal，与 fixture() 的 float 不相等，正是原缺陷。
        self.assertNotEqual(strict, review_seed.fixture(trusted))
        for profile in review_seed.PROFILES:
            with self.subTest(profile=profile):
                value = loads_strict((FIXTURE_ROOT / SUITES[profile]).read_bytes())
                self.assertEqual(review_seed.checked(value), review_seed.fixture(profile))

    def test_readback_evidence_survives_the_secret_projection(self):
        """readback 落盘要过 write_control 的泄露扫描：证据行里不得出现敏感键名。"""
        value = review_seed.fixture()
        expected = review_seed._expected(value)
        projected, issues = security.safe_projection(expected, set())
        self.assertEqual(issues, [])
        self.assertEqual(projected, expected)

    def test_unknown_profile_and_tampered_value_are_refused(self):
        """未登记 profile 与偏离版本化文件的样本都被拒绝。"""
        with self.assertRaises(ToolError):
            review_seed.fixture("stage2-review-v1")
        for profile in review_seed.PROFILES:
            with self.subTest(profile=profile):
                value = json.loads(json.dumps(review_seed.fixture(profile)))
                value["questions"][0]["stem_text"] = "被篡改的题干"
                with self.assertRaises(ToolError) as error:
                    review_seed.checked(value)
                self.assertEqual(error.exception.code, "INVALID_FIXTURE")

    def test_binding_state_is_the_only_structural_difference(self):
        """trusted/quarantined 只差命名空间状态，unbound 没有任何绑定行。"""
        trusted = review_seed.fixture("stage2-review-read-v1")
        quarantine = review_seed.fixture("stage2-review-quarantine-v1")
        unbound = review_seed.fixture("stage2-review-unbound-v1")
        self.assertEqual(trusted["binding"]["state"], "trusted")
        self.assertEqual(quarantine["binding"]["state"], "quarantined")
        self.assertIsNone(unbound["binding"])
        for value in (trusted, quarantine):
            self.assertEqual(value["binding"]["binding"]["embedding_namespace_state"],
                             value["binding"]["state"])
        self.assertEqual([q["id"] for q in quarantine["questions"]],
                         [q["id"] for q in unbound["questions"]])
        self.assertEqual([q["id"] for q in trusted["questions"]][:5],
                         [q["id"] for q in quarantine["questions"]])

    def test_trusted_fixture_fixes_the_visibility_matrix(self):
        """trusted 夹具固定候选、任务与试卷的可见性矩阵。"""
        value = review_seed.fixture("stage2-review-read-v1")
        self.assertEqual(len(value["questions"]), 6)
        self.assertEqual(len(value["papers"]), 6)
        self.assertEqual(len(value["jobs"]), 7)
        self.assertEqual(len(value["candidates"]), 10)
        self.assertEqual(len(value["relations"]), 2)
        jobs = {job["id"]: job for job in value["jobs"]}
        batches = {batch["id"]: batch for batch in value["batches"]}
        statuses = {candidate["status"] for candidate in value["candidates"]}
        self.assertLessEqual({"review_required", "approved", "superseded", "duplicate"}, statuses)
        # 至少一条 legacy 任务、一条初始导入、一条重处理、一条取消。
        # 至少一条 legacy 任务、一条初始导入、一条重处理、一条取消。
        self.assertEqual({job["job_type"] for job in value["jobs"]}, {"initial_import", "reparse"})
        self.assertEqual({job["status"] for job in value["jobs"]}, {"succeeded", "cancelled"})
        self.assertEqual(sum(job["status"] == "cancelled" for job in jobs.values()), 1)
        # 可见性必须可区分：legacy 候选由他人创建仍共享，重复候选所在任务在审核队列不可见。
        legacy = [c for c in value["candidates"] if jobs[c["import_job_id"]]["stage_inputs"] == {}]
        self.assertTrue(legacy)
        for candidate in legacy:
            job = jobs[candidate["import_job_id"]]
            self.assertNotEqual(batches[job["batch_id"]]["created_by"], value["user_id"])
        duplicates = [c for c in value["candidates"]
                      if c["duplicate_of_question_id"] == value["questions"][0]["id"]]
        self.assertTrue(duplicates)
        for candidate in duplicates:
            self.assertNotEqual(jobs[candidate["import_job_id"]]["job_type"], "initial_import")

    def test_vectors_are_single_basis_coordinates(self):
        """向量按坐标稀疏表示，展开后恰好 1024 维且与声明一致。"""
        for profile in review_seed.PROFILES:
            value = review_seed.fixture(profile)
            versions = {embedding["embedding_version"] for embedding in value["embeddings"]}
            self.assertEqual(len(versions), 2)
            for embedding in value["embeddings"]:
                with self.subTest(profile=profile, embedding=embedding["id"]):
                    literal = review_seed.vector_literal(embedding["coordinates"])
                    self.assertTrue(literal.startswith("[") and literal.endswith("]"))
                    self.assertEqual(len(literal[1:-1].split(",")), review_seed.EMBEDDING_DIMENSION)
                    self.assertEqual(sum(item != "0.0" for item in literal[1:-1].split(",")), 1)

    def test_fixture_files_are_curated_build_inputs(self):
        """三份夹具文件都真实存在并进入精选构建上下文。"""
        for profile, name in sorted(SUITES.items()):
            with self.subTest(profile=profile):
                self.assertTrue((FIXTURE_ROOT / name).is_file())
                self.assertIn("tools/migration_parity/fixtures/" + name, test_build_identity.FIXED)
                self.assertTrue(test_build_identity.selected(
                    "tools/migration_parity/fixtures/" + name))


class ReviewScopeWiringTests(unittest.TestCase):
    """scope、suite、fixture_set 与三处 profile 白名单必须逐一对齐。"""

    def setUp(self):
        """加载 scopes 与三份 suite。"""
        self.scopes = json.loads((REQUESTS / "scopes.json").read_bytes())
        self.suites = {name: load_suite((REQUESTS / name).read_bytes())
                       for name in SUITES.values()}

    def test_scopes_are_registered_with_exact_cases_and_capabilities(self):
        """每个 scope 的 case、能力、目标与 fixture 都逐字节绑定到 suite。"""
        for scope_id, name in sorted(SUITES.items()):
            with self.subTest(scope=scope_id):
                scope = self.scopes[scope_id]
                suite = self.suites[name]
                self.assertEqual(scope["scope_id"], scope_id)
                self.assertEqual(scope["suite"], name)
                self.assertEqual(scope["targets"], ["python"])
                self.assertIs(scope["claims_full_dual"], False)
                self.assertEqual(suite["fixture_set"], scope_id)
                self.assertEqual(scope["case_ids"], [c["case_id"] for c in suite["cases"]])
                self.assertEqual(scope["required_capabilities"],
                                 sorted({cap for c in suite["cases"]
                                         for cap in c["capability_ids"]}))

    def test_profiles_are_wired_into_every_dispatch_table(self):
        """env_seed、environment、java_seed、java_environment 都登记了三个 profile。"""
        for profile in review_seed.PROFILES:
            with self.subTest(profile=profile):
                self.assertEqual(env_seed.FIXTURE_FILES[profile], SUITES[profile])
                self.assertIn(profile, env_seed.REVIEW_PROFILES)
                self.assertIn(profile, environment.SEED_PROFILES)
                self.assertEqual(environment.REGISTERED_SUITES[profile], (SUITES[profile],))
                self.assertEqual(java_seed.FIXTURES[profile], SUITES[profile])
                self.assertIn(profile, java_seed.PROFILES)
                self.assertIn(profile, java_environment.READBACK_PROFILES)
                self.assertEqual(test_env_policy.PROFILE_OF_FIXTURE[profile], "backend-tests")

    def test_review_java_cases_match_the_read_suite(self):
        """java_environment 的 case 白名单与 read suite 完全一致。"""
        suite = self.suites[SUITES["stage2-review-read-v1"]]
        self.assertEqual(java_environment.REVIEW_CASES,
                         {case["case_id"] for case in suite["cases"]})
        self.assertEqual(java_environment.REVIEW_QUARANTINE_CASES,
                         {case["case_id"] for case in self.suites[SUITES["stage2-review-quarantine-v1"]]["cases"]})
        self.assertEqual(java_environment.REVIEW_UNBOUND_CASES,
                         {case["case_id"] for case in self.suites[SUITES["stage2-review-unbound-v1"]]["cases"]})

    def test_review_fixtures_are_reachable_from_exactly_their_it_classes(self):
        """S2-02.2：三份审核夹具各由自己的 IT 类触达，SEEDS/FIXTURE_MODULES 与之一一对应。"""
        from tools.migration_parity import test_docker_environment as adapter
        from tools.migration_parity.test_env_policy import REVIEW_IT, REVIEW_QUARANTINE_IT, REVIEW_UNBOUND_IT
        self.assertEqual({test_env_policy.FIXTURES[name] for name in REVIEW_IT},
                         {"stage2-review-read-v1"})
        self.assertEqual({test_env_policy.FIXTURES[name] for name in REVIEW_QUARANTINE_IT},
                         {"stage2-review-quarantine-v1"})
        self.assertEqual({test_env_policy.FIXTURES[name] for name in REVIEW_UNBOUND_IT},
                         {"stage2-review-unbound-v1"})
        for profile in review_seed.PROFILES:
            with self.subTest(profile=profile):
                self.assertIn(profile, adapter.SEEDS)
                self.assertEqual(adapter.FIXTURE_MODULES[profile], "review_seed")


class FixtureProbeTests(unittest.TestCase):
    """三份夹具共用 review_seed：探针必须按所选 profile 读回，否则会把默认集误判为已就位。"""

    def test_probe_code_pins_the_selected_profile(self):
        """每个审核夹具的探针脚本都显式传入自己的 profile。"""
        from tools.migration_parity import test_docker_environment as adapter
        docker = Mock()
        state = {"bindings": {"java": {"id": "a" * 64}}}
        credentials = {"java": {"password": "b" * 48}}
        for profile in review_seed.PROFILES:
            with self.subTest(profile=profile):
                docker.call.return_value = json.dumps({"fixture_set": profile, "match": True})
                self.assertTrue(adapter._probe_fixture(docker, state, credentials, profile))
                code = docker.call.call_args.args[0][-1]
                self.assertIn("module.fixture(%r)" % profile, code)
                self.assertNotIn("module.fixture()", code)

    def test_each_review_fixture_has_its_own_seed_profile(self):
        """seeder 闭包按 profile 取夹具，不共享默认集。"""
        from tools.migration_parity import test_docker_environment as adapter
        docker = Mock()
        state = {"bindings": {"java": {"id": "a" * 64}}}
        credentials = {"java": {"password": "b" * 48}}
        for profile in review_seed.PROFILES:
            with self.subTest(profile=profile):
                docker.call.return_value = json.dumps({"status": "ok"})
                adapter.SEEDS[profile](docker, state, credentials)
                code = docker.call.call_args.args[0][-1]
                self.assertIn("review_seed.fixture(%r)" % profile, code)


class ReviewSeedTests(unittest.TestCase):
    """seed 只按外键顺序写入，失败不留半套行。"""

    def setUp(self):
        """准备 trusted 夹具与临时 storage。"""
        self.value = review_seed.fixture()
        self.temp = tempfile.TemporaryDirectory(dir=__import__("os").environ.get("TMPDIR"))
        self.addCleanup(self.temp.cleanup)
        self.storage = Path(self.temp.name) / "storage"
        self.storage.mkdir()

    def statements(self, connection):
        """返回记录到的 SQL 语句列表。"""
        return [statement for statement, _ in connection.spy.calls]

    def test_seed_writes_binding_then_graph_in_foreign_key_order(self):
        """绑定与业务行按外键顺序插入并只提交一次。"""
        connection = SeedConnection(SeedCursor())
        self.assertEqual(review_seed.seed(connection, self.storage, self.value),
                         {"status": "ok"})
        self.assertEqual((connection.commits, connection.rollbacks), (1, 0))
        statements = self.statements(connection)
        markers = ("INSERT INTO model_providers", "INSERT INTO model_provider_revisions",
                   "INSERT INTO model_bindings", "INSERT INTO import_batches", "INSERT INTO papers",
                   "INSERT INTO import_jobs", "UPDATE papers", "INSERT INTO questions",
                   "INSERT INTO question_candidates", "INSERT INTO paper_questions",
                   "INSERT INTO question_embeddings")
        positions = [next(index for index, sql in enumerate(statements) if marker in sql)
                     for marker in markers]
        self.assertEqual(positions, sorted(positions))
        self.assertEqual(sum("INSERT INTO question_candidates" in sql for sql in statements), 10)
        self.assertEqual(sum("INSERT INTO question_embeddings" in sql for sql in statements), 4)
        self.assertEqual(sum("INSERT INTO papers" in sql for sql in statements), 6)

    def test_seed_rejects_nonempty_tables_and_wrong_identity(self):
        """表非空或身份不符时不写入任何行并回滚。"""
        for table in review_seed.EMPTY_TABLES:
            with self.subTest(table=table):
                connection = SeedConnection(SeedCursor(counts={table: 1}))
                with self.assertRaises(ToolError) as error:
                    review_seed.seed(connection, self.storage, self.value)
                self.assertEqual(error.exception.code, "DATABASE_NOT_EMPTY")
                self.assertEqual((connection.commits, connection.rollbacks), (0, 1))
                self.assertFalse(any("INSERT INTO" in sql for sql in self.statements(connection)))
        for database, user in (("production", "postgres"), ("questionbank_java_test", "owner")):
            with self.subTest(database=database, user=user):
                connection = SeedConnection(SeedCursor(database=database, user=user))
                with self.assertRaises(ToolError) as error:
                    review_seed.seed(connection, self.storage, self.value)
                self.assertEqual(error.exception.code, "WRONG_DATABASE")
                self.assertEqual((connection.commits, connection.rollbacks), (0, 1))

    def test_unbound_fixture_writes_no_binding_rows(self):
        """unbound 夹具不写任何 model_* 行。"""
        connection = SeedConnection(SeedCursor())
        review_seed.seed(connection, self.storage, review_seed.fixture("stage2-review-unbound-v1"))
        statements = self.statements(connection)
        self.assertFalse(any("INSERT INTO model_" in sql for sql in statements))
        self.assertEqual(sum("INSERT INTO questions" in sql for sql in statements), 5)
        self.assertFalse(any("INSERT INTO question_candidates" in sql for sql in statements))

    def test_env_seed_dispatches_review_fixtures_to_review_seed(self):
        """env_seed 的 seed 入口按 fixture_set 派发到 review_seed。"""
        connection = SeedConnection(SeedCursor())
        self.assertEqual(env_seed.seed(connection, self.storage, self.value), {"status": "ok"})
        self.assertEqual((connection.commits, connection.rollbacks), (1, 0))
        self.assertTrue(any("INSERT INTO model_bindings" in sql
                            for sql in self.statements(connection)))

    def test_reset_controls_sql_is_idempotent_upsert(self):
        """重置后补种用途控制的语句是幂等 upsert，覆盖四个已知用途。"""
        sql = review_seed.RESET_CONTROLS_SQL
        self.assertIn("INSERT INTO model_purpose_controls", sql)
        self.assertIn("ON CONFLICT (purpose) DO NOTHING", sql)
        for purpose in ("question_embedding", "llm_analyzer", "llm_auditor", "mineru_ocr"):
            self.assertIn(purpose, sql)


class EnumValueTests(unittest.TestCase):
    """夹具用到的枚举取值必须落在真实数据库枚举内，防止离线测试看不见的 seed 失败。"""

    ENUMS = {
        "import_job_type_enum": "JOB_TYPES",
        "import_job_status_enum": "JOB_STATUSES",
        "question_candidate_status_enum": "CANDIDATE_STATUSES",
        "question_type_enum": "QUESTION_TYPES",
        "question_quality_status_enum": "QUALITY_STATUSES",
    }

    def database_enum_values(self, enum_name):
        """从 Alembic 迁移解析该枚举取值（不导入后端模块，保持标准库测试）。"""
        values = set()
        found = False
        for path in sorted(BACKEND_ROOT.joinpath("alembic/versions").glob("*.py")):
            text = path.read_text(encoding="utf-8")
            # 迁移里大量使用相邻字符串字面量拼接，先合并再匹配。
            joined = re.sub(r'"\s*\n\s*"', "", text)
            for match in re.finditer(r"= postgresql\.ENUM\((.*?)\n\s*\)", joined, re.S):
                block = match.group(1)
                if f'name="{enum_name}"' not in block:
                    continue
                found = True
                values.update(re.findall(r'"([a-z_]+)"', block.split("name=")[0]))
            added = re.findall(
                rf"ALTER TYPE {enum_name}\s+ADD VALUE IF NOT EXISTS '([a-z_]+)'", joined)
            if added:
                found = True
                values.update(added)
        self.assertTrue(found, f"{enum_name} 未在迁移中定义")
        return values

    def test_module_enum_constants_match_the_migrations(self):
        """模块内的枚举常量必须与迁移定义逐值一致。"""
        for enum_name, attribute in sorted(self.ENUMS.items()):
            with self.subTest(enum=enum_name):
                self.assertEqual(set(getattr(review_seed, attribute)),
                                 self.database_enum_values(enum_name))

    def test_fixture_enum_values_are_inside_the_database_enums(self):
        """三份夹具用到的每个枚举取值都在真实数据库枚举内。"""
        for profile in review_seed.PROFILES:
            value = review_seed.fixture(profile)
            with self.subTest(profile=profile):
                self.assertLessEqual({job["job_type"] for job in value["jobs"]},
                                     self.database_enum_values("import_job_type_enum"))
                self.assertLessEqual({job["status"] for job in value["jobs"]},
                                     self.database_enum_values("import_job_status_enum"))
                self.assertLessEqual({item["status"] for item in value["candidates"]},
                                     self.database_enum_values("question_candidate_status_enum"))
                self.assertLessEqual({item["question_type"] for item in value["questions"]},
                                     self.database_enum_values("question_type_enum"))
                self.assertLessEqual({item["quality_status"] for item in value["questions"]},
                                     self.database_enum_values("question_quality_status_enum"))


class ReviewReadbackCursor:
    """只按 SQL 形状应答的假游标，用来覆盖 readback 的成功与失败路径。"""

    def __init__(self, value, *, files_rows=0, vector_distance=0.0, heads=None,
                 binding_rows=None):
        self.value = value
        self.expected = review_seed._expected(value)
        self.files_rows = files_rows
        self.vector_distance = vector_distance
        self.heads = ["0036_question_figure_role"] if heads is None else heads
        self.binding_rows = binding_rows
        self.calls = []
        self.rows = []
        self.row = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def rows_for(self, name):
        """把声明的期望行还原成 SELECT 列元组（时间列还原为 datetime）。"""
        _sql, keys, times = review_seed._SELECTS[name]
        rows = []
        for item in self.expected[name]:
            row = []
            for key in keys:
                value = item[key]
                if key in times and isinstance(value, str):
                    value = datetime.fromisoformat(value)
                row.append(value)
            rows.append(tuple(row))
        return rows

    def execute(self, sql, params=None):
        """按语句形状设置结果集。"""
        text = " ".join(sql.split())
        self.calls.append(text)
        self.rows, self.row = [], None
        if text == "SELECT current_database(), current_user":
            self.rows = [("questionbank_parity", "postgres")]
        elif text.startswith("SELECT version_num FROM alembic_version"):
            self.rows = [(head,) for head in self.heads]
        elif text.startswith("SELECT count(*) FROM questions WHERE stem_tsv"):
            self.row = (0,)
        elif text.startswith("SELECT count(*) FROM model_bindings WHERE purpose"):
            self.row = (0 if self.value["binding"] is None else 1,)
        elif text.startswith("SELECT embedding_namespace_state, embedding_version"):
            if self.binding_rows is not None:
                self.rows = list(self.binding_rows)
            elif self.value["binding"] is None:
                self.rows = []
            else:
                row = self.value["binding"]
                self.rows = [(row["state"], row["binding"]["embedding_version"])]
        elif text.startswith("SELECT count(*) FROM"):
            table = text.split()[-1]
            if table == "files":
                self.row = (self.files_rows,)
            elif table in self.expected:
                self.row = (len(self.expected[table]),)
            else:
                self.row = (0,)
        elif text.startswith("SELECT vector_dims(embedding)"):
            self.row = (review_seed.EMBEDDING_DIMENSION, self.vector_distance)
        else:
            for name in review_seed._SELECTS:
                if f" FROM {name} " in text:
                    self.rows = self.rows_for(name)
                    break
            else:
                raise AssertionError("未预料的语句: " + text)

    def fetchall(self):
        """返回当前结果集。"""
        return list(self.rows)

    def fetchone(self):
        """返回当前单行结果；未显式设置时退回结果集首行。"""
        if self.row is not None:
            return self.row
        return self.rows[0] if self.rows else None


class ReviewReadbackConnection:
    """假连接：readback 通过 connection.cursor() 取得上面那个假游标。"""

    def __init__(self, cursor):
        self.cursor_instance = cursor

    def cursor(self):
        """返回绑定的假游标（本身是上下文管理器）。"""
        return self.cursor_instance


class ReviewReadbackTests(unittest.TestCase):
    """readback 必须能真的跑完，并对坐标变化与多余行 fail-closed。"""

    def setUp(self):
        """准备 trusted 夹具。"""
        self.value = review_seed.fixture()

    def run_readback(self, cursor):
        """用假连接与假游标执行 readback。"""
        return review_seed.readback(ReviewReadbackConnection(cursor), None, self.value)

    def test_readback_succeeds_for_every_profile(self):
        """成功路径：三份夹具都能跑完，且覆盖向量与绑定前态。"""
        for profile in review_seed.PROFILES:
            with self.subTest(profile=profile):
                value = review_seed.fixture(profile)
                result = review_seed.readback(
                    ReviewReadbackConnection(ReviewReadbackCursor(value)), None, value)
                self.assertEqual(result["schema_heads"], ["0036_question_figure_role"])
                self.assertEqual(len(result["fixture_sha256"]), 64)
                self.assertEqual(len(result["readback"]["vectors"]), len(value["embeddings"]))
                self.assertEqual(result["readback"]["binding"]["active_count"],
                                 0 if value["binding"] is None else 1)

    def test_readback_rejects_a_scaled_vector(self):
        """向量只被放大（方向不变）时也必须拒绝，余弦距离无法发现这种改动。"""
        cursor = ReviewReadbackCursor(self.value, vector_distance=1.0)
        with self.assertRaises(ToolError) as error:
            self.run_readback(cursor)
        self.assertEqual(error.exception.code, "SAMPLE_MISMATCH")

    def test_readback_rejects_unexpected_file_rows(self):
        """未投影的 files 表出现行时必须拒绝。"""
        cursor = ReviewReadbackCursor(self.value, files_rows=1)
        with self.assertRaises(ToolError) as error:
            self.run_readback(cursor)
        self.assertEqual(error.exception.code, "SAMPLE_MISMATCH")

    def test_readback_rejects_empty_or_duplicated_schema_heads(self):
        """库头为空或重复时拒绝。

        多分支但互不相同的库头由证据层（`evidence.validate_fingerprints` 绑定
        `schema_heads`）与已批准基线比对把关，Java 路径另由 `java_seed.readback`
        强制恰好一个；共享的 readback 不重复实现该判断。
        """
        for heads in ([], ["0036_question_figure_role"] * 2):
            with self.subTest(heads=heads):
                with self.assertRaises(ToolError):
                    self.run_readback(ReviewReadbackCursor(self.value, heads=heads))
    def test_readback_rejects_a_wrong_binding_state(self):
        """绑定前态与样本不符时拒绝。"""
        cursor = ReviewReadbackCursor(
            self.value, binding_rows=[("quarantined",
                                      self.value["binding"]["binding"]["embedding_version"])])
        with self.assertRaises(ToolError) as error:
            self.run_readback(cursor)
        self.assertEqual(error.exception.code, "SAMPLE_MISMATCH")

    def test_every_empty_table_is_projected_or_declared_unprojected(self):
        """EMPTY_TABLES 的每一项都必须有行投影或被显式声明为不投影。"""
        for name in review_seed.EMPTY_TABLES:
            with self.subTest(table=name):
                self.assertTrue(name in review_seed._SELECTS
                                or name in review_seed.UNPROJECTED_TABLES)


class JavaSeedReviewProfileTests(unittest.TestCase):
    """java_seed 的三个新 profile 必须真的建立连接后读回。"""

    def test_review_profiles_readback_over_a_fresh_connection(self):
        """每个新 profile 都通过 connect() 拿到连接再读回，并投影单数库头。"""
        for profile in review_seed.PROFILES:
            with self.subTest(profile=profile):
                connection = Mock()
                context = Mock()
                context.__enter__ = Mock(return_value=connection)
                context.__exit__ = Mock(return_value=False)
                with patch.object(java_seed, "connect", return_value=context) as connect, \
                     patch.object(java_seed, "physical",
                                  return_value={"jar_sha256": "a" * 64}), \
                     patch.object(java_seed.review_seed, "readback",
                                  return_value={"schema_heads": ["0036_question_figure_role"]}) as readback:
                    result = java_seed.readback(profile)
                connect.assert_called_once_with()
                self.assertIs(readback.call_args.args[0], connection)
                self.assertEqual(readback.call_args.args[2]["fixture_set"], profile)
                self.assertEqual(result["schema_head"], "0036_question_figure_role")
                self.assertNotIn("schema_heads", result)


if __name__ == "__main__":
    unittest.main()
