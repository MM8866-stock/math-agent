// 模块职责：前端自动化测试（frontend/tests/unit/e2e-runtime-difficulty-reference.test.ts）。
// 覆盖 reference-only E2E runtime 的隔离护栏：显式开关、真实 JWT、显式 PYTHON_BIN、
// 固定题池、与 metadata/composer 互斥，以及 setup/application 两种进程的 AUTH_BYPASS 差异。

import os from 'node:os'
import path from 'node:path'

import { describe, expect, it } from 'vitest'

import {
  isDifficultyReferenceE2EEnabled,
  resolveE2EApplicationEnvironment,
  resolveE2EBackendEnvironment,
  resolveE2EDifficultyReferenceEnvironment,
} from '../e2e/runtime'

const REFERENCE_FLAG = 'E2E_DIFFICULTY_REFERENCE'
const REFERENCE_POOL = 'E2E_DIFFICULTY_REFERENCE_POOL'
const VALID_SECRET = 'e2e-only-jwt-secret-0123456789abcdef'
const PYTHON_BIN = '/Users/mac/Documents/project/MathAgent/backend/.venv/bin/python'

const validReferenceEnvironment = {
  [REFERENCE_FLAG]: '1',
  [REFERENCE_POOL]: 'full',
  E2E_DATABASE_URL_ASYNC: 'postgresql+asyncpg://e2e:password@127.0.0.1:15432/questionbank_e2e',
  E2E_DATABASE_URL_SYNC: 'postgresql+psycopg2://e2e:password@127.0.0.1:15432/questionbank_e2e',
  E2E_REDIS_URL: 'redis://127.0.0.1:16379/15',
  E2E_STORAGE_ROOT: path.join(os.tmpdir(), 'math-agent-e2e-reference-runtime-test'),
  PYTHON_BIN,
  JWT_SECRET: VALID_SECRET,
}

const referenceOnly = { ...validReferenceEnvironment }

function resolveReference(overrides: Record<string, string | undefined> = {}) {
  return resolveE2EDifficultyReferenceEnvironment({ ...referenceOnly, ...overrides })
}

function resolveApplication(overrides: Record<string, string | undefined> = {}) {
  return resolveE2EApplicationEnvironment({ ...referenceOnly, ...overrides })
}


describe('isDifficultyReferenceE2EEnabled', () => {
  it('only treats the literal 1 as enabled', () => {
    expect(isDifficultyReferenceE2EEnabled({ [REFERENCE_FLAG]: '1' })).toBe(true)
    expect(isDifficultyReferenceE2EEnabled({ [REFERENCE_FLAG]: '0' })).toBe(false)
    expect(isDifficultyReferenceE2EEnabled({ [REFERENCE_FLAG]: 'true' })).toBe(false)
    expect(isDifficultyReferenceE2EEnabled({})).toBe(false)
  })
})


