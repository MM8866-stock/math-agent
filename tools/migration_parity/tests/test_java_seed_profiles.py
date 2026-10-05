"""S2-01.5 java parity 环境的 questions-v1 接线：无 Docker、无数据库。

这里锁定三件事：`java_seed` 的 profile 白名单只多出 questions-v1、owner 侧的只读角色
加固与 runner 的 IT 路径共用同一份夹具字节、以及 questions-v1 的 java 读回与宿主票据
读回（`env_seed.readback`）给出同一枚规范化指纹与同一个单数库头。
"""
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from tools.migration_parity import environment, env_seed, java_environment, java_seed
from tools.migration_parity import questions_seed as qseed
from tools.migration_parity.fixtures.build_pdf import build_pdf
from tools.migration_parity.java_environment import _observed_head
from tools.migration_parity.model import ToolError
from tools.migration_parity.test_build_identity import selected as build_selected
from tools.migration_parity.tests.test_seed import ReadbackCursor, SeedConnection

FIXTURE_DIR = Path(__file__).resolve().parents[1] / 'fixtures'
HEAD = '0036_question_figure_role'
READ_SECRET = 'read-secret'
APP_SECRET = 'app-secret'
OWNER_SECRET = 'owner-secret'


class Statement:
    """provision 用到的 psycopg2.sql 组合子：只保文本，不做真实转义。"""

    def __init__(self, text):
        self.text = text

    def format(self, *values):
        """按占位符拼接子语句的文本。"""
        return Statement(self.text.format(*[value.text for value in values]))


class SQL:
    """`from psycopg2 import sql` 的最小替身。"""

    SQL = staticmethod(Statement)
    Literal = staticmethod(lambda value: Statement(repr(value)))
    Identifier = staticmethod(lambda value: Statement(str(value)))


def _text(statement):
    raw = statement.text if isinstance(statement, Statement) else str(statement)
    return ' '.join(raw.split())


class OwnerCursor:
    """只按 provision 的 SQL 形状应答的 owner 假游标。"""

    def __init__(self, databases=('questionbank_parity', 'template1')):
        self.databases = list(databases)
        self.calls = []
        self.result = None
        self.rows = []

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def execute(self, statement, params=None):
        """记录语句并按脚本准备结果。"""
        self.calls.append((_text(statement), params))
        if _text(statement) == 'SELECT current_database(),current_user':
            self.result = ('questionbank_parity', 'postgres')
        elif _text(statement) == 'SELECT datname FROM pg_database':
            self.rows = [(name,) for name in self.databases]
        else:
            self.result = None

    def fetchone(self):
        """返回当前结果行。"""
        return self.result

    def fetchall(self):
        """返回当前结果集。"""
        return self.rows


class OwnerConnection:
    """provision 第一个连接的假替身（上下文管理器 + 游标）。"""

    def __init__(self, cursor):
        self.spy = cursor

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def cursor(self):
        """返回 owner 假游标。"""
        return self.spy

class ReadbackConnection(SeedConnection):
    """补上上下文管理器的假连接（readback 用 `with connect() as connection`）。"""

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


class SeedTargetConnection(ReadbackConnection):
    """owner seed 连接的假替身：上下文管理器返回自身，便于身份断言。"""


def provision(profile):
    """用假连接与假 psycopg2 跑一次 provision，返回记录到的语句与 seed 调用。"""
    owner = OwnerConnection(OwnerCursor())
    seed_connection = SeedTargetConnection(None)
    seed = Mock(return_value={'status': 'ok'})
    connect = Mock(return_value=seed_connection)
    fake = SimpleNamespace(connect=connect, sql=SQL)
    with patch.dict(sys.modules, {'psycopg2': fake}), \
         patch.object(java_seed, 'connect', return_value=owner), \
         patch.object(java_seed, 'env_seed', SimpleNamespace(seed=seed)), \
         patch.object(java_seed, 'FIXTURE_ROOT', FIXTURE_DIR), \
         patch.dict(os.environ, {'PARITY_READ_PASSWORD': READ_SECRET,
                                 'PARITY_APP_PASSWORD': APP_SECRET,
                                 'PGPASSWORD': OWNER_SECRET}):
        result = java_seed.provision(profile)
    return result, [statement for statement, _ in owner.spy.calls], seed, seed_connection, connect


