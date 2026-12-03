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
    auth_head = '0048_browser_auth'
    auth_parent = '0047_question_processing'
    main_head = '0050_difficulty_reference_sets'
    auth_only_target = f'{auth_head}@{auth_parent}'
    if (head != '0051_merge_auth_and_reference'
            or scripts.get_revision(head).down_revision != (main_head, auth_head)
            or scripts.get_revision(auth_head).down_revision != auth_parent
            or [step.revision.revision for step in scripts._downgrade_revs(auth_only_target, (head,))]
            != [head, auth_head]):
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
    # A bare 0047 destination would downgrade both branches. Remove only auth
    # and require the unrelated main branch and its table set to remain intact.
    migrate(auth_only_target, downgrade=True)
    live()
    with engine.connect() as connection:
        if MigrationContext.configure(connection).get_current_heads() != (main_head,):
            raise RuntimeError('OWNED_HISTORY_DOWNGRADE_WRONG_HEAD')
        auth_tables = {'users', 'browser_families', 'browser_logout_requests', 'browser_sessions'}
        expected = (set(Base.metadata.tables) | {'alembic_version'}) - auth_tables
        if set(inspect(connection).get_table_names(schema='public')) != expected:
            raise RuntimeError('OWNED_HISTORY_DOWNGRADE_UNEXPECTED_TABLES')
    migrate(head)
    verify_head()
    return [
        'merged revision graph base-to-head and all-model schema comparison',
        'versioned auth-only downgrade preserves main revision and non-auth tables',
        'versioned auth re-upgrade to merged head and all-model schema comparison',
    ]
