"""Isolated Redis construction checks: never create a network connection."""
import os
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[2]


class RedisMaintenanceOfflineTests(unittest.TestCase):
    def test_sync_constructors_force_maintenance_off_and_refuse_reenable(self):
        program = r'''
import sys
sys.path.insert(0, sys.argv[1])
import e2e_backend
import redis
from redis import connection
from redis.maint_notifications import MaintNotificationsConfig
assert redis.__version__ == '8.0.1', 'test expects locked redis-py version'
connection_init = connection.MaintNotificationsAbstractConnection.__init__
redis.__version__ = '8.0.2'
try:
    e2e_backend._redis_maintenance_guard(connection)
except RuntimeError:
    pass
else:
    raise AssertionError('unreviewed Redis version accepted')
assert connection.MaintNotificationsAbstractConnection.__init__ is connection_init
redis.__version__ = '8.0.1'
owner = connection.MaintNotificationsAbstractConnection
original_enable = owner._enable_maintenance_notifications
owner._enable_maintenance_notifications = lambda self: None
try:
    try:
        e2e_backend._redis_maintenance_guard(connection)
    except RuntimeError:
        pass
    else:
        raise AssertionError('unreviewed maintenance signature accepted')
    assert owner.__init__ is connection_init
finally:
    owner._enable_maintenance_notifications = original_enable
disabled = e2e_backend._redis_maintenance_guard(connection)
for requested in (None, MaintNotificationsConfig(enabled=True), MaintNotificationsConfig(enabled=False)):
    client = redis.Redis.from_url('redis://127.0.0.1:6379/15', protocol=3,
                                  maint_notifications_config=requested)
    conn = client.connection_pool.make_connection()
    disabled(conn)
    assert conn.maint_notifications_config.enabled is False
    assert conn.protocol == 3 and conn.db == 15
    if requested is not None:
        requested.enabled = True
        disabled(conn)
    conn.maint_notifications_config.enabled = True
    try:
        disabled(conn)
    except RuntimeError:
        pass
    else:
        raise AssertionError('mutated connection config accepted')
    conn.maint_notifications_config.enabled = False
    try:
        client.connection_pool.update_maint_notifications_config(MaintNotificationsConfig(enabled=True))
    except RuntimeError:
        pass
    else:
        raise AssertionError('maintenance re-enable accepted')
    disabled(conn)
    try:
        conn.set_maint_notifications_pool_handler_for_connection(object())
    except RuntimeError:
        pass
    else:
        raise AssertionError('maintenance handler accepted')
    disabled(conn)
print('offline maintenance guard assertions passed')
'''
        from tests.offline_fork_runner import run_isolated_python

        env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1')
        result = run_isolated_python(
            program,
            cwd=ROOT,
            env=env,
            argv=[str(ROOT / 'scripts')],
            timeout=15,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('offline maintenance guard assertions passed', result.stdout)

    def test_wire_guard_refuses_unowned_keys_and_admin_commands_without_network(self):
        program = r'''
import sys, types
from pathlib import Path
sys.path[:0] = [sys.argv[1], str(Path(sys.argv[1]).parent / 'backend')]
import e2e_backend
import e2e_capability
import e2e_infra_docker
from tests.test_e2e_infra_docker_offline import FakeEngine, MemoryJournal, intent
import redis
from redis import connection
# Fake application constants, driver handshake/response and transport. This
# exercises the real guard/RESP parser but NOT an actual Redis handshake/Lua.
# Avoid loading application settings or ambient dotenv files.
for name in ('app', 'app.services', 'app.services.settings', 'app.services.imports', 'app.auth'):
    module = types.ModuleType(name)
    module.__path__ = []
    sys.modules[name] = module
def module(name, values):
    mod = types.ModuleType(name)
    for key, value in values.items():
        setattr(mod, key, value)
    sys.modules[name] = mod
module('app.services.settings.diagnostic_limits', {
    name: name for name in ('_PERMIT_ACQUIRE_SCRIPT', '_PERMIT_REFRESH_SCRIPT',
                            '_PERMIT_RELEASE_SCRIPT', '_RATE_LIMIT_SCRIPT')})
module('app.services.imports.split_permits', {name: name for name in ('_ACQUIRE', '_REFRESH', '_RELEASE')})
module('app.auth.login_limits', {'_SCRIPT': 'test-login-lua', '_WRITE_SCRIPT': 'test-write-lua'})
def audit(event, args):
    if event in ('socket.connect', 'socket.bind', 'socket.sendto'):
        raise AssertionError('network access is forbidden in this test')
sys.addaudithook(audit)
adapter = e2e_infra_docker.DockerInfraAdapter(FakeEngine(intent()), MemoryJournal(), sleep=lambda _: None)
owned = adapter.create(intent())
authority = e2e_capability.LiveInfraAuthority(adapter, owned)
grant = e2e_backend._backend_context({'protocol': 2, 'active': True, 'run_id': owned.record.intent.run_id,
    'authorized_action': 'claim-api', 'purpose': 'api', 'lifecycle_phase': 'ready',
    'repo': str(e2e_backend.REPO), 'root': '/offline/root', 'storage': '/offline/root/storage',
    'queue': 'offline-queue', 'auth_bypass': '0',
    'capability': authority.backend_grant('api').to_wire()}, 'api')
binding = grant['capability']['redis']
sent, disconnected = [], []
mode = 'valid'
def fake_send(self, command, check_health=True):
    sent.append(b''.join(command))
def fake_handshake(self, check_health=True):
    conn = self
    if mode == 'inject-business':
        conn.send_command('GET', 'e2e:' + grant['run_id'] + ':key', check_health=False)
        return
    conn.send_command('HELLO', 3, 'AUTH', 'default', conn.password, check_health=False)
    if conn.driver_info and conn.driver_info.formatted_name:
        conn.send_command('CLIENT', 'SETINFO', 'LIB-NAME', conn.driver_info.formatted_name,
                          check_health=False)
    if conn.driver_info and conn.driver_info.lib_version:
        conn.send_command('CLIENT', 'SETINFO', 'LIB-VER', conn.driver_info.lib_version,
                          check_health=False)
    conn.send_command('SELECT', 15, check_health=False)
def fake_response(conn, **kwargs):
    conn._unit_reads += 1
    if conn._unit_reads == 1:
        instance = '0' * 40 if mode == 'wrong-server' else binding['server']['instance_id']
        return ('redis_version:7.4.11\r\nrun_id:' + instance + '\r\n').encode()
    return b'id=1 db=14' if mode == 'wrong-db' else b'id=1 db=15'
def fake_disconnect(conn, **kwargs):
    disconnected.append(conn)
    conn._sock = None
connection.AbstractConnection.send_packed_command = fake_send
connection.AbstractConnection.on_connect_check_health = fake_handshake
connection.AbstractConnection.read_response = fake_response
connection.AbstractConnection.disconnect = fake_disconnect
e2e_backend.require_backend_context = lambda: grant
e2e_backend._redis_guards(grant)
def fresh():
    conn = redis.Connection(host=grant['redis_host'], port=grant['redis_port'], db=15,
                            username='default', password=binding['password'], protocol=3)
    conn._sock = object()  # Opaque simulated transport; never a real socket.
    conn._unit_reads = 0
    return conn
conn = fresh()
try:
    conn.send_packed_command(conn.pack_command('GET', 'e2e:' + grant['run_id'] + ':key'))
except RuntimeError:
    pass
else:
    raise AssertionError('business wire accepted without identity proof')
assert not sent
conn.on_connect_check_health()
start = len(sent)
conn.send_packed_command(conn.pack_command('GET', 'e2e:' + grant['run_id'] + ':key'))
assert len(sent) == start + 1
from hashlib import sha1
for args in (('GET', 'foreign:key'), ('CLIENT', 'LIST'), ('INFO', 'server'), ('CLIENT', 'INFO'),
             ('AUTH', binding['password']), ('SELECT', 15), ('FLUSHDB',),
             ('CLIENT', 'MAINT_NOTIFICATIONS', 'ON'),
             ('EVALSHA', sha1(b'test-write-lua', usedforsecurity=False).hexdigest(), 1,
              'math-agent:auth-write:ip:' + 'a' * 64)):
    previous = len(sent)
    try:
        conn.send_packed_command(conn.pack_command(*args))
    except RuntimeError:
        pass
    else:
        raise AssertionError('unsafe command accepted')
    assert len(sent) == previous, 'unsafe command reached the transport'
for script, keys in (('test-login-lua', ['math-agent:login:ip:' + 'a' * 64,
                                      'math-agent:login:pair:' + 'b' * 64]),
                     ('test-write-lua', ['math-agent:auth-write:ip:' + 'c' * 64])):
    conn.send_packed_command(conn.pack_command('EVAL', script, len(keys), *keys))
    for key in keys:
        assert ('e2e:' + grant['run_id'] + ':' + key).encode() in sent[-1]
    for malformed in (('EVAL', script, len(keys), *keys, 'unexpected-argv'),
                      ('EVAL', script, len(keys), *['foreign' for _ in keys])):
        previous = len(sent)
        try:
            conn.send_packed_command(conn.pack_command(*malformed))
        except RuntimeError:
            pass
        else:
            raise AssertionError('malformed auth script accepted')
        assert len(sent) == previous
conn._sock = object()  # A changed transport invalidates a previously ready proof.
previous = len(sent)
try:
    conn.send_packed_command(conn.pack_command('GET', 'e2e:' + grant['run_id'] + ':key'))
except RuntimeError:
    pass
else:
    raise AssertionError('stale transport proof accepted')
assert len(sent) == previous
for mode in ('inject-business', 'wrong-server', 'wrong-db'):
    candidate = fresh()
    try:
        candidate.on_connect_check_health()
    except RuntimeError:
        pass
    else:
        raise AssertionError('invalid handshake/identity was accepted')
    assert candidate._sock is None and disconnected[-1] is candidate
assert 'app.config' not in sys.modules
print('offline wire guard assertions passed')
'''
        from tests.offline_fork_runner import run_isolated_python

        env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1')
        result = run_isolated_python(
            program,
            cwd=ROOT,
            env=env,
            argv=[str(ROOT / 'scripts')],
            timeout=15,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('offline wire guard assertions passed', result.stdout)


if __name__ == '__main__':
    unittest.main()
