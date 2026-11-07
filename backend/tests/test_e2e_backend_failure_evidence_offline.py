"""Private bounded failure metadata only; no child output, resource or network I/O."""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
import e2e_backend as backend


class BackendFailureEvidenceOfflineTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='mathagent-failure-evidence-')
        self.addCleanup(temporary.cleanup)
        self.parent = Path(temporary.name).resolve()
        self.root = self.parent / ('math-agent-e2e-' + 'a' * 32)
        self.root.mkdir(mode=0o700)
        self.storage = self.root / 'storage'
        self.storage.mkdir(mode=0o700)
        self.grant = {'run_id': 'a' * 32, 'root': str(self.root), 'storage': str(self.storage)}
        for patcher in (
            patch.object(backend, '_CONTEXT', self.grant),
            patch.object(backend, '_PURPOSE', 'setup'),
            patch('socket.socket', side_effect=AssertionError('network forbidden')),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    @staticmethod
    def failure():
        try:
            raise RuntimeError('STUB_PRIVATE_VALUE password=do-not-serialize')
        except RuntimeError as error:
            return error

    def test_failure_file_is_private_bounded_and_contains_no_exception_value_or_globals(self):
        backend._record_failure_evidence(self.failure())
        path = self.storage / 'backend-setup-failure.json'
        encoded = path.read_bytes()
        value = json.loads(encoded)
        self.assertLessEqual(len(encoded), 8192)
        self.assertEqual(set(value), {'protocol', 'run_id', 'purpose', 'error_type', 'frames'})
        self.assertEqual((value['protocol'], value['run_id'], value['purpose'], value['error_type']),
                         (1, self.grant['run_id'], 'setup', 'RuntimeError'))
        self.assertTrue(value['frames'])
        for frame in value['frames']:
            self.assertEqual(set(frame), {'file', 'function', 'line'})
            self.assertGreater(frame['line'], 0)
            self.assertNotIn('/', frame['file'])
        self.assertNotIn(b'STUB_PRIVATE_VALUE', encoded)
        self.assertNotIn(b'password=', encoded)
        self.assertNotIn(str(self.parent).encode(), encoded)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(path.stat().st_nlink, 1)

    def test_second_error_cannot_overwrite_the_first_evidence(self):
        backend._record_failure_evidence(self.failure())
        path = self.storage / 'backend-setup-failure.json'
        original = path.read_bytes()
        backend._record_failure_evidence(ValueError('private replacement'))
        self.assertEqual(path.read_bytes(), original)

    def test_symlink_cannot_overwrite_an_unrelated_file(self):
        unrelated = self.parent / 'unrelated'
        unrelated.write_text('unchanged', encoding='utf-8')
        (self.storage / 'backend-setup-failure.json').symlink_to(unrelated)
        backend._record_failure_evidence(self.failure())
        self.assertEqual(unrelated.read_text(encoding='utf-8'), 'unchanged')

    def test_no_context_or_invalid_purpose_or_scope_creates_nothing(self):
        for context, purpose in ((None, 'setup'), (self.grant, None), (self.grant, 'frontend'),
                                 ({**self.grant, 'storage': str(self.parent)}, 'setup')):
            with self.subTest(purpose=purpose), patch.object(backend, '_CONTEXT', context), \
                    patch.object(backend, '_PURPOSE', purpose):
                backend._record_failure_evidence(self.failure())
                self.assertEqual(list(self.storage.iterdir()), [])

    def test_logger_failure_retains_only_exception_metadata_not_formatted_output(self):
        logger = logging.Logger('private-worker-evidence')
        logger.propagate = False
        with patch.object(backend, '_PURPOSE', 'worker'):
            backend._attach_failure_evidence_logger(logger=logger)
            backend._attach_failure_evidence_logger(logger=logger)
            self.assertEqual(len(logger.handlers), 1)
            try:
                raise ValueError('STUB_PRIVATE_EXCEPTION')
            except ValueError:
                logger.exception('STUB_PRIVATE_OUTPUT %s', 'password=not-retained')
        path = self.storage / 'backend-worker-failure.json'
        encoded = path.read_bytes()
        self.assertEqual(json.loads(encoded)['error_type'], 'ValueError')
        self.assertNotIn(b'STUB_PRIVATE', encoded)
        self.assertNotIn(b'password=', encoded)

    def test_retry_error_inside_exception_context_retains_only_active_exception_metadata(self):
        logger = logging.Logger('private-retry-evidence')
        logger.propagate = False
        with patch.object(backend, '_PURPOSE', 'worker'):
            backend._attach_failure_evidence_logger(logger=logger)
            try:
                raise ConnectionError('STUB_PRIVATE_EXCEPTION')
            except ConnectionError:
                # Celery's broker retry errback omits exc_info; never inspect or
                # format its message/arguments to recover the active exception.
                logger.error('STUB_PRIVATE_OUTPUT %s', 'password=not-retained')
        encoded = (self.storage / 'backend-worker-failure.json').read_bytes()
        value = json.loads(encoded)
        self.assertEqual(value['error_type'], 'ConnectionError')
        self.assertTrue(value['frames'])
        self.assertNotIn(b'STUB_PRIVATE', encoded)
        self.assertNotIn(b'password=', encoded)

    def test_warning_or_error_without_exception_retains_no_raw_message(self):
        logger = logging.Logger('private-nonfatal-evidence')
        logger.propagate = False
        backend._attach_failure_evidence_logger(logger=logger)
        logger.error('STUB_PRIVATE_OUTPUT')
        try:
            raise ValueError('STUB_PRIVATE_EXCEPTION')
        except ValueError:
            logger.warning('STUB_PRIVATE_WARNING', exc_info=True)
        self.assertEqual(list(self.storage.iterdir()), [])

    def test_untrusted_directory_mode_refuses_diagnostic_write(self):
        os.chmod(self.storage, 0o755)
        backend._record_failure_evidence(self.failure())
        self.assertEqual(list(self.storage.iterdir()), [])


if __name__ == '__main__':
    unittest.main()
