"""Precondition checks only; migrations run separately on new owned resources."""
from pathlib import Path
import sys
import unittest
from unittest.mock import MagicMock, patch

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
        scripts.get_current_head.return_value = '0048_browser_auth'
        scripts.get_revision.return_value.down_revision = '0047_question_processing'
        migration_context = MagicMock()
        migration_context.get_current_heads.side_effect = [
            ('0048_browser_auth',), ('0047_question_processing',), ('0048_browser_auth',),
        ]
        environment = MagicMock()
        with patch('socket.socket', side_effect=AssertionError('network forbidden')), \
                patch('sqlalchemy.inspect', return_value=inspector), \
                patch('alembic.script.ScriptDirectory.from_config', return_value=scripts), \
                patch('alembic.runtime.environment.EnvironmentContext', return_value=environment), \
                patch('alembic.migration.MigrationContext.configure', return_value=migration_context), \
                patch('alembic.autogenerate.compare_metadata', return_value=[]):
            results = run_migration_history(engine, MagicMock())
        self.assertEqual(len(results), 3)
        # engine.begin() would hide the transaction from Alembic, whose legacy
        # autocommit_block() requires its own MigrationContext._transaction.
        engine.begin.assert_not_called()
        self.assertEqual(environment.__enter__.return_value.begin_transaction.call_count, 3)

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
