"""Docker adapter for the unified test_environment CLI (legacy CLI retained).

No implicit daemon, existing resource adoption, host ports, bind mounts, prune or
compose down. The v3 envelope journals exact physical objects and build identity.
operations remain fail-closed for inspected recovery, never auto-expire a lease.
"""
import argparse
import base64
import hashlib
import hmac
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import time
import tempfile

from .model import ToolError
from .test_env_io import directory, lease
from .test_env_policy import (METRICS_RETENTION_TEST, check_fixture_profile, checked_args,
                              check_profile, require, required_fixture, text, validate_manifest)
from .test_docker_image import image_context, verify_unchanged
from . import test_docker_state as state_io

ROOT = Path(__file__).resolve().parents[2]


class Docker:
    """Docker 适配器：命令都走显式 DOCKER_HOST，并限制输出大小。"""
    def __init__(self, host=None):
        selected = os.environ.get('DOCKER_HOST', '')
        require(not os.environ.get('DOCKER_CONTEXT') and selected.startswith('unix:///'))
        require(not any(c in selected for c in ('\n', '?', '#')))
        require('..' not in Path(selected[7:]).parts)
        require(host is None or host == selected)
        self.host = selected

    def call(self, args, data=None, timeout=120, secret_env=None):
        """执行一条 docker 命令：固定环境变量、限制 stdout 大小，失败抛稳定错误码。"""
        env = {key: os.environ[key] for key in ('PATH', 'HOME') if key in os.environ}
        env['DOCKER_HOST'] = self.host
        if secret_env is not None:
            require(set(secret_env) == {'POSTGRES_PASSWORD'})
            env.update(secret_env)
        try:
            with tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as errors:
                result = subprocess.run(['docker', *args], input=data, env=env,
                                        stdout=output, stderr=errors, timeout=timeout)
                output.seek(0)
                stdout = output.read(8 * 1024 * 1024 + 1)
                from .test_diagnostics import stderr_tail
                diagnostic = stderr_tail(errors)
        except (OSError, subprocess.TimeoutExpired):
            raise ToolError('TEST_DOCKER_DELIVERY_UNKNOWN') from None
        if result.returncode:
            # 只报稳定错误码会让排查变成盲猜：把失败命令与 stderr 一并打出来。
            # 这条打印是排查 create/run 红灯的主要手段，删掉它等于让人回到试错。
            import sys as _sys
            print('DOCKER_FAIL rc=%d args=%r stderr=%s'
                  % (result.returncode, args[:3], diagnostic.strip()), file=_sys.stderr)
            raise ToolError('TEST_DOCKER_COMMAND')
        require(len(stdout) <= 8 * 1024 * 1024)
        return stdout.decode().strip()

    def inspect(self, kind, ident):
        """inspect 单个容器/卷/网络并返回其 JSON 对象。"""
        args = ['inspect', '--type', 'container', ident] if kind == 'container' else [kind, 'inspect', ident]
        result = json.loads(self.call(args), object_pairs_hook=state_io.pairs)
        require(type(result) is list and len(result) == 1)
        return result[0]

    def ids(self, kind):
        """返回某类 Docker 对象的全部 ID 集合。"""
        command = {'container': ['ps', '-aq', '--no-trunc'],
                   'network': ['network', 'ls', '-q', '--no-trunc'],
                   'volume': ['volume', 'ls', '-q']}[kind]
        return set(self.call(command).splitlines())

    def inventory(self, state):
        """按标签核对容器/卷/网络清单与日志绑定完全一致，并逐个复核 inspect 结果。"""
        for kind, command in (('container', ['ps', '-aq', '--no-trunc']),
                              ('volume', ['volume', 'ls', '-q']), ('network', ['network', 'ls', '-q', '--no-trunc'])):
            expected = {b['id'] for b in state['bindings'].values() if b['kind'] == kind}
            # Union of both labels catches an object with one label removed.
            actual = set()
            for label in (state_io.LABEL, state_io.PROJECT):
                actual.update(self.call([*command, '--filter', f'label={label}={state["run_id"]}']).splitlines())
            require(expected == actual)
        for slot, binding in state['bindings'].items():
            state_io.assert_inspect(state, slot, self.inspect(binding['kind'], binding['id']))


def _record(docker, state, fd, slot, ident):
    kind = state_io.SLOTS[slot]
    item = docker.inspect(kind, ident)
    pending = state['pending']
    require(pending is not None and pending['operation'] == 'create' and pending['slot'] == slot)
    labels = item.get('Config', {}).get('Labels') if kind == 'container' else item.get('Labels')
    require(labels.get(state_io.LABEL) == state['run_id'] == labels.get(state_io.PROJECT))
    require(item['Name'].lstrip('/') == pending['name'])
    require(item.get('Image') == pending['image'])
    born = item['CreatedAt' if kind == 'volume' else 'Created']
    require(datetime.fromisoformat(born.replace('Z', '+00:00')) >= datetime.fromisoformat(pending['since']))
    state['bindings'][slot] = dict(id=item['Name'] if kind == 'volume' else item['Id'], kind=kind,
                                  image=item.get('Image') if kind == 'container' else None,
                                  created=item['CreatedAt' if kind == 'volume' else 'Created'])
    state['bindings'][slot]['mounts'] = [dict(volume_id=state['bindings'][volume]['id'],
        destination=destination, read_only=False) for volume, destination in state_io.MOUNTS.get(slot, [])]
    state['pending'] = None
    state_io.write(fd, state_io.STATE, state)



def _create_object(docker, state, fd, slot, command, image=None, secret_env=None):
    require(state['pending'] is None and slot not in state['bindings'])
    state['pending'] = dict(operation='create', slot=slot,
        name=state['run_id'] + ('' if slot == 'network' else '-' + slot), image=image,
        since=datetime.now(timezone.utc).replace(microsecond=0).isoformat())
    state_io.write(fd, state_io.STATE, state)
    ident = docker.call(command, secret_env=secret_env)
    _record(docker, state, fd, slot, ident)