class ProvisionProfileTests(unittest.TestCase):
    """questions-v1 的 owner 载入与前态语义：只读角色加固不变、夹具字节同源。"""

    EXPECTED = ['SELECT current_database(),current_user',
                "CREATE ROLE parity_java_read LOGIN NOINHERIT PASSWORD 'read-secret'",
                "CREATE ROLE parity_java_app LOGIN NOINHERIT PASSWORD 'app-secret'",
                'SELECT datname FROM pg_database',
                'REVOKE ALL ON DATABASE questionbank_parity FROM PUBLIC',
                'REVOKE ALL ON DATABASE template1 FROM PUBLIC',
                'REVOKE CREATE ON SCHEMA public FROM PUBLIC',
                'GRANT CONNECT ON DATABASE questionbank_parity TO parity_java_read',
                'GRANT USAGE ON SCHEMA public TO parity_java_read',
                'GRANT SELECT ON ALL TABLES IN SCHEMA public TO parity_java_read',
                'GRANT CONNECT ON DATABASE questionbank_parity TO parity_java_app',
                'GRANT USAGE ON SCHEMA public TO parity_java_app',
                'GRANT SELECT ON ALL TABLES IN SCHEMA public TO parity_java_app',
                'GRANT UPDATE ON TABLE public.import_jobs TO parity_java_app',
                'GRANT UPDATE ON TABLE public.papers TO parity_java_app',
                'GRANT UPDATE ON TABLE public.questions TO parity_java_app',
                'GRANT UPDATE ON TABLE public.model_purpose_controls TO parity_java_app',
                'GRANT UPDATE ON TABLE public.processing_artifacts TO parity_java_app',
                'GRANT UPDATE ON TABLE public.review_policies TO parity_java_app',
                'GRANT UPDATE ON TABLE public.question_candidates TO parity_java_app',
                'GRANT UPDATE ON TABLE public.paper_questions TO parity_java_app']

    def test_read_only_role_stays_select_only_and_unchanged(self):
        """只读角色走与 papers 集逐字相同的加固，且只拿到 SELECT。"""
        result, statements, _seed, _connection, _connect = provision('questions-v1')
        self.assertEqual(result, {'status': 'ok'})
        self.assertEqual(statements, self.EXPECTED)
        read_only = [statement for statement in statements if 'parity_java_read' in statement]
        self.assertEqual(read_only, [self.EXPECTED[1], *self.EXPECTED[7:10]])
        self.assertFalse(any('UPDATE' in statement or 'INSERT' in statement or 'DELETE' in statement
                             for statement in read_only))

    def test_application_role_gets_the_row_lock_and_no_other_write(self):
        """应用角色只多出审核与题目读路径真实加锁的三张表 UPDATE：无 INSERT/DELETE/TRUNCATE/DDL。"""
        _result, statements, _seed, _connection, _connect = provision('questions-v1')
        grants = [statement for statement in statements if 'GRANT' in statement]
        self.assertEqual(grants, self.EXPECTED[7:])
        writes = [statement for statement in grants if 'SELECT' not in statement and 'CONNECT' not in statement
                  and 'USAGE' not in statement]
        self.assertEqual(writes, ['GRANT UPDATE ON TABLE public.%s TO parity_java_app' % table
                                  for table in java_seed.LOCK_TABLES])
        for forbidden in ('INSERT', 'DELETE', 'TRUNCATE', 'GRANT ALL', 'GRANT CREATE', 'OWNER'):
            self.assertFalse(any(forbidden in statement for statement in statements), forbidden)

    def test_role_passwords_come_from_separate_variables(self):
        """两个角色各取自己的口令变量：只读与应用口令不共用。"""
        _result, statements, _seed, _connection, _connect = provision('questions-v1')
        read_create = next(statement for statement in statements if 'parity_java_read LOGIN' in statement)
        app_create = next(statement for statement in statements if 'parity_java_app LOGIN' in statement)
        self.assertIn(READ_SECRET, read_create)
        self.assertNotIn(APP_SECRET, read_create)
        self.assertIn(APP_SECRET, app_create)
        self.assertNotIn(READ_SECRET, app_create)

    def test_questions_fixture_is_byte_identical_to_the_runner_it_path(self):
        """owner 载入的是 runner IT 路径同一份 questions 夹具与同一 seed 实现。"""
        _result, statements, seed, connection, connect = provision('questions-v1')
        value = seed.call_args.args[2]
        self.assertEqual(seed.call_args.args[:2], (connection, java_seed.STORAGE))
        self.assertIs(seed.call_args.args[0], connection)
        self.assertEqual(value, qseed.fixture())
        self.assertEqual(value['fixture_set'], 'questions-v1')
        self.assertEqual(statements, self.EXPECTED)
        # 载入走 owner 连接；只读角色只被授权，不参与写入。
        self.assertEqual(connect.call_args.kwargs,
                         dict(host='db', dbname=java_seed.DATABASE, user='postgres',
                              password=OWNER_SECRET))

    def test_every_profile_maps_to_an_existing_build_context_fixture(self):
        """每个 profile 的文件名都真实存在，并且确实进入 java 镜像的构建上下文。"""
        # papers.json 不在精选清单里，由 java_environment.context() 显式补入镜像。
        explicit = {'tools/migration_parity/fixtures/papers.json'}
        self.assertEqual(set(java_seed.PROFILES),
                         {'papers-v1', 'papers-read-v2', 'stage1-rpc-v1', 'questions-v1',
                          'stage2-edit-v1', 'stage2-policy-v1', 'stage2-assets-v1',
                          'stage2-delete-v1', 'stage2-zjw-review-v1',
                          'stage2-review-read-v1', 'stage2-review-quarantine-v1',
                          'stage2-review-unbound-v1',
                          'stage2-review-write-v1'})
        for profile, name in sorted(java_seed.FIXTURES.items()):
            with self.subTest(profile=profile):
                path = 'tools/migration_parity/fixtures/' + name
                self.assertTrue((FIXTURE_DIR / name).is_file())
                self.assertTrue(build_selected(path) or path in explicit)

    def test_unknown_profile_is_refused_before_any_connection_or_statement(self):
        """未知 profile 在任何连接、授权或写入之前就拒绝（fail-closed）。"""
        seed = Mock()
        connect = Mock(side_effect=AssertionError('connect'))
        with patch.object(java_seed, 'connect', connect), \
             patch.object(java_seed, 'env_seed', SimpleNamespace(seed=seed)):
            for profile in ('questions-v2', 'papers-v2', '', 'questions-v1 '):
                with self.subTest(profile=profile), self.assertRaises(ToolError) as error:
                    java_seed.provision(profile)
                self.assertEqual(error.exception.code, 'JAVA_PARITY_READBACK_REFUSED')
        connect.assert_not_called()
        seed.assert_not_called()


