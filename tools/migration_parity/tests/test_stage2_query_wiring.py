"""S2-01.2 runner wiring: exact IT->fixture map, exact counts and on-demand loading.

Resource-free: every Docker interaction here is a Mock, and no journal or container
is created. The point is that the questions-v1 sample is only reachable through the
two exact IT classes, never through a wildcard or a "contains" match.
"""
import json
import tempfile
import unittest
from unittest.mock import Mock, patch

from tools.migration_parity import test_docker_environment as adapter
from tools.migration_parity import test_docker_state as state
from tools.migration_parity.model import ToolError
from tools.migration_parity.test_env_io import directory
from tools.migration_parity.test_env_policy import (FIXTURES, PAPER_IT, QUESTION_IT, RPC_IT,
                                                    check_fixture_profile, checked_args,
                                                    required_fixture)
from tools.migration_parity.test_java_contract import CLASSES
from tools.migration_parity.tests.test_docker_safety import fixture

QUESTION_ARGS = ['-Ppostgres-it', '-Dit.test=QuestionQueriesIT,QuestionReadIT', 'verify']
PAPER_ARGS = ['-Ppostgres-it', '-Dit.test=PaperMappingIT,RequestContractIT,PaperQueriesIT', 'verify']


class FixtureSelectionTests(unittest.TestCase):
    """S2-01.2 的 IT 到夹具映射、精确计数与按需加载回归。"""
    def test_question_classes_map_to_questions_v1_only(self):
        """题目相关 IT 只映射 questions-v1，且每类恰好一个夹具。"""
        self.assertEqual(sorted(QUESTION_IT),
                         ['QuestionDeletionIT', 'QuestionQueriesIT', 'QuestionReadIT'])
        self.assertEqual({name: FIXTURES[name] for name in sorted(QUESTION_IT)},
                         {'QuestionQueriesIT': 'questions-v1', 'QuestionReadIT': 'questions-v1',
                          'QuestionDeletionIT': 'questions-v1'})
        self.assertEqual({FIXTURES[name] for name in sorted(PAPER_IT)}, {'papers-read-v2'})
        self.assertEqual({FIXTURES[name] for name in sorted(RPC_IT)},
                         {'stage1-rpc-v1', 'stage3-rpc-batches-v1'})
        # 每个已登记 IT 类恰好一个夹具，且计数表与夹具表覆盖同一批类。
        self.assertEqual(set(FIXTURES), set(CLASSES))
        self.assertEqual(set(adapter.SEEDS), set(FIXTURES.values()))
        self.assertEqual(set(adapter.FIXTURE_MODULES), set(FIXTURES.values()))

    def test_selection_resolves_to_one_exact_fixture(self):
        """选择能解析出唯一夹具，python-test 则不需要夹具。"""
        self.assertEqual(required_fixture('java-test', QUESTION_ARGS), 'questions-v1')
        self.assertEqual(required_fixture('java-test', PAPER_ARGS), 'papers-read-v2')
        self.assertEqual(required_fixture(
            'java-test', ['-Ppostgres-it,rpc-it', '-Dit.test=RpcAuthIT', 'verify']), 'stage1-rpc-v1')
        self.assertIsNone(required_fixture('python-test', ['tests/test_paper_api.py', '-q']))

    def test_wildcard_mixed_and_unknown_selections_are_refused(self):
        """通配、混合、未知选择与额外参数一律拒绝。"""
        for args in (['-Ppostgres-it', '-Dit.test=PaperQueriesIT,QuestionReadIT', 'verify'],
                     ['-Ppostgres-it', '-Dit.test=QuestionQueriesIT,QuestionReadIT,*', 'verify'],
                     ['-Ppostgres-it', '-Dit.test=QuestionQueriesIT,UnknownIT', 'verify'],
                     ['-Ppostgres-it', '-Dit.test=QuestionQueriesIT', 'verify', '-DskipTests'],
                     ['-Ppostgres-it,rpc-it', '-Dit.test=QuestionReadIT', 'verify'],
                     ['-Prpc-it', '-Dit.test=QuestionQueriesIT', 'verify']):
            with self.subTest(args=args), self.assertRaises(ToolError):
                required_fixture('java-test', args)

    def test_fixture_belongs_to_exactly_one_profile(self):
        """每个夹具只属于一个 profile，错配即拒绝。"""
        self.assertEqual(check_fixture_profile('questions-v1', 'backend-tests'), 'questions-v1')
        self.assertEqual(check_fixture_profile('stage1-rpc-v1', 'rpc-tests'), 'stage1-rpc-v1')
        self.assertIsNone(check_fixture_profile(None, 'rpc-tests'))
        for pair in (('questions-v1', 'rpc-tests'), ('stage1-rpc-v1', 'backend-tests'),
                     ('papers-read-v2', 'rpc-tests')):
            with self.subTest(pair=pair), self.assertRaises(ToolError):
                check_fixture_profile(*pair)

    def test_registered_counts_are_exact(self):
        """已登记 IT 的用例数精确且总数固定。"""
        self.assertEqual(CLASSES['QuestionQueriesIT'],
                         ('com.mathagent.backend.persistence.QuestionQueriesIT', 4))
        self.assertEqual(CLASSES['QuestionReadIT'],
                         ('com.mathagent.backend.api.QuestionReadIT', 9))
        self.assertEqual(CLASSES['ReviewVisibilityIT'],
                         ('com.mathagent.backend.application.ReviewVisibilityIT', 14))
        self.assertEqual(CLASSES['SimilarityQueriesIT'],
                         ('com.mathagent.backend.persistence.SimilarityQueriesIT', 4))
        self.assertEqual(CLASSES['SimilarityQueriesQuarantinedIT'],
                         ('com.mathagent.backend.persistence.SimilarityQueriesQuarantinedIT', 1))
        self.assertEqual(CLASSES['SimilarityQueriesUnboundIT'],
                         ('com.mathagent.backend.persistence.SimilarityQueriesUnboundIT', 1))
        self.assertEqual(CLASSES['PaperEditIT'],
                         ('com.mathagent.backend.application.PaperEditIT', 5))
        self.assertEqual(CLASSES['QuestionEditIT'],
                         ('com.mathagent.backend.application.QuestionEditIT', 12))
        self.assertEqual(CLASSES['AssetHttpIT'],
                         ('com.mathagent.backend.api.AssetHttpIT', 6))
        self.assertEqual(CLASSES['AssetFigureIT'],
                         ('com.mathagent.backend.api.AssetFigureIT', 6))
        self.assertEqual(CLASSES['AssetCandidateFigureIT'],
                         ('com.mathagent.backend.api.AssetCandidateFigureIT', 3))
        self.assertEqual(CLASSES['AssetBundleIT'],
                         ('com.mathagent.backend.api.AssetBundleIT', 16))
        self.assertEqual(CLASSES['ModelProviderIT'],
                         ('com.mathagent.backend.api.ModelProviderIT', 3))
        self.assertEqual(CLASSES['ModelBindingIT'],
                         ('com.mathagent.backend.api.ModelBindingIT', 3))
        self.assertEqual(CLASSES['ModelProviderDeleteIT'],
                         ('com.mathagent.backend.api.ModelProviderDeleteIT', 4))
        self.assertEqual(CLASSES['ModelProviderDisableIT'],
                         ('com.mathagent.backend.api.ModelProviderDisableIT', 4))
        self.assertEqual(CLASSES['ModelProviderCreateIT'],
                         ('com.mathagent.backend.api.ModelProviderCreateIT', 4))
        self.assertEqual(CLASSES['ModelBindingLifecycleIT'],
                         ('com.mathagent.backend.api.ModelBindingLifecycleIT', 3))
        self.assertEqual(CLASSES['ModelBindingDraftIT'],
                         ('com.mathagent.backend.api.ModelBindingDraftIT', 3))
        self.assertEqual(CLASSES['ModelBindingDeleteIT'],
                         ('com.mathagent.backend.api.ModelBindingDeleteIT', 3))
        self.assertEqual(CLASSES['ModelProviderProbeIT'],
                         ('com.mathagent.backend.api.ModelProviderProbeIT', 4))
        self.assertEqual(CLASSES['ModelProviderTestIT'],
                         ('com.mathagent.backend.api.ModelProviderTestIT', 3))
        self.assertEqual(CLASSES['ModelProviderDiscoveryIT'],
                         ('com.mathagent.backend.api.ModelProviderDiscoveryIT', 4))
        self.assertEqual(CLASSES['ModelProviderUpdateIT'],
                         ('com.mathagent.backend.api.ModelProviderUpdateIT', 3))
        self.assertEqual(CLASSES['ModelPriceIT'],
                         ('com.mathagent.backend.api.ModelPriceIT', 3))
        self.assertEqual(CLASSES['ModelUsageIT'],
                         ('com.mathagent.backend.api.ModelUsageIT', 16))
        self.assertEqual(sum(count for _, count in CLASSES.values()),
                         1 + 36 + 2 + 4 + 9 + 14 + 4 + 1 + 1 + 5 + 12 + 6 + 8 + 5 + 3 + 19 + 10 + 6 + 6 + 3 + 16 + 3 + 4 + 3 + 3 + 4 + 4 + 4 + 3 + 3 + 3 + 4 + 3 + 4 + 3 + 3 + 27 + 7 + 5 + 7 + 2)


    def test_questions_fixture_is_a_curated_build_input(self):
        """questions 夹具属于精选的构建输入。"""
        from tools.migration_parity import test_build_identity as build
        name = 'tools/migration_parity/fixtures/questions.json'
        self.assertIn(name, build.FIXED)
        self.assertTrue(build.selected(name))

