"""S1-03 versioned fixture, exact registry and failure/rollback contracts; no resources."""
import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from tools.migration_parity import env_seed, read_seed, java_environment, environment
from tools.migration_parity.environment import load_suite
from tools.migration_parity.model import ToolError
from tools.migration_parity.test_env_policy import checked_args
from tools.migration_parity.test_java_contract import CLASSES, reports
from tools.migration_parity.test_build_identity import selected

ROOT = Path(__file__).resolve().parents[1]


class Stage1ReadTests(unittest.TestCase):
    """S1-03 版本化夹具、精确注册表与失败回滚回归。"""
    def test_registry_is_exact_three_python_candidates_not_full_dual(self):
        """注册表恰好是三个 python 候选，且声明非完整双端。"""
        suite = load_suite((ROOT / 'requests/stage1-read.json').read_bytes())
        scope = json.loads((ROOT / 'requests/scopes.json').read_text())['stage1-read-v1']
        self.assertEqual(scope['case_ids'], [c['case_id'] for c in suite['cases']])
        self.assertEqual(len(suite['cases']), 3)
        self.assertEqual(scope['targets'], ['python'])
        self.assertIs(scope['claims_full_dual'], False)
        self.assertEqual(suite['fixture_set'], read_seed.PROFILE)
        self.assertTrue(all(c['isolation'] == 'fresh_fixture' for c in suite['cases']))

    def test_legacy_fixture_still_has_two_unlinked_papers(self):
        """旧夹具仍是两篇未关联作业的论文。"""
        value = json.loads((ROOT / 'fixtures/papers.json').read_text())
        _, papers, _ = env_seed._fixture(value)
        self.assertEqual(value['fixture_set'], 'papers-v1')
        self.assertEqual(len(papers), 2)
        self.assertTrue(all('job_id' not in p for p in papers))

    def test_versioned_fixture_has_three_papers_two_pointer_pairs(self):
        """v2 夹具三篇论文、两对指针，且不允许指针重复。"""
        value = read_seed.fixture()
        self.assertEqual(len(value['papers']), 3)
        self.assertEqual(sum(p['job_id'] is not None for p in value['papers']), 2)
        self.assertTrue(selected('tools/migration_parity/fixtures/papers-read-v2.json'))
        bad = copy.deepcopy(value)
        bad['papers'][0]['job_id'] = bad['papers'][1]['job_id']
        with self.assertRaises(ToolError):
            read_seed.checked(bad)

    def test_wrong_database_rejected_before_seed(self):
        """库名不符时在写库之前就拒绝。"""
        cursor = MagicMock()
        cursor.fetchone.return_value = ('questionbank', 'postgres')
        with self.assertRaises(ToolError):
            read_seed.identity(cursor)

    def test_existing_storage_file_is_never_deleted_on_exclusive_open_failure(self):
        """独占创建失败时不删除既有存储文件，并回滚事务。"""
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchone.side_effect = [('questionbank_java_test', 'test_java')] + [(0,)] * 5
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'parity').mkdir()
            path = root / 'parity/fixed.pdf'
            path.write_bytes(b'previous')
            with self.assertRaises(FileExistsError):
                read_seed.seed(connection, root, read_seed.fixture())
            self.assertEqual(path.read_bytes(), b'previous')
        connection.rollback.assert_called_once()
        connection.commit.assert_not_called()

    def test_deferred_constraint_failure_removes_only_created_file(self):
        """延迟约束失败时只删除本次创建的文件。"""
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchone.side_effect = [('questionbank_java_test', 'test_java')] + [(0,)] * 5
        connection.commit.side_effect = RuntimeError('deferred constraint')
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with self.assertRaises(RuntimeError):
                read_seed.seed(connection, root, read_seed.fixture())
            self.assertFalse((root / 'parity/fixed.pdf').exists())
        connection.rollback.assert_called_once()

    def test_runner_exact_queries_it_and_no_extra_profile(self):
        """PaperQueriesIT 的用例数固定，混入其它选择一律拒绝。"""
        checked_args('java-test', ['-Ppostgres-it', '-Dit.test=PaperQueriesIT', 'verify'])
        self.assertEqual(CLASSES['PaperQueriesIT'][1], 2)
        for selection in ('PaperQueriesIT,*', 'PaperQueriesIT,UnknownIT'):
            with self.assertRaises(ToolError):
                checked_args('java-test', ['-Ppostgres-it', '-Dit.test=' + selection, 'verify'])
        with self.assertRaises(ToolError):
            checked_args('java-test', ['-Ppostgres-it,rpc-it', '-Dit.test=PaperQueriesIT', 'verify'])

    def test_missing_queries_reports_rejected(self):
        """缺少报告文件时拒绝。"""
        with tempfile.TemporaryDirectory() as directory, self.assertRaises(ToolError):
            reports(directory, ['-Ppostgres-it', '-Dit.test=PaperQueriesIT', 'verify'], 0)

    def test_java_prepare_rejects_mutated_registered_case_before_docker(self):
        """注册用例被改动时，Java prepare 在碰 Docker 之前就拒绝。"""
        suite, case = environment._prepared_case(ROOT / 'requests/stage1-read.json', 'A-paper-list-001')
        mutated = copy.deepcopy(case)
        mutated['steps'][0]['request']['path'] = '/api/v1/admin'
        with patch.object(java_environment, 'ensure_inactive'), patch.object(environment, '_prepared_case', side_effect=[(suite, mutated), (suite, case)]), self.assertRaises(ToolError) as error:
            java_environment.prepare(Path('/unused'), {}, ROOT / 'requests/stage1-read.json', 'A-paper-list-001')
        self.assertEqual(error.exception.code, 'PREPARATION_PROFILE_UNAVAILABLE')