describe('resolveE2EDifficultyReferenceEnvironment', () => {
  it('returns the explicit flag and the fixed pool for a full batch', () => {
    expect(resolveReference()).toMatchObject({
      [REFERENCE_FLAG]: '1',
      [REFERENCE_POOL]: 'full',
    })
  })

  it.each(['full', 'shortfall', 'empty'])('accepts the %s pool', (pool) => {
    expect(resolveReference({ [REFERENCE_POOL]: pool })).toMatchObject({ [REFERENCE_POOL]: pool })
  })

  it('keeps the original off mode as an empty addition', () => {
    expect(resolveE2EDifficultyReferenceEnvironment({ ...referenceOnly, [REFERENCE_FLAG]: '0' }))
      .toEqual({})
    expect(resolveE2EDifficultyReferenceEnvironment({ ...referenceOnly, [REFERENCE_FLAG]: undefined }))
      .toEqual({})
  })

  it.each([
    ['missing secret', { JWT_SECRET: '' }],
    ['blank secret', { JWT_SECRET: '   ' }],
    ['short secret', { JWT_SECRET: 'short-secret' }],
    ['weak development default', { JWT_SECRET: 'dev-secret-change-in-production' }],
  ])('rejects a %s', (_description, overrides) => {
    expect(() => resolveReference(overrides)).toThrow(/JWT_SECRET/)
  })

  it.each([
    ['missing PYTHON_BIN', { PYTHON_BIN: '' }],
    ['relative PYTHON_BIN', { PYTHON_BIN: 'backend/.venv/bin/python' }],
    ['bare interpreter name', { PYTHON_BIN: 'python3' }],
  ])('rejects %s', (_description, overrides) => {
    expect(() => resolveReference(overrides)).toThrow(/PYTHON_BIN/)
  })

  it.each([
    ['missing pool', { [REFERENCE_POOL]: '' }],
    ['unknown pool', { [REFERENCE_POOL]: 'tiny' }],
  ])('rejects %s', (_description, overrides) => {
    expect(() => resolveReference(overrides)).toThrow(/POOL|pool/)
  })

  it('rejects a non-PostgreSQL database URL even when the host and name look valid', () => {
    expect(() => resolveReference({
      E2E_DATABASE_URL_ASYNC: 'mysql://e2e:password@127.0.0.1:15432/questionbank_e2e',
    })).toThrow(/PostgreSQL/)
  })

  it('counts non-whitespace bytes instead of the raw length', () => {
    expect(() => resolveReference({ JWT_SECRET: `${' '.repeat(40)}abc${' '.repeat(40)}` }))
      .toThrow(/JWT_SECRET/)
  })

  it('keeps the exact secret bytes instead of trimming them', () => {
    const secret = `  ${'a'.repeat(32)}  `

    expect(resolveReference({ JWT_SECRET: secret }).JWT_SECRET).toBe(secret)
  })

  it('rejects enabling metadata analysis at the same time', () => {
    expect(() => resolveReference({ E2E_METADATA_ANALYSIS: '1' })).toThrow()
  })

  it('rejects enabling the paper composer at the same time', () => {
    expect(() => resolveReference({ E2E_PAPER_COMPOSER: '1' })).toThrow()
  })

  it.each([
    ['wrong async database name', { E2E_DATABASE_URL_ASYNC: 'postgresql+asyncpg://e2e:password@127.0.0.1:15432/questionbank_test' }],
    ['remote database host', { E2E_DATABASE_URL_SYNC: 'postgresql+psycopg2://e2e:password@database.example.test:15432/questionbank_e2e' }],
    ['missing storage root', { E2E_STORAGE_ROOT: '' }],
    ['missing Redis URL', { E2E_REDIS_URL: '' }],
    ['default Redis database', { E2E_REDIS_URL: 'redis://127.0.0.1:16379/0' }],
    ['storage outside the temporary directory', { E2E_STORAGE_ROOT: '/var/tmp/math-agent-e2e-reference-runtime-test' }],
  ])('keeps the original guard for %s', (_description, overrides) => {
    expect(() => resolveReference(overrides)).toThrow(/E2E_/)
  })
})


describe('resolveE2EApplicationEnvironment', () => {
  it('turns the auth bypass off for the real uvicorn process in reference mode', () => {
    const application = resolveApplication()

    expect(application.AUTH_BYPASS_FOR_TEST).toBe('0')
    expect(application.ENV).toBe('testing')
    expect(application.DATABASE_URL_ASYNC).toBe(referenceOnly.E2E_DATABASE_URL_ASYNC)
    expect(application.DATABASE_URL_SYNC).toBe(referenceOnly.E2E_DATABASE_URL_SYNC)
    expect(application.REDIS_URL).toBe(referenceOnly.E2E_REDIS_URL)
    expect(application.STORAGE_ROOT).toBe(referenceOnly.E2E_STORAGE_ROOT)
    expect(application.JWT_SECRET).toBe(VALID_SECRET)
    expect(application.PYTHON_BIN).toBe(PYTHON_BIN)
  })

  it('treats non-1 switch values as the original off mode', () => {
    for (const value of ['true', '0', '']) {
      expect(resolveE2EDifficultyReferenceEnvironment({ ...referenceOnly, [REFERENCE_FLAG]: value }))
        .toEqual({})
      expect(resolveE2EApplicationEnvironment({ ...referenceOnly, [REFERENCE_FLAG]: value })
        .AUTH_BYPASS_FOR_TEST).toBe('1')
    }
  })

  it('keeps the original application mode untouched when reference is off', () => {
    const application = resolveE2EApplicationEnvironment({
      ...referenceOnly,
      [REFERENCE_FLAG]: '0',
    })

    expect(application.AUTH_BYPASS_FOR_TEST).toBe('1')
    expect(application.JWT_SECRET).toBe('dev-secret-change-in-production')
  })

  it('still lets the setup process use the auth bypass', () => {
    const setup = resolveE2EBackendEnvironment(referenceOnly)

    expect(setup.AUTH_BYPASS_FOR_TEST).toBe('1')
    expect(resolveApplication().AUTH_BYPASS_FOR_TEST).toBe('0')
  })

  it('reuses the same reference guard instead of accepting a weak secret', () => {
    expect(() => resolveApplication({ JWT_SECRET: 'short' })).toThrow(/JWT_SECRET/)
  })
})
