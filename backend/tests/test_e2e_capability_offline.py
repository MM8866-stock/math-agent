"""Live-owner DTO contracts against a fake Engine; all sockets are forbidden.

These tests prove neither Docker ownership in a real daemon nor transport/child
lifetime safety. Already issued private snapshots cannot be recalled.
"""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
from pathlib import Path
import sys
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import e2e_capability as capability  # noqa: E402
import e2e_infra as infra  # noqa: E402
import e2e_infra_docker as docker  # noqa: E402
from tests.test_e2e_infra_docker_offline import FakeEngine, MemoryJournal, intent  # noqa: E402


class CapabilityOfflineTests(unittest.TestCase):
    def setUp(self):
        self.network = patch('socket.socket', side_effect=AssertionError('network forbidden'))
        self.network.start()
        self.addCleanup(self.network.stop)
        self.engine = FakeEngine(intent())
        self.adapter = docker.DockerInfraAdapter(self.engine, MemoryJournal(), sleep=lambda _: None)
        self.owned = self.adapter.create(intent())
        self.authority = capability.LiveInfraAuthority(self.adapter, self.owned)

    def test_public_status_has_only_exact_public_keys_and_no_secret_bindings(self):
        before = len(self.engine.calls)
        wire = self.authority.public_snapshot().to_wire()
        self.assertEqual(wire, {'protocol': 1, 'run_id': self.owned.record.intent.run_id, 'active': True})
        encoded = json.dumps(wire)
        for value in (self.owned.credentials.postgres_password, self.owned.credentials.redis_password,
                      self.owned.record.intent.ownership_nonce, self.owned.record.resources.network_id,
                      self.owned.record.postgres.server.instance_nonce):
            self.assertNotIn(value, encoded)
        self.assertEqual(len(self.engine.calls), before, 'checks must not contact the Engine')
        wire['active'] = False
        self.assertTrue(self.authority.public_snapshot().active)

    def test_private_material_is_explicit_redacted_and_keeps_nat_identities_separate(self):
        for purpose in ('setup', 'api', 'worker'):
            with self.subTest(purpose=purpose):
                grant = self.authority.backend_grant(purpose)
                wire = grant.to_wire()
                self.assertEqual(wire['purpose'], purpose)
                self.assertEqual(wire['postgres']['client']['host'], '127.0.0.1')
                self.assertEqual(wire['postgres']['server']['address'], '172.19.0.2')
                self.assertNotEqual(wire['postgres']['client']['port'], wire['postgres']['server']['port'])
                self.assertEqual(wire['redis']['selected_database'], 15)
                explicit_json = json.dumps(wire)
                for secret in (self.owned.credentials.postgres_password, self.owned.credentials.redis_password):
                    self.assertIn(secret, explicit_json, 'explicit serialization really is secret-bearing')
                    for value in (self.authority, grant, wire, wire['postgres'], wire['redis'],
                                  wire['postgres']['server'], wire['resources']):
                        self.assertNotIn(secret, repr(value))
                        self.assertNotIn(secret, str(value))
                self.assertEqual(self.adapter.record.state, infra.ResourceState.VERIFIED)

    def test_nested_private_wires_are_independent_copies(self):
        grant = self.authority.backend_grant('setup')
        wire = grant.to_wire()
        wire['postgres']['client']['port'] = 22222
        wire['postgres']['password'] = 'changed'
        wire['resources']['network_id'] = 'changed'
        self.assertEqual(grant.to_wire()['postgres']['client']['port'], self.owned.record.postgres.client.port)
        self.assertEqual(grant.to_wire()['postgres']['password'], self.owned.credentials.postgres_password)
        self.assertEqual(self.authority.backend_grant('setup').to_wire()['resources']['network_id'],
                         self.owned.record.resources.network_id)

    def test_runtime_purpose_allowlist_never_returns_secrets_for_other_consumers(self):
        for purpose in ('inspect', 'verify', 'frontend', 'status', '', None, True, ['setup'], {'purpose': 'api'}):
            with self.subTest(purpose=purpose), self.assertRaises(capability.CapabilityError):
                self.authority.backend_grant(purpose)
        self.assertTrue(self.authority.public_snapshot().active)

    def test_forged_equal_owned_snapshot_is_not_bound_to_original_owner(self):
        forged = docker.OwnedInfra(replace(self.owned.record), self.owned.credentials)
        with self.assertRaises(capability.CapabilityError):
            capability.LiveInfraAuthority(self.adapter, forged)
        forged_credentials = docker.OwnedInfra(self.owned.record, replace(self.owned.credentials))
        with self.assertRaises(capability.CapabilityError):
            capability.LiveInfraAuthority(self.adapter, forged_credentials)
        with self.assertRaises(capability.CapabilityError):
            capability.LiveInfraAuthority(self.owned.record, self.owned)

    def test_all_nested_reference_replacements_latch_closed_even_if_values_are_equal(self):
        paths = [
            ('intent',), ('resources',), ('postgres',), ('redis',),
            ('intent', 'postgres_image'), ('intent', 'redis_image'),
            ('postgres', 'client'), ('postgres', 'server'),
            ('redis', 'client'), ('redis', 'server'),
        ]
        for path in paths:
            with self.subTest(path=path):
                authority = capability.LiveInfraAuthority(self.adapter, self.owned)
                parent = self.owned.record
                for component in path[:-1]:
                    parent = getattr(parent, component)
                field = path[-1]
                original = getattr(parent, field)
                object.__setattr__(parent, field, replace(original))
                try:
                    self.assertFalse(authority.public_snapshot().active)
                finally:
                    object.__setattr__(parent, field, original)
                self.assertFalse(authority.public_snapshot().active)
                with self.assertRaises(capability.CapabilityError):
                    authority.backend_grant('setup')

    def test_equal_record_replacement_cannot_rebase_the_original_authority(self):
        original = self.adapter.record
        self.adapter._record = replace(original)
        self.assertFalse(self.authority.public_snapshot().active)
        self.adapter._record = original
        self.assertFalse(self.authority.public_snapshot().active)

    def test_mutated_endpoint_scalar_fails_even_when_object_identity_is_unchanged(self):
        endpoint = self.owned.record.postgres.client
        original = endpoint.port
        object.__setattr__(endpoint, 'port', original + 1)
        try:
            with self.assertRaises(capability.CapabilityError):
                self.authority.backend_grant('api')
        finally:
            object.__setattr__(endpoint, 'port', original)
        self.assertFalse(self.authority.public_snapshot().active)

    def test_owner_credentials_reference_and_usable_flag_cannot_be_restored_into_authority(self):
        original = self.adapter._credentials
        self.adapter._credentials = replace(original)
        self.assertFalse(self.authority.public_snapshot().active)
        self.adapter._credentials = original
        self.assertFalse(self.authority.public_snapshot().active)
        second = capability.LiveInfraAuthority(self.adapter, self.owned)
        self.adapter._usable = False
        self.assertFalse(second.public_snapshot().active)
        self.adapter._usable = True
        self.assertFalse(second.public_snapshot().active)

    def test_unknown_owner_is_neither_granted_nor_cleaned_and_restoration_stays_revoked(self):
        original = self.adapter.record
        self.adapter._record = infra.transition(original, infra.ResourceState.UNKNOWN,
                                               uncertainty=infra.Uncertainty.OBSERVATION_INCOMPLETE)
        self.assertFalse(self.authority.public_snapshot().active)
        calls = len(self.engine.calls)
        with self.assertRaises(capability.CapabilityError):
            self.authority.revoke(cleanup=True)
        self.assertEqual(len(self.engine.calls), calls)
        self.adapter._record = original
        with self.assertRaises(capability.CapabilityError):
            self.authority.backend_grant('worker')
        with self.assertRaises(capability.CapabilityError):
            self.authority.revoke(cleanup=True)

    def test_explicit_revoke_is_monotonic_but_optional_cleanup_can_follow_once(self):
        before = len(self.engine.calls)
        snapshot = self.authority.backend_grant('setup')
        self.assertIsNone(self.authority.revoke())
        self.assertFalse(self.authority.public_snapshot().active)
        self.assertEqual(len(self.engine.calls), before)
        with self.assertRaises(capability.CapabilityError):
            self.authority.backend_grant('setup')
        # An issued copy retains credentials: this is an explicit limitation,
        # not a connection capability that callers may use without revalidation.
        self.assertEqual(snapshot.to_wire()['postgres']['password'], self.owned.credentials.postgres_password)
        removed = self.authority.revoke(cleanup=True)
        self.assertIs(removed, self.adapter.record)
        self.assertEqual(removed.state, infra.ResourceState.REMOVED)
        self.assertEqual(removed.resources, self.owned.record.resources)
        with self.assertRaises(capability.CapabilityError):
            self.authority.revoke(cleanup=True)

    def test_non_boolean_cleanup_latches_closed_without_io(self):
        before = len(self.engine.calls)
        with self.assertRaises(capability.CapabilityError):
            self.authority.revoke(cleanup='yes')
        self.assertFalse(self.authority.public_snapshot().active)
        self.assertEqual(len(self.engine.calls), before)

    def test_cleanup_exception_is_redacted_and_never_retried(self):
        for error in (OSError(self.owned.credentials.redis_password), KeyboardInterrupt()):
            with self.subTest(error=type(error).__name__):
                with patch.object(self.adapter, 'cleanup', side_effect=error) as cleanup:
                    authority = capability.LiveInfraAuthority(self.adapter, self.owned)
                if isinstance(error, Exception):
                    with self.assertRaises(capability.CapabilityError) as raised:
                        authority.revoke(cleanup=True)
                    self.assertNotIn(self.owned.credentials.redis_password, str(raised.exception))
                    self.assertTrue(raised.exception.__suppress_context__)
                else:
                    with self.assertRaises(KeyboardInterrupt):
                        authority.revoke(cleanup=True)
                self.assertFalse(authority.public_snapshot().active)
                with self.assertRaises(capability.CapabilityError):
                    authority.revoke(cleanup=True)
                cleanup.assert_called_once_with()

    def test_cleanup_result_cannot_switch_the_original_resource_scope(self):
        original = self.adapter.record

        def wrong_cleanup():
            self.adapter._record = replace(original, state=infra.ResourceState.REMOVED,
                                          resources=replace(original.resources, daemon_id='a' * 64))
            return self.adapter.record

        with patch.object(self.adapter, 'cleanup', side_effect=wrong_cleanup):
            authority = capability.LiveInfraAuthority(self.adapter, self.owned)
        with self.assertRaises(capability.CapabilityError):
            authority.revoke(cleanup=True)
        self.assertFalse(authority.public_snapshot().active)

    def test_cleanup_cannot_overtake_an_in_progress_grant_check(self):
        check_entered, release_check, cleanup_started = (threading.Event() for _ in range(3))
        original_validate = capability._validated_copy
        original_cleanup = self.adapter.cleanup
        order = []

        def validate(owned):
            if threading.current_thread().name.startswith('capability-grant'):
                check_entered.set()
                if not release_check.wait(3):
                    raise AssertionError('test did not release grant validation')
            return original_validate(owned)

        def cleanup():
            order.append('cleanup')
            return original_cleanup()

        def revoke():
            cleanup_started.set()
            return authority.revoke(cleanup=True)

        original_dto = capability.BackendGrant

        def dto(*args):
            result = original_dto(*args)
            order.append('issued')
            return result

        with patch.object(self.adapter, 'cleanup', side_effect=cleanup):
            authority = capability.LiveInfraAuthority(self.adapter, self.owned)
        with patch.object(capability, '_validated_copy', side_effect=validate), \
                patch.object(capability, 'BackendGrant', side_effect=dto), \
                ThreadPoolExecutor(max_workers=1, thread_name_prefix='capability-grant') as grant_pool, \
                ThreadPoolExecutor(max_workers=1) as cleanup_pool:
            issuing = grant_pool.submit(authority.backend_grant, 'api')
            try:
                self.assertTrue(check_entered.wait(3))
                removing = cleanup_pool.submit(revoke)
                self.assertTrue(cleanup_started.wait(3))
                self.assertFalse(removing.done())
            finally:
                release_check.set()
            self.assertEqual(issuing.result(timeout=3).purpose, 'api')
            self.assertEqual(removing.result(timeout=3).state, infra.ResourceState.REMOVED)
        self.assertEqual(order, ['issued', 'cleanup'])
        self.assertFalse(authority.public_snapshot().active)

    def test_grant_waiting_during_cleanup_cannot_escape_after_revocation(self):
        cleanup_entered, release_cleanup, grant_started = (threading.Event() for _ in range(3))
        original_cleanup = self.adapter.cleanup

        def cleanup():
            cleanup_entered.set()
            if not release_cleanup.wait(3):
                raise AssertionError('test did not release cleanup')
            return original_cleanup()

        def grant():
            grant_started.set()
            with self.assertRaises(capability.CapabilityError):
                authority.backend_grant('worker')

        with patch.object(self.adapter, 'cleanup', side_effect=cleanup):
            authority = capability.LiveInfraAuthority(self.adapter, self.owned)
        with ThreadPoolExecutor(max_workers=2) as pool:
            removing = pool.submit(authority.revoke, cleanup=True)
            try:
                self.assertTrue(cleanup_entered.wait(3))
                issuing = pool.submit(grant)
                self.assertTrue(grant_started.wait(3))
                self.assertFalse(issuing.done())
            finally:
                release_cleanup.set()
            self.assertEqual(removing.result(timeout=3).state, infra.ResourceState.REMOVED)
            issuing.result(timeout=3)
        self.assertFalse(authority.public_snapshot().active)


if __name__ == '__main__':
    unittest.main()
