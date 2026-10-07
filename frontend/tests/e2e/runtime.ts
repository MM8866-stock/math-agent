// 模块职责：前端自动化测试（frontend/tests/e2e/runtime.ts）。

import os from 'node:os'
import path from 'node:path';


export const E2E_DATABASE_NAME = 'questionbank_e2e'
/** 显式开关：只有值为 1 时才启用「API + 独立 worker + 专用队列 + 本地假模型」链路。 */
export const E2E_METADATA_ANALYSIS_FLAG = 'E2E_METADATA_ANALYSIS'
/** 元数据任务的专用队列：普通应用 worker 不消费该队列。 */
export const E2E_METADATA_QUEUE = 'metadata-analysis-e2e'
/** 只用于本地假模型服务的测试占位密钥，不是任何真实凭证。 */
export const E2E_METADATA_FAKE_MODEL_API_KEY = 'e2e-placeholder-key'
/** 只用于加密测试库内假凭证的占位 Fernet 密钥（本地生成，与真实密钥无关）。 */
export const E2E_METADATA_SECRET_KEY = 'MNLwmhLx5-s7kItK60wnwDi1PQMyMhX3PPhz4wbI4ZU='
export const E2E_METADATA_DEFAULT_FAKE_CASE = 'plain_with_source_tag'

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


export function isMetadataAnalysisE2EEnabled(environment: Environment): boolean {
  return environment[E2E_METADATA_ANALYSIS_FLAG] === '1'
}


export function resolveE2EMetadataQueue(environment: Environment): string {
  const value = environment.E2E_METADATA_QUEUE?.trim() || E2E_METADATA_QUEUE
  if (!/^[a-z][a-z0-9._-]{0,63}$/.test(value)) {
    throw new Error('E2E_METADATA_QUEUE must be a simple lowercase queue name')
  }
  return value
}


/**
 * 假模型服务地址必须只指向本机、显式端口且不带凭证；不接受任何远端地址。
 */
export function resolveE2EMetadataFakeModelBaseUrl(environment: Environment): string {
  const raw = requireValue(
    'E2E_METADATA_FAKE_MODEL_BASE_URL',
    environment.E2E_METADATA_FAKE_MODEL_BASE_URL,
  )
  let parsed: URL
  try {
    parsed = new URL(raw)
  } catch {
    throw new Error('E2E_METADATA_FAKE_MODEL_BASE_URL must be a valid local http URL')
  }
  if (
    parsed.protocol !== 'http:'
    || !localHosts.has(parsed.hostname)
    || !parsed.port
    || Boolean(parsed.username)
    || Boolean(parsed.password)
  ) {
    throw new Error(
      'E2E_METADATA_FAKE_MODEL_BASE_URL must be a local http://127.0.0.1:<port> URL without credentials',
    )
  }
  return raw.replace(/\/+$/, '')
}


/** 假模型按顺序返回的固定用例名；多于一个时用于验证「非法 ID 修复一次」等路径。 */
export function resolveE2EMetadataFakeCases(environment: Environment): string[] {
  const raw = environment.E2E_METADATA_FAKE_CASES?.trim()
  const names = (raw ? raw.split(',') : [E2E_METADATA_DEFAULT_FAKE_CASE])
    .map((name) => name.trim())
    .filter(Boolean)
  if (!names.length) {
    throw new Error('E2E_METADATA_FAKE_CASES must list at least one fixed case name')
  }
  return names
}


/**
 * 元数据 E2E 追加的环境变量；开关未开启时返回空对象，既有 E2E 行为完全不变。
 */
export function resolveE2EMetadataEnvironment(environment: Environment): Record<string, string> {
  if (!isMetadataAnalysisE2EEnabled(environment)) {
    return {}
  }
  return {
    [E2E_METADATA_ANALYSIS_FLAG]: '1',
    E2E_METADATA_QUEUE: resolveE2EMetadataQueue(environment),
    E2E_METADATA_FAKE_MODEL_BASE_URL: resolveE2EMetadataFakeModelBaseUrl(environment),
    E2E_METADATA_FAKE_MODEL_API_KEY:
      environment.E2E_METADATA_FAKE_MODEL_API_KEY?.trim() || E2E_METADATA_FAKE_MODEL_API_KEY,
    // 功能开关只在 ENV=testing 的 E2E 进程里打开，生产配置不读这些变量。
    METADATA_ANALYSIS_ENABLED: 'true',
    // 测试库内假凭证的加密密钥：占位值，且被下面的隔离覆盖清空时会被重新写回。
    MODEL_SECRET_ENCRYPTION_KEY: E2E_METADATA_SECRET_KEY,
  }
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
    ...resolveE2EMetadataEnvironment(environment),
  }
}