def _resolve_pending(docker, state, fd):
    pending = state['pending']
    if pending is None:
        return
    slot = pending['slot']
    kind = state_io.SLOTS[slot]
    ids = docker.ids(kind)
    if pending['operation'] == 'remove':
        # An interrupted rm is only acknowledged absent by a successful full list.
        if state['bindings'][slot]['id'] not in ids:
            del state['bindings'][slot]
    else:
        matches = []
        for ident in ids:
            item = docker.inspect(kind, ident)
            if item['Name'].lstrip('/') == pending['name']:
                matches.append(ident)
        require(len(matches) <= 1)
        if matches:
            _record(docker, state, fd, slot, matches[0])
    state['pending'] = None
    state_io.write(fd, state_io.STATE, state)

def _contract(state, credentials, profile):
    now = datetime.now(timezone.utc).replace(microsecond=0)
    resources = []
    for slot, kind in (('pg', 'container'), ('redis', 'container'), ('python', 'container'),
                       ('java', 'container'), ('network', 'network'), ('storage', 'volume')):
        resources.append(dict(id=slot, type=kind, runtime_id=state['run_id'], project_label=state['run_id'],
                              network_ids=['network'] if kind == 'container' else [],
                              image_digest=state['bindings'][slot]['image'], mounts=[]))
    identity = state['build_identity']
    from .test_java_contract import EXECUTION
    return validate_manifest(dict(format_version=3, run_id=state['run_id'], profile=profile,
        execution=dict(EXECUTION),
        created_at=now.isoformat(), expires_at=(now + timedelta(days=1)).isoformat(),
        head=identity['head'], dirty_sha256=identity['dirty_sha256'],
        build_recipe_sha256=identity['build_recipe_sha256'], resources=resources,
        databases=dict(base='questionbank', python_test='questionbank_test', java_test='questionbank_java_test',
                       host='pg', port=5432,
                       allowed_users=['test_python', 'test_java', 'test_java_app', 'test_java_read'],
                       schema_head='pending'),
        redis=dict(resource_id='redis', db=1, prefix=state['run_id'] + ':'),
        storage=dict(volume_id='storage', root='/test-storage'),
        targets=[dict(language='java', image_digest=state['bindings']['java']['image'],
                      jar_sha256=state['java_artifact']['jar_sha256'],
                      origin='http://java:18001', role='candidate', auth_bypass=False)],
        credential_file_sha256=state_io.credential_digest(credentials), active_lease_id=None))


def _sql(docker, state, sql):
    # Local socket is inside the exclusively owned PG container; no host DSN.
    return docker.call(['exec', '-i', state['bindings']['pg']['id'], 'psql', '-U', 'postgres',
                        '-v', 'ON_ERROR_STOP=1', '-q'], sql.encode())


def _provision(docker, state, credentials):
    sql = 'REVOKE CONNECT ON DATABASE postgres,template0,template1 FROM PUBLIC;\n'
    for role in ('test_python', 'test_java'):
        password = credentials['python' if role == 'test_python' else 'java']['password']
        sql += f"CREATE ROLE {role} LOGIN PASSWORD '{password}' NOSUPERUSER NOCREATEDB NOCREATEROLE;\n"
    for name, role in (('questionbank', 'test_python'), ('questionbank_test', 'test_python'),
                       ('questionbank_java_test', 'test_java')):
        sql += f'''CREATE DATABASE {name} OWNER {role};
REVOKE CONNECT ON DATABASE {name} FROM PUBLIC;
GRANT CONNECT ON DATABASE {name} TO {role};
\\connect {name}
CREATE SCHEMA extensions;
CREATE EXTENSION vector SCHEMA extensions;
CREATE EXTENSION pg_trgm SCHEMA extensions;
GRANT USAGE ON SCHEMA extensions TO {role};
ALTER ROLE {role} IN DATABASE {name} SET search_path=public,extensions;
'''
    read_password = credentials['java_read']['password']
    application_password = credentials['java_app']['password']
    sql += f'''CREATE ROLE test_java_read LOGIN PASSWORD '{read_password}' NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT;
CREATE ROLE test_java_app LOGIN PASSWORD '{application_password}' NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT;
GRANT CONNECT ON DATABASE questionbank_java_test TO test_java_read;
GRANT CONNECT ON DATABASE questionbank_java_test TO test_java_app;
\\connect questionbank_java_test
REVOKE TEMP ON DATABASE questionbank_java_test FROM PUBLIC;
GRANT USAGE ON SCHEMA public,extensions TO test_java_read;
GRANT USAGE ON SCHEMA public,extensions TO test_java_app;
ALTER ROLE test_java_read IN DATABASE questionbank_java_test SET search_path=public,extensions;
ALTER ROLE test_java_app IN DATABASE questionbank_java_test SET search_path=public,extensions;
ALTER DEFAULT PRIVILEGES FOR ROLE test_java IN SCHEMA public GRANT SELECT ON TABLES TO test_java_read;
ALTER DEFAULT PRIVILEGES FOR ROLE test_java IN SCHEMA public GRANT SELECT ON TABLES TO test_java_app;
'''
    _sql(docker, state, sql)
    docker.call(['exec', state['bindings']['redis']['id'], 'redis-cli', '-n', '1',
                 'SET', state['run_id'] + ':owner', state['run_id']])


# 行锁所需的写权限：与 Python 审核/题目读路径的 `SELECT … FOR UPDATE` 对齐。
# `candidate_for_mutation` 锁 `import_jobs` 与 `papers`，`question_detail` 锁 `questions`；
# S2-03 编辑再锁 `model_purpose_controls`（用途控制）与 `processing_artifacts`（配图校验）。
# PostgreSQL 的 `SELECT … FOR UPDATE` 需要目标表的 UPDATE 权限，因此这些表都必须有 UPDATE。
APPLICATION_LOCK_TABLES = ('import_jobs', 'papers', 'questions', 'files', 'model_purpose_controls',
                           'processing_artifacts', 'review_policies', 'question_candidates',
                           'paper_questions', 'model_providers',
                           'model_provider_revisions', 'model_bindings', 'model_provider_models',
                           'model_call_attempts',
                           # J3-3 组卷网取消发现按批次行加锁后原地更新状态。
                           'import_batches', 'import_batch_items')
