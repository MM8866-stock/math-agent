"""CI-collected bridge: native configuration assertions always run out of process."""
from pathlib import Path
import os
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET

import pytest

CASES = Path(__file__).with_name('native_settings_cases.py')
BACKEND = Path(__file__).resolve().parents[2]
NAMES = [
    ('test_weak_jwt_secret_rejected_in_production', 1),
    ('test_weak_jwt_secret_allowed_in_development', 1),
    ('test_empty_or_short_jwt_secret_rejected_in_production[empty]', 1),
    ('test_empty_or_short_jwt_secret_rejected_in_production[whitespace]', 1),
    ('test_empty_or_short_jwt_secret_rejected_in_production[short]', 1),
    ('test_strong_jwt_secret_allowed_in_production', 1),
    ('test_settings_accept_complete_native_env_without_extra_fields', 1),
    ('test_settings_still_reject_unknown_env_keys', 1),
]


@pytest.mark.parametrize('name,count', NAMES, ids=[name for name, _ in NAMES])
def test_native_settings(name, count):
    # sys.executable here is CI's active backend test interpreter, not the outer
    # stdlib migration tool interpreter. Never inherit daily settings/pytest opts.
    """在子进程中运行原生配置用例并校验用例数量与结果。"""
    with tempfile.TemporaryDirectory(prefix='native-settings-') as scratch:
        report = Path(scratch) / 'results.xml'
        program = f'''
import sys, socket
sys.path.insert(0, {str(BACKEND)!r})
def denied(*args, **kwargs):
    raise AssertionError('NETWORK_FORBIDDEN')
socket.socket.connect = denied
socket.socket.connect_ex = denied
socket.create_connection = denied
import pytest
raise SystemExit(pytest.main({['-c', str(BACKEND / 'pytest.ini'), '--confcutdir', str(CASES.parent), '-p', 'no:cacheprovider', '--basetemp', str(Path(scratch) / 'tmp'), '--junitxml', str(report), str(CASES) + '::' + name]!r}))
'''
        result = subprocess.run([sys.executable, '-I', '-B', '-c', program], cwd=scratch,
                                env={'PYTEST_DISABLE_PLUGIN_AUTOLOAD': '1', 'HOME': scratch,
                                     'TMPDIR': scratch, 'ENV': 'development',
                                     'AUTH_BYPASS_FOR_TEST': '0'},
                                capture_output=True, text=True, timeout=30)
        assert result.returncode == 0, result.stdout + result.stderr
        suite = ET.parse(report).getroot().find('testsuite')
        assert suite is not None
        assert int(suite.attrib['tests']) == count
        assert len(suite.findall('testcase')) == count
        assert all(int(suite.attrib[key]) == 0 for key in ('errors', 'failures', 'skipped'))
        assert not any(suite.iter('skipped'))
        assert os.getcwd() != scratch