class PythonReferenceAllowlistTests(unittest.TestCase):
    """S2-01.4 Python 参考组：白名单是精确文件清单，仍然 fail-closed。"""

    # 字母序固定，便于逐项核对；新增/删除文件必须同时改这里与 test_env_policy.PYTHON_TESTS。
    EXPECTED = ('tests/test_api_auth.py', 'tests/test_embedding_repository.py',
                'tests/test_mineru_region_review_gate.py',
                'tests/test_model_metrics_retention_closeout.py', 'tests/test_paper_api.py',
                'tests/test_question_api.py', 'tests/test_question_figure_references.py',
                'tests/test_review_api.py', 'tests/test_review_text.py',
                'tests/test_rpc_auth.py', 'tests/test_rpc_batch_handlers.py',
                'tests/test_rpc_batches.py', 'tests/test_rpc_contract.py',
                'tests/test_rpc_import_queries.py')
    S2_01_4 = ['tests/test_question_api.py', 'tests/test_paper_api.py',
               'tests/test_review_text.py', 'tests/test_question_figure_references.py', '-q']

    def test_allowlist_is_exactly_the_pinned_files(self):
        """python 参考白名单恰好是钉住的那批文件。"""
        from tools.migration_parity.test_env_policy import BACKEND_ROOT, PYTHON_TESTS
        self.assertEqual(sorted(PYTHON_TESTS), list(self.EXPECTED))
        # 每条都必须是 backend 下的真实常规文件，白名单不能指向缺失或软链目标。
        for name in sorted(PYTHON_TESTS):
            with self.subTest(name=name):
                path = BACKEND_ROOT / name
                self.assertTrue(path.is_file())
                self.assertFalse(any(p.is_symlink() for p in (path, *path.parents)))

    def test_s2_01_4_reference_command_is_accepted(self):
        """S2-01.4 的参考命令与其单文件形式都被接受。"""
        self.assertTrue(checked_args('python-test', self.S2_01_4))
        for name in self.S2_01_4[:-1]:
            with self.subTest(name=name):
                self.assertTrue(checked_args('python-test', [name, '-q']))

    def test_allowlist_stays_fail_closed(self):
        """白名单外的文件、重复、通配与未知选项都 fail closed。"""
        cases = [self.S2_01_4 + ['tests/test_question_api.py'],
                 ['tests/test_question_api.py', 'tests/test_question_api.py'],
                 ['tests/test_question_api.py', 'tests/test_*.py'],
                 ['tests/test_question_api.py', 'tests/test_review_text'],
                 ['tests/test_question_api.py', '--maxfail=1'],
                 ['tests/test_question_api.py', '-q', '-q'],
                 ['tests/test_question_api.py', '-k', 'a' * 257],
                 ['tests/test_question_api.py', '-k', 'x*'],
                 ['/tmp/test_question_api.py'], ['tests/../tests/test_question_api.py'],
                 ['tests/test_question_figure_references.py', '-p', 'evil'],
                 ['tests/absent_question_api.py']]
        for args in cases:
            with self.subTest(args=args), self.assertRaises(ToolError):
                checked_args('python-test', args)