class ReadbackShapeTests(unittest.TestCase):
    """questions-v1 的 java 读回：observe 期望的形状 + 与宿主票据读回同指纹。"""

    def setUp(self):
        """准备 questions 夹具、固定 PDF 与假连接。"""
        self.fixture = qseed.fixture()
        self.temp = tempfile.TemporaryDirectory(dir=os.environ.get('TMPDIR'))
        self.addCleanup(self.temp.cleanup)
        self.storage = Path(self.temp.name) / 'storage'
        (self.storage / 'parity').mkdir(parents=True)
        (self.storage / 'parity/fixed.pdf').write_bytes(build_pdf())
        self.connection = self.connect()

    def connect(self, **options):
        """按样本声明的行构造读回假连接。"""
        return ReadbackConnection(ReadbackCursor(qseed._expected(self.fixture), **options))

    def readback(self, physical=None):
        """调用被测的 java 读回函数并返回文档与 connect 调用。"""
        physical = physical or dict(jar_sha256='a' * 64, build_sha='b' * 40, source_sha256='c' * 64)
        with patch.object(java_seed, 'connect', return_value=self.connection) as connect, \
             patch.object(java_seed, 'STORAGE', self.storage), \
             patch.object(java_seed, 'physical', return_value=physical):
            return java_seed.readback('questions-v1'), connect

    def test_shape_is_the_observed_projection_plus_physical_identity(self):
        """读回是 observe 期望的字段闭包：单数库头、规范化指纹与物理身份。"""
        document, connect = self.readback()
        self.assertEqual(set(document), {'schema_head', 'fixture_sha256', 'readback',
                                         'jar_sha256', 'build_sha', 'source_sha256'})
        self.assertEqual(document['schema_head'], HEAD)
        self.assertRegex(document['fixture_sha256'], r'^[0-9a-f]{64}$')
        self.assertEqual(document['jar_sha256'], 'a' * 64)
        self.assertEqual(document['build_sha'], 'b' * 40)
        self.assertEqual(document['source_sha256'], 'c' * 64)
        self.assertEqual(_observed_head(document), HEAD)
        # 只读角色读回：connect 不带 owner 标记。
        self.assertEqual(connect.call_args.args, ())

    def test_fingerprint_matches_the_host_ticket_readback(self):
        """同一连接上，java 读回与宿主票据读回给出同一指纹、库头与事实。"""
        document, _connect = self.readback()
        reference = env_seed.readback(self.connection, self.storage, self.fixture)
        self.assertEqual(document['fixture_sha256'], reference['fixture_sha256'])
        self.assertEqual(document['schema_head'], reference['schema_heads'][0])
        self.assertEqual(document['readback'], reference['readback'])

    def test_readback_facts_are_the_questions_sample(self):
        """读回事实就是 questions 样本：三篇试卷、两个题目、三种题图 role。"""
        document, _connect = self.readback()
        tables = document['readback']['tables']
        self.assertEqual(len(tables['papers']), 3)
        self.assertEqual(len(tables['questions']), 2)
        self.assertEqual([row['question_number'] for row in tables['questions']], [1, 2])
        self.assertEqual([row['role'] for row in tables['question_figure_references']],
                         ['stem', 'solution', None])
        self.assertEqual(len(tables['audit_events']), 2)
        self.assertEqual(document['readback']['counts']['question_embeddings'], 0)

    def test_multiple_schema_heads_are_refused(self):
        """库头不是恰好一个时拒绝：单数投影不能掩盖多分支 schema。"""
        self.connection = self.connect(heads=(HEAD, '0037_other'))
        with self.assertRaises(ToolError) as error:
            self.readback()
        self.assertEqual(error.exception.code, 'JAVA_PARITY_READBACK_REFUSED')

    def test_physical_identity_is_read_after_the_database_readback(self):
        """物理身份来自 physical()，不被夹具或数据库内容替代。"""
        document, _connect = self.readback(physical=dict(jar_sha256='d' * 64, build_sha='e' * 40,
                                                         source_sha256='f' * 64))
        self.assertEqual(document['jar_sha256'], 'd' * 64)
        self.assertEqual(document['build_sha'], 'e' * 40)
        self.assertEqual(document['source_sha256'], 'f' * 64)


