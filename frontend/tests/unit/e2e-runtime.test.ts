import os from 'node:os'
import path from 'node:path'

import { describe, expect, it } from 'vitest'

import {
  resolveE2EBackendEnvironment,
  resolveE2EModelHubEnvironment,
} from '../e2e/runtime'


const validEnvironment = {
  E2E_DATABASE_URL_ASYNC: 'postgresql+asyncpg://e2e:password@127.0.0.1:15432/questionbank_e2e',
  E2E_DATABASE_URL_SYNC: 'postgresql+psycopg2://e2e:password@127.0.0.1:15432/questionbank_e2e',
  E2E_REDIS_URL: 'redis://127.0.0.1:16379/15',
  E2E_STORAGE_ROOT: path.join(os.tmpdir(), 'math-agent-e2e-playwright-runtime-test'),
  POSTGRES_PASSWORD: 'must-not-reach-the-test-backend',
  MINERU_TOKEN: 'must-not-reach-the-test-backend',
  SILICONFLOW_API_KEY: 'must-not-reach-the-test-backend',
  MODEL_SECRET_ENCRYPTION_KEY: 'must-not-reach-the-test-backend',
  MODEL_SECRET_PREVIOUS_ENCRYPTION_KEYS: '["must-not-reach-the-test-backend"]',
  MODEL_METRICS_MAINTENANCE_DATABASE_URL: 'must-not-reach-the-test-backend',
  JWT_SECRET: 'must-not-reach-the-test-backend',
}