# 应用连接在生产是库 owner，能写审计；隔离库按被测写路径最小授予 INSERT。
# S2-03 试卷/题目编辑在被测路径上会追加 audit_events 行并整体替换配图引用行。
APPLICATION_INSERT_TABLES = ('audit_events', 'question_figure_references', 'review_policies',
                             'questions', 'paper_questions', 'question_embeddings',
                             'model_provider_revisions', 'model_providers', 'model_provider_models',
                             'model_bindings',
                             # J3-3 组卷网批次提交新建批次行（非幂等入口）。
                             'import_batches',
                             # J3-3 重处理按指定模式新建子任务行。
                             'import_jobs')
# 题目内容变化时删除该题的旧向量行；配图替换先删旧引用行。
APPLICATION_DELETE_TABLES = ('question_embeddings', 'question_figure_references', 'question_candidates',
                'paper_questions', 'questions', 'processing_artifacts', 'import_split_windows',
                'import_jobs', 'papers', 'files', 'import_batches', 'model_providers',
                'model_bindings', 'embedding_rebuild_jobs', 'embedding_refresh_failures')


def _grant_application_lock(docker, state):
    """只给应用账号补被测写路径需要的行锁/追加/删除权限；不授予 TRUNCATE 与 DDL。"""
    statements = ''.join(f'GRANT UPDATE ON TABLE public.{table} TO test_java_app;\n'
                         for table in APPLICATION_LOCK_TABLES)
    statements += ''.join(f'GRANT INSERT ON TABLE public.{table} TO test_java_app;\n'
                          for table in APPLICATION_INSERT_TABLES)
    statements += ''.join(f'GRANT DELETE ON TABLE public.{table} TO test_java_app;\n'
                          for table in APPLICATION_DELETE_TABLES)
    _sql(docker, state, '\\connect questionbank_java_test\n' + statements)


def _maintenance_password(state, credentials):
    """从本 runtime 独占凭据派生专用口令；不扩持久凭据字段，也不读取日常配置。"""
    require(credentials['python']['run_id'] == state['run_id'])
    text(credentials['python']['password'], r'[a-f0-9]{48}')
    label = ('metrics-maintenance:' + state['run_id']).encode('ascii')
    return hmac.new(bytes.fromhex(credentials['python']['password']), label,
                    hashlib.sha256).hexdigest()


def _worker(docker, state, credentials, runner, args, slot='python'):
    request = dict(manifest=state['contract'], credentials=credentials[slot], runner=runner, args=list(args))
    if runner == 'python-test' and METRICS_RETENTION_TEST in args:
        require(slot == 'python')
        from .metrics_retention_seed import role_statements
        secret = _maintenance_password(state, credentials)
        # run 已完成新物理连接预检；表由 Alembic 建好后才授权，只落 python 测试库。
        _sql(docker, state, role_statements(state['contract']['databases']['python_test'], secret))
        request['maintenance_password'] = secret
    request['slot'] = slot
    if state['format_version'] >= 3:
        request['build_identity'] = state['build_identity']
    ident = state['bindings']['python']['id']
    return json.loads(docker.call(['exec', '-i', ident, 'python', '-I', '-B',
        '/workspace/tools/migration_parity/test_docker_worker.py'], json.dumps(request).encode(), timeout=900))


def _java_worker(docker, state, credentials, runner, args):
    require(state['format_version'] == 4)
    request = dict(manifest=state['contract'], credentials=credentials['java_read'],
                   application_credentials=credentials['java_app'],
                   runner=runner, args=list(args), build_identity=state['build_identity'])
    return json.loads(docker.call(['exec', '-i', state['bindings']['java']['id'], 'python', '-I', '-B',
        '/workspace/tools/migration_parity/test_java_worker.py'], json.dumps(request).encode(), timeout=600))


def _artifact(docker, state):
    code = ("import sys,json; sys.path.insert(0,'/workspace'); "
            "from tools.migration_parity.test_java_contract import artifact; print(json.dumps(artifact()))")
    return json.loads(docker.call(['exec', state['bindings']['java']['id'], 'python', '-I', '-B', '-c', code]))


def _seed_java(docker, state, credentials):
    # The owner alone seeds; the test/application grant remains SELECT-only.
    code = ("import sys,json;sys.path.insert(0,'/workspace');from pathlib import Path;"
            "import psycopg2;from tools.migration_parity import read_seed;"
            "password=json.load(sys.stdin)['password'];"
            "c=psycopg2.connect(host='pg',dbname='questionbank_java_test',user='test_java',password=password);"
            "read_seed.seed(c,Path('/test-storage'),read_seed.fixture());c.close();"
            "c=psycopg2.connect(host='pg',dbname='questionbank_java_test',user='test_java',password=password);"
            "print(json.dumps(read_seed.readback(c,Path('/test-storage'),read_seed.fixture())));c.close()")
    return json.loads(docker.call(['exec', '-i', state['bindings']['java']['id'], 'python', '-I', '-B', '-c', code],
                                 json.dumps({'password': credentials['java']['password']}).encode()))


def _seed_rpc(docker, state, credentials):
    """S1-05 只读 RPC 前态：所有者写入，应用只读角色仍是 SELECT。"""
    code = ("import sys,json;sys.path.insert(0,'/workspace');"
            "from pathlib import Path;import psycopg2;from tools.migration_parity import rpc_seed;"
            "password=json.load(sys.stdin)['password'];"
            "c=psycopg2.connect(host='pg',dbname='questionbank_java_test',user='test_java',password=password);"
            "rpc_seed.seed(c,Path('/test-storage'),rpc_seed.fixture());c.close();"
            "c=psycopg2.connect(host='pg',dbname='questionbank_java_test',user='test_java',password=password);"
            "print(json.dumps(rpc_seed.readback(c,rpc_seed.fixture())));c.close()")
    return json.loads(docker.call(['exec', '-i', state['bindings']['java']['id'], 'python', '-I', '-B', '-c', code],
                                  json.dumps({'password': credentials['java']['password']}).encode()))


