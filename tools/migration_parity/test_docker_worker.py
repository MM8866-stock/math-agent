"""Private container worker. No public DSN or shell execution interface."""
import contextlib
import io
import json
import os
from pathlib import Path
import sys

ROOT = Path('/workspace')
BACKEND = ROOT / 'backend'


def retention_runner(request):
    """该请求是否为保留期测试：python-test 且 args 选中保留期测试文件。

    纯判定，不读凭证也不碰资源；``prepare_request`` 与 ``apply_retention_environment``
    都以它作为唯一前提，因此「只有这一个测试能拿到维护口令」只在一处定义。
    """
    from tools.migration_parity.test_env_policy import METRICS_RETENTION_TEST
    return (request.get('runner') == 'python-test' and type(request.get('args')) is list
            and METRICS_RETENTION_TEST in request['args'])


def apply_retention_environment(request):
    """把维护口令放进**本进程环境**供保留期测试读取；返回 None，绝不回传口令。

    只有 ``retention_runner`` 为真的请求才会设置该键；口令不进入 ``arm`` 的引导配置
    （键集闭合），也不出现在任何结果 JSON 或日志里。
    """
    if retention_runner(request):
        os.environ['METRICS_MAINTENANCE_PASSWORD'] = request['maintenance_password']


def prepare_request(request):
    """校验请求字段与凭证，返回隔离进程的配置字典；cleanup-preflight 只做只读检查。"""
    from tools.migration_parity.test_env_policy import (
        checked_args, fields, require, text, validate_cleanup_manifest,
    )
    extra = ' build_identity' if request.get('manifest', {}).get('format_version', 0) >= 2 else ''
    # 维护口令是保留期测试的专属执行授权：只有 python-test 精确选择该文件时字段才存在，
    # 其余任何 runner 带此字段都在字段闭包处被拒（不是「忽略」，是拒绝）。
    retention = retention_runner(request)
    fields(request, 'manifest credentials runner args slot' + extra
           + (' maintenance_password' if retention else ''))
    require(request['slot'] in ('python', 'java'))
    runner = request['runner']
    if retention:
        # 维护角色只建立在 questionbank_test（python 槽位）；口令形状与派生源一致。
        require(request['slot'] == 'python')
        text(request['maintenance_password'], '[a-f0-9]{64}')
    if runner in ('preflight', 'cleanup-preflight'):
        require(type(request['args']) is list and request['args'] == [])
    else:
        checked_args(runner, request['args'])
    if runner == 'cleanup-preflight':
        # Readback only. Do not initialize backend settings, arm bootstrap, or
        # turn an expired contract into a renewed execution grant.
        manifest = validate_cleanup_manifest(request['manifest'])
        credentials = request['credentials']
        fields(credentials, 'run_id username password jwt_secret')
        require(credentials['run_id'] == manifest['run_id'])
        require(credentials['username'] == 'test_' + request['slot'])
        require(credentials['username'] in manifest['databases']['allowed_users'])
        text(credentials['password'], r'[a-f0-9]{48}')
        text(credentials['jwt_secret'], r'[a-f0-9]{64}')
        return None
    from backend.tests.isolated_bootstrap import Credentials, settings_values
    return settings_values(request['manifest'], Credentials(**request['credentials']))


def verify_build(request, root):
    """Read image bytes, not a manifest echo; v1 is legacy cleanup only."""
    from tools.migration_parity import test_build_identity as build
    from tools.migration_parity.test_env_policy import fields, require
    if request['manifest']['format_version'] == 1:
        require(request['runner'] == 'cleanup-preflight')
        return None
    expected = build.validate(request['build_identity'])
    for key in ('head', 'dirty_sha256', 'build_recipe_sha256'):
        require(request['manifest'][key] == expected[key])
    from tools.migration_parity.test_docker_state import pairs
    raw = build._read(root, 'test-build-identity.json')
    stored = json.loads(raw, object_pairs_hook=pairs)
    fields(stored, 'identity inputs')
    require(stored['identity'] == {k: v for k, v in expected.items() if k != 'build_context_sha256'})
    files = build.inputs(root)
    actual = {name: build.sha(data) for name, data in files.items()}
    require(actual == stored['inputs'] and build.sha(build.encoded(actual)) == expected['source_sha256'])
    files['Dockerfile'] = build._read(root, 'Dockerfile')
    require(build.sha(files['Dockerfile']) == expected['build_recipe_sha256'])
    files['test-build-identity.json'] = raw
    from tools.migration_parity.test_docker_image import pack
    require(build.sha(pack(files)) == expected['build_context_sha256'])
    return dict(stored['identity'], build_context_sha256=expected['build_context_sha256'])


@contextlib.contextmanager
def _readback_cursor(connection):
    """psycopg2 的事务退出不关闭会话；进入下一阶段前还要释放本次预检连接。"""
    with contextlib.closing(connection), connection, connection.cursor() as cursor:
        yield cursor


