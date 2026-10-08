"""有界脱敏诊断纯测试，不创建 Docker 或访问数据库。"""
from contextlib import redirect_stderr
import io
from pathlib import Path
import tempfile
import unittest

from tools.migration_parity.test_diagnostics import (
    MAX_DIAGNOSTIC, pytest_failure, redact, request_secrets, stderr_tail, worker_failure,
)


class DiagnosticTests(unittest.TestCase):
    def test_stderr_reads_the_terminal_state_not_the_startup_prefix(self):
        stream = io.BytesIO(b'startup\n' * 5000 + b'JAVA_IT_REPORTS failed\nJAVA_IT_CGROUP_MEMORY delta=0\n')
        result = stderr_tail(stream)
        self.assertLessEqual(len(result.encode()), MAX_DIAGNOSTIC)
        self.assertIn('JAVA_IT_REPORTS failed', result)
        self.assertIn('JAVA_IT_CGROUP_MEMORY delta=0', result)

    def test_partial_secret_at_tail_boundary_is_dropped(self):
        stream = io.BytesIO(b'a' * 64 + b'\nfailure\n')
        self.assertEqual(stderr_tail(stream, 20), 'failure\n')
        for value in (0, -1, MAX_DIAGNOSTIC + 1, True):
            with self.subTest(value=value), self.assertRaises(ValueError):
                stderr_tail(stream, value)

    def test_password_jwt_key_and_dsn_are_redacted(self):
        secret = 'a' * 64
        jwt = 'eyJmb28iOiJiYXIifQ.eyJzdWIiOiJ1In0.abcdefABC123'
        key = 'Z' * 43 + '='
        dsn = 'postgresql+psycopg2://owner:arbitrary-password@pg/questionbank_test'
        result = redact(' '.join((secret, jwt, key, dsn, 'known-nonhex-secret')),
                        ('known-nonhex-secret',))
        for item in (secret, jwt, key, 'arbitrary-password', 'known-nonhex-secret'):
            self.assertNotIn(item, result)
        self.assertIn('pg/questionbank_test', result)
        self.assertIn('<redacted>', result)

    def test_generated_spring_password_is_not_printed(self):
        secret = '9748659c-5f88-40b8-8a8e-ed46c672cb46'
        result = redact('Using generated security password: ' + secret + '\nstartup')
        self.assertNotIn(secret, result)
        self.assertIn('Using generated security password: <redacted>', result)
        self.assertIn('startup', result)

    def test_request_secrets_does_not_expand_other_fields(self):
        self.assertEqual(request_secrets(None), ())
        self.assertEqual(request_secrets({'credentials': 'bad'}), ('', '', ''))
        self.assertEqual(request_secrets({'credentials': {'password': 'p', 'jwt_secret': 'j'},
                                          'maintenance_password': 'm'}), ('p', 'j', 'm'))

    def test_pytest_reports_real_failures_without_known_secret(self):
        secret = 'unique-private-password'
        raw = ('<testsuites><testsuite tests="2" failures="1" errors="0" skipped="0">'
               '<testcase classname="test_metrics" name="delete_old">'
               '<failure message="permission denied ' + secret + '">'
               'Traceback\nE AssertionError: expected 1 but was 0 ' + secret +
               '</failure></testcase></testsuite></testsuites>')
        with tempfile.TemporaryDirectory() as folder:
            report = Path(folder) / 'result.xml'
            report.write_text(raw)
            output = io.StringIO()
            with redirect_stderr(output):
                pytest_failure(report, 1, (secret,))
        text = output.getvalue()
        self.assertIn('PYTHON_TEST_REPORT rc=1', text)
        self.assertIn('tests=2 failures=1', text)
        self.assertIn('test_metrics.delete_old', text)
        self.assertIn('expected 1 but was 0', text)
        self.assertNotIn(secret, text)

    def test_bad_missing_and_oversize_xml_fail_closed(self):
        with tempfile.TemporaryDirectory() as folder:
            report = Path(folder) / 'result.xml'
            for data in (None, b'<broken', b'<!DOCTYPE x [<!ENTITY x "bad">]><x/>',
                         b'x' * (1024 * 1024 + 1)):
                with self.subTest(data=None if data is None else len(data)):
                    if data is not None:
                        report.write_bytes(data)
                    output = io.StringIO()
                    with redirect_stderr(output):
                        pytest_failure(report, 1)
                    self.assertEqual(output.getvalue(), 'PYTHON_TEST_REPORT_UNAVAILABLE rc=1\n')

    def test_report_output_remains_bounded(self):
        raw = ('<testsuites><testsuite tests="20" failures="20">' +
               ''.join('<testcase name="case"><failure message="' + 'x' * 5000 +
                       '">' + 'E ' + 'y' * 5000 + '</failure></testcase>' for _ in range(20)) +
               '</testsuite></testsuites>')
        with tempfile.TemporaryDirectory() as folder:
            report = Path(folder) / 'result.xml'
            report.write_text(raw)
            output = io.StringIO()
            with redirect_stderr(output):
                pytest_failure(report, 1)
        self.assertLessEqual(len(output.getvalue()), MAX_DIAGNOSTIC + 1)

    def test_worker_exception_summary_is_redacted_and_bounded(self):
        secret = 'b' * 64
        output = io.StringIO()
        with redirect_stderr(output):
            worker_failure(ValueError('authorization ' + secret + ' x' * 3000),
                           {'maintenance_password': secret})
        self.assertIn('PYTHON_WORKER_FAILURE ValueError:', output.getvalue())
        self.assertNotIn(secret, output.getvalue())
        self.assertLessEqual(len(output.getvalue()), 2050)