def _seed_rpc_batches(docker, state, credentials):
    """保留旧任务前态，追加独立 zjw 批次清单；仅 owner 播种。"""
    code = ("import sys,json;sys.path.insert(0,'/workspace');"
            "from pathlib import Path;import psycopg2;from tools.migration_parity import rpc_batch_seed;"
            "password=json.load(sys.stdin)['password'];fixture=rpc_batch_seed.fixture();"
            "c=psycopg2.connect(host='pg',dbname='questionbank_java_test',user='test_java',password=password);"
            "rpc_batch_seed.seed(c,Path('/test-storage'),fixture);c.close();"
            "c=psycopg2.connect(host='pg',dbname='questionbank_java_test',user='test_java',password=password);"
            "print(json.dumps(rpc_batch_seed.readback(c,fixture)));c.close()")
    return json.loads(docker.call(
        ['exec', '-i', state['bindings']['java']['id'], 'python', '-I', '-B', '-c', code],
        json.dumps({'password': credentials['java']['password']}).encode()))


def _question_seeder(profile):
    """S2-01/S2-03 题目样本：owner 写入固定 UUID、关系、审计、题图与（编辑集）向量后独立读回。"""
    def seed(docker, state, credentials):
        code = ("import sys,json;sys.path.insert(0,'/workspace');from pathlib import Path;"
                "import psycopg2;from tools.migration_parity import questions_seed;"
                "password=json.load(sys.stdin)['password'];"
                "fixture=questions_seed.fixture(%r);" % profile
                + "c=psycopg2.connect(host='pg',dbname='questionbank_java_test',user='test_java',password=password);"
                "questions_seed.seed(c,Path('/test-storage'),fixture);c.close();"
                "c=psycopg2.connect(host='pg',dbname='questionbank_java_test',user='test_java',password=password);"
                "print(json.dumps(questions_seed.readback(c,Path('/test-storage'),fixture)));"
                "c.close()")
        return json.loads(docker.call(
            ['exec', '-i', state['bindings']['java']['id'], 'python', '-I', '-B', '-c', code],
            json.dumps({'password': credentials['java']['password']}).encode()))
    return seed


def _policy_seeder(docker, state, credentials):
    """S2-06 审核策略前态：不写业务行，owner 只确认库为空且用途控制行齐备。"""
    code = ("import sys,json;sys.path.insert(0,'/workspace');from pathlib import Path;"
            "import psycopg2;from tools.migration_parity import policy_seed;"
            "password=json.load(sys.stdin)['password'];"
            "c=psycopg2.connect(host='pg',dbname='questionbank_java_test',user='test_java',password=password);"
            "policy_seed.seed(c,Path('/test-storage'),policy_seed.fixture());c.close();"
            "c=psycopg2.connect(host='pg',dbname='questionbank_java_test',user='test_java',password=password);"
            "print(json.dumps(policy_seed.readback(c,Path('/test-storage'),policy_seed.fixture())));"
            "c.close()")
    return json.loads(docker.call(
        ['exec', '-i', state['bindings']['java']['id'], 'python', '-I', '-B', '-c', code],
        json.dumps({'password': credentials['java']['password']}).encode()))


def _review_seeder(profile):
    """按绑定前态选择夹具集；同一个 review_seed 实现，只换 profile。"""
    def seed(docker, state, credentials):
        code = ("import sys,json;sys.path.insert(0,'/workspace');from pathlib import Path;"
                "import psycopg2;from tools.migration_parity import review_seed;"
                "password=json.load(sys.stdin)['password'];"
                "fixture=review_seed.fixture(%r);" % profile
                + "c=psycopg2.connect(host='pg',dbname='questionbank_java_test',user='test_java',password=password);"
                "review_seed.seed(c,Path('/test-storage'),fixture);c.close();"
                "c=psycopg2.connect(host='pg',dbname='questionbank_java_test',user='test_java',password=password);"
                "print(json.dumps(review_seed.readback(c,Path('/test-storage'),fixture)));"
                "c.close()")
        return json.loads(docker.call(
            ['exec', '-i', state['bindings']['java']['id'], 'python', '-I', '-B', '-c', code],
            json.dumps({'password': credentials['java']['password']}).encode()))
    return seed


def _assets_seeder(docker, state, credentials):
    """S2-08 资产前态：owner 生成固定 PNG 字节并写文件/产物/题图关联行后独立读回。"""
    code = ("import sys,json;sys.path.insert(0,'/workspace');from pathlib import Path;"
            "import psycopg2;from tools.migration_parity import assets_seed;"
            "password=json.load(sys.stdin)['password'];"
            "fixture=assets_seed.fixture();"
            "c=psycopg2.connect(host='pg',dbname='questionbank_java_test',user='test_java',password=password);"
            "assets_seed.seed(c,Path('/test-storage'),fixture);c.close();"
            "c=psycopg2.connect(host='pg',dbname='questionbank_java_test',user='test_java',password=password);"
            "print(json.dumps(assets_seed.readback(c,Path('/test-storage'),fixture)));"
            "c.close()")
    return json.loads(docker.call(
        ['exec', '-i', state['bindings']['java']['id'], 'python', '-I', '-B', '-c', code],
        json.dumps({'password': credentials['java']['password']}).encode()))


def _deletion_seeder(docker, state, credentials):
    """S2-07 删除前态：owner 写三张试卷与共享题引用后独立读回。"""
    code = ("import sys,json;sys.path.insert(0,'/workspace');from pathlib import Path;"
            "import psycopg2;from tools.migration_parity import deletion_seed;"
            "password=json.load(sys.stdin)['password'];"
            "fixture=deletion_seed.fixture();"
            "c=psycopg2.connect(host='pg',dbname='questionbank_java_test',user='test_java',password=password);"
            "deletion_seed.seed(c,Path('/test-storage'),fixture);c.close();"
            "c=psycopg2.connect(host='pg',dbname='questionbank_java_test',user='test_java',password=password);"
            "print(json.dumps(deletion_seed.readback(c,Path('/test-storage'),fixture)));"
            "c.close()")
    return json.loads(docker.call(
        ['exec', '-i', state['bindings']['java']['id'], 'python', '-I', '-B', '-c', code],
        json.dumps({'password': credentials['java']['password']}).encode()))


