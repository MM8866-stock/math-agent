"""Isolated Redis construction checks: never create a network connection."""
import os
from pathlib import Path
import subprocess
import sys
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
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1')
        result = subprocess.run([sys.executable, '-c', program, str(ROOT / 'scripts')],
                                capture_output=True, text=True, env=env, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('offline maintenance guard assertions passed', result.stdout)

    def test_wire_guard_refuses_unowned_keys_and_admin_commands_without_network(self):
        program = r'''
import sys, types
sys.path.insert(0, sys.argv[1])
import e2e_backend
import redis
from redis import connection
# Exact script bodies are irrelevant for these commands. Fake the application
# modules to avoid loading application settings or ambient dotenv files.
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
module('app.auth.login_limits', {'_SCRIPT': 'test-login-lua'})
def audit(event, args):
    if event in ('socket.connect', 'socket.bind', 'socket.sendto'):
        raise AssertionError('network access is forbidden in this test')
sys.addaudithook(audit)
sent = []
def fake_send(conn, packed, check_health=True):
    sent.append(b''.join(packed))
connection.AbstractConnection.send_packed_command = fake_send
grant = {'redis_host': '127.0.0.1', 'redis_port': 6379, 'run_id': 'offline-run'}
e2e_backend.require_backend_context = lambda: grant
e2e_backend._redis_guards(grant)
conn = redis.Connection(host='127.0.0.1', port=6379, db=15, protocol=3)
conn.send_packed_command(conn.pack_command('GET', 'e2e:offline-run:key'))
assert len(sent) == 1
for args in (('GET', 'foreign:key'), ('CLIENT', 'LIST'),
             ('CLIENT', 'MAINT_NOTIFICATIONS', 'ON'), ('FLUSHDB',)):
    try:
        conn.send_packed_command(conn.pack_command(*args))
    except RuntimeError:
        pass
    else:
        raise AssertionError(f'unsafe command accepted: {args!r}')
    assert len(sent) == 1, 'unsafe command reached the transport'
print('offline wire guard assertions passed')
'''
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1')
        result = subprocess.run([sys.executable, '-c', program, str(ROOT / 'scripts')],
                                capture_output=True, text=True, env=env, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('offline wire guard assertions passed', result.stdout)


if __name__ == '__main__':
    unittest.main()
