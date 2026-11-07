// Only the Python owner may launch a backend. These tests do not start processes
// or prove actual supervisor, database, Redis, or browser isolation.
import { afterEach, describe, expect, it, vi } from 'vitest'

import * as control from '../e2e/control'
import { resolveE2EBackendEnvironment } from '../e2e/runtime'

const closed = 'E2E_CONTROL: frontend backend spawning is closed; Python-owned lifecycle is not wired'

afterEach(() => {
  vi.restoreAllMocks()
  vi.unstubAllEnvs()
})

describe('resolveE2EBackendEnvironment', () => {
  it('refuses to construct a backend environment without an owner', () => {
    const handshake = vi.spyOn(control, 'requireControlledE2E')
    expect(() => resolveE2EBackendEnvironment({})).toThrow(closed)
    expect(handshake).not.toHaveBeenCalled()
  })

  it('does not promote a valid frontend capability to a backend capability', () => {
    vi.stubEnv('E2E_FRONTEND_TOKEN', 'a'.repeat(64))
    const handshake = vi.spyOn(control, 'requireControlledE2E')
    expect(() => resolveE2EBackendEnvironment({ ENV: 'testing', E2E_ALLOW_RESET: '1' })).toThrow(closed)
    expect(handshake).not.toHaveBeenCalled()
  })

  it('rejects even legacy backend-looking settings without reading or forwarding them', () => {
    const hostile = {
      NODE_ENV: 'production', AUTH_BYPASS_FOR_TEST: '1', DATABASE_URL_ASYNC: 'production',
      E2E_DATABASE_URL_ASYNC: 'postgresql://remote/production', REDIS_URL: 'redis://remote/0',
      E2E_CONTROL_TOKEN: 'b'.repeat(64), E2E_BACKEND_TOKEN: 'c'.repeat(64), E2E_BACKEND_PURPOSE: 'setup',
      MINERU_TOKEN: 'STUB_SECRET', MODEL_HUB_TEST_REDIS_URL: 'redis://remote/0',
      MODEL_SECRET_ENCRYPTION_KEY: 'STUB_SECRET', JWT_SECRET: 'STUB_SECRET',
    }
    Object.defineProperty(hostile, 'DATABASE_URL_SYNC', {
      get() { throw new Error('caller configuration was read') },
    })
    expect(() => resolveE2EBackendEnvironment(hostile)).toThrow(closed)
  })
})