def _zjw_review_seeder(docker, state, credentials):
    """J2-3 组卷网候选前态：owner 写任务、材料包、片段产物与待审候选后独立读回。"""
    code = ("import sys,json;sys.path.insert(0,'/workspace');from pathlib import Path;"
            "import psycopg2;from tools.migration_parity import zjw_review_seed;"
            "password=json.load(sys.stdin)['password'];"
            "fixture=zjw_review_seed.fixture();"
            "c=psycopg2.connect(host='pg',dbname='questionbank_java_test',user='test_java',password=password);"
            "zjw_review_seed.seed(c,Path('/test-storage'),fixture);c.close();"
            "c=psycopg2.connect(host='pg',dbname='questionbank_java_test',user='test_java',password=password);"
            "print(json.dumps(zjw_review_seed.readback(c,Path('/test-storage'),fixture)));"
            "c.close()")
    return json.loads(docker.call(
        ['exec', '-i', state['bindings']['java']['id'], 'python', '-I', '-B', '-c', code],
        json.dumps({'password': credentials['java']['password']}).encode()))


def _model_seeder(docker, state, credentials):
    """J3-1 模型提供方样本：请求头密文按容器里注入的 Fernet 密钥现算。"""
    code = ("import sys,json;sys.path.insert(0,'/workspace');from pathlib import Path;"
            "import psycopg2;from tools.migration_parity import model_seed;"
            "password=json.load(sys.stdin)['password'];"
            "fixture=model_seed.fixture();"
            "c=psycopg2.connect(host='pg',dbname='questionbank_java_test',user='test_java',password=password);"
            "model_seed.seed(c,Path('/test-storage'),fixture);c.close();"
            "c=psycopg2.connect(host='pg',dbname='questionbank_java_test',user='test_java',password=password);"
            "print(json.dumps(model_seed.readback(c,Path('/test-storage'),fixture)));c.close()")
    return json.loads(docker.call(
        ['exec', '-i', state['bindings']['java']['id'], 'python', '-I', '-B', '-c', code],
        json.dumps({'password': credentials['java']['password']}).encode()))


CLOSEOUT_FIXTURES = {'stage3-model-success-v1': 'model_success_seed',
                     'stage3-usage-windows-v1': 'usage_windows_seed'}


def _closeout_seeder(profile):
    """现阶段成功/窗口前态：封闭模块映射，owner 写入后换新连接独立读回。"""
    module = CLOSEOUT_FIXTURES[profile]

    def seed(docker, state, credentials):
        code = ("import sys,json;sys.path.insert(0,'/workspace');from pathlib import Path;"
                "import psycopg2;from tools.migration_parity import %s as module;" % module
                + "password=json.load(sys.stdin)['password'];fixture=module.fixture(%r);" % profile
                + "c=psycopg2.connect(host='pg',dbname='questionbank_java_test',user='test_java',password=password);"
                "module.seed(c,Path('/test-storage'),fixture);c.close();"
                "c=psycopg2.connect(host='pg',dbname='questionbank_java_test',user='test_java',password=password);"
                "print(json.dumps(module.readback(c,Path('/test-storage'),fixture)));c.close()")
        return json.loads(docker.call(
            ['exec', '-i', state['bindings']['java']['id'], 'python', '-I', '-B', '-c', code],
            json.dumps({'password': credentials['java']['password']}).encode()))
    return seed


# 夹具集合到 owner 种子的精确映射；没有映射的集合不会被任何 IT 选择带到。
SEEDS = {'papers-read-v2': _seed_java, 'stage2-models-v1': _model_seeder, 'questions-v1': _question_seeder('questions-v1'),
         'stage2-edit-v1': _question_seeder('stage2-edit-v1'),
         'stage2-assets-v1': _assets_seeder,
         'stage2-delete-v1': _deletion_seeder,
         'stage2-zjw-review-v1': _zjw_review_seeder,
         'stage2-policy-v1': _policy_seeder,
         'stage1-rpc-v1': _seed_rpc,
         'stage3-rpc-batches-v1': _seed_rpc_batches,
         'stage2-review-read-v1': _review_seeder('stage2-review-read-v1'),
         'stage2-review-quarantine-v1': _review_seeder('stage2-review-quarantine-v1'),
         'stage2-review-unbound-v1': _review_seeder('stage2-review-unbound-v1'),
         'stage2-review-write-v1': _review_seeder('stage2-review-write-v1')}
SEEDS.update({profile: _closeout_seeder(profile) for profile in CLOSEOUT_FIXTURES})


FIXTURE_MODULES = {'papers-read-v2': 'read_seed', 'stage2-models-v1': 'model_seed', 'questions-v1': 'questions_seed',
                   'stage2-edit-v1': 'questions_seed',
                   'stage2-assets-v1': 'assets_seed',
                   'stage2-delete-v1': 'deletion_seed',
                   'stage2-zjw-review-v1': 'zjw_review_seed',
                   'stage2-policy-v1': 'policy_seed',
                   'stage1-rpc-v1': 'rpc_seed',
                   'stage3-rpc-batches-v1': 'rpc_batch_seed',
                   'stage2-review-read-v1': 'review_seed',
                   'stage2-review-quarantine-v1': 'review_seed',
                   'stage2-review-unbound-v1': 'review_seed',
                   'stage2-review-write-v1': 'review_seed'}
FIXTURE_MODULES.update(CLOSEOUT_FIXTURES)
# 同一实现承载多个绑定前态：探针必须显式传 profile，否则会用默认集误判为“已就位”。
REVIEW_FIXTURES = ('stage2-review-read-v1', 'stage2-review-quarantine-v1',
                   'stage2-review-unbound-v1')
