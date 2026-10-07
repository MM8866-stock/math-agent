"""Private Java container worker. Validated immutable source + split read/application grants."""
import contextlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request

ROOT = Path('/workspace')
# 报告副本落在 java 容器自己的 tmpfs 上：不导出到宿主、不含日志或凭据。
REPORT_COPY = Path('/tmp/java-it-reports')

# 宿主注入的模型密钥加密键。main() 会清空环境以防宿主配置泄漏，所以只能在导入时先取出。
# Python 参考进程与应用必须用同一把：不同值不会报错，只会让请求头一侧解得开、另一侧解不开。
MODEL_SECRET_ENCRYPTION_KEY = os.environ.get('MODEL_SECRET_ENCRYPTION_KEY', '')


def _memory_events(path=Path('/sys/fs/cgroup/memory.events')):
    """只读有界的 cgroup 计数；非 Linux 或格式异常时不影响原业务结果。"""
    try:
        with path.open('rb') as stream:
            raw = stream.read(8193)
        if len(raw) > 8192:
            return {}
        result = {}
        for line in raw.decode('ascii').splitlines():
            name, value = line.split()
            if name in ('oom', 'oom_kill', 'oom_group_kill'):
                count = int(value)
                if count < 0:
                    return {}
                result[name] = count
        return result
    except (OSError, ValueError, UnicodeError):
        return {}


def _report_memory_events(before, *, failed=False, path=Path('/sys/fs/cgroup/memory.events')):
    """容器 fence/重启前保留数字证据，不把连接失败自动归为 OOM。"""
    after = _memory_events(path)
    delta = {key: after[key] - value for key, value in before.items()
             if key in after and after[key] >= value}
    oom = any(value > 0 for value in delta.values())
    if oom or failed:
        marker = 'JAVA_IT_CGROUP_OOM' if oom else 'JAVA_IT_CGROUP_MEMORY'
        print(marker + ' ' + json.dumps(dict(before=before, after=after, delta=delta),
                                       sort_keys=True), file=sys.stderr)


def fetch(url):
    # No host proxy, redirects or unbounded response bodies.
    """用禁用代理与重定向的 opener 请求 URL，限制响应体大小并解析 JSON。"""
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args):
            return None
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    with opener.open(url, timeout=2) as response:
        raw = response.read(65537)
        if len(raw) > 65536:
            raise ValueError
        return json.loads(raw)



def wait(url, processes):
    """轮询 URL 直到返回响应，期间要求所有子进程仍存活，超时即失败。"""
    from tools.migration_parity.test_env_policy import require
    for _ in range(90):
        require(all(p.poll() is None for p in processes))
        try:
            return fetch(url)
        except (OSError, ValueError):
            time.sleep(0.5)
    require(False)


def rpc_evidence(private, args):
    """只读读取所选 IT 各自自写的脱敏证据；缺失/超限/形状不符一律拒绝。"""
    from tools.migration_parity.test_env_policy import require
    from tools.migration_parity.test_java_contract import evidence_names, validate_rpc_evidence
    result = {}
    for name, kind in evidence_names(args):
        path = private / 'rpc-faults' / name
        require(path.is_file() and not path.is_symlink() and path.stat().st_size <= 65536)
        value = validate_rpc_evidence(json.loads(path.read_bytes()))
        require(value['kind'] == kind)
        result[name] = dict(kind=kind, http=len(value['http']), calls=value['rpc']['calls'],
                            sessions_opened=value['rpc']['sessions_opened'])
    return result


def log_scan(private, credentials):
    """日志泄漏扫描：只回报计数，绝不导出日志内容或凭据。

    `credentials` 是本次执行实际下发的全部账号（只读 + 应用），每个账号的 JWT 密钥
    与口令都要扫描；运行级共享的签名密钥只登记一次，任一命中即不干净。
    """
    groups = {'jwt_secret': [], 'password': [], 'jwt_token': [b'eyJ'], 'bearer_header': [b'Bearer ']}
    for item in credentials:
        for name, value in (('jwt_secret', item['jwt_secret']), ('password', item['password'])):
            encoded = value.encode()
            if encoded not in groups[name]:
                groups[name].append(encoded)
    hits = {name: 0 for name in groups}
    files = 0
    for path in sorted(private.rglob('*.log')):
        try:
            info = path.lstat()
        except OSError:
            continue
        if not path.is_file() or path.is_symlink() or info.st_size > 8 * 1024 * 1024:
            continue
        raw = path.read_bytes()
        files += 1
        for name, needles in groups.items():
            for needle in needles:
                hits[name] += raw.count(needle)
    return {'files': files, 'hits': hits, 'clean': not any(hits.values())}