class CommandLineTests(unittest.TestCase):
    """容器内 argv 白名单：新增 questions-v1 两种形式，未知 profile 仍拒绝。"""

    def run_main(self, arguments):
        """在给定 argv 下运行 main，返回退出码与输出。"""
        stdout, stderr = StringIO(), StringIO()
        with patch.object(sys, 'argv', ['java_seed', *arguments]), \
             redirect_stdout(stdout), redirect_stderr(stderr):
            code = java_seed.main()
        return code, stdout.getvalue(), stderr.getvalue()

    def test_exact_accepted_commands_and_arguments(self):
        """白名单恰好是文档化的命令与参数组合，参数原样传给对应实现。"""
        for arguments, target, expected in ((['seed'], 'provision', ('papers-v1',)),
                                           (['artifact'], 'physical', ()),
                                           (['readback'], 'readback', ('papers-v1',)),
                                           (['seed', 'papers-read-v2'], 'provision', ('papers-read-v2',)),
                                           (['seed', 'stage1-rpc-v1'], 'provision', ('stage1-rpc-v1',)),
                                           (['seed', 'questions-v1'], 'provision', ('questions-v1',)),
                                           (['readback', 'stage1-rpc-v1'], 'readback', ('stage1-rpc-v1',)),
                                           (['readback', 'questions-v1'], 'readback', ('questions-v1',)),
                                           (['seed', 'stage2-review-read-v1'], 'provision', ('stage2-review-read-v1',)),
                                           (['seed', 'stage2-review-quarantine-v1'], 'provision', ('stage2-review-quarantine-v1',)),
                                           (['seed', 'stage2-review-unbound-v1'], 'provision', ('stage2-review-unbound-v1',)),
                                           (['readback', 'stage2-review-read-v1'], 'readback', ('stage2-review-read-v1',)),
                                           (['readback', 'stage2-review-quarantine-v1'], 'readback', ('stage2-review-quarantine-v1',)),
                                           (['readback', 'stage2-review-unbound-v1'], 'readback', ('stage2-review-unbound-v1',))):
            with self.subTest(arguments=arguments):
                result = {'ok': True}
                with patch.object(java_seed, target, return_value=result) as called:
                    code, out, err = self.run_main(list(arguments))
                self.assertEqual((code, err), (0, ''))
                self.assertEqual(json.loads(out), result)
                self.assertEqual(called.call_args.args, expected)

    def test_unknown_profiles_and_extra_arguments_are_refused(self):
        """未知 profile、多余参数以及未登记的默认集形式一律拒绝且不落任何调用。"""
        refused = (['seed', 'questions-v2'], ['readback', 'questions-v2'],
                   ['seed', 'questions-v1', 'extra'], ['readback', 'questions-v1', 'extra'],
                   ['seed', 'papers-v1'], ['readback', 'papers-read-v2'], ['artifact', 'questions-v1'],
                   ['seed', 'stage2-review-v1'], ['readback', 'stage2-review-read-v1', 'extra'])
        for arguments in refused:
            with self.subTest(arguments=arguments):
                handlers = {name: patch.object(java_seed, name, return_value={'ok': True})
                            for name in ('provision', 'readback', 'physical')}
                with handlers['provision'] as provision_mock, handlers['readback'] as readback_mock, \
                     handlers['physical'] as physical_mock:
                    code, out, err = self.run_main(list(arguments))
                self.assertEqual((code, out), (2, ''))
                self.assertEqual(err.strip(), 'JAVA_PARITY_READBACK_REFUSED')
                for handler in (provision_mock, readback_mock, physical_mock):
                    handler.assert_not_called()


