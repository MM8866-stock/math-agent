"""Container-only parity provisioning/readback; never imports pytest or app settings."""
import json
import os
from pathlib import Path
import sys

from . import env_seed
from . import review_seed
from .model import ToolError
from .test_build_identity import encoded, sha
from .test_java_contract import artifact

DATABASE = 'questionbank_parity'
USER = 'parity_java_read'
# 生产等价的应用角色：与 IT 的 test_java_app 同口径（全部 public 表 SELECT，被测写路径上
# 真实加锁的表才有 UPDATE）；只读角色继续供验证/零写读回与 python-rpc 服务使用。
APPLICATION_USER = 'parity_java_app'
# `question_detail`/`candidate_for_mutation`/`lock_question_embedding_purpose`/
# `validate_question_figures` 的 `SELECT … FOR UPDATE` 目标；PostgreSQL 的行锁需要 UPDATE 权限。
LOCK_TABLES = ('import_jobs', 'papers', 'questions', 'model_purpose_controls',
               'processing_artifacts', 'review_policies', 'question_candidates',
               'paper_questions')
# 容器内夹具目录、各 profile 的固定文件名与唯一 storage 根；默认集仍是 papers.json。
FIXTURE_ROOT = Path('/workspace/tools/migration_parity/fixtures')
FIXTURES = {'papers-v1': 'papers.json', 'papers-read-v2': 'papers-read-v2.json',
            'stage1-rpc-v1': 'stage1-rpc-v1.json', 'questions-v1': 'questions.json',
            'stage2-edit-v1': 'stage2-edit.json',
            'stage2-policy-v1': 'stage2-policy.json',
            'stage2-assets-v1': 'stage2-assets.json',
            'stage2-delete-v1': 'stage2-delete.json',
            'stage2-zjw-review-v1': 'stage2-zjw-review.json',
            'stage2-review-read-v1': 'stage2-review-read.json',
            'stage2-review-quarantine-v1': 'stage2-review-quarantine.json',
            'stage2-review-unbound-v1': 'stage2-review-unbound.json',
            'stage2-review-write-v1': 'stage2-review-write.json'}
PROFILES = tuple(FIXTURES)
STORAGE = Path('/workspace/backend/storage')


def require(value):
    """断言条件为真，否则抛 JAVA_PARITY_READBACK_REFUSED。"""
    if not value:
        raise ToolError('JAVA_PARITY_READBACK_REFUSED')


def connect(owner=False):
    """按 owner 选择 postgres 或只读角色，连接容器内的 questionbank_parity。"""
    import psycopg2
    return psycopg2.connect(host='db', port=5432, dbname=DATABASE,
                           user='postgres' if owner else USER,
                           password=os.environ['PGPASSWORD' if owner else 'PARITY_READ_PASSWORD'],
                           connect_timeout=5)


def provision(profile='papers-v1'):
    """创建只读与应用角色并收紧库/表权限，再按 profile 载入对应夹具数据。"""
    # 未知 profile 在任何授权或写入之前就拒绝，失败不留半套权限。
    require(profile in PROFILES)
    import psycopg2
    from psycopg2 import sql
    with connect(True) as connection, connection.cursor() as cursor:
        cursor.execute('SELECT current_database(),current_user')
        require(cursor.fetchone() == (DATABASE, 'postgres'))
        for role, variable in ((USER, 'PARITY_READ_PASSWORD'), (APPLICATION_USER, 'PARITY_APP_PASSWORD')):
            cursor.execute(sql.SQL('CREATE ROLE {} LOGIN NOINHERIT PASSWORD {}').format(
                sql.Identifier(role), sql.Literal(os.environ[variable])))
        cursor.execute('SELECT datname FROM pg_database')
        for (name,) in cursor.fetchall():
            cursor.execute(sql.SQL('REVOKE ALL ON DATABASE {} FROM PUBLIC').format(sql.Identifier(name)))
        cursor.execute('REVOKE CREATE ON SCHEMA public FROM PUBLIC')
        for role in (USER, APPLICATION_USER):
            cursor.execute(sql.SQL('GRANT CONNECT ON DATABASE questionbank_parity TO {}').format(sql.Identifier(role)))
            cursor.execute(sql.SQL('GRANT USAGE ON SCHEMA public TO {}').format(sql.Identifier(role)))
            cursor.execute(sql.SQL('GRANT SELECT ON ALL TABLES IN SCHEMA public TO {}').format(sql.Identifier(role)))
        # 行锁所需写权限：对齐 Python `candidate_for_mutation` 与 `question_detail` 的
        # `SELECT … FOR UPDATE`；不给 INSERT/DELETE/TRUNCATE/DDL，其余写权限继续由服务器 ACL 拒绝。
        for table in LOCK_TABLES:
            cursor.execute(sql.SQL('GRANT UPDATE ON TABLE public.{} TO {}').format(
                sql.Identifier(table), sql.Identifier(APPLICATION_USER)))
    # 夹具字节与 runner 的 IT 路径同源：同一目录、同一文件、同一 seed 实现。
    fixture = json.loads((FIXTURE_ROOT / FIXTURES[profile]).read_text())
    with psycopg2.connect(host='db', dbname=DATABASE, user='postgres',
                          password=os.environ['PGPASSWORD']) as connection:
        return env_seed.seed(connection, STORAGE, fixture)


