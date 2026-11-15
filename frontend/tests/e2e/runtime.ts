// 模块职责：前端自动化测试（frontend/tests/e2e/runtime.ts）。

import os from 'node:os'
import path from 'node:path';


export const E2E_DATABASE_NAME = 'questionbank_e2e'
/** 参考批次测试独立于组卷/模型种子；必须显式开启并使用真实 JWT。 */
export const E2E_DIFFICULTY_REFERENCE_FLAG = 'E2E_DIFFICULTY_REFERENCE'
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


function resolveE2EInfrastructureEnvironment(environment: Environment): Record<string, string> {
  return {
    POSTGRES_DB: E2E_DATABASE_NAME,
    DATABASE_URL_ASYNC: requireE2EDatabaseUrl(
      'E2E_DATABASE_URL_ASYNC', environment.E2E_DATABASE_URL_ASYNC,
    ),
    DATABASE_URL_SYNC: requireE2EDatabaseUrl(
      'E2E_DATABASE_URL_SYNC', environment.E2E_DATABASE_URL_SYNC,
    ),
    REDIS_URL: requireE2ERedisUrl(environment.E2E_REDIS_URL),
    STORAGE_ROOT: resolveE2EStorageRoot(environment.E2E_STORAGE_ROOT),
  }
}


export function isDifficultyReferenceE2EEnabled(environment: Environment): boolean {
  return environment[E2E_DIFFICULTY_REFERENCE_FLAG] === '1'
}


/**
 * 参考批次的测试环境增量：真实 JWT、显式解释器和题池，不启动其他种子或模型。
 * 独立调用也执行基础设施护栏；没有显式开关时不改变既有 E2E 行为。
 */
export function resolveE2EDifficultyReferenceEnvironment(environment: Environment): Record<string, string> {
  if (!isDifficultyReferenceE2EEnabled(environment)) return {}
  if (isMetadataAnalysisE2EEnabled(environment) || environment.E2E_PAPER_COMPOSER === '1') {
    throw new Error('E2E_DIFFICULTY_REFERENCE must run without metadata or paper-composer seeds')
  }

  const secret = environment.JWT_SECRET
  if (
    !secret
    || secret.trim() === isolatedEnvironmentOverrides.JWT_SECRET
    || Buffer.byteLength(secret.replace(/\s/gu, ''), 'utf8') < 32
  ) {
    throw new Error('JWT_SECRET must be an explicit reference-E2E secret with at least 32 non-whitespace bytes')
  }
  const pythonBin = requireValue('PYTHON_BIN', environment.PYTHON_BIN)
  if (!path.isAbsolute(pythonBin)) {
    throw new Error('PYTHON_BIN must be an explicit absolute interpreter path for reference E2E')
  }
  const pool = requireValue('E2E_DIFFICULTY_REFERENCE_POOL', environment.E2E_DIFFICULTY_REFERENCE_POOL)
  if (!['full', 'shortfall', 'empty'].includes(pool)) {
    throw new Error('E2E_DIFFICULTY_REFERENCE_POOL must be full, shortfall or empty')
  }
  requireValue('E2E_STORAGE_ROOT', environment.E2E_STORAGE_ROOT)
  const infrastructure = resolveE2EInfrastructureEnvironment(environment)
  for (const [name, url] of [
    ['E2E_DATABASE_URL_ASYNC', infrastructure.DATABASE_URL_ASYNC],
    ['E2E_DATABASE_URL_SYNC', infrastructure.DATABASE_URL_SYNC],
  ]) {
    if (!/^postgresql(?:\+[a-z0-9_]+)?:$/u.test(new URL(url).protocol)) {
      throw new Error(`${name} must be a local PostgreSQL URL for reference E2E`)
    }
  }

  return {
    ...infrastructure,
    [E2E_DIFFICULTY_REFERENCE_FLAG]: '1',
    E2E_DIFFICULTY_REFERENCE_POOL: pool,
    PYTHON_BIN: pythonBin,
    // 校验不改写签名密钥；浏览器测试和后端必须使用完全相同的字节。
    JWT_SECRET: secret,
  }
}


/** 初始化脚本保留原有显式 AUTH_BYPASS=1 护栏，不影响服务进程的鉴权设置。 */
export function resolveE2EBackendEnvironment(environment: Environment): NodeJS.ProcessEnv {
  const referenceEnvironment = resolveE2EDifficultyReferenceEnvironment(environment)
  return {
    ...environment,
    NODE_ENV: 'test',
    ENV: 'testing',
    AUTH_BYPASS_FOR_TEST: '1',
    ...resolveE2EInfrastructureEnvironment(environment),
    ...isolatedEnvironmentOverrides,
    ...resolveE2EMetadataEnvironment(environment),
    ...referenceEnvironment,
  }
}


/** 参考批次的真实 API 进程关闭无令牌旁路，所有写请求都必须验证显式 JWT。 */
export function resolveE2EApplicationEnvironment(environment: Environment): NodeJS.ProcessEnv {
  const application = resolveE2EBackendEnvironment(environment)
  if (!isDifficultyReferenceE2EEnabled(environment)) return application
  return { ...application, AUTH_BYPASS_FOR_TEST: '0' }
}
