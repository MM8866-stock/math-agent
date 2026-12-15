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


@pytest.fixture(scope='module')
def _native_settings_batch(request):
    # sys.executable here is CI's active backend test interpreter, not the outer
    # stdlib migration tool interpreter. Never inherit daily settings/pytest opts.
    """在单个隔离 -I -B 子进程中批量运行选中的原生配置用例并逐例恢复干净环境快照。"""
    this_file = Path(__file__).resolve()
    selected_names: list[str] = []
    for item in request.session.items:
        if Path(item.path).resolve() == this_file and hasattr(item, 'callspec'):
            case_name = item.callspec.params.get('name')
            if case_name is not None and case_name not in selected_names:
                selected_names.append(case_name)
    if not selected_names:
        selected_names = [case_name for case_name, _ in NAMES]

    counts_by_name = dict(NAMES)
    expected_total = sum(counts_by_name[case_name] for case_name in selected_names)
    nodeids = [f'{CASES}::{case_name}' for case_name in selected_names]

    with tempfile.TemporaryDirectory(prefix='native-settings-') as scratch:
        report = Path(scratch) / 'results.xml'
        pytest_args = [
            '-c', str(BACKEND / 'pytest.ini'),
            '--confcutdir', str(CASES.parent),
            '-p', 'no:cacheprovider',
            '--basetemp', str(Path(scratch) / 'tmp'),
            '--junitxml', str(report),
            *nodeids,
        ]
        program = f'''
import os, socket, sys
sys.path.insert(0, {str(BACKEND)!r})
def denied(*args, **kwargs):
    raise AssertionError('NETWORK_FORBIDDEN')
socket.socket.connect = denied
socket.socket.connect_ex = denied
socket.create_connection = denied
_BASE_ENV = dict(os.environ)
_BASE_CWD = os.getcwd()
class _CaseIsolationPlugin:
    def _restore(self):
        os.environ.clear()
        os.environ.update(_BASE_ENV)
        os.chdir(_BASE_CWD)
    def pytest_runtest_setup(self, item):
        self._restore()
    def pytest_runtest_teardown(self, item, nextitem):
        self._restore()
import pytest
raise SystemExit(pytest.main({pytest_args!r}, plugins=[_CaseIsolationPlugin()]))
'''
        result = subprocess.run(
            [sys.executable, '-I', '-B', '-c', program],
            cwd=scratch,
            env={
                'PYTEST_DISABLE_PLUGIN_AUTOLOAD': '1',
                'HOME': scratch,
                'TMPDIR': scratch,
                'ENV': 'development',
                'AUTH_BYPASS_FOR_TEST': '0',
            },
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert os.getcwd() != scratch
        assert result.returncode == 0, result.stdout + result.stderr
        suite = ET.parse(report).getroot().find('testsuite')
        assert suite is not None
        assert int(suite.attrib['tests']) == expected_total
        testcases = suite.findall('testcase')
        assert len(testcases) == expected_total
        assert all(int(suite.attrib[key]) == 0 for key in ('errors', 'failures', 'skipped'))
        assert not any(suite.iter('skipped'))
        by_name: dict[str, list[dict[str, bool]]] = {}
        for testcase in testcases:
            case_name = testcase.attrib['name']
            by_name.setdefault(case_name, []).append({
                'failed': testcase.find('failure') is not None,
                'errored': testcase.find('error') is not None,
                'skipped': testcase.find('skipped') is not None,
            })
        return by_name


@pytest.mark.parametrize('name,count', NAMES, ids=[name for name, _ in NAMES])
def test_native_settings(name, count, _native_settings_batch):
    """校验单个隔离原生配置用例的数量与执行结果。"""
    records = _native_settings_batch.get(name, [])
    assert len(records) == count
    assert all(not r['failed'] and not r['errored'] and not r['skipped'] for r in records)
