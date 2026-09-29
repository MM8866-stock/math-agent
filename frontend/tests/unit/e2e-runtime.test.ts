// 模块职责：前端自动化测试（frontend/tests/unit/e2e-runtime.test.ts）。

import os from 'node:os'
import path from 'node:path'

import { describe, expect, it } from 'vitest'

import { resolveE2EBackendEnvironment } from '../e2e/runtime'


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
      MINERU_TOKEN: '',
      SILICONFLOW_API_KEY: '',
      LLM_API_KEY: '',
      LLM_ANALYZER_API_KEY: '',
      LLM_AUDITOR_API_KEY: '',
      MODEL_SECRET_ENCRYPTION_KEY: '',
      MODEL_SECRET_PREVIOUS_ENCRYPTION_KEYS: '[]',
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
