// Legacy browser-suite selectors are not resource permissions after the merge.
import { afterEach, describe, expect, it, vi } from 'vitest'

import * as control from '../e2e/control'
import { resolveE2EBackendEnvironment } from '../e2e/runtime'

const legacyRuntime = {
  E2E_START_BACKEND: '1',
  E2E_ALLOW_RESET: '1',
  E2E_DATABASE_URL_ASYNC: 'postgresql+asyncpg://e2e:placeholder@127.0.0.1:15432/questionbank_e2e',
  E2E_DATABASE_URL_SYNC: 'postgresql+psycopg2://e2e:placeholder@127.0.0.1:15432/questionbank_e2e',
  E2E_REDIS_URL: 'redis://127.0.0.1:16379/15',
  E2E_STORAGE_ROOT: '/tmp/math-agent-e2e-reference-runtime-test',
  PYTHON_BIN: '/tmp/reference-test/bin/python',
  JWT_SECRET: 'fixture-jwt-not-a-real-key-0123456789abcdef',
}

afterEach(() => {
  vi.restoreAllMocks()
})

describe('legacy browser E2E resource admission', () => {
  it.each(['full', 'shortfall', 'empty'])('denies the legacy reference pool %s without forwarding settings', (pool) => {
    const handshake = vi.spyOn(control, 'requireControlledE2E')
    const environment = {
      ...legacyRuntime,
      E2E_DIFFICULTY_REFERENCE: '1',
      E2E_DIFFICULTY_REFERENCE_POOL: pool,
    }
    Object.defineProperty(environment, 'JWT_SECRET', {
      get() { throw new Error('legacy JWT must not be read by the frontend') },
    })
    expect(() => resolveE2EBackendEnvironment(environment)).toThrow(/^E2E_CONTROL: frontend backend spawning is closed;/u)
    expect(handshake).not.toHaveBeenCalled()
  })

  it('also denies the legacy composer selector', () => {
    expect(() => resolveE2EBackendEnvironment({ ...legacyRuntime, E2E_PAPER_COMPOSER: '1' }))
      .toThrow(/^E2E_CONTROL: frontend backend spawning is closed;/u)
  })
})