class FixtureLoadingTests(unittest.TestCase):
    """ensure_fixture 只读探针 + 按需重建；全部使用假 Docker。"""

    def setUp(self):
        """准备 Mock docker、state 与各账号凭据。"""
        self.docker = Mock()
        self.state = {'bindings': {'java': {'id': 'a' * 64}}}
        self.credentials = {'java': {'password': 'b' * 48}, 'java_app': {'password': 'd' * 64},
                            'java_read': {'password': 'c' * 64}}

    def probe(self, match):
        """构造探针脚本的 JSON 回答。"""
        return json.dumps({'fixture_set': 'questions-v1', 'match': match})

    def test_matching_fixture_is_never_rewritten(self):
        """夹具匹配时不重置，只做一次探针。"""
        self.docker.call.return_value = self.probe(True)
        self.assertEqual(adapter.ensure_fixture(self.docker, self.state, self.credentials, 'questions-v1'),
                         {'fixture_set': 'questions-v1', 'reloaded': False})
        self.assertEqual(self.docker.call.call_count, 1)

    def test_mismatch_resets_seeds_and_reprobes(self):
        """夹具不匹配时按重置、播种、复探的顺序处理，凭据只走 stdin。"""
        self.docker.call.side_effect = [self.probe(False), json.dumps({'reset': True}),
                                        json.dumps({'status': 'ok'}), self.probe(True)]
        result = adapter.ensure_fixture(self.docker, self.state, self.credentials, 'questions-v1')
        self.assertEqual(result, {'fixture_set': 'questions-v1', 'reloaded': True,
                                  'readback': {'status': 'ok'}})
        scripts = [call.args[0][-1] for call in self.docker.call.call_args_list]
        self.assertIn('module.readback', scripts[0])
        self.assertIn('questions_seed as module', scripts[0])
        self.assertIn('TRUNCATE TABLE', scripts[1])
        self.assertIn('questions_seed.seed', scripts[2])
        self.assertEqual(scripts[3], scripts[0])
        # 只有 probe 的夹具名与所选一致；重置脚本核库身份，凭据只走 stdin。
        for call in self.docker.call.call_args_list:
            self.assertEqual(call.args[0][:5], ['exec', '-i', 'a' * 64, 'python', '-I'])
            self.assertNotIn(self.credentials['java']['password'], str(call.args[0]))

    def test_probe_answer_must_be_closed(self):
        """探针回答的字段必须闭合，夹具名与布尔值都需精确。"""
        for answer in (json.dumps({'fixture_set': 'papers-read-v2', 'match': True}),
                       json.dumps({'fixture_set': 'questions-v1', 'match': 1}),
                       json.dumps({'fixture_set': 'questions-v1'})):
            self.docker.call.return_value = answer
            with self.subTest(answer=answer), self.assertRaises(ToolError):
                adapter.ensure_fixture(self.docker, self.state, self.credentials, 'questions-v1')

    def test_unmapped_fixture_refused_without_docker(self):
        """未映射的夹具直接拒绝，且不调用 Docker。"""
        with self.assertRaises(ToolError):
            adapter.ensure_fixture(self.docker, self.state, self.credentials, 'papers-v1')
        self.docker.call.assert_not_called()


