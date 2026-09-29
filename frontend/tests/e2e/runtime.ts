// 模块职责：前端自动化测试（frontend/tests/e2e/runtime.ts）。

import os from 'node:os'
import path from 'node:path'


export const E2E_DATABASE_NAME = 'questionbank_e2e'

type Environment = Record<string, string | undefined>

const localHosts = new Set(['localhost', '127.0.0.1', '::1'])

const isolatedEnvironmentOverrides = {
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
} as const


function requireValue(name: string, value: string | undefined): string {
  if (!value?.trim()) {
    throw new Error(`${name} must be configured for E2E_START_BACKEND=1`)
  }
  return value.trim()
}


function requireE2EDatabaseUrl(name: string, value: string | undefined): string {
  const url = requireValue(name, value)
  let parsed: URL
  try {
    parsed = new URL(url)
  } catch {
    throw new Error(`${name} must be a valid dedicated E2E database URL`)
  }

  const databaseName = decodeURIComponent(parsed.pathname).replace(/^\/+/, '')
  if (databaseName !== E2E_DATABASE_NAME || !localHosts.has(parsed.hostname)) {
    throw new Error(`${name} must target local ${E2E_DATABASE_NAME}`)
  }
  return url
}


function requireE2ERedisUrl(value: string | undefined): string {
  const url = requireValue('E2E_REDIS_URL', value)
  let parsed: URL
  try {
    parsed = new URL(url)
  } catch {
    throw new Error('E2E_REDIS_URL must be a valid Redis URL')
  }
  if (
    (parsed.protocol !== 'redis:' && parsed.protocol !== 'rediss:')
    || !localHosts.has(parsed.hostname)
    || parsed.pathname !== '/15'
  ) {
    throw new Error('E2E_REDIS_URL must target local Redis database 15')
  }
  return url
}


function resolveE2EStorageRoot(value: string | undefined): string {
  const temporaryRoots = [...new Set([
    path.resolve(os.tmpdir()),
    path.resolve('/tmp'),
    path.resolve('/private/tmp'),
  ])]
  const defaultTemporaryRoot = temporaryRoots[0]
  const candidate = path.resolve(
    value?.trim() || path.join(defaultTemporaryRoot, 'math-agent-e2e-playwright'),
  )
  const isInTemporaryRoot = temporaryRoots.some((temporaryRoot) => {
    const relative = path.relative(temporaryRoot, candidate)
    return (
      Boolean(relative)
      && !relative.startsWith(`..${path.sep}`)
      && !path.isAbsolute(relative)
    )
  })

  if (!isInTemporaryRoot || !path.basename(candidate).startsWith('math-agent-e2e-')) {
    throw new Error(
      'E2E_STORAGE_ROOT must be an isolated math-agent-e2e-* directory under the system temporary directory',
    )
  }
  return candidate
}


export function resolveE2EBackendEnvironment(environment: Environment): NodeJS.ProcessEnv {
  const databaseUrlAsync = requireE2EDatabaseUrl(
    'E2E_DATABASE_URL_ASYNC',
    environment.E2E_DATABASE_URL_ASYNC,
  )
  const databaseUrlSync = requireE2EDatabaseUrl(
    'E2E_DATABASE_URL_SYNC',
    environment.E2E_DATABASE_URL_SYNC,
  )
  const redisUrl = requireE2ERedisUrl(environment.E2E_REDIS_URL)
  const storageRoot = resolveE2EStorageRoot(environment.E2E_STORAGE_ROOT)

  return {
    ...environment,
    NODE_ENV: 'test',
    ENV: 'testing',
    AUTH_BYPASS_FOR_TEST: '1',
    POSTGRES_DB: E2E_DATABASE_NAME,
    DATABASE_URL_ASYNC: databaseUrlAsync,
    DATABASE_URL_SYNC: databaseUrlSync,
    REDIS_URL: redisUrl,
    STORAGE_ROOT: storageRoot,
    ...isolatedEnvironmentOverrides,
  }
}
