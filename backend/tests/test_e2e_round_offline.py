"""Owner CLI/lifecycle contracts with substituted I/O; never starts a round."""
from contextlib import nullcontext, redirect_stderr, redirect_stdout
import hashlib
import io
import os
from pathlib import Path
import signal
import socket
import stat
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
import e2e_control as control  # noqa: E402
import e2e_round as owner_round  # noqa: E402
from e2e_infra import ResourceState  # noqa: E402


class RoundCLIOfflineTests(unittest.TestCase):
    @staticmethod
    def arguments():
        return ['e2e_control.py', 'run', '--docker-socket', '/not-used/docker.sock',
                '--platform', 'linux/arm64', '--postgres-image', 'pgvector/pgvector@sha256:' + 'a' * 64,
                '--redis-image', 'redis@sha256:' + 'b' * 64,
                '--python', '/not-used/python', '--node', '/not-used/node']

    def assert_rejected_without_echo(self, extra):
        stderr, stdout = io.StringIO(), io.StringIO()
        with patch.object(sys, 'argv', self.arguments() + extra), redirect_stderr(stderr), \
                redirect_stdout(stdout), patch.object(control, '_run') as run:
            with self.assertRaises(SystemExit) as result:
                control.main()
        self.assertEqual(result.exception.code, 2)
        run.assert_not_called()
        self.assertNotIn('STUB_PRIVATE_VALUE', stderr.getvalue() + stdout.getvalue())

    def test_removed_database_or_redis_cli_urls_are_rejected_without_value_echo(self):
        for option, value in (
            ('--redis', 'redis://default:STUB_PRIVATE_VALUE@127.0.0.1:15433/15'),
            ('--database-sync', 'postgresql+psycopg2://e2e_user:STUB_PRIVATE_VALUE@127.0.0.1:15432/questionbank_e2e'),
        ):
            with self.subTest(option=option):
                self.assert_rejected_without_echo([option, value])

    def test_invalid_choice_or_numeric_option_does_not_echo_the_input(self):
        for option in ('--platform', '--auth-bypass', '--fake-port'):
            with self.subTest(option=option):
                self.assert_rejected_without_echo([option, 'STUB_PRIVATE_VALUE'])

    def test_help_still_works_without_owner_or_resource_access(self):
        output = io.StringIO()
        with patch.object(sys, 'argv', ['e2e_control.py', 'run', '--help']), \
                redirect_stdout(output), patch.object(control, '_run') as run:
            with self.assertRaises(SystemExit) as result:
                control.main()
        self.assertEqual(result.exception.code, 0)
        self.assertIn('--docker-socket', output.getvalue())
        self.assertIn('--postgres-image', output.getvalue())
        self.assertNotIn('--database-sync', output.getvalue())
        run.assert_not_called()


class RoundPreflightOfflineTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(patch.stopall)
        self.temporary = tempfile.TemporaryDirectory(prefix='mathagent-round-contract-')
        self.root = Path(self.temporary.name).resolve()
        self.addCleanup(self.cleanup_temporary)
        self.repo = self.root / 'repo'
        dependencies = self.repo / 'frontend' / 'node_modules'
        for relative in ('@playwright/test/cli.js', 'next/dist/bin/next'):
            entry = dependencies / relative
            entry.parent.mkdir(parents=True, exist_ok=True)
            entry.write_text('// inert test fixture\n', encoding='utf-8')
        base_python = self.root / 'base-python'
        base_python.write_text('inert', encoding='utf-8')
        base_python.chmod(0o700)
        self.venv_python = self.root / 'venv-python'
        self.venv_python.symlink_to(base_python)
        self.node = self.root / 'node'
        self.node.write_text('inert', encoding='utf-8')
        self.node.chmod(0o700)
        self.arguments = SimpleNamespace(
            metadata=False, docker_socket='/unit-only/docker.sock', platform='linux/arm64',
            postgres_image='docker.io/pgvector/pgvector@sha256:' + hashlib.sha256(b'unit-pg').hexdigest(),
            redis_image='docker.io/library/redis@sha256:' + hashlib.sha256(b'unit-redis').hexdigest(),
            python=str(self.venv_python), node=str(self.node),
            auth_bypass='0', fake_port=19090, fake_cases='plain_with_source_tag',
        )
        original_stat = Path.stat

        def fake_docker_stat(path, **kwargs):
            if path == Path('/unit-only/docker.sock'):
                return SimpleNamespace(st_mode=stat.S_IFSOCK | 0o600)
            return original_stat(path, **kwargs)

        patch.object(Path, 'stat', fake_docker_stat).start()
        patch.object(socket.socket, 'connect', side_effect=AssertionError('no network permitted')).start()
        patch.object(socket.socket, 'bind', side_effect=AssertionError('no listener permitted')).start()
        patch.object(owner_round.subprocess, 'Popen', side_effect=AssertionError('no child permitted')).start()
        patch.object(owner_round, 'DockerInfraAdapter', side_effect=AssertionError('no resources permitted')).start()

    def cleanup_temporary(self):
        target = Path(self.temporary.name).resolve()
        self.assertEqual(target, self.root)
        self.assertEqual(target.parent, Path(tempfile.gettempdir()).resolve())
        self.assertTrue(target.name.startswith('mathagent-round-contract-'))
        self.temporary.cleanup()

    def test_explicit_preflight_preserves_venv_symlink_and_ignores_ambient_targets(self):
        with patch.dict(os.environ, {'DOCKER_HOST': 'tcp://192.0.2.1', 'PGHOST': 'foreign',
                                     'DATABASE_URL_SYNC': 'STUB_PRIVATE_VALUE'}, clear=True):
            options = owner_round.validate_options(self.arguments, repo=self.repo)
        self.assertEqual(options.python, str(self.venv_python))
        self.assertNotEqual(options.python, str(self.venv_python.resolve()))
        self.assertEqual(options.docker_socket, '/unit-only/docker.sock')
        self.assertEqual(options.auth_bypass, '0')

    def test_unsupported_or_ambiguous_input_is_refused_before_round_side_effects(self):
        invalid = [
            {'metadata': True}, {'auth_bypass': '1'}, {'auth_bypass': True},
            {'database_sync': 'STUB_PRIVATE_VALUE'}, {'redis': 'STUB_PRIVATE_VALUE'},
            {'postgres_image': 'STUB_PRIVATE_VALUE'}, {'platform': 'linux/unknown'},
            {'docker_socket': '/unit-only/../docker.sock'}, {'fake_port': True},
            {'fake_port': 3000}, {'fake_cases': '../uncontrolled-file'},
        ]
        for change in invalid:
            arguments = SimpleNamespace(**(vars(self.arguments) | change))
            with self.subTest(fields=tuple(change)), self.assertRaises(owner_round.RoundError) as error:
                owner_round.validate_options(arguments, repo=self.repo)
            self.assertNotIn('STUB_PRIVATE_VALUE', str(error.exception))

    def test_only_application_listener_ports_are_reserved_not_obsolete_fixed_database_ports(self):
        for port in (3000, 8000, 80, 65536):
            candidate = SimpleNamespace(**(vars(self.arguments) | {'fake_port': port}))
            with self.subTest(port=port), self.assertRaises(owner_round.RoundError):
                owner_round.validate_options(candidate, repo=self.repo)
        for port in (15432, 16379):
            candidate = SimpleNamespace(**(vars(self.arguments) | {'fake_port': port}))
            with self.subTest(port=port):
                self.assertEqual(owner_round.validate_options(candidate, repo=self.repo).fake_port, port)

    def test_executable_dependency_symlink_cannot_escape_its_checkout(self):
        dependency = self.repo / 'frontend' / 'node_modules' / '@playwright/test/cli.js'
        # This test owns the exact file created in setUp; verify before unlink.
        self.assertTrue(dependency.resolve().is_relative_to(self.root))
        dependency.unlink()
        dependency.symlink_to(self.node)
        with self.assertRaisesRegex(owner_round.RoundError, 'escapes this checkout'):
            owner_round.validate_options(self.arguments, repo=self.repo)

    def test_closed_runtime_does_not_create_lease_or_resources_even_after_valid_preflight(self):
        fake_control = SimpleNamespace(REPO=self.repo, RUNTIME_READY=False, LEASE_ROOT=Mock())
        with self.assertRaisesRegex(owner_round.RoundError, 'gate is closed'):
            owner_round.run_owned(self.arguments, control=fake_control)
        fake_control.LEASE_ROOT.mkdir.assert_not_called()

    def test_endpoint_reservation_failure_reports_only_fixed_stage_and_numeric_errno(self):
        for index, (failing, expected_stage) in enumerate((
            ('ipv6', 'reserve-ipv6-loopback-endpoints'),
            ('api', 'reserve-api-listener'),
            ('frontend', 'reserve-frontend-endpoint'),
        )):
            fake_control = SimpleNamespace(
                REPO=self.repo, PROTOCOL=2, RUNTIME_READY=True, LEASE_ROOT=self.root / f'lease-{index}',
                TEMP_ROOT=self.root, _new_tokens=Mock(return_value={}), _token_hashes=Mock(return_value={}),
                _owned_directory=Mock(), _write_new=Mock(), validate_owned_paths=Mock(),
                _ipv6_loopback_fence=Mock(side_effect=lambda: nullcontext()),
                _owned_api_listener=Mock(side_effect=lambda: nullcontext(object())),
                _copy_frontend=Mock(),
            )
            private_error = OSError(48, 'STUB_PRIVATE_VALUE')
            if failing == 'ipv6':
                fake_control._ipv6_loopback_fence.side_effect = private_error
            elif failing == 'api':
                fake_control._owned_api_listener.side_effect = private_error
            frontend_side_effect = private_error if failing == 'frontend' else lambda: nullcontext(object())
            with self.subTest(endpoint=failing), \
                    patch.object(owner_round, '_signals', side_effect=lambda: nullcontext({'teardown': False})), \
                    patch.object(owner_round, '_fsync_directory'), \
                    patch.object(owner_round, '_frontend_port', side_effect=frontend_side_effect), \
                    patch.object(owner_round, '_emit') as emit:
                self.assertEqual(owner_round.run_owned(self.arguments, control=fake_control), 1)
                failure = next(call for call in emit.call_args_list if call.args[0] == 'retained-after-failure')
                self.assertEqual(failure.kwargs, {
                    'failed_stage': expected_stage, 'error_type': 'OSError', 'error_errno': 48,
                })
                self.assertNotIn('STUB_PRIVATE_VALUE', repr(emit.call_args_list))
                fake_control._copy_frontend.assert_not_called()

    def test_backend_argv_keeps_explicit_venv_and_isolated_trusted_bootstrap(self):
        arguments = owner_round._backend_argv({'python': str(self.venv_python)}, 'worker', repo=self.repo)
        self.assertEqual(arguments[:4], [str(self.venv_python), '-I', '-B', '-c'])
        self.assertIn(str(self.repo / 'scripts' / 'e2e_backend.py'), arguments[4])
        self.assertIn('sys.path.insert(0,', arguments[4])

    def test_broken_diagnostic_pipe_never_interrupts_teardown_control_flow(self):
        with patch('builtins.print', side_effect=BrokenPipeError('STUB_PRIVATE_VALUE')):
            self.assertIsNone(owner_round._emit('fixed-stage', 'a' * 32))

    def test_import_pipeline_case_is_reachable_from_the_fixed_cli_preflight(self):
        exact = SimpleNamespace(**(vars(self.arguments) | {'fake_cases': 'import_pipeline'}))
        self.assertEqual(owner_round.validate_options(exact, repo=self.repo).fake_cases, 'import_pipeline')
        for near_miss in ('import-pipeline', 'Import_Pipeline', 'import_pipeline '):
            with self.subTest(fake_cases=near_miss), self.assertRaises(owner_round.RoundError):
                owner_round.validate_options(
                    SimpleNamespace(**(vars(self.arguments) | {'fake_cases': near_miss})), repo=self.repo)


class ChildOwnershipOfflineTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(patch.stopall)
        self.selector = Mock()
        self.selector.select.return_value = []
        patch.object(owner_round.selectors, 'DefaultSelector', return_value=self.selector).start()
        self.children = owner_round._Children()
        self.process = Mock()
        self.process.pid = 424242  # Never used in a real OS call.
        self.process.returncode = None
        self.process.poll.side_effect = lambda: self.process.returncode
        self.child = owner_round._Child('unit-child', self.process)
        self.child.eof = True
        self.children.children.append(self.child)
        self.killpg = patch.object(owner_round.os, 'killpg').start()
        self.getpgid = patch.object(owner_round.os, 'getpgid', return_value=self.process.pid).start()

    def test_playwright_output_retains_only_fixed_failure_categories_not_messages(self):
        self.child.label, self.child.eof = 'playwright', False
        self.selector.select.return_value = [(SimpleNamespace(data=self.child, fd=17), 1)]
        data = (b'STUB_PRIVATE_VALUE E2E_CONTROL: live frontend capability was rejected\n'
                b"Error: Cannot find module 'STUB_PRIVATE_VALUE'\n"
                b'no recognized diagnostic STUB_PRIVATE_VALUE\n')
        with patch.object(owner_round.os, 'read', side_effect=[data, BlockingIOError()]):
            self.children.pump()
        self.assertEqual(self.child.failures, {'control-refused', 'frontend-capability-rejected', 'module-not-found'})
        self.assertEqual(self.child.line, bytearray())
        self.assertNotIn('STUB_PRIVATE_VALUE', repr(self.child))
        self.assertFalse(self.child.ready)

    def test_reaped_group_never_gets_a_nonzero_signal_even_if_numeric_group_exists(self):
        self.process.returncode = 0
        self.assertEqual(self.children.poll(self.child), 0)
        self.assertTrue(self.child.retired)
        self.assertTrue(self.children.uncertain)
        self.children._signal(self.child, signal.SIGKILL)
        self.assertFalse(self.children.stop())
        self.assertTrue(all(call.args[1] == 0 for call in self.killpg.call_args_list))
        self.getpgid.assert_not_called()

    def test_live_leader_signals_only_matching_group_then_retires_and_reaps(self):
        def killpg(_pid, signum):
            if signum == 0:
                raise ProcessLookupError()
            self.process.returncode = 0
        self.killpg.side_effect = killpg
        self.assertTrue(self.children.stop())
        self.assertEqual([call.args[1] for call in self.killpg.call_args_list], [signal.SIGINT, 0])
        self.assertTrue(self.child.retired)
        self.process.wait.assert_called_once_with(timeout=0.1)
        self.selector.close.assert_called_once()

    def test_changed_live_process_group_is_not_a_signaling_authority(self):
        self.getpgid.return_value = self.process.pid + 1
        self.children._signal(self.child, signal.SIGTERM)
        self.assertTrue(self.children.uncertain)
        self.killpg.assert_not_called()

    def test_tracking_precedes_fallible_pipe_registration(self):
        self.children.children.clear()
        self.process.stdout.fileno.return_value = 17  # All FD syscalls substituted.
        self.selector.register.side_effect = RuntimeError('REGISTRATION_FAILED')
        with patch.object(owner_round.subprocess, 'Popen', return_value=self.process) as spawn, \
                patch.object(owner_round.os, 'set_blocking'), self.assertRaisesRegex(RuntimeError, 'REGISTRATION_FAILED'):
            self.children.spawn('setup', ['/not-executed/python'], cwd=Path('/offline'), env={'ONLY_ROLE': 'setup'})
        self.assertTrue(self.children.uncertain)
        self.assertIs(self.children.children[0].process, self.process)
        self.assertTrue(spawn.call_args.kwargs['start_new_session'])
        self.assertTrue(spawn.call_args.kwargs['close_fds'])
        self.assertEqual(spawn.call_args.kwargs['env'], {'ONLY_ROLE': 'setup'})


class LaunchFailureOfflineTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(patch.stopall)
        self.events = []
        self.authority = Mock()
        self.authority.public_snapshot.return_value = SimpleNamespace(run_id='a' * 32, active=True)

        def revoke(*, cleanup=False):
            self.events.append('cleanup' if cleanup else 'revoke')
            return SimpleNamespace(state=ResourceState.REMOVED)

        self.authority.revoke.side_effect = revoke
        self.children = Mock()
        self.children.stop.side_effect = lambda: self.events.append('children-stop') or True
        self.supervisor = Mock()
        self.supervisor.close.side_effect = lambda: self.events.append('supervisor-stop')
        self.fake_control = SimpleNamespace(
            REPO=Path('/offline/repo'), _Supervisor=Mock(return_value=self.supervisor),
            _api_listener_identity=Mock(return_value={'unit': 'identity'}),
            _environment=Mock(return_value={'ONLY_ROLE': 'frontend'}),
        )
        self.context = {'root': '/offline/root', 'metadata': False, 'auth_bypass': '0',
                        'node': '/not-executed/node', 'python': '/not-executed/python'}
        self.tokens = {role: role + '-unit-proof' for role in ('frontend', 'setup', 'api', 'worker')}
        patch.object(owner_round, '_signals', side_effect=lambda: nullcontext({'teardown': False})).start()
        patch.object(owner_round, '_cleanup_deadline', side_effect=lambda: nullcontext()).start()
        self.emit = patch.object(owner_round, '_emit').start()
        self.constructor = patch.object(owner_round, '_Children', return_value=self.children).start()
        patch.object(socket.socket, 'connect', side_effect=AssertionError('network forbidden')).start()
        patch.object(owner_round.subprocess, 'Popen', side_effect=AssertionError('real child forbidden')).start()

    def launch(self):
        return owner_round.launch_round(
            self.context, SimpleNamespace(metadata=False), self.tokens, object(),
            authority=self.authority, frontend_reservation=Mock(), control=self.fake_control,
        )

    def test_constructor_failure_revokes_before_single_cleanup_with_no_child(self):
        self.constructor.side_effect = RuntimeError('STUB_PRIVATE_VALUE')
        self.assertEqual(self.launch(), 1)
        self.assertEqual(self.events, ['revoke', 'cleanup'])
        self.assertTrue(all('STUB_PRIVATE_VALUE' not in repr(call) for call in self.emit.call_args_list))

    def test_supervisor_construction_failure_stops_tracked_children_before_cleanup(self):
        self.fake_control._Supervisor.side_effect = RuntimeError('CONSTRUCTION_FAILED')
        self.assertEqual(self.launch(), 1)
        self.assertEqual(self.events, ['revoke', 'children-stop', 'cleanup'])

    def test_uncertain_spawn_or_stop_revokes_and_retains_infrastructure(self):
        self.children.spawn.side_effect = RuntimeError('SPAWN_FAILED')
        self.children.stop.side_effect = lambda: self.events.append('children-stop') or False
        self.assertEqual(self.launch(), 1)
        self.assertEqual(self.events, ['revoke', 'supervisor-stop', 'children-stop'])
        self.assertFalse(any(call.kwargs.get('cleanup') for call in self.authority.revoke.call_args_list))

    def test_supervisor_stop_failure_still_stops_children_but_does_not_delete(self):
        self.children.spawn.side_effect = RuntimeError('SPAWN_FAILED')
        self.supervisor.close.side_effect = RuntimeError('CLOSE_FAILED')
        self.assertEqual(self.launch(), 1)
        self.assertEqual(self.events, ['revoke', 'children-stop'])

    def test_worker_timeout_reports_only_bounded_non_secret_lifecycle_facts(self):
        for code, marker in ((None, False), (0, False), (1, False), (None, True), ('STUB_PRIVATE_VALUE', False)):
            with self.subTest(code=code, marker=marker):
                self.events.clear()
                self.emit.reset_mock()
                self.children.spawn.side_effect = [
                    SimpleNamespace(process=SimpleNamespace(returncode=0), ready=True, eof=True, invalid_output=False),
                    SimpleNamespace(process=SimpleNamespace(returncode=0)),
                    SimpleNamespace(process=SimpleNamespace(returncode=code), ready=marker, eof=False),
                ]
                self.supervisor._state_lock = threading.Lock()
                self.supervisor.phase = 'ready'
                self.supervisor.setup_ticket = None
                self.supervisor.claimed = {'setup', 'worker'}
                with patch.object(owner_round, '_wait', side_effect=[None, None, owner_round.RoundError('STUB_PRIVATE_VALUE')]):
                    self.assertEqual(self.launch(), 1)
                failed = next(call for call in self.emit.call_args_list if call.args[0] == 'round-failed')
                self.assertEqual(failed.kwargs['failed_stage'], 'worker')
                self.assertEqual(failed.kwargs['worker_exit_code'], code if type(code) is int else None)
                self.assertIs(failed.kwargs['worker_ready_marker'], marker)
                self.assertIs(failed.kwargs['worker_stdout_closed'], False)
                self.assertIs(failed.kwargs['worker_claimed'], True)
                self.assertEqual(failed.kwargs['worker_supervisor_phase'], 'ready')
                self.assertNotIn('STUB_PRIVATE_VALUE', repr(failed))
                self.assertEqual(self.events, ['revoke', 'supervisor-stop', 'children-stop', 'cleanup'])

    def test_cleanup_failure_is_never_retried(self):
        self.children.spawn.side_effect = RuntimeError('SPAWN_FAILED')
        original = self.authority.revoke.side_effect

        def revoke(*, cleanup=False):
            if cleanup:
                self.events.append('cleanup-failed')
                raise RuntimeError('DELETE_UNKNOWN')
            return original()

        self.authority.revoke.side_effect = revoke
        self.assertEqual(self.launch(), 1)
        self.assertEqual(self.events, ['revoke', 'supervisor-stop', 'children-stop', 'cleanup-failed'])
        self.assertEqual(sum(bool(call.kwargs.get('cleanup')) for call in self.authority.revoke.call_args_list), 1)


