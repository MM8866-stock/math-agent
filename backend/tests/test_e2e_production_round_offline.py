"""Offline contract for the controlled frontend production build inside a round.

The production helper itself is exercised by
frontend/tests/unit/e2e-production.test.ts. Here only the Python owner is under
test: the build child's fixed label/argv/marker/env, its position after the live
API readiness gate and before the single port-3000 release, and the bounded
failure facts that may cross the diagnostic boundary. No child, socket or
filesystem effect is real: spawn/poll/wait are substituted, so this file never
proves a live build, start, browser or infrastructure run.
"""
from contextlib import nullcontext
from pathlib import Path
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
import e2e_round as owner_round  # noqa: E402
from e2e_infra import ResourceState  # noqa: E402


RUN_ID = 'b' * 32
ROOT = Path('/offline/root')
FRONTEND = ROOT / 'frontend'
BUILD_MARKER = ('E2E_FRONTEND_PRODUCTION_BUILD_OK:' + RUN_ID).encode('ascii')
BUILD_FACTS = ('frontend_build_exit_code', 'frontend_build_ready_marker',
               'frontend_build_stdout_closed')


class ProductionBuildOfflineTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(patch.stopall)
        self.configure()

    def configure(self, build_spec=None, fake_cases='import_pipeline', on_build_spawn=None):
        """Rebuild every substituted collaborator so subtests stay independent."""
        patch.stopall()
        self.events = []
        self.spawned = []
        self.waits = []
        self.build_spec = dict(returncode=0, ready=True, eof=True) if build_spec is None else build_spec
        self.on_build_spawn = on_build_spawn

        self.authority = Mock()
        self.authority.public_snapshot.return_value = SimpleNamespace(run_id=RUN_ID, active=True)

        def revoke(*, cleanup=False):
            self.events.append('cleanup' if cleanup else 'revoke')
            return SimpleNamespace(state=ResourceState.REMOVED)

        self.authority.revoke.side_effect = revoke
        self.children = Mock()
        self.children.uncertain = False
        self.children.spawn.side_effect = self.spawn
        self.children.poll.side_effect = lambda child: child.process.returncode
        self.children.pump.side_effect = lambda timeout=0.1: None
        self.children.stop.side_effect = self.stop

        self.supervisor = Mock()
        self.supervisor.active = True
        self.supervisor.thread = Mock()
        self.supervisor.thread.is_alive.return_value = True
        self.supervisor.phase = 'ready'
        self.supervisor.setup_ticket = None
        self.supervisor.claimed = {'setup', 'worker', 'api'}
        self.supervisor._state_lock = threading.Lock()
        self.supervisor.close.side_effect = lambda: self.events.append('supervisor-stop')

        self.fake_control = SimpleNamespace(
            REPO=Path('/offline/repo'),
            _Supervisor=Mock(return_value=self.supervisor),
            _api_listener_identity=Mock(return_value={'unit': 'identity'}),
            _environment=Mock(side_effect=self.environment),
        )
        self.context = {'root': str(ROOT), 'metadata': False, 'auth_bypass': '0',
                        'node': '/not-executed/node', 'python': '/not-executed/python',
                        'fake_cases': fake_cases}
        self.tokens = {role: role + '-unit-proof'
                       for role in ('frontend', 'setup', 'api', 'worker')}
        self.reservation = Mock()
        self.reservation.getsockname.return_value = ('127.0.0.1', 3000)
        self.reservation.close.side_effect = lambda: self.events.append('release')

        patch.object(owner_round, '_signals',
                     side_effect=lambda: nullcontext({'teardown': False})).start()
        patch.object(owner_round, '_cleanup_deadline',
                     side_effect=lambda: nullcontext()).start()
        self.emit = patch.object(owner_round, '_emit').start()
        patch.object(owner_round, '_Children', return_value=self.children).start()
        patch.object(owner_round, '_api_health', return_value=True).start()
        patch.object(owner_round, '_wait', side_effect=self.wait).start()

    # -- substituted collaborators -------------------------------------------
    def environment(self, _context, _token, _node, _python, *, purpose):
        self.events.append(('environment', purpose))
        return {'ROLE': purpose}

    def child(self, label, *, returncode=None, ready=False, eof=False, invalid_output=False):
        return SimpleNamespace(label=label, process=SimpleNamespace(returncode=returncode),
                               ready=ready, eof=eof, invalid_output=invalid_output,
                               failures=set(), retired=False, group_absent=False)

    def spawn(self, label, argv, *, cwd, env, marker=None):
        self.events.append(('spawn', label, list(argv), Path(cwd), dict(env), marker))
        defaults = {
            'node-version': dict(returncode=0, ready=True, eof=True),
            'setup': dict(returncode=0, eof=True),
            'worker': dict(returncode=None, ready=True, eof=False),
            'api': dict(returncode=None, eof=False),
            'frontend-build': dict(returncode=0, ready=True, eof=True),
            'playwright': dict(returncode=0, eof=True),
        }
        spec = dict(defaults.get(label, {}))
        if label == 'frontend-build':
            spec = dict(self.build_spec)
        child = self.child(label, **spec)
        self.spawned.append(child)
        if label == 'frontend-build' and self.on_build_spawn is not None:
            self.on_build_spawn()
        return child

    def wait(self, children, predicate, *, timeout, check):
        """One bounded observation; a false predicate means the deadline expired."""
        self.waits.append(timeout)
        check()
        if not predicate():
            raise owner_round.RoundError('Controlled child readiness deadline exceeded')

    def stop(self):
        self.events.append('children-stop')
        for child in self.spawned:
            child.process.returncode = 0 if child.process.returncode is None else child.process.returncode
            child.eof = True
            child.group_absent = True
        return True

    def launch(self):
        return owner_round.launch_round(
            self.context, SimpleNamespace(metadata=False), self.tokens, object(),
            authority=self.authority, frontend_reservation=self.reservation,
            control=self.fake_control,
        )

    # -- assertions ----------------------------------------------------------
    def spawn_events(self, label):
        return [event for event in self.events if event[0] == 'spawn' and event[1] == label]

    def failed(self):
        calls = [call for call in self.emit.call_args_list if call.args[0] == 'round-failed']
        self.assertEqual(len(calls), 1)
        return calls[0]

    def assert_build_refused(self, expected_code, expected_marker, expected_closed):
        self.assertEqual(self.launch(), 1)
        self.assertNotIn('release', self.events)
        self.reservation.close.assert_not_called()
        self.assertEqual(self.spawn_events('playwright'), [])
        failed = self.failed()
        self.assertEqual(failed.kwargs['failed_stage'], 'frontend-build')
        self.assertEqual(failed.kwargs['error_type'], 'RoundError')
        self.assertEqual(set(failed.kwargs),
                         {'failed_stage', 'error_type', *BUILD_FACTS})
        self.assertEqual(failed.kwargs['frontend_build_exit_code'], expected_code)
        self.assertIs(failed.kwargs['frontend_build_ready_marker'], expected_marker)
        self.assertIs(failed.kwargs['frontend_build_stdout_closed'], expected_closed)
        for call in self.emit.call_args_list:
            self.assertNotIn('STUB_PRIVATE_VALUE', repr(call))
            self.assertNotIn(str(ROOT), repr(call))
        self.assertEqual(self.events[-4:], ['revoke', 'supervisor-stop', 'children-stop', 'cleanup'])

    # -- tests ---------------------------------------------------------------
    def test_build_runs_after_live_api_readiness_and_before_the_single_release(self):
        self.assertEqual(self.launch(), 0)
        self.assertEqual([event[1] for event in self.events if event[0] == 'spawn'],
                         ['node-version', 'setup', 'worker', 'api', 'frontend-build', 'playwright'])
        self.assertEqual(self.waits, [10.0, owner_round.SETUP_TIMEOUT,
                                      owner_round.READINESS_TIMEOUT, owner_round.READINESS_TIMEOUT,
                                      owner_round.BUILD_TIMEOUT, owner_round.PLAYWRIGHT_TIMEOUT])
        spawns = [event[1] for event in self.events if event[0] == 'spawn']
        self.assertLess(spawns.index('api'), spawns.index('frontend-build'))
        self.assertLess(spawns.index('frontend-build'), spawns.index('playwright'))
        build_at = next(index for index, event in enumerate(self.events)
                        if event[0] == 'spawn' and event[1] == 'frontend-build')
        release_at = self.events.index('release')
        self.assertLess(build_at, release_at)
        self.reservation.close.assert_called_once()

    def test_build_child_uses_the_fixed_owned_helper_argv_marker_and_frontend_environment(self):
        self.assertEqual(self.launch(), 0)
        spawn = self.spawn_events('frontend-build')[0]
        self.assertEqual(spawn[2], ['/not-executed/node',
                                    str(FRONTEND / 'scripts' / 'e2e-production.cjs'), 'build'])
        self.assertEqual(spawn[3], FRONTEND)
        self.assertEqual(spawn[4], {'ROLE': 'frontend'})
        self.assertNotIn('NODE_ENV', spawn[4])
        self.assertEqual(spawn[5], BUILD_MARKER)
        # The helper, not the Python owner, owns the production NODE_ENV switch.
        self.assertEqual([call.kwargs['purpose']
                          for call in self.fake_control._environment.call_args_list],
                         ['frontend', 'setup', 'worker', 'api', 'frontend', 'frontend'])

    def test_build_waits_for_exit_and_stdout_eof(self):
        self.configure(build_spec=dict(returncode=0, ready=True, eof=False))
        self.assert_build_refused(0, True, False)

    def test_build_failure_never_releases_port_3000_or_starts_playwright(self):
        for spec, expected in (
            (dict(returncode=1, ready=True, eof=True), (1, True, True)),
            (dict(returncode=0, ready=False, eof=True), (0, False, True)),
            (dict(returncode=None, ready=False, eof=False), (None, False, False)),
            (dict(returncode='STUB_PRIVATE_VALUE', ready=False, eof=True), (None, False, True)),
        ):
            with self.subTest(spec=spec):
                self.configure(build_spec=spec)
                self.assert_build_refused(*expected)

    def test_revocation_during_build_stops_before_release_and_playwright(self):
        def revoke():
            self.authority.public_snapshot.return_value.active = False

        self.configure(on_build_spawn=revoke)
        self.assertEqual(self.launch(), 1)
        self.assertNotIn('release', self.events)
        self.assertEqual(self.spawn_events('playwright'), [])
        failed = self.failed()
        self.assertEqual(failed.kwargs['failed_stage'], 'frontend-build')
        self.assertEqual(self.events[-4:], ['revoke', 'supervisor-stop', 'children-stop', 'cleanup'])

    def test_build_timeout_is_the_dedicated_300_second_budget(self):
        self.assertEqual(owner_round.BUILD_TIMEOUT, 300.0)
        self.configure(build_spec=dict(returncode=None, ready=False, eof=False))
        self.assert_build_refused(None, False, False)
        self.assertIn(owner_round.BUILD_TIMEOUT, self.waits)

    def test_build_failure_keeps_the_original_playwright_failure_categories(self):
        self.configure(build_spec=dict(returncode=1, ready=True, eof=True))
        self.assertEqual(self.launch(), 1)
        self.assertEqual(owner_round._PLAYWRIGHT_FAILURES, (
            ('takeover-evidence-timeout', b'IMPORT_PIPELINE: takeover evidence did not reach the expected phase'),
            ('takeover-evidence-invalid', b'E2E_CONTROL: invalid takeover evidence'),
            ('control-refused', b'E2E_CONTROL:'),
            ('frontend-capability-rejected', b'live frontend capability was rejected'),
            ('frontend-context-mismatch', b'frontend process does not match the exact non-private context'),
            ('durable-lease-invalid', b'invalid durable lease'),
            ('module-not-found', b'Cannot find module'),
            ('module-not-found', b'ERR_MODULE_NOT_FOUND'),
            ('module-format', b'ERR_REQUIRE_ESM'),
            ('browser-not-installed', b"Executable doesn't exist"),
            ('webserver-start-failed', b'Process from config.webServer'),
        ))
        for tag, fragment in owner_round._PLAYWRIGHT_FAILURES:
            self.assertNotIn(b'build', fragment)
            self.assertNotIn('build', tag)

    def test_build_does_not_change_the_fixed_spec_argv(self):
        for fake_cases, spec in (('import_pipeline', 'import-pipeline.spec.ts'),
                                 ('auth_only', 'browser-auth.spec.ts')):
            with self.subTest(fake_cases=fake_cases):
                self.configure(fake_cases=fake_cases)
                self.assertEqual(self.launch(), 0)
                spawn = self.spawn_events('playwright')[0]
                self.assertEqual(spawn[2], [
                    '/not-executed/node',
                    str(FRONTEND / 'node_modules' / '@playwright' / 'test' / 'cli.js'),
                    'test', spec, '--project=chromium',
                ])
                self.assertEqual(spawn[3], FRONTEND)

    def test_takeover_cache_observed_only_on_exact_playwright_stage_failure(self):
        for case, code, expected in (
            ('import_worker_takeover', 7, 'pending'),
            ('import_worker_takeover', None, 'pending'),
            ('import_pipeline', 7, None),
            ('import_worker_takeover_extra', 7, None),
            ('import_worker_takeover', 0, None),
        ):
            with self.subTest(case=case, code=code):
                self.configure(fake_cases=case)
                self.supervisor._takeover_evidence = owner_round.TakeoverEvidenceCache(RUN_ID)

                def spawn(*args, **kwargs):
                    child = self.spawn(*args, **kwargs)
                    if child.label == 'playwright':
                        child.process.returncode = code
                    return child

                self.children.spawn.side_effect = spawn
                observed = owner_round._observe_takeover_cache

                def observe(supervisor):
                    self.assertNotIn('revoke', self.events)
                    return observed(supervisor)

                with patch.object(owner_round, '_observe_takeover_cache', side_effect=observe) as sample:
                    self.assertEqual(self.launch(), int(code != 0))
                if expected is None:
                    sample.assert_not_called()
                    if code != 0:
                        self.assertNotIn('takeover_cache_phase', self.failed().kwargs)
                else:
                    sample.assert_called_once_with(self.supervisor)
                    failure = self.failed().kwargs
                    self.assertEqual(failure['failed_stage'], 'playwright')
                    self.assertEqual(failure['playwright_exit_code'], code)
                    self.assertEqual(failure['takeover_cache_phase'], expected)
                self.assertEqual(self.events[-4:], ['revoke', 'supervisor-stop', 'children-stop', 'cleanup'])

    def test_successful_build_still_removes_exact_infrastructure(self):
        self.assertEqual(self.launch(), 0)
        stages = [call.args[0] for call in self.emit.call_args_list]
        self.assertIn('exact-infrastructure-removed', stages)
        self.assertNotIn('infrastructure-retained', stages)


if __name__ == '__main__':
    unittest.main()