class ObserveProfileArgumentTests(unittest.TestCase):
    """observe 只对需要独立读回投影的 profile 传参，其余仍走默认 papers 投影。"""

    def observe(self, profile):
        """用假 docker 跑一次 observe，返回 java_seed readback 的 argv。"""
        state = dict(revision='a' * 40, source_sha256='b' * 64, jar_sha256='')
        actual = dict(build_sha='a' * 40, source_sha256='b' * 64, jar_sha256='c' * 64, schema_head=HEAD)
        identity = dict(language='java', build_sha='a' * 40, jar_sha256='c' * 64, schema_head=HEAD,
                        role='candidate', auth_bypass=False)
        calls = []

        def docker(_state, argv, **_options):
            calls.append(argv)
            return json.dumps(actual if 'tools.migration_parity.java_seed' in argv else identity)

        with patch.object(java_environment, 'api', return_value='container-api'), \
             patch.object(environment, '_docker', side_effect=docker), \
             patch.object(environment, '_compose', return_value='0'), \
             patch.object(java_environment, '_link_probe'):
            java_environment.observe(state, [], profile)
        return next(argv for argv in calls if 'tools.migration_parity.java_seed' in argv)

    def test_papers_profiles_keep_the_default_projection(self):
        """papers 集的 java 读回不带参数。"""
        for profile in ('papers-v1', 'papers-read-v2'):
            with self.subTest(profile=profile):
                self.assertEqual(self.observe(profile)[-1], 'readback')

    def test_questions_and_rpc_profiles_pass_their_own_projection(self):
        """questions-v1 与 stage1-rpc-v1 把 profile 传给 java_seed readback。"""
        for profile in ('questions-v1', 'stage1-rpc-v1'):
            with self.subTest(profile=profile):
                self.assertEqual(self.observe(profile)[-2:], ['readback', profile])

    def test_readback_profiles_stay_inside_java_seed(self):
        """需要传参的集合是 java_seed 已知 profile 的子集，默认集不在其中。"""
        self.assertTrue(set(java_environment.READBACK_PROFILES) <= set(java_seed.PROFILES))
        self.assertNotIn('papers-v1', java_environment.READBACK_PROFILES)
        self.assertNotIn('papers-read-v2', java_environment.READBACK_PROFILES)

    def test_every_seed_profile_has_a_java_readback_projection(self):
        """环境侧每个非默认 fixture 集都有对应的 java 读回投影，不会静默退回 papers。"""
        self.assertTrue(set(environment.SEED_PROFILES) <=
                        set(java_environment.READBACK_PROFILES) | {'papers-read-v2'})


if __name__ == '__main__':
    unittest.main()