# questions_seed 默认是 questions-v1，编辑集必须显式指定，否则探针会拿只读前态比对。
PROFILE_FIXTURES = ('stage2-edit-v1', 'stage2-review-write-v1', 'stage2-assets-v1',
                    'stage2-delete-v1', 'stage2-zjw-review-v1') + REVIEW_FIXTURES + tuple(CLOSEOUT_FIXTURES)
# 只读探针：readback 通过就是该夹具已经就位；任何异常都按“未就位”处理，随后按 owner 重建。
FIXTURE_PROBE = """
import json, sys
sys.path.insert(0, '/workspace')
from pathlib import Path
import psycopg2
from tools.migration_parity import {module} as module
password = json.load(sys.stdin)['password']
connection = psycopg2.connect(host='pg', dbname='questionbank_java_test', user='test_java', password=password)
try:
    module.readback(connection{arguments})
    match = True
except Exception:
    match = False
finally:
    connection.close()
print(json.dumps({{'fixture_set': '{fixture}', 'match': match}}))
"""
# 专属 java 库只能持有一个固定夹具；清库前先核身份，且只清两个夹具拥有的表。
# S2-02 的 model_* 夹具会让 TRUNCATE CASCADE 连带清掉 model_purpose_controls，
# 因此清库后按迁移基线补种用途控制行（幂等，未截断时也不改变结果）。
FIXTURE_RESET = """
import json, sys
sys.path.insert(0, '/workspace')
from pathlib import Path
import psycopg2
from tools.migration_parity import model_seed, policy_seed, questions_seed, review_seed
from tools.migration_parity import model_success_seed, usage_windows_seed, rpc_batch_seed
password = json.load(sys.stdin)['password']
connection = psycopg2.connect(host='pg', dbname='questionbank_java_test', user='test_java', password=password)
connection.autocommit = True
with connection.cursor() as cursor:
    cursor.execute('SELECT current_database(), current_user')
    assert cursor.fetchone() == ('questionbank_java_test', 'test_java')
    tables = list(dict.fromkeys(questions_seed.EMPTY_TABLES + questions_seed.SIDE_EFFECT_TABLES
                                + review_seed.EMPTY_TABLES + review_seed.SIDE_EFFECT_TABLES
                                + policy_seed.EMPTY_TABLES + model_seed.EMPTY_TABLES
                                + model_success_seed.EMPTY_TABLES + usage_windows_seed.EMPTY_TABLES
                                + rpc_batch_seed.TABLES))
    cursor.execute('TRUNCATE TABLE ' + ', '.join(tables) + ' RESTART IDENTITY CASCADE')
    cursor.execute(review_seed.RESET_CONTROLS_SQL)
connection.close()
root = Path('/test-storage')
for path in sorted(root.rglob('*'), key=lambda item: len(item.parts), reverse=True):
    if path.name == '.runtime-id':
        continue
    if path.is_dir() and not path.is_symlink():
        path.rmdir()
    else:
        path.unlink()
print(json.dumps({'reset': True}))
"""


def _probe_fixture(docker, state, credentials, fixture):
    """当前库内容是否就是该夹具；用夹具自己的独立读回判断，不看任何簿记字段。"""
    module = FIXTURE_MODULES[fixture]
    if fixture in ('stage1-rpc-v1', 'stage3-rpc-batches-v1'):
        arguments = ", module.fixture()"
    elif fixture in PROFILE_FIXTURES:
        arguments = ", Path('/test-storage'), module.fixture(%r)" % fixture
    else:
        arguments = ", Path('/test-storage'), module.fixture()"
    code = FIXTURE_PROBE.format(module=module, arguments=arguments, fixture=fixture)
    answer = json.loads(docker.call(['exec', '-i', state['bindings']['java']['id'], 'python', '-I', '-B', '-c', code],
                                   json.dumps({'password': credentials['java']['password']}).encode()))
    require(type(answer) is dict and set(answer) == {'fixture_set', 'match'}
            and answer['fixture_set'] == fixture and type(answer['match']) is bool)
    return answer['match']


def _reset_fixture(docker, state, credentials):
    """清空本 runtime 独占的 java 库与 storage；owner 之外的账号没有任何写权限。"""
    answer = json.loads(docker.call(['exec', '-i', state['bindings']['java']['id'], 'python', '-I', '-B', '-c',
                                     FIXTURE_RESET],
                                    json.dumps({'password': credentials['java']['password']}).encode()))
    require(answer == {'reset': True})
    return answer


def ensure_fixture(docker, state, credentials, fixture):
    """让专属库持有所选 IT 要求的固定夹具；已就位时不写任何行，也不动 storage。"""
    require(fixture in FIXTURE_MODULES)
    if _probe_fixture(docker, state, credentials, fixture):
        return {'fixture_set': fixture, 'reloaded': False}
    _reset_fixture(docker, state, credentials)
    readback = SEEDS[fixture](docker, state, credentials)
    require(_probe_fixture(docker, state, credentials, fixture))
    return {'fixture_set': fixture, 'reloaded': True, 'readback': readback}



