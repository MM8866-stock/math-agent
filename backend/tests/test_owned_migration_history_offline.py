"""Precondition checks only; migrations run separately on new owned resources."""
from pathlib import Path
import sys
import unittest
from unittest.mock import ANY, MagicMock, call, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tests.owned_migration_history_scenarios import run_migration_history  # noqa: E402


class OwnedMigrationPreconditionTests(unittest.TestCase):
    def test_failed_live_owner_never_opens_connection(self):
        engine = MagicMock()
        live = MagicMock(side_effect=RuntimeError('owner revoked'))
        with patch('socket.socket', side_effect=AssertionError('network forbidden')):
            with self.assertRaisesRegex(RuntimeError, '^owner revoked$'):
                run_migration_history(engine, live)
        engine.connect.assert_not_called()
        engine.begin.assert_not_called()

    def test_nonempty_database_rejected_before_revision_planner(self):
        engine = MagicMock()
        inspector = MagicMock()
        inspector.get_table_names.return_value = ['foreign_table']
        with patch('socket.socket', side_effect=AssertionError('network forbidden')), \
                patch('sqlalchemy.inspect', return_value=inspector), \
                patch('alembic.script.ScriptDirectory.from_config', side_effect=AssertionError('planner must not run')):
            with self.assertRaisesRegex(RuntimeError, '^OWNED_HISTORY_REQUIRES_EMPTY_DATABASE$'):
                run_migration_history(engine, MagicMock())
        engine.begin.assert_not_called()

    def test_alembic_owns_transaction_for_legacy_autocommit_blocks(self):
        from app.database import Base
        import app.models  # noqa: F401
        engine = MagicMock()
        all_tables = set(Base.metadata.tables) | {'alembic_version'}
        auth = {'users', 'browser_families', 'browser_logout_requests', 'browser_sessions'}
        inspector = MagicMock()
        inspector.get_table_names.side_effect = [[], list(all_tables), list(all_tables - auth), list(all_tables)]
        scripts = MagicMock()
        head = '0051_merge_auth_and_reference'
        main = '0050_difficulty_reference_sets'
        auth = '0048_browser_auth'
        parents = {head: (main, auth), auth: '0047_question_processing'}
        scripts.get_current_head.return_value = head
        scripts.get_revision.side_effect = lambda revision: MagicMock(down_revision=parents[revision])
        scripts._downgrade_revs.return_value = [
            MagicMock(revision=MagicMock(revision=revision)) for revision in (head, auth)
        ]
        migration_context = MagicMock()
        migration_context.get_current_heads.side_effect = [(head,), (main,), (head,)]
        environment = MagicMock()
        with patch('socket.socket', side_effect=AssertionError('network forbidden')), \
                patch('sqlalchemy.inspect', return_value=inspector), \
                patch('alembic.script.ScriptDirectory.from_config', return_value=scripts), \
                patch('alembic.migration.MigrationContext.configure', return_value=migration_context), \
                patch('alembic.autogenerate.compare_metadata', return_value=[]), \
                patch('alembic.runtime.environment.EnvironmentContext', return_value=environment) as context_factory:
            results = run_migration_history(engine, MagicMock())
        self.assertEqual(len(results), 3)
        # engine.begin() would hide the transaction from Alembic, whose legacy
        # autocommit_block() requires its own MigrationContext._transaction.
        engine.begin.assert_not_called()
        self.assertEqual(environment.__enter__.return_value.begin_transaction.call_count, 3)
        target = '0048_browser_auth@0047_question_processing'
        scripts._downgrade_revs.assert_called_once_with(target, (head,))
        self.assertEqual(context_factory.call_args_list, [
            call(ANY, scripts, fn=ANY, destination_rev=revision)
            for revision in (head, target, head)
        ])

    def test_real_planner_preserves_the_other_branch(self):
        from alembic.config import Config
        from alembic.script import ScriptDirectory

        config = Config()
        config.set_main_option('script_location', str(Path(__file__).resolve().parents[1] / 'alembic'))
        scripts = ScriptDirectory.from_config(config)
        head = '0051_merge_auth_and_reference'
        self.assertIn(head, {rev.revision for rev in scripts.walk_revisions(head=scripts.get_current_head())})
        with patch('socket.socket', side_effect=AssertionError('network forbidden')):
            auth_add = scripts._upgrade_revs(head, ('0050_difficulty_reference_sets',))
            main_add = scripts._upgrade_revs(head, ('0048_browser_auth',))
            auth_remove = scripts._downgrade_revs('0048_browser_auth@0047_question_processing', (head,))
        self.assertEqual([step.revision.revision for step in auth_add], ['0048_browser_auth', head])
        self.assertEqual([step.revision.revision for step in main_add], [
            '0048_paper_composer', '0049_composed_papers', '0050_difficulty_reference_sets', head,
        ])
        self.assertEqual([step.revision.revision for step in auth_remove], [head, '0048_browser_auth'])

    def test_revision_drift_rejected_before_migrations(self):
        engine = MagicMock()
        inspector = MagicMock()
        inspector.get_table_names.return_value = []
        scripts = MagicMock()
        scripts.get_current_head.return_value = 'future_revision'
        with patch('socket.socket', side_effect=AssertionError('network forbidden')), \
                patch('sqlalchemy.inspect', return_value=inspector), \
                patch('alembic.script.ScriptDirectory.from_config', return_value=scripts):
            with self.assertRaisesRegex(RuntimeError, '^OWNED_HISTORY_REVISION_CONTRACT_CHANGED$'):
                run_migration_history(engine, MagicMock())
        engine.begin.assert_not_called()
        scripts._upgrade_revs.assert_not_called()


if __name__ == '__main__':
    unittest.main()