class PlaywrightSpecSelectionOfflineTests(unittest.TestCase):
    """Only the exact import_pipeline case selects its own fixed Playwright spec.

    Every child, listener and resource is substituted, so the assertions cover
    the real argv/cwd/env construction, the fixed production build child that
    must precede Playwright, and the original revoke-stop-cleanup order without
    spawning a process or opening a socket.
    """

    def setUp(self):
        self.addCleanup(patch.stopall)
        self.events = []
        self.authority = Mock()
        self.authority.public_snapshot.return_value = SimpleNamespace(run_id='a' * 32, active=True)

        def revoke(*, cleanup=False):
            self.events.append('cleanup' if cleanup else 'revoke')
            return SimpleNamespace(state=ResourceState.REMOVED)

        self.authority.revoke.side_effect = revoke
        self.children = Mock()
        self.children.spawn.return_value = SimpleNamespace(
            process=SimpleNamespace(returncode=0), ready=True, eof=True, invalid_output=False,
        )
        self.children.stop.side_effect = lambda: self.events.append('children-stop') or True
        self.supervisor = Mock()
        self.supervisor._state_lock = threading.Lock()
        self.supervisor.phase = 'ready'
        self.supervisor.setup_ticket = None
        self.supervisor.claimed = {'setup', 'worker', 'api'}
        self.supervisor.close.side_effect = lambda: self.events.append('supervisor-stop')
        self.environments = []

        def environment(_context, _token, _node, _python, *, purpose):
            self.environments.append(purpose)
            return {'PURPOSE': purpose}

        self.fake_control = SimpleNamespace(
            REPO=Path('/offline/repo'), _Supervisor=Mock(return_value=self.supervisor),
            _api_listener_identity=Mock(return_value={'unit': 'identity'}),
            _environment=Mock(side_effect=environment),
        )
        self.context = {'root': '/offline/root', 'metadata': False, 'auth_bypass': '0',
                        'node': '/not-executed/node', 'python': '/not-executed/python'}
        self.tokens = {role: role + '-unit-proof' for role in ('frontend', 'setup', 'api', 'worker')}
        self.frontend_reservation = Mock()
        self.frontend_reservation.getsockname.return_value = ('127.0.0.1', 3000)
        patch.object(owner_round, '_signals', side_effect=lambda: nullcontext({'teardown': False})).start()
        patch.object(owner_round, '_cleanup_deadline', side_effect=lambda: nullcontext()).start()
        self.emit = patch.object(owner_round, '_emit').start()
        self.constructor = patch.object(owner_round, '_Children', return_value=self.children).start()
        self.wait = patch.object(owner_round, '_wait').start()
        patch.object(owner_round, '_api_health', return_value=True).start()
        patch.object(socket.socket, 'connect', side_effect=AssertionError('network forbidden')).start()
        patch.object(owner_round.subprocess, 'Popen', side_effect=AssertionError('real child forbidden')).start()

    def launch(self, **changes):
        return owner_round.launch_round(
            {**self.context, **changes}, SimpleNamespace(metadata=False), self.tokens, object(),
            authority=self.authority, frontend_reservation=self.frontend_reservation,
            control=self.fake_control,
        )

    def build_spawn(self):
        label, argv = self.children.spawn.call_args_list[4].args
        self.assertEqual(label, 'frontend-build')
        return argv, self.children.spawn.call_args_list[4].kwargs

    def playwright_spawn(self):
        self.assertEqual(self.children.spawn.call_count, 6)
        label, argv = self.children.spawn.call_args_list[5].args
        self.assertEqual(label, 'playwright')
        return argv, self.children.spawn.call_args_list[5].kwargs

    def test_exact_import_case_selects_only_the_import_spec_with_fixed_argv(self):
        self.assertEqual(self.launch(fake_cases='import_pipeline'), 0)
        frontend = Path('/offline/root') / 'frontend'
        build_argv, build_kwargs = self.build_spawn()
        self.assertEqual(build_argv, [
            '/not-executed/node',
            str(frontend / 'scripts' / 'e2e-production.cjs'), 'build',
        ])
        self.assertEqual(build_kwargs['cwd'], frontend)
        self.assertEqual(build_kwargs['env'], {'PURPOSE': 'frontend'})
        self.assertEqual(build_kwargs['marker'],
                         ('E2E_FRONTEND_PRODUCTION_BUILD_OK:' + 'a' * 32).encode('ascii'))
        argv, kwargs = self.playwright_spawn()
        self.assertEqual(argv, [
            '/not-executed/node',
            str(frontend / 'node_modules' / '@playwright' / 'test' / 'cli.js'),
            'test', 'import-pipeline.spec.ts', '--project=chromium',
        ])
        self.assertEqual(kwargs['cwd'], frontend)
        self.assertEqual(kwargs['env'], {'PURPOSE': 'frontend'})
        self.assertEqual(self.environments,
                         ['frontend', 'setup', 'worker', 'api', 'frontend', 'frontend'])
        self.assertEqual(self.events, ['revoke', 'supervisor-stop', 'children-stop', 'cleanup'])
        self.frontend_reservation.close.assert_called_once_with()
        spec = Path(owner_round.__file__).resolve().parents[1] / 'frontend' / 'tests' / 'e2e' / argv[3]
        self.assertTrue(spec.is_file(), 'the selected spec must exist in this checkout')

    def test_worker_takeover_case_selects_the_takeover_spec_with_fixed_argv(self):
        self.assertEqual(self.launch(fake_cases='import_worker_takeover'), 0)
        frontend = Path('/offline/root') / 'frontend'
        argv, kwargs = self.playwright_spawn()
        self.assertEqual(argv, [
            '/not-executed/node',
            str(frontend / 'node_modules' / '@playwright' / 'test' / 'cli.js'),
            'test', 'import-worker-takeover.spec.ts', '--project=chromium',
        ])
        self.assertEqual(kwargs['cwd'], frontend)
        self.assertEqual(kwargs['env'], {'PURPOSE': 'frontend'})
        self.assertEqual(self.environments,
                         ['frontend', 'setup', 'worker', 'api', 'frontend', 'frontend'])
        self.assertEqual(self.events, ['revoke', 'supervisor-stop', 'children-stop', 'cleanup'])
        spec = Path(owner_round.__file__).resolve().parents[1] / 'frontend' / 'tests' / 'e2e' / argv[3]
        self.assertTrue(spec.is_file(), 'the selected spec must exist in this checkout')

    def test_missing_other_or_approximate_cases_keep_the_auth_spec(self):
        for case in (None, 'plain_with_source_tag', '', 'import-pipeline', 'Import_Pipeline',
                     'import_pipeline ', 'import_pipelines', 'ximport_pipeline',
                     'import_pipeline,plain_with_source_tag', ['import_pipeline'],
                     'import_worker_takeover ', 'Import_Worker_Takeover',
                     'import_worker_takeover_v2', 'import_worker_takeovers',
                     'ximport_worker_takeover', 'import_worker_takeover,plain_with_source_tag',
                     ['import_worker_takeover']):
            with self.subTest(fake_cases=case):
                self.children.spawn.reset_mock()
                self.events.clear()
                changes = {} if case is None else {'fake_cases': case}
                self.assertEqual(self.launch(**changes), 0)
                argv, kwargs = self.playwright_spawn()
                self.assertEqual(argv[3], 'browser-auth.spec.ts')
                self.assertEqual(kwargs['cwd'], Path('/offline/root') / 'frontend')
                self.assertEqual(kwargs['env'], {'PURPOSE': 'frontend'})
                self.assertEqual(self.events, ['revoke', 'supervisor-stop', 'children-stop', 'cleanup'])


if __name__ == '__main__':
    unittest.main()
