"""Opt-in full-history checks, called ONLY by the guarded owned-resource runner.

No URL/engine creation, app environment bootstrap, standalone entry point or
pytest collection. The caller supplies its already guarded engine and live-owner
check. Alembic's environment script is intentionally NOT loaded: it creates its
own engine from config. This uses the pinned Alembic revision planner with the
supplied verified connection instead. No snapshots authorize connections here.
"""
from pathlib import Path


def run_migration_history(engine, live) -> list[str]:
    from alembic.autogenerate import compare_metadata
    from alembic.config import Config
    from alembic.migration import MigrationContext
    from alembic.runtime.environment import EnvironmentContext
    from alembic.script import ScriptDirectory
    from sqlalchemy import inspect
    from app.database import Base
    import app.models  # noqa: F401 - complete model registration

    live()
    with engine.connect() as connection:
        if inspect(connection).get_table_names(schema='public'):
            raise RuntimeError('OWNED_HISTORY_REQUIRES_EMPTY_DATABASE')
    config = Config()
    config.set_main_option('script_location', str(Path(__file__).resolve().parents[1] / 'alembic'))
    scripts = ScriptDirectory.from_config(config)
    head = scripts.get_current_head()
    if head != '0048_browser_auth' or scripts.get_revision(head).down_revision != '0047_question_processing':
        raise RuntimeError('OWNED_HISTORY_REVISION_CONTRACT_CHANGED')

    def migrate(destination, *, downgrade=False):
        # Match pinned Alembic command.upgrade/downgrade's revision planning,
        # but never call env.py or construct an engine from a URL.
        planner = scripts._downgrade_revs if downgrade else scripts._upgrade_revs

        def revisions(current, _context):
            return planner(destination, current)

        live()
        with EnvironmentContext(config, scripts, fn=revisions, destination_rev=destination) as environment:
            # Alembic must own this transaction: legacy revisions use
            # autocommit_block(), which commits/restarts its tracked transaction.
            with engine.connect() as connection:
                live()
                environment.configure(connection=connection, target_metadata=Base.metadata, compare_type=True)
                with environment.begin_transaction():
                    environment.run_migrations()

    def verify_head():
        live()
        with engine.connect() as connection:
            context = MigrationContext.configure(connection, opts={'compare_type': True})
            if context.get_current_heads() != (head,):
                raise RuntimeError('OWNED_HISTORY_WRONG_HEAD')
            if compare_metadata(context, Base.metadata):
                raise RuntimeError('OWNED_HISTORY_MODEL_SCHEMA_DIFFERENCE')
            expected = set(Base.metadata.tables) | {'alembic_version'}
            if set(inspect(connection).get_table_names(schema='public')) != expected:
                raise RuntimeError('OWNED_HISTORY_UNEXPECTED_TABLES')

    migrate(head)
    verify_head()
    migrate('0047_question_processing', downgrade=True)
    with engine.connect() as connection:
        if MigrationContext.configure(connection).get_current_heads() != ('0047_question_processing',):
            raise RuntimeError('OWNED_HISTORY_DOWNGRADE_WRONG_HEAD')
        if set(inspect(connection).get_table_names(schema='public')) & {
            'users', 'browser_families', 'browser_logout_requests', 'browser_sessions',
        }:
            raise RuntimeError('OWNED_HISTORY_DOWNGRADE_RETAINED_AUTH_TABLES')
    migrate(head)
    verify_head()
    return [
        'full revision graph base-to-head and all-model schema comparison',
        'versioned auth downgrade to 0047 with auth tables removed',
        'versioned auth re-upgrade to head and all-model schema comparison',
    ]
