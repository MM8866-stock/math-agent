"""Process-isolation checks only; never create containers/connect to services."""
import os
from pathlib import Path
import subprocess
import sys
import textwrap
import unittest

ROOT = Path(__file__).resolve().parents[2]


class OwnedRunnerOfflineTests(unittest.TestCase):
    def test_help_has_no_resource_side_effect(self):
        result = subprocess.run([sys.executable, str(ROOT / 'backend/tests/run_owned_browser_auth.py'), '--help'],
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('--postgres-image', result.stdout)
        self.assertIn('--full-history', result.stdout)
        self.assertNotIn('run_id', result.stdout)

    def test_sealed_process_discards_host_config_and_rejects_foreign_network(self):
        program = '''
import os, sys, tempfile
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, str(Path.cwd() / 'backend/tests'))
from test_e2e_infra_docker_offline import FakeEngine, MemoryJournal, intent
from e2e_infra_docker import DockerInfraAdapter
from run_owned_browser_auth import _isolate
value = intent()
with patch('socket.socket', side_effect=AssertionError('no network')):
    owned = DockerInfraAdapter(FakeEngine(value), MemoryJournal()).create(value)
with tempfile.TemporaryDirectory(prefix='owned-auth-offline-') as temporary:
    directory = Path(temporary).resolve()
    os.environ.update({'PGHOSTADDR': '10.0.0.1', 'MINERU_TOKEN': 'not-real',
                       'AUTH_BYPASS_FOR_TEST': '1', 'LLM_API_KEY': 'not-real',
                       'DATABASE_URL_ASYNC': 'postgresql://foreign'})
    _isolate(owned, Path(directory), '/explicit/test/docker.sock')
    assert 'PGHOSTADDR' not in os.environ
    assert 'MINERU_TOKEN' not in os.environ and 'LLM_API_KEY' not in os.environ
    assert os.environ['AUTH_BYPASS_FOR_TEST'] == '0'
    assert Path.cwd() == Path(directory)
    from app.config import settings
    assert settings.POSTGRES_DB == 'questionbank_e2e'
    assert settings.LLM_API_KEY == '' and settings.MINERU_TOKEN == ''
    assert settings.DEBUG is False
    from redis.asyncio.connection import parse_url
    redis_options = parse_url(settings.REDIS_URL)
    assert redis_options.get('password') == owned.credentials.redis_password, 'sealed Redis credential was lost'
    assert redis_options.get('username') == 'default'
    assert redis_options['host'] == owned.record.redis.client.host
    assert redis_options['port'] == owned.record.redis.client.port and redis_options['db'] == 15
    for target in [('10.0.0.1', 5432), ('127.0.0.1', 5432), '/foreign/docker.sock']:
        try:
            sys.audit('socket.connect', None, target)
        except RuntimeError as error:
            assert str(error) == 'OWNED_RUNNER_NETWORK_TARGET'
        else:
            raise AssertionError('foreign address allowed')
    sys.audit('socket.connect', None, ('127.0.0.1', owned.record.postgres.client.port))
    sys.audit('socket.connect', None, '/explicit/test/docker.sock')
    try:
        sys.audit('socket.getaddrinfo', 'outside.example', 443, 0, 0, 0)
    except RuntimeError:
        pass
    else:
        raise AssertionError('foreign DNS allowed')
print('sealed process verified without network')
'''
        from tests.offline_fork_runner import run_isolated_python

        result = run_isolated_python(
            textwrap.dedent(program),
            cwd=ROOT,
            env=dict(os.environ, PYTHONDONTWRITEBYTECODE='1'),
            timeout=15,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('sealed process verified', result.stdout)


if __name__ == '__main__':
    unittest.main()