class RunWiringTests(unittest.TestCase):
    """runner 与夹具装配的接线回归。"""
    def setUp(self):
        """准备夹具与凭据。"""
        self.value, self.credentials = fixture()

    def runtime(self, tmp, profile='backend-tests'):
        """按给定 profile 返回 runtime 状态。"""
        self.value['contract']['profile'] = profile
        return self.value

    def test_java_it_run_loads_its_exact_fixture_before_maven(self):
        """java IT 在跑 Maven 之前先加载其精确夹具。"""
        with tempfile.TemporaryDirectory() as tmp, directory(tmp) as fd:
            state.write(fd, state.STATE, self.runtime(tmp))
            state.write(fd, state.CREDENTIALS, self.credentials)
            with patch.object(state, 'runtime_path', return_value=tmp), \
                 patch.object(adapter, 'Docker'), patch.object(adapter, '_worker'), \
                 patch.object(adapter, '_java_worker', return_value={'database': {'read_only': True, 'application_lock': True}}), \
                 patch.object(adapter, '_quiesce'), patch.object(adapter, 'ensure_fixture') as load:
                load.return_value = {'fixture_set': 'questions-v1', 'reloaded': True}
                result = adapter.run(tmp, 'java-test', QUESTION_ARGS)
        load.assert_called_once()
        self.assertEqual(load.call_args.args[3], 'questions-v1')
        self.assertEqual(result['fixture'], {'fixture_set': 'questions-v1', 'reloaded': True})

    def test_python_runner_consumes_no_fixture(self):
        """python runner 不消费任何夹具。"""
        with tempfile.TemporaryDirectory() as tmp, directory(tmp) as fd:
            state.write(fd, state.STATE, self.runtime(tmp))
            state.write(fd, state.CREDENTIALS, self.credentials)
            with patch.object(state, 'runtime_path', return_value=tmp), \
                 patch.object(adapter, 'Docker'), \
                 patch.object(adapter, '_worker', return_value={'database': {'read_only': True, 'application_lock': True}}), \
                 patch.object(adapter, '_java_worker', return_value={'database': {'read_only': True, 'application_lock': True}}), \
                 patch.object(adapter, '_quiesce'), patch.object(adapter, 'ensure_fixture') as load:
                result = adapter.run(tmp, 'python-lint', ['ruff', 'check', 'app/'])
        load.assert_not_called()
        self.assertIsNone(result['fixture'])

    def test_wrong_profile_is_refused_before_any_docker_call(self):
        """profile 与夹具不符时，在任何 Docker 调用之前就拒绝。"""
        with tempfile.TemporaryDirectory() as tmp, directory(tmp) as fd:
            state.write(fd, state.STATE, self.runtime(tmp, 'rpc-tests'))
            state.write(fd, state.CREDENTIALS, self.credentials)
            with patch.object(state, 'runtime_path', return_value=tmp), \
                 patch.object(adapter, 'Docker') as docker:
                with self.assertRaises(ToolError):
                    adapter.run(tmp, 'java-test', QUESTION_ARGS)
            docker.assert_not_called()
            self.assertIsNone(state.read(fd, state.STATE)['active'])