def create(runtime, profile):
    """创建专属 runtime：校验 profile、生成运行标识与凭据、构建固定镜像并登记资源绑定。"""
    check_profile(profile)
    path = state_io.runtime_path(runtime)
    docker = Docker()
    data, identity = image_context(ROOT)
    run_id = 'mathagent-test-' + secrets.token_hex(6)
    state = dict(format_version=4, run_id=run_id, docker_host=docker.host, phase='creating',
                 contract=None, bindings={}, active=None, pending=None, java_artifact=None,
                 source_sha256=identity['source_sha256'], build_identity=identity)
    with directory(path, create=True) as fd, lease(fd):
        # JWT 密钥是本次运行的应用签名密钥（Java 应用、IT 与两个参考进程必须互认），
        # 因此四个账号共享同一个值；只有数据库口令按账号区分。
        jwt = secrets.token_hex(32)
        # 模型密钥加密键：Python 与 Java 必须同值。不同值不会报错，只会让请求头
        # 一侧解得开、另一侧解不开，把真实分歧伪装成「夹具没数据」。
        model_secret_key = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode('ascii')
        credentials = {slot: dict(run_id=run_id, username='test_' + slot,
                                 password=secrets.token_hex(24), jwt_secret=jwt)
                       for slot in ('python', 'java')}
        credentials['java_read'] = dict(run_id=run_id, username='test_java_read',
            password=secrets.token_hex(32), jwt_secret=jwt)
        # 应用账号：生产等价的可锁连接，SELECT 全部业务表 + 仅行锁表 UPDATE。
        credentials['java_app'] = dict(run_id=run_id, username='test_java_app',
            password=secrets.token_hex(32), jwt_secret=jwt)
        state_io.write(fd, state_io.CREDENTIALS, credentials)
        state_io.write(fd, state_io.STATE, state)
        labels = ['--label', f'{state_io.LABEL}={run_id}', '--label', f'{state_io.PROJECT}={run_id}']
        image_tag = 'mathagent-s1-test:' + identity['build_context_sha256'][:24]
        docker.call(['build', '-q', '-t', image_tag, '-'], data, timeout=1200)
        # All build bytes are already frozen; a changed HEAD/source cannot be
        # reported as this snapshot. Refuse before creating any Docker resources.
        verify_unchanged(ROOT, identity)
        images = {}
        for slot, image in (('pg', 'pgvector/pgvector:pg16'), ('redis', 'redis:7'), ('python', image_tag), ('java', image_tag)):
            images[slot] = json.loads(docker.call(['image', 'inspect', image]))[0]['Id']
        _create_object(docker, state, fd, 'network', ['network', 'create', '--internal', *labels, run_id])
        network = state['bindings']['network']['id']
        for slot in ('pgdata', 'redisdata', 'storage'):
            _create_object(docker, state, fd, slot, ['volume', 'create', *labels, run_id + '-' + slot])
        for slot in ('pg', 'redis', 'python', 'java'):
            options = ['create', '--name', run_id + '-' + slot, *labels, '--network', network,
                       '--network-alias', slot, '--pids-limit', '256', '--memory', '2g']
            for volume, destination in state_io.MOUNTS[slot]:
                options += ['--mount', f'type=volume,source={state["bindings"][volume]["id"]},target={destination}']
            if slot == 'pg':
                # Random admin credential is used only for initialization, not tests.
                options += ['-e', 'POSTGRES_PASSWORD']
            if slot in ('python', 'java'):
                # java worker 必须在专属 tmpfs 上跑 maven/protoc：容器根文件系统是只读的，
                # 而 Docker 的 --tmpfs 默认带 noexec，会让 protoc 无法执行。仅本容器内放开 exec。
                options += ['--user', '10001:10001', '--read-only', '--cap-drop', 'ALL',
                            '--security-opt', 'no-new-privileges', '--tmpfs', '/tmp:rw,exec,nosuid,nodev,size=512m']
                options += ['-e', 'MODEL_SECRET_ENCRYPTION_KEY=' + model_secret_key]
            _create_object(docker, state, fd, slot, [*options, images[slot]], image=images[slot],
                secret_env={'POSTGRES_PASSWORD': secrets.token_hex(32)} if slot == 'pg' else None)
            docker.call(['start', state['bindings'][slot]['id']])
        docker.inventory(state)
        for _ in range(60):
            try:
                docker.call(['exec', state['bindings']['pg']['id'], 'pg_isready', '-h', '127.0.0.1', '-U', 'postgres'])
                break
            except ToolError:
                time.sleep(1)
        else:
            raise ToolError('TEST_DOCKER_PG_NOT_READY')
        _provision(docker, state, credentials)
        docker.call(['exec', '-i', state['bindings']['python']['id'], 'python', '-c',
                     "from pathlib import Path; import sys; Path('/test-storage/.runtime-id').write_text(sys.stdin.read())"], run_id.encode())
        state['active'] = secrets.token_hex(16)
        state_io.write(fd, state_io.STATE, state)
        try:
            state['java_artifact'] = _artifact(docker, state)
            require(state['java_artifact']['build_sha'] == identity['head'])
            state['contract'] = _contract(state, credentials, profile)
            state_io.write(fd, state_io.STATE, state)
            reports = [_worker(docker, state, credentials, 'python-alembic', ['upgrade', 'head'], slot)
                       for slot in ('python', 'java')]
            heads = {s['head'] for report in reports for s in report['slots'].values()}
            require(len(heads) == 1 and None not in heads)
            state['contract']['databases']['schema_head'] = heads.pop()
            # 表已由迁移 owner 建出，此时才给应用账号补行锁所需的 UPDATE。
            _grant_application_lock(docker, state)
            # 两个 profile 各自拥有固定前态：backend-tests 先建 papers 集（题目/关联读组
            # 的 questions-v1 在 run 时按精确 IT 选择装载），rpc-tests 用 stage1-rpc-v1 集。
            seeded = 'stage1-rpc-v1' if profile == 'rpc-tests' else 'papers-read-v2'
            SEEDS[seeded](docker, state, credentials)
            state_io.write(fd, state_io.STATE, state)
            reports.append(_java_worker(docker, state, credentials, 'preflight', []))
        finally:
            _quiesce(docker, state)
            state['active'] = None
            state_io.write(fd, state_io.STATE, state)
        state['phase'] = 'ready'
        state_io.validate(state)
        state_io.write(fd, state_io.STATE, state)
        return {'run_id': run_id, 'phase': 'ready', 'build_identity': identity,
                'fixture_set': seeded, 'readback': reports}


