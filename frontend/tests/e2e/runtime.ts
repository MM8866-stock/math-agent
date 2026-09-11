import os from 'node:os'
import path from 'node:path'


export const E2E_DATABASE_NAME = 'questionbank_e2e'
export const E2E_JWT_SECRET = 'dev-secret-change-in-production'
export const E2E_FAKE_PROVIDER_TARGET_ID = 'e2e-fake-provider'

const E2E_FAKE_PROVIDER_SWITCH = 'E2E_START_FAKE_PROVIDER'
const E2E_MODEL_SECRET_ENCRYPTION_KEY = 'MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY='
const E2E_DIAGNOSTIC_PREFIX_START = 'math-agent:diagnostic:test:'

type Environment = Record<string, string | undefined>

const localHosts = new Set(['localhost', '127.0.0.1', '::1'])

const isolatedEnvironmentOverrides = {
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
  JWT_SECRET: E2E_JWT_SECRET,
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


function requireE2EDiagnosticRedisUrl(redisUrl: string): string {
  const parsed = new URL(redisUrl)
  if (parsed.protocol !== 'redis:') {
    throw new Error('E2E model hub diagnostics require a redis:// E2E_REDIS_URL')
  }
  parsed.pathname = '/14'
  parsed.search = ''
  parsed.hash = ''
  return parsed.toString()
}


function requireFakeProviderPort(value: number): number {
  if (!Number.isInteger(value) || value < 1 || value > 65_535) {
    throw new Error('E2E fake provider must bind to a concrete local port')
  }
  return value
}


function requireDiagnosticPrefix(value: string): string {
  if (
    !value.startsWith(E2E_DIAGNOSTIC_PREFIX_START)
    || !/^[a-zA-Z0-9:_-]{1,128}$/.test(value)
  ) {
    throw new Error('E2E model hub diagnostic prefix must stay in its test namespace')
  }
  return value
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
    DEBUG: '0',
    AUTH_BYPASS_FOR_TEST: '1',
    POSTGRES_DB: E2E_DATABASE_NAME,
    DATABASE_URL_ASYNC: databaseUrlAsync,
    DATABASE_URL_SYNC: databaseUrlSync,
    REDIS_URL: redisUrl,
    STORAGE_ROOT: storageRoot,
    ...isolatedEnvironmentOverrides,
  }
}


export function createE2EDiagnosticPrefix(): string {
  return `${E2E_DIAGNOSTIC_PREFIX_START}playwright-${process.pid}-${Date.now()}`
}


export function resolveE2EModelHubEnvironment(
  environment: Environment,
  {
    fakeProviderPort,
    diagnosticPrefix,
    productionProviderPort,
  }: {
    fakeProviderPort: number
    diagnosticPrefix: string
    productionProviderPort?: number
  },
): NodeJS.ProcessEnv {
  if (environment[E2E_FAKE_PROVIDER_SWITCH] !== '1') {
    throw new Error(`${E2E_FAKE_PROVIDER_SWITCH}=1 is required for model hub E2E`)
  }

  const base = resolveE2EBackendEnvironment(environment)
  const port = requireFakeProviderPort(fakeProviderPort)
  const prefix = requireDiagnosticPrefix(diagnosticPrefix)
  const diagnosticRedisUrl = requireE2EDiagnosticRedisUrl(
    requireE2ERedisUrl(base.REDIS_URL),
  )
  const target = {
    target_id: E2E_FAKE_PROVIDER_TARGET_ID,
    scheme: 'http',
    hostname: '127.0.0.1',
    port,
    base_path: '/v1',
    allowed_operations: ['models', 'embedding'],
    resolver: 'system',
    allowed_addresses: ['127.0.0.1'],
    auth_mode: 'none',
    display_name: 'E2E Fake Provider',
  }

  return {
    ...base,
    MODEL_HUB_ENABLED: '1',
    MODEL_SECRET_ENCRYPTION_KEY: E2E_MODEL_SECRET_ENCRYPTION_KEY,
    MODEL_SECRET_PREVIOUS_ENCRYPTION_KEYS: '[]',
    MATH_AGENT_INTRANET_ALLOWLIST: JSON.stringify([target, ...(productionProviderPort === undefined ? [] : [{
      ...target, target_id: 'e2e-production-provider', hostname: 'localhost',
      allowed_addresses: ['127.0.0.1', '::1'], port: requireFakeProviderPort(productionProviderPort),
      allowed_operations: ['models', 'embedding', 'chat'], display_name: 'E2E Production Provider',
    }])]),
    MODEL_HUB_TEST_REDIS_URL: diagnosticRedisUrl,
    MODEL_HUB_DIAGNOSTIC_REDIS_URL: '',
    MODEL_HUB_DIAGNOSTIC_REDIS_PREFIX: prefix,
    MODEL_HUB_SPLIT_REDIS_URL: '',
    MODEL_HUB_SPLIT_REDIS_PREFIX: `${prefix}:production`,
    MODEL_HUB_E2E_NAMESPACE: prefix,
    LLM_IMPORT_SPLIT_ENABLED: productionProviderPort === undefined ? '0' : '1',
    // The controlled request sequence reaches both the fake-upstream failure
    // and the sixth-request rate-limit state.  These values apply only to the
    // isolated DB 14 prefix, never to a development or production service.
    MODEL_HUB_DIAGNOSTIC_ACTOR_PER_MINUTE: '5',
    MODEL_HUB_DIAGNOSTIC_IP_PER_MINUTE: '5',
  }
}