def execute(request):
    """校验请求与清单后按 runner 执行 Java IT，核对身份、制品与报告并返回结果。"""
    from tools.migration_parity.test_env_policy import (
        fields, require, checked_args, validate_manifest, validate_cleanup_manifest, validate_identity,
    )
    from tools.migration_parity.test_java_contract import (
        application_credentials, artifact, JAR, read_credentials, reports,
    )
    from tools.migration_parity.test_docker_worker import verify_build
    from tools.migration_parity.test_java_database import verify
    fields(request, 'manifest credentials application_credentials runner args build_identity')
    runner, args = request['runner'], request['args']
    if runner in ('preflight', 'cleanup-preflight'):
        require(args == [])
    else:
        require(runner == 'java-test')
        checked_args(runner, args)
    manifest = (validate_cleanup_manifest if runner == 'cleanup-preflight' else validate_manifest)(request['manifest'])
    require(manifest['format_version'] == 3 and Path('/.dockerenv').is_file())
    if runner == 'java-test':
        # 运行时 profile 必须与所选 IT 组一致：rpc-tests 只能跑 rpc-it，
        # backend-tests 只能跑 postgres-it，避免在错误前态上产出假绿灯。
        require(args[0] == ('-Ppostgres-it,rpc-it' if manifest['profile'] == 'rpc-tests'
                            else '-Ppostgres-it'))
    credentials = read_credentials(request['credentials'], manifest['run_id'])
    application = application_credentials(request['application_credentials'], manifest['run_id'])
    build = verify_build(request, ROOT)
    actual = artifact()
    target = manifest['targets'][0]
    require(actual == dict(jar_sha256=target['jar_sha256'], build_sha=manifest['head']))
    database = verify(manifest, credentials, application)
    import redis
    client = redis.Redis(host='redis', port=6379, db=1, socket_timeout=5)
    require(client.get(manifest['redis']['prefix'] + 'owner') == manifest['run_id'].encode())
    require(Path('/test-storage/.runtime-id').read_text() == manifest['run_id'])
    result = dict(build_readback=build, artifact=actual, database=database)
    if runner == 'cleanup-preflight':
        return result  # Read-only cleanup never starts application/reference/IT.
    # 缺键就拒绝启动：宁可报错，也不产出「两边都解不开」的假绿灯。
    require(MODEL_SECRET_ENCRYPTION_KEY.strip())
    env = dict(PATH='/opt/java/openjdk/bin:/usr/share/maven/bin:/usr/local/bin:/usr/bin:/bin',
               JAVA_HOME='/opt/java/openjdk', HOME='/tmp', TMPDIR='/tmp',
               MODEL_SECRET_ENCRYPTION_KEY=MODEL_SECRET_ENCRYPTION_KEY)
    expected = dict(language='java', build_sha=actual['build_sha'], jar_sha256=actual['jar_sha256'],
                    schema_head=database['schema_head'], role='candidate', auth_bypass=False)
    memory_before = _memory_events()
    processes = []
    with tempfile.TemporaryDirectory(prefix='java-it-', dir='/tmp') as directory:
        private = Path(directory)
        work = private / 'project'
        # Logs may include library details: never export them, even on failure.
        with (private / 'service.log').open('wb') as output:
            try:
                # 应用进程用生产等价的可锁账号；IT 验证连接仍用只读 grant。
                application_env = dict(env, JAVA_DATABASE_URL='jdbc:postgresql://pg:5432/questionbank_java_test',
                    JAVA_DATABASE_USER='test_java_app', JAVA_DATABASE_PASSWORD=application['password'],
                    JWT_SECRET=credentials['jwt_secret'], ISOLATED_IDENTITY_ENABLED='true', SERVER_ADDRESS='0.0.0.0',
                    PYTHON_RPC_TARGET='127.0.0.1:18004', JAVA_STORAGE_ROOT='/test-storage')
                processes.append(subprocess.Popen(['/opt/java/openjdk/bin/java', '-Xmx384m', '-jar', JAR],
                    env=application_env, stdout=output, stderr=output, start_new_session=True))
                identity = wait('http://127.0.0.1:18002/runtime-identity', processes)
                validate_identity(expected, identity)
                require(wait(target['origin'] + '/api/v1/health', processes) == {'status': 'ok'})
                result['identity'] = identity
                if runner == 'preflight':
                    return result
                # No application grant or test JVM is started until all checks above passed.
                peer = subprocess.Popen([sys.executable, '-I', '-B',
                    '/workspace/tools/migration_parity/test_java_reference.py'], stdin=subprocess.PIPE,
                    env=env, stdout=output, stderr=output, start_new_session=True)
                processes.append(peer)
                peer.stdin.write(json.dumps(dict(manifest=manifest, credentials=application)).encode())
                peer.stdin.close()
                require(wait('http://127.0.0.1:18003/api/v1/health', processes) == {'status': 'ok'})
                # pom 的 ${rpc.proto.root} 与 RpcPresenceTest 的 fixture 都用 ../ 相对路径，
                # 必须在私有副本里保持同一布局。
                shutil.copytree(ROOT / 'contracts', private / 'contracts')
                shutil.copytree(ROOT / 'backend' / 'tests' / 'rpc_fixtures',
                                private / 'backend' / 'tests' / 'rpc_fixtures')
                shutil.copytree(ROOT / 'backend-java', work)
                for name in ('failsafe-reports', 'surefire-reports'):
                    shutil.rmtree(work / 'target' / name, ignore_errors=True)
                # 镜像里的 protoc 以 root 安装（0744）；worker 以 10001 运行，只给本次私有副本补执行位。
                plugins = work / 'target' / 'protoc-plugins'
                if plugins.is_dir():
                    for entry in sorted(plugins.iterdir()):
                        if entry.is_file():
                            os.chmod(entry, 0o755)
                # grant 同时给出只读账号（IT 验证/零写读回）与可锁应用账号（IT 内的参考进程）；
                # 两者都是非 owner，且口令互不相同。
                grant = dict(run_id=manifest['run_id'], jdbc=application_env['JAVA_DATABASE_URL'],
                    user='test_java_read', password=credentials['password'],
                    application_user='test_java_app', application_password=application['password'],
                    head=database['schema_head'], **actual)
                grant_path = private / 'grant.json'
                with grant_path.open('x') as stream:
                    os.chmod(grant_path, 0o600)
                    json.dump(grant, stream)
                test_env = dict(env, ISOLATED_POSTGRES_GRANT=str(grant_path), JWT_SECRET=credentials['jwt_secret'],
                                MAVEN_OPTS='-Xmx384m')
                command = ['/usr/share/maven/bin/mvn', '-o', '-B', '-ntp',
                    '-Dmaven.repo.local=/opt/maven-cache/repository', '-f', str(work / 'pom.xml'), *args]
                with (private / 'maven.log').open('wb') as log:
                    completed = subprocess.run(command, env=test_env, stdout=log, stderr=log, timeout=240)
                if completed.returncode:
                    # 应用中途挂掉时，IT 只会报连不上端口，看不出为什么。打一段**有界**的
                    # 服务日志尾部 —— 与 Docker.call 失败时打 stderr 尾部同一口径。
                    _service_log_tail(private)
                result['suites'] = reports(work / 'target' / 'failsafe-reports', args, completed.returncode)
                result['tests'] = sum(suite['tests'] for suite in result['suites'].values())
                result['skipped'] = result['failures'] = result['errors'] = 0
                require(artifact() == actual)
                validate_identity(expected, fetch('http://127.0.0.1:18002/runtime-identity'))
                verify(manifest, credentials, application)
                if manifest['profile'] == 'rpc-tests':
                    # RPC IT 必须自带只读证据文件；缺失或超限即失败，绝不伪造绿灯。
                    result['rpc_evidence'] = rpc_evidence(private, args)
                return result
            finally:
                _report_memory_events(memory_before, failed=sys.exc_info()[0] is not None)
                # 只读副本：仅 JUnit XML（无服务日志、无凭据），供隔离观察者在 tmpfs 拆除前读取
                # 真实红灯/绿灯证据；失败路径同样先复制再抛出。
                with contextlib.suppress(OSError, ValueError):
                    source = work / 'target' / 'failsafe-reports'
                    if source.is_dir():
                        shutil.rmtree(REPORT_COPY, ignore_errors=True)
                        shutil.copytree(source, REPORT_COPY)
                # Best effort local stop; adapter MUST fence whole container before lease release.
                for process in reversed(processes):
                    with contextlib.suppress(ProcessLookupError):
                        process.terminate()
                    try:
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait()
                # 假 JWT/凭据泄漏扫描：进程退出后日志已 flush；只回报计数，命中即失败。
                result['log_scan'] = log_scan(private, (credentials, application))
                if not result['log_scan']['clean'] and sys.exc_info()[0] is None:
                    require(False)