def main():
    """读一次性请求、隔离环境后按 runner 执行预检/建库/测试/静态检查，失败返回 2。"""
    request = None
    try:
        raw = sys.stdin.buffer.read(65537)
        if len(raw) > 65536:
            raise ValueError
        request = json.loads(raw)
        os.environ.clear()
        os.environ.update(PYTEST_DISABLE_PLUGIN_AUTOLOAD='1', HOME='/tmp', TMPDIR='/tmp')
        sys.path.insert(0, str(ROOT))
        sys.path.insert(0, str(BACKEND))
        os.chdir(BACKEND)
        manifest = request['manifest']
        values = prepare_request(request)
        build_readback = verify_build(request, ROOT)
        if values is not None:
            from app._isolated_settings import arm
            os.environ.update(values)
            arm(values)
            # 维护口令只注入本进程环境，供保留期测试读取；它不进入 arm 的引导配置
            # （键集闭合），也不出现在任何结果 JSON 里。prepare_request 已保证只有
            # python-test 精确选择该文件时才允许这个字段存在。
            apply_retention_environment(request)
        import psycopg2
        db = manifest['databases']
        credentials = request['credentials']

        def connection(name):
            return psycopg2.connect(host=db['host'], port=db['port'], dbname=name,
                                    user=credentials['username'], password=credentials['password'],
                                    connect_timeout=5)

        result = {'slots': {}, 'build_readback': build_readback}
        # New physical connections, never a pooled identity assertion.
        if request['slot'] not in ('python', 'java'):
            raise ValueError
        names = (db['base'], db['python_test']) if request['slot'] == 'python' else (db['java_test'],)
        for name in names:
            with _readback_cursor(connection(name)) as cursor:
                cursor.execute('SELECT current_database(),current_user')
                identity = cursor.fetchone()
                if identity != (name, credentials['username']):
                    raise ValueError
                cursor.execute('SELECT rolsuper,rolcreatedb,rolcreaterole FROM pg_roles WHERE rolname=current_user')
                if any(cursor.fetchone()):
                    raise ValueError
                cursor.execute("SELECT to_regclass('public.alembic_version')")
                head = None
                if cursor.fetchone()[0]:
                    cursor.execute('SELECT version_num FROM public.alembic_version')
                    rows = cursor.fetchall()
                    head = rows[0][0] if len(rows) == 1 else None
                cursor.execute("SELECT count(*) FROM pg_tables WHERE schemaname='public'")
                empty = cursor.fetchone()[0] == 0
                result['slots'][name] = {'database': identity[0], 'user': identity[1], 'head': head,
                                        'schema_empty': empty}
        forbidden = db['java_test'] if request['slot'] == 'python' else db['python_test']
        try:
            unexpected = connection(forbidden)
        except psycopg2.OperationalError:
            pass
        else:
            unexpected.close()
            raise ValueError
        result['cross_slot_denied'] = True
        import redis
        client = redis.Redis(host=manifest['redis']['resource_id'], port=6379,
                             db=manifest['redis']['db'], socket_timeout=5)
        if not client.ping() or client.get(manifest['redis']['prefix'] + 'owner') != manifest['run_id'].encode():
            raise ValueError
        marker = Path(manifest['storage']['root']) / '.runtime-id'
        if marker.read_text() != manifest['run_id']:
            raise ValueError
        result['redis_owner'] = result['storage_owner'] = manifest['run_id']
        runner, args = request['runner'], request['args']
        if runner in ('preflight', 'cleanup-preflight'):
            for name, identity in result['slots'].items():
                if identity['head'] != db['schema_head'] and not (
                        name == db['python_test'] and identity['head'] is None and identity['schema_empty']):
                    raise ValueError
            print(json.dumps(result))
            return 0
        from tools.migration_parity.test_env_policy import checked_args
        checked_args(runner, args)
        if runner == 'python-alembic':
            from alembic.config import Config
            from alembic import command
            from alembic.script import ScriptDirectory
            from sqlalchemy.engine import make_url
            expected = ScriptDirectory.from_config(Config('alembic.ini')).get_current_head()
            for name in result['slots']:
                config = Config('alembic.ini', stdout=io.StringIO())
                url = make_url(values['DATABASE_URL_SYNC']).set(database=name).render_as_string(hide_password=False)
                config.set_main_option('sqlalchemy.url', url.replace('%', '%%'))
                with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                    if args == ['upgrade', 'head']:
                        command.upgrade(config, 'head')
                    elif args == ['check']:
                        command.check(config)
                    else:
                        command.heads(config)
                with _readback_cursor(connection(name)) as cursor:
                    cursor.execute('SELECT version_num FROM public.alembic_version')
                    if cursor.fetchall() != [(expected,)]:
                        raise ValueError
                result['slots'][name]['head'] = expected
                result['slots'][name]['schema_empty'] = False
            print(json.dumps(result))
            return 0
        if runner == 'python-test':
            from backend.tests.isolated_bootstrap import pytest_arguments, check_report
            import pytest
            report = Path('/tmp/results.xml')
            report.unlink(missing_ok=True)
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                code = int(pytest.main(pytest_arguments(args, report)))
            try:
                check_report(report, code)
            except Exception:
                from tools.migration_parity.test_diagnostics import pytest_failure, request_secrets
                pytest_failure(report, code, request_secrets(request))
                raise
            import xml.etree.ElementTree as ET
            result['tests'] = sum(int(s.attrib['tests']) for s in ET.parse(report).getroot().iter('testsuite'))
            result['skipped'] = 0
            print(json.dumps(result))
            return 0
        if runner == 'python-lint':
            import subprocess
            completed = subprocess.run([sys.executable, '-m', 'ruff', 'check', '--no-cache', 'app/'],
                                       capture_output=True)
            if completed.returncode:
                raise ValueError
            print(json.dumps({'lint': 'ok'}))
            return 0
        raise ValueError
    except Exception as error:
        print('TEST_DOCKER_WORKER_REFUSED', file=sys.stderr)
        with contextlib.suppress(Exception):
            sys.path.insert(0, str(ROOT))
            from tools.migration_parity.test_diagnostics import worker_failure
            worker_failure(error, request)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
