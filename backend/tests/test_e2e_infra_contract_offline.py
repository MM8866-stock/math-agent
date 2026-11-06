"""Pure contract checks; no Docker, sockets, database, or ownership verification."""
from copy import deepcopy
from dataclasses import replace
import hashlib
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
import e2e_infra as infra  # noqa: E402


def digest(label):
    # Synthetic syntax fixtures only, never actual image identities.
    return hashlib.sha256(label.encode()).hexdigest()


def intent():
    platform = infra.Platform.LINUX_ARM64
    return infra.ResourceIntent(
        version=1, run_id=digest('run')[:32], ownership_nonce=digest('nonce'),
        platform=platform,
        postgres_image=infra.ImagePin('docker.io/pgvector/pgvector@sha256:' + digest('pg'), platform),
        redis_image=infra.ImagePin('docker.io/library/redis@sha256:' + digest('redis'), platform),
        postgres_user='e2e_user', database_name='questionbank_e2e', redis_database=15,
    )


def resource_ids(value):
    return infra.ResourceIds(
        value.run_id, value.ownership_nonce, digest('daemon'),
        digest('network'), digest('pg-container'), digest('redis-container'),
    )


def bindings(value):
    return (
        infra.PostgresBinding(
            infra.ClientEndpoint('127.0.0.1', 15432),
            infra.PostgresServerIdentity('172.19.0.2', 5432, 'questionbank_e2e',
                                         value.postgres_user, value.ownership_nonce),
        ),
        infra.RedisBinding(
            infra.ClientEndpoint('127.0.0.1', 16379),
            infra.RedisServerIdentity('172.19.0.3', 6379, digest('redis-instance')[:40]), 15,
        ),
    )