def run(runtime, runner, args):
    """在专属 runtime 内跑选定 runner：先预检、确保夹具匹配，再收集读回证据。"""
    checked_args(runner, args)
    # 所选 IT 决定唯一固定夹具；混合/未知选择在动任何资源之前就拒绝。
    fixture = required_fixture(runner, args)
    with directory(state_io.runtime_path(runtime)) as fd, lease(fd):
        state = state_io.validate(state_io.read(fd, state_io.STATE))
        require(state['active'] is None)
        check_fixture_profile(fixture, state['contract']['profile'])
        credentials = state_io.credentials(state_io.read(fd, state_io.CREDENTIALS), state['run_id'], state['format_version'])
        require(state_io.credential_digest(credentials) == state['contract']['credential_file_sha256'])
        docker = Docker(state['docker_host'])
        docker.inventory(state)
        state['active'] = secrets.token_hex(16)
        state_io.write(fd, state_io.STATE, state)
        try:
            for slot in ('python', 'java'):
                _worker(docker, state, credentials, 'preflight', [], slot)
            java_preflight = _java_worker(docker, state, credentials, 'preflight', [])
            # 同一专属库只持有一个固定夹具：不匹配时先清后种，匹配时一个字节都不写。
            loaded = None if fixture is None else ensure_fixture(docker, state, credentials, fixture)
            if runner == 'java-test':
                results = [_java_worker(docker, state, credentials, runner, args)]
            else:
                results = [_worker(docker, state, credentials, runner, args, slot)
                           for slot in (('python', 'java') if runner == 'python-alembic' else ('python',))]
            # 两项读回证据缺一即拒绝；缺字段不能当作通过。
            preflight_database = java_preflight.get('database') if type(java_preflight) is dict else None
            require(type(preflight_database) is dict)
            require(preflight_database.get('read_only') is True)
            require(preflight_database.get('application_lock') is True)
        finally:
            _quiesce(docker, state)
            state['active'] = None
            state_io.write(fd, state_io.STATE, state)
        return {'run_id': state['run_id'], 'results': results, 'fixture': loaded}


def _quiesce(docker, state):
    for slot in ('java', 'python'):
        if slot not in state['bindings']:
            continue
        ident = state['bindings'][slot]['id']
        state_io.assert_inspect(state, slot, docker.inspect('container', ident))
        docker.call(['stop', '--time', '5', ident])
        require(docker.inspect('container', ident)['State']['Running'] is False)
        # Stop fences every descendant, including setsid daemons, before active release.
        docker.call(['start', ident])


def recover(runtime):
    """Explicit recovery: exact-object verification then stop all worker processes.

    Does not infer safety from elapsed time/PID reuse and never clears a lease
    before the container has actually stopped. Database state is not rolled back.
    """
    with directory(state_io.runtime_path(runtime)) as fd, lease(fd):
        state_io.discard_pending_writes(fd)
        state = state_io.validate(state_io.read(fd, state_io.STATE), partial=True)
        require(state['phase'] in ('ready', 'creating'))
        require(state['active'] is not None)
        docker = Docker(state['docker_host'])
        docker.inventory(state)
        _quiesce(docker, state)
        state['active'] = None
        state_io.write(fd, state_io.STATE, state)
        return {'run_id': state['run_id'], 'recovered': True}


def destroy(runtime):
    """销毁专属 runtime 的全部资源：先做预检读回，再逐个删除登记的资源。"""
    with directory(state_io.runtime_path(runtime)) as fd, lease(fd):
        state_io.discard_pending_writes(fd)
        state = state_io.validate(state_io.read(fd, state_io.STATE), partial=True)
        require(state['active'] is None)
        docker = Docker(state['docker_host'])
        _resolve_pending(docker, state, fd)
        docker.inventory(state)
        credentials = state_io.credentials(state_io.read(fd, state_io.CREDENTIALS), state['run_id'], state['format_version'])
        if state['phase'] == 'ready':
            state_io.validate(state, cleanup=True)
            require(state_io.credential_digest(credentials) == state['contract']['credential_file_sha256'])
            state['active'] = secrets.token_hex(16)
            state_io.write(fd, state_io.STATE, state)
            try:
                for slot in ('python', 'java'):
                    _worker(docker, state, credentials, 'cleanup-preflight', [], slot)
                if state['format_version'] == 4:
                    _java_worker(docker, state, credentials, 'cleanup-preflight', [])
            finally:
                _quiesce(docker, state)
                state['active'] = None
                state_io.write(fd, state_io.STATE, state)
        state['phase'] = 'destroying'
        state_io.write(fd, state_io.STATE, state)
        for slot in ('java', 'python', 'redis', 'pg', 'storage', 'redisdata', 'pgdata', 'network'):
            if slot not in state['bindings']:
                continue
            binding = state['bindings'][slot]
            state_io.assert_inspect(state, slot, docker.inspect(binding['kind'], binding['id']))
            command = ['rm', '-f'] if binding['kind'] == 'container' else [binding['kind'], 'rm']
            state['pending'] = dict(operation='remove', slot=slot)
            state_io.write(fd, state_io.STATE, state)
            docker.call([*command, binding['id']])
            del state['bindings'][slot]
            state['pending'] = None
            state_io.write(fd, state_io.STATE, state)
        docker.inventory(state)
        state['phase'] = 'destroyed'
        state_io.write(fd, state_io.STATE, state)
        return {'run_id': state['run_id'], 'phase': 'destroyed', 'resources_remaining': 0}


class Parser(argparse.ArgumentParser):
    """参数错误只抛稳定错误码，不打印用法文本。"""
    def error(self, message):
        """参数错误统一抛 TEST_DOCKER_USAGE，不打印用法文本。"""
        raise ToolError('TEST_DOCKER_USAGE')


def main(argv=None):
    """解析 create/run/destroy/recover 命令并分发，失败只输出稳定错误码并返回 2。"""
    try:
        parser = Parser(allow_abbrev=False, add_help=False)
        parser.add_argument('command', choices=('create', 'run', 'destroy', 'recover'))
        parser.add_argument('--runtime', required=True)
        parser.add_argument('--profile', default='backend-tests')
        namespace, args = parser.parse_known_args(argv)
        check_profile(namespace.profile)
        if namespace.command == 'create':
            require(not args)
            result = create(namespace.runtime, namespace.profile)
        elif namespace.command in ('destroy', 'recover'):
            require(not args)
            result = (destroy if namespace.command == 'destroy' else recover)(namespace.runtime)
        else:
            require(args[:1] == ['--'] and len(args) >= 2)
            result = run(namespace.runtime, args[1], args[2:])
        print(json.dumps(result, sort_keys=True))
        return 0
    except Exception:
        print('TEST_DOCKER_REFUSED', file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