def physical():
    """Byte readback is independent of jar's self-report and image labels."""
    root = Path('/workspace')
    manifest = json.loads((root / 'parity-source.json').read_text())
    observed = {}
    for name in manifest:
        path = root / name
        require(not path.is_symlink() and path.is_relative_to(root) and '..' not in path.parts)
        observed[name] = sha(path.read_bytes())
    require(observed == manifest)
    return dict(**artifact(), source_sha256=sha(encoded(observed)))


def readback(profile='papers-v1'):
    """papers 集走原投影；其余集交各自独立的前态读回。"""
    if profile == 'stage1-rpc-v1':
        from . import rpc_seed
        with connect() as connection:
            document = rpc_seed.readback(connection, rpc_seed.fixture())
        document.update(physical())
        return document
    if profile in ('questions-v1', 'stage2-edit-v1'):
        # 与 runner 的 IT 路径同一份夹具、同一读回函数；库头按单数投影。
        from . import questions_seed
        with connect() as connection:
            document = questions_seed.readback(connection, STORAGE,
                                               questions_seed.fixture(profile))
        heads = document.pop('schema_heads')
        require(type(heads) is list and len(heads) == 1)
        document['schema_head'] = heads[0]
        document.update(physical())
        return document
    if profile == 'stage2-policy-v1':
        from . import policy_seed
        with connect() as connection:
            document = policy_seed.readback(connection, STORAGE, policy_seed.fixture())
        heads = document.pop('schema_heads')
        require(type(heads) is list and len(heads) == 1)
        document['schema_head'] = heads[0]
        document.update(physical())
        return document
    if profile == 'stage2-zjw-review-v1':
        from . import zjw_review_seed
        with connect() as connection:
            document = zjw_review_seed.readback(connection, STORAGE, zjw_review_seed.fixture())
        heads = document.pop('schema_heads')
        require(type(heads) is list and len(heads) == 1)
        document['schema_head'] = heads[0]
        document.update(physical())
        return document
    if profile == 'stage2-delete-v1':
        from . import deletion_seed
        with connect() as connection:
            document = deletion_seed.readback(connection, STORAGE, deletion_seed.fixture())
        heads = document.pop('schema_heads')
        require(type(heads) is list and len(heads) == 1)
        document['schema_head'] = heads[0]
        document.update(physical())
        return document
    if profile == 'stage2-assets-v1':
        from . import assets_seed
        with connect() as connection:
            document = assets_seed.readback(connection, STORAGE, assets_seed.fixture())
        heads = document.pop('schema_heads')
        require(type(heads) is list and len(heads) == 1)
        document['schema_head'] = heads[0]
        document.update(physical())
        return document
    if profile in review_seed.PROFILES:
        # 与 runner 的 IT 路径同一份夹具、同一读回函数；库头按单数投影。
        with connect() as connection:
            document = review_seed.readback(connection, STORAGE, review_seed.fixture(profile))
        heads = document.pop('schema_heads')
        require(type(heads) is list and len(heads) == 1)
        document['schema_head'] = heads[0]
        document.update(physical())
        return document
    from psycopg2 import sql
    with connect() as connection, connection.cursor() as cursor:
        cursor.execute('SELECT current_database(),current_user,version_num FROM alembic_version')
        rows = cursor.fetchall()
        require(len(rows) == 1 and rows[0][:2] == (DATABASE, USER))
        head = rows[0][2]
        cursor.execute('SELECT rolsuper,rolcreatedb,rolcreaterole,rolreplication,rolbypassrls,rolinherit '
                       'FROM pg_roles WHERE rolname=current_user')
        require(cursor.fetchone() == (False,) * 6)
        cursor.execute('SELECT count(*) FROM pg_auth_members WHERE member=(SELECT oid FROM pg_roles WHERE rolname=current_user)')
        require(cursor.fetchone() == (0,))
        cursor.execute("SELECT count(*) FROM pg_database WHERE "
                       "(datname <> current_database() AND has_database_privilege(current_user,oid,'CONNECT')) "
                       "OR has_database_privilege(current_user,oid,'CREATE,TEMP')")
        require(cursor.fetchone() == (0,))
        cursor.execute("SELECT count(*) FROM pg_namespace WHERE nspname !~ '^pg_' AND "
                       "nspname <> 'information_schema' AND has_schema_privilege(current_user,oid,'CREATE')")
        require(cursor.fetchone() == (0,))
        cursor.execute("SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace "
                       "WHERE n.nspname !~ '^pg_' AND n.nspname <> 'information_schema' AND "
                       "c.relkind IN ('r','p','v','m','f') AND (has_table_privilege(current_user,c.oid,'INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER') "
                       "OR has_any_column_privilege(current_user,c.oid,'INSERT,UPDATE,REFERENCES'))")
        require(cursor.fetchone() == (0,))
        cursor.execute("SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE "
                       "n.nspname !~ '^pg_' AND c.relkind='S' AND has_sequence_privilege(current_user,c.oid,'USAGE,UPDATE')")
        require(cursor.fetchone() == (0,))
        cursor.execute("SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace WHERE "
                       "n.nspname !~ '^pg_' AND p.prosecdef AND has_function_privilege(current_user,p.oid,'EXECUTE')")
        require(cursor.fetchone() == (0,))
        cursor.execute("SELECT tablename FROM pg_tables WHERE schemaname='public' ORDER BY tablename")
        tables = {}
        for (table,) in cursor.fetchall():
            cursor.execute(sql.SQL('SELECT row_to_json(t)::text FROM public.{} t ORDER BY row_to_json(t)::text').format(sql.Identifier(table)))
            tables[table] = sha(encoded(cursor.fetchall()))
        # Server-side rejection, not merely a client configuration convention.
        cursor.execute('SAVEPOINT readonly_check')
        try:
            cursor.execute("INSERT INTO papers(id) VALUES ('99999999-9999-4999-8999-999999999999')")
        except Exception as exc:
            require(getattr(exc, 'pgcode', None) == '42501')
        else:
            raise ToolError('JAVA_PARITY_WRITE_ALLOWED')
        finally:
            cursor.execute('ROLLBACK TO SAVEPOINT readonly_check')
    storage = STORAGE
    files = {}
    for path in sorted(storage.rglob('*')):
        require(not path.is_symlink())
        if path.is_file():
            files[str(path.relative_to(storage))] = sha(path.read_bytes())
    return dict(database=DATABASE, user=USER, schema_head=head, tables=tables, files=files,
                insert_sqlstate='42501', **physical())


def main():
    """按命令行 seed/artifact/readback 分发；任何失败只输出固定代码并返回 2。"""
    try:
        command = sys.argv[1]
        require(sys.argv[1:] in (["seed"], ["seed", "papers-read-v2"], ["seed", "stage1-rpc-v1"],
                                 ["seed", "questions-v1"], ["seed", "stage2-edit-v1"],
                                 ["artifact"], ["readback"],
                                 ["readback", "stage1-rpc-v1"], ["readback", "questions-v1"],
                                 ["readback", "stage2-edit-v1"],
                                 ["seed", "stage2-policy-v1"], ["readback", "stage2-policy-v1"])
                or (len(sys.argv) == 3 and sys.argv[1] in ("seed", "readback")
                    and sys.argv[2] in review_seed.PROFILES))
        result = (provision(sys.argv[2] if len(sys.argv) == 3 else 'papers-v1') if command == 'seed'
                  else physical() if command == 'artifact'
                  else readback(sys.argv[2] if len(sys.argv) == 3 else 'papers-v1'))
        require(result is not None)
        print(json.dumps(result, sort_keys=True))
    except Exception:
        print('JAVA_PARITY_READBACK_REFUSED', file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