def _service_log_tail(private, limit=4000):
    """把服务日志的尾部打到 stderr；内容按行截断，避免把整份日志带出来。"""
    try:
        raw = (private / 'service.log').read_bytes()[-limit * 4:]
    except OSError:
        return
    text = raw.decode('utf-8', 'replace')
    lines = [line for line in text.splitlines() if line.strip()]
    print('SERVICE_LOG_TAIL', file=sys.stderr)
    for line in lines[-40:]:
        print('  ' + line[:400], file=sys.stderr)


def main():
    """读一次性请求、隔离宿主环境后执行 Java worker 逻辑，失败返回 2。

    stdout 只放结果 JSON；失败时 stderr 先给固定代码，再给真实 traceback ——
    只报固定代码等于让调用方猜，而这一层恰好最容易出「从 stdin 读到空串」这类问题。
    """
    try:
        raw = sys.stdin.buffer.read(65537)
        if len(raw) > 65536:
            raise ValueError
        os.environ.clear()
        sys.path[:0] = [str(ROOT), str(ROOT / 'backend')]
        from tools.migration_parity.test_docker_state import pairs
        request = json.loads(raw, object_pairs_hook=pairs)
        print(json.dumps(execute(request)))
        return 0
    except Exception:
        import traceback
        print('TEST_JAVA_WORKER_REFUSED', file=sys.stderr)
        traceback.print_exc(file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