if __name__ == '__main__':
    unittest.main()


class Stage2EditWiringTests(unittest.TestCase):
    """S2-03：stage2-edit-v1 与 questions_seed 同实现，但必须在每个分派表里独立登记。"""

    PROFILE = "stage2-edit-v1"
    SUITE = "stage2-edit.json"

    def test_profile_is_wired_into_every_dispatch_table(self):
        """env_seed、environment、java_seed、java_environment 与策略表都登记了编辑集。"""
        from tools.migration_parity import (env_seed, environment, java_environment, java_seed,
                                            questions_seed, test_env_policy)
        self.assertEqual(env_seed.FIXTURE_FILES[self.PROFILE], self.SUITE)
        self.assertIn(self.PROFILE, env_seed.QUESTIONS_PROFILES)
        self.assertNotIn(self.PROFILE, env_seed.REVIEW_PROFILES)
        self.assertIn(self.PROFILE, environment.SEED_PROFILES)
        self.assertEqual(environment.REGISTERED_SUITES[self.PROFILE], (self.SUITE,))
        self.assertEqual(java_seed.FIXTURES[self.PROFILE], self.SUITE)
        self.assertIn(self.PROFILE, java_seed.PROFILES)
        self.assertIn(self.PROFILE, java_environment.READBACK_PROFILES)
        self.assertEqual(test_env_policy.PROFILE_OF_FIXTURE[self.PROFILE], "backend-tests")
        self.assertIn(self.PROFILE, questions_seed.FIXTURE_FILES)
        # questions_seed 承载两个 profile：默认仍是 questions-v1，编辑集必须显式指定。
        self.assertEqual(questions_seed.fixture()["fixture_set"], "questions-v1")
        self.assertEqual(questions_seed.fixture(self.PROFILE)["fixture_set"], self.PROFILE)

    def test_edit_fixture_is_reachable_from_exactly_its_it_class(self):
        """编辑集只由 QuestionEditIT 触达，且 SEEDS/FIXTURE_MODULES 与之一一对应。"""
        from tools.migration_parity import test_env_policy
        from tools.migration_parity.test_env_policy import QUESTION_EDIT_IT
        self.assertEqual(QUESTION_EDIT_IT, frozenset({'QuestionEditIT'}))
        self.assertEqual({test_env_policy.FIXTURES[name] for name in QUESTION_EDIT_IT},
                         {self.PROFILE})
        self.assertIn(self.PROFILE, adapter.SEEDS)
        self.assertEqual(adapter.FIXTURE_MODULES[self.PROFILE], "questions_seed")
        # 多 profile 模块的探针必须显式传 profile，否则会拿默认集误判为“已就位”。
        self.assertIn(self.PROFILE, adapter.PROFILE_FIXTURES)

    def test_edit_fixture_declares_the_write_path_grants(self):
        """编辑写路径需要的行锁/追加/删除权限逐表登记，且不含 TRUNCATE 或 DDL。"""
        from tools.migration_parity import test_java_database as database
        self.assertEqual(adapter.APPLICATION_LOCK_TABLES, database.LOCK_TABLES)
        self.assertEqual(adapter.APPLICATION_INSERT_TABLES, database.INSERT_TABLES)
        self.assertEqual(adapter.APPLICATION_DELETE_TABLES, database.DELETE_TABLES)
        # 行锁表：用途控制与配图产物校验；PostgreSQL 的 FOR UPDATE 需要 UPDATE 权限。
        self.assertIn('model_purpose_controls', adapter.APPLICATION_LOCK_TABLES)
        self.assertIn('processing_artifacts', adapter.APPLICATION_LOCK_TABLES)
        # 改价路径要写模型条目与历史调用费用。
        self.assertIn('model_provider_models', adapter.APPLICATION_LOCK_TABLES)
        self.assertIn('model_call_attempts', adapter.APPLICATION_LOCK_TABLES)
        # 内容变化删旧向量、配图替换删旧引用；S2-07 的试卷删除还要清切题检查点、
        # 产物、任务、试卷、文件与空批次。
        self.assertEqual(set(adapter.APPLICATION_DELETE_TABLES),
                         {'question_embeddings', 'question_figure_references',
                          'question_candidates', 'paper_questions', 'questions',
                          'processing_artifacts', 'import_split_windows', 'import_jobs',
                          'papers', 'files', 'import_batches', 'model_providers',
                          'model_bindings', 'embedding_rebuild_jobs',
                          'embedding_refresh_failures'})
        self.assertIn('question_figure_references', adapter.APPLICATION_INSERT_TABLES)