class InfraContractTests(unittest.TestCase):
    def test_intent_roundtrip_and_fresh_documents(self):
        value = intent()
        document = infra.intent_to_dict(value)
        self.assertEqual(infra.intent_from_dict(document), value)
        document['postgres_image']['reference'] = 'changed'
        self.assertNotEqual(infra.intent_to_dict(value)['postgres_image']['reference'], 'changed')

    def test_exact_fields_types_and_scope_rejected(self):
        original = infra.intent_to_dict(intent())
        mutations = [
            ('version', True), ('version', '1'), ('run_id', '0' * 32),
            ('database_name', 'questionbank'), ('redis_database', 0),
            ('redis_database', '15'), ('platform', 'darwin/arm64'),
            ('postgres_user', 'user;DROP TABLE users'), ('extra', 'secret'),
        ]
        for field, value in mutations:
            with self.subTest(field=field, value=value):
                changed = deepcopy(original)
                changed[field] = value
                with self.assertRaises(infra.ContractError):
                    infra.intent_from_dict(changed)
        del original['ownership_nonce']
        with self.assertRaises(infra.ContractError):
            infra.intent_from_dict(original)

    def test_image_rejects_tags_credentials_and_platform_mismatch(self):
        for reference in ['redis:7', 'docker.io/library/redis:7',
                          'https://docker.io/library/redis@sha256:' + digest('x'),
                          'user:password@docker.io/library/redis@sha256:' + digest('x'),
                          'example.com/library/redis@sha256:' + digest('x')]:
            with self.subTest(reference=reference), self.assertRaises(infra.ContractError):
                infra.ImagePin(reference, infra.Platform.LINUX_ARM64)
        with self.assertRaises(infra.ContractError):
            replace(intent(), platform=infra.Platform.LINUX_AMD64)

    def test_client_nat_address_is_not_server_identity(self):
        pg, redis = bindings(intent())
        self.assertNotEqual(pg.client.host, pg.server.address)
        self.assertNotEqual(pg.client.port, pg.server.port)
        for host in ['localhost', '::1', '0.0.0.0', '172.19.0.2']:
            with self.subTest(host=host), self.assertRaises(infra.ContractError):
                infra.ClientEndpoint(host, 15432)
        for port in [True, '15432', 0, 1023, 65536]:
            with self.subTest(port=port), self.assertRaises(infra.ContractError):
                infra.ClientEndpoint('127.0.0.1', port)
        with self.assertRaises(infra.ContractError):
            replace(pg.server, port=pg.client.port)
        with self.assertRaises(infra.ContractError):
            replace(redis, selected_database=0)

    def test_creation_journal_is_append_only_and_scoped(self):
        value = intent()
        ids = resource_ids(value)
        record = infra.transition(infra.ResourceRecord(value), infra.ResourceState.CREATING)
        partial = replace(ids, postgres_container_id=None, redis_container_id=None)
        record = infra.record_resources(record, partial)
        complete = infra.record_resources(record, ids)
        self.assertEqual(complete.resources, ids)
        self.assertEqual(record.resources, partial)
        for changed in [replace(ids, network_id=None),
                        replace(ids, network_id=digest('other-network')),
                        replace(ids, daemon_id=digest('other-daemon')),
                        replace(ids, run_id=digest('other-run')[:32]),
                        replace(ids, ownership_nonce=digest('other-nonce'))]:
            with self.subTest(changed=changed), self.assertRaises(infra.ContractError):
                infra.record_resources(complete, changed)
        with self.assertRaises(infra.ContractError):
            infra.transition(record, infra.ResourceState.OWNED)

    def test_normal_lifecycle_retains_exact_ids_and_observations(self):
        value = intent()
        pg, redis = bindings(value)
        record = infra.transition(infra.ResourceRecord(value), infra.ResourceState.CREATING)
        record = infra.record_resources(record, resource_ids(value))
        for state in [infra.ResourceState.OWNED, infra.ResourceState.STARTING]:
            record = infra.transition(record, state)
        record = infra.transition(record, infra.ResourceState.VERIFIED, postgres=pg, redis=redis)
        for state in [infra.ResourceState.GRANTED, infra.ResourceState.REVOKING,
                      infra.ResourceState.REMOVING, infra.ResourceState.REMOVED]:
            record = infra.transition(record, state)
            self.assertEqual(record.resources, resource_ids(value))
            self.assertEqual(record.postgres, pg)
            self.assertEqual(record.redis, redis)
        with self.assertRaises(infra.ContractError):
            infra.transition(record, infra.ResourceState.CREATING)

    def test_verification_requires_complete_consistent_bindings(self):
        value = intent()
        record = infra.ResourceRecord(value, infra.ResourceState.STARTING, resource_ids(value))
        pg, redis = bindings(value)
        for overrides in [{}, {'postgres': pg},
                          {'postgres': replace(pg, server=replace(pg.server, user='other')), 'redis': redis},
                          {'postgres': pg, 'redis': replace(redis, client=pg.client)}]:
            with self.subTest(overrides=overrides), self.assertRaises(infra.ContractError):
                infra.transition(record, infra.ResourceState.VERIFIED, **overrides)
        with self.assertRaises(infra.ContractError):
            infra.transition(record, infra.ResourceState.GRANTED)

    def test_uncertain_outcome_cannot_authorize_retry_or_cleanup(self):
        record = infra.transition(infra.ResourceRecord(intent()), infra.ResourceState.UNKNOWN,
                                  uncertainty=infra.Uncertainty.CREATE_OUTCOME_UNKNOWN)
        for state in [infra.ResourceState.CREATING, infra.ResourceState.OWNED,
                      infra.ResourceState.VERIFIED, infra.ResourceState.REMOVING,
                      infra.ResourceState.REMOVED]:
            with self.subTest(state=state), self.assertRaises(infra.ContractError):
                infra.transition(record, state)
        quarantined = infra.transition(record, infra.ResourceState.QUARANTINED)
        self.assertEqual(quarantined.uncertainty, infra.Uncertainty.CREATE_OUTCOME_UNKNOWN)
        with self.assertRaises(infra.ContractError):
            infra.transition(record, infra.ResourceState.QUARANTINED,
                             uncertainty=infra.Uncertainty.INTERRUPTED)
        with self.assertRaises(infra.ContractError):
            infra.transition(quarantined, infra.ResourceState.REMOVING)


if __name__ == '__main__':
    unittest.main()
