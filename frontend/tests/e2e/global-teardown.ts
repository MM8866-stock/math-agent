import { type ChildProcess, spawnSync } from 'child_process'


type E2EGlobal = typeof globalThis & {
  __BACKEND_PROCESS__?: ChildProcess
  __FAKE_PROVIDER_PROCESS__?: ChildProcess
  __PRODUCTION_PROVIDER_PROCESS__?: ChildProcess
  __E2E_WORKER_PROCESS__?: ChildProcess
  __E2E_WORKER_REDIS_URL__?: string
  __E2E_DIAGNOSTIC_REDIS_URL__?: string
  __E2E_DIAGNOSTIC_REDIS_PREFIX__?: string
  __E2E_PYTHON_BIN__?: string
}


async function stopProcess(process: ChildProcess | undefined, label: string) {
  if (!process || process.exitCode !== null || process.signalCode !== null) return
  console.log(`Stopping ${label}...`)
  process.kill('SIGINT')
  await new Promise<void>((resolve) => {
    const timeout = setTimeout(() => {
      if (process.exitCode === null) process.kill('SIGKILL')
      resolve()
    }, 2_000)
    process.once('close', () => {
      clearTimeout(timeout)
      resolve()
    })
  })
}


function cleanupDiagnosticRedisKeys(
  pythonBin: string | undefined,
  redisUrl: string | undefined,
  keyPrefix: string | undefined,
  database = '/14',
) {
  if (!pythonBin || !redisUrl || !keyPrefix) return
  const cleanupProgram = [
    'import os',
    'from urllib.parse import urlsplit',
    'import redis',
    'url = os.environ["MODEL_HUB_TEST_REDIS_URL"]',
    'prefix = os.environ["MODEL_HUB_DIAGNOSTIC_REDIS_PREFIX"]',
    'parsed = urlsplit(url)',
    `if (":test:" not in prefix or parsed.scheme != "redis" or parsed.hostname not in {"127.0.0.1", "::1", "localhost"} or parsed.path != "${database}"):`,
    '    raise SystemExit("refusing non-test diagnostic Redis cleanup")',
    'client = redis.Redis.from_url(url, decode_responses=False, socket_connect_timeout=0.5, socket_timeout=0.5)',
    'keys = list(client.scan_iter(match=f"{prefix}:*"))',
    'if keys:',
    '    client.delete(*keys)',
  ].join('\n')
  const result = spawnSync(pythonBin, ['-c', cleanupProgram], {
    env: {
      NODE_ENV: 'test',
      PATH: process.env.PATH,
      MODEL_HUB_TEST_REDIS_URL: redisUrl,
      MODEL_HUB_DIAGNOSTIC_REDIS_PREFIX: keyPrefix,
    },
    stdio: 'pipe',
    timeout: 10_000,
  })
  if (result.status !== 0) {
    throw new Error(`E2E diagnostic Redis cleanup failed with code ${result.status}`)
  }
}


export default async function globalTeardown() {
  console.log('Starting global teardown for E2E tests...')

  const e2eGlobal = globalThis as E2EGlobal
  await stopProcess(e2eGlobal.__BACKEND_PROCESS__, 'backend process')
  await stopProcess(e2eGlobal.__E2E_WORKER_PROCESS__, 'isolated Celery worker')
  await stopProcess(e2eGlobal.__FAKE_PROVIDER_PROCESS__, 'loopback fake provider')
  await stopProcess(e2eGlobal.__PRODUCTION_PROVIDER_PROCESS__, 'production loopback fake provider')
  cleanupDiagnosticRedisKeys(
    e2eGlobal.__E2E_PYTHON_BIN__,
    e2eGlobal.__E2E_DIAGNOSTIC_REDIS_URL__,
    e2eGlobal.__E2E_DIAGNOSTIC_REDIS_PREFIX__,
  )
  cleanupDiagnosticRedisKeys(e2eGlobal.__E2E_PYTHON_BIN__, e2eGlobal.__E2E_WORKER_REDIS_URL__,
    e2eGlobal.__E2E_DIAGNOSTIC_REDIS_PREFIX__, '/15')
}