describe('resolveE2EBackendEnvironment', () => {
  it('uses only dedicated E2E infrastructure and disables external providers', () => {
    const result = resolveE2EBackendEnvironment({
      ...validEnvironment,
      NODE_ENV: 'production',
    })

    expect(result).toMatchObject({
      NODE_ENV: 'test',
      ENV: 'testing',
      AUTH_BYPASS_FOR_TEST: '1',
      DATABASE_URL_ASYNC: validEnvironment.E2E_DATABASE_URL_ASYNC,
      DATABASE_URL_SYNC: validEnvironment.E2E_DATABASE_URL_SYNC,
      REDIS_URL: validEnvironment.E2E_REDIS_URL,
      STORAGE_ROOT: validEnvironment.E2E_STORAGE_ROOT,
      POSTGRES_USER: 'e2e',
      POSTGRES_PASSWORD: '',
      MINERU_BASE_URL: '',
      MINERU_TOKEN: '',
      LLM_API_URL: '',
      SILICONFLOW_API_KEY: '',
      SILICONFLOW_API_URL: '',
      LLM_ANALYZER_API_URL: '',
      LLM_API_KEY: '',
      LLM_ANALYZER_API_KEY: '',
      LLM_AUDITOR_API_URL: '',
      LLM_AUDITOR_API_KEY: '',
      MODEL_SECRET_ENCRYPTION_KEY: '',
      MODEL_SECRET_PREVIOUS_ENCRYPTION_KEYS: '[]',
      MODEL_METRICS_MAINTENANCE_DATABASE_URL: '',
      JWT_SECRET: 'dev-secret-change-in-production',
    })
  })

  it('accepts a conventional isolated directory under /tmp', () => {
    const result = resolveE2EBackendEnvironment({
      ...validEnvironment,
      E2E_STORAGE_ROOT: '/tmp/math-agent-e2e-playwright-runtime-test',
    })

    expect(result.STORAGE_ROOT).toBe('/tmp/math-agent-e2e-playwright-runtime-test')
  })

  it('registers only the loopback fake provider for model hub E2E', () => {
    const result = resolveE2EModelHubEnvironment({
      ...validEnvironment,
      E2E_START_FAKE_PROVIDER: '1',
    }, {
      fakeProviderPort: 18_080,
      diagnosticPrefix: 'math-agent:diagnostic:test:playwright-runtime',
    })

    expect(result).toMatchObject({
      MODEL_HUB_ENABLED: '1',
      MODEL_HUB_TEST_REDIS_URL: 'redis://127.0.0.1:16379/14',
      MODEL_HUB_DIAGNOSTIC_REDIS_PREFIX: 'math-agent:diagnostic:test:playwright-runtime',
      MODEL_HUB_DIAGNOSTIC_ACTOR_PER_MINUTE: '5',
      MODEL_HUB_DIAGNOSTIC_IP_PER_MINUTE: '5',
      MINERU_TOKEN: '',
      SILICONFLOW_API_KEY: '',
    })
    expect(JSON.parse(result.MATH_AGENT_INTRANET_ALLOWLIST || '[]')).toEqual([{
      target_id: 'e2e-fake-provider',
      scheme: 'http',
      hostname: '127.0.0.1',
      port: 18_080,
      base_path: '/v1',
      allowed_operations: ['models', 'embedding'],
      resolver: 'system',
      allowed_addresses: ['127.0.0.1'],
      auth_mode: 'none',
      display_name: 'E2E Fake Provider',
    }])
  })

  it('refuses model hub wiring without the explicit fake-provider switch', () => {
    expect(() => resolveE2EModelHubEnvironment(validEnvironment, {
      fakeProviderPort: 18_080,
      diagnosticPrefix: 'math-agent:diagnostic:test:playwright-runtime',
    })).toThrow(/E2E_START_FAKE_PROVIDER/)
  })

  it('isolates production split and worker wiring to a second explicitly started loopback fake', () => {
    const result = resolveE2EModelHubEnvironment({ ...validEnvironment, E2E_START_FAKE_PROVIDER: '1',
      MODEL_HUB_SPLIT_REDIS_URL: 'redis://real.example/0' }, {
      fakeProviderPort: 18080, productionProviderPort: 18081,
      diagnosticPrefix: 'math-agent:diagnostic:test:playwright-runtime',
    })
    expect(result.LLM_IMPORT_SPLIT_ENABLED).toBe('1')
    expect(result.MODEL_HUB_SPLIT_REDIS_URL).toBe('')
    expect(result.MODEL_HUB_SPLIT_REDIS_PREFIX).toBe('math-agent:diagnostic:test:playwright-runtime:production')
    expect(result.MODEL_HUB_E2E_NAMESPACE).toBe('math-agent:diagnostic:test:playwright-runtime')
    const targets = JSON.parse(result.MATH_AGENT_INTRANET_ALLOWLIST || '[]')
    expect(targets[1]).toMatchObject({ target_id: 'e2e-production-provider', hostname: 'localhost', port: 18081,
      allowed_operations: ['models', 'embedding', 'chat'] })
    expect(targets).toHaveLength(2)
  })

  it.each([
    ['missing async database URL', { ...validEnvironment, E2E_DATABASE_URL_ASYNC: '' }],
    ['wrong async database name', { ...validEnvironment, E2E_DATABASE_URL_ASYNC: 'postgresql+asyncpg://e2e:password@127.0.0.1:15432/questionbank' }],
    ['wrong sync database name', { ...validEnvironment, E2E_DATABASE_URL_SYNC: 'postgresql+psycopg2://e2e:password@127.0.0.1:15432/questionbank_test' }],
    ['remote database host', { ...validEnvironment, E2E_DATABASE_URL_SYNC: 'postgresql+psycopg2://e2e:password@database.example.test:15432/questionbank_e2e' }],
    ['missing Redis URL', { ...validEnvironment, E2E_REDIS_URL: '' }],
    ['remote Redis host', { ...validEnvironment, E2E_REDIS_URL: 'redis://cache.example.test:16379/15' }],
    ['default Redis database', { ...validEnvironment, E2E_REDIS_URL: 'redis://127.0.0.1:16379/0' }],
    ['storage outside the temporary directory', { ...validEnvironment, E2E_STORAGE_ROOT: '/var/tmp/math-agent-e2e-playwright-runtime-test' }],
  ])('rejects %s', (_description, environment) => {
    expect(() => resolveE2EBackendEnvironment(environment)).toThrow(/E2E_/)
  })
})
