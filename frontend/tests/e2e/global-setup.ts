// 模块职责：前端自动化测试（frontend/tests/e2e/global-setup.ts）。

import { type ChildProcess, spawn, spawnSync } from 'child_process'
import fs from 'node:fs'
import http from 'node:http'
import path from 'path'

import {
  isMetadataAnalysisE2EEnabled,
  resolveE2EApplicationEnvironment,
  resolveE2EBackendEnvironment,
  resolveE2EMetadataFakeCases,
  resolveE2EMetadataQueue,
} from './runtime'

type E2EGlobal = typeof globalThis & {
  __BACKEND_PROCESS__?: ChildProcess
  __E2E_CHILD_PROCESSES__?: ChildProcess[]
  __E2E_FAKE_MODEL_SERVER__?: http.Server
}

type TrackedProcess = { process: ChildProcess; label: string }

const tracked: TrackedProcess[] = []


function spawnTracked(
  label: string,
  command: string,
  args: string[],
  options: Parameters<typeof spawn>[2],
): ChildProcess {
  const child = spawn(command, args, options)
  tracked.push({ process: child, label })
  const globalScope = globalThis as E2EGlobal
  globalScope.__E2E_CHILD_PROCESSES__ = tracked.map((entry) => entry.process)
  return child
}


async function stopTrackedProcesses(): Promise<void> {
  await Promise.all(
    tracked.map(async ({ process: child, label }) => {
      if (child.exitCode !== null || child.signalCode !== null) return
      console.log(`Stopping ${label}...`)
      child.kill('SIGINT')
      await new Promise<void>((resolve) => {
        const timeout = setTimeout(() => {
          if (child.exitCode === null && child.signalCode === null) child.kill('SIGKILL')
          resolve()
        }, 5_000)
        child.once('close', () => {
          clearTimeout(timeout)
          resolve()
        })
      })
    }),
  )
  tracked.length = 0
}


function waitForOutput(child: ChildProcess, needle: RegExp, timeoutMs: number, label: string): Promise<void> {
  return new Promise<void>((resolve, reject) => {
    let output = ''
    let settled = false

    const finish = (callback: () => void) => {
      if (settled) return
      settled = true
      clearTimeout(timeout)
      callback()
    }

    const timeout = setTimeout(() => {
      finish(() => reject(new Error(`Timed out waiting for ${label} to start\n${output.slice(-2000)}`)))
    }, timeoutMs)

    const inspect = (data: Buffer) => {
      output += data.toString()
      if (needle.test(output)) finish(resolve)
    }

    child.stdout?.on('data', inspect)
    child.stderr?.on('data', inspect)
    child.once('error', (error) => finish(() => reject(error)))
    child.once('close', (code, signal) => {
      finish(() => reject(new Error(`${label} exited before startup (code ${code}, signal ${signal})\n${output.slice(-2000)}`)))
    })
  })
}


function loadFixedCases(backendDir: string): Record<string, unknown> {
  const fixturePath = path.join(backendDir, 'tests', 'fixtures', 'metadata', 'fixed_cases.json')
  const parsed = JSON.parse(fs.readFileSync(fixturePath, 'utf8')) as { cases?: Record<string, unknown> }
  if (!parsed.cases || typeof parsed.cases !== 'object') {
    throw new Error('metadata fixed_cases.json must contain a cases object')
  }
  return parsed.cases
}


/**
 * 本地假模型服务：只监听 127.0.0.1，按顺序返回固定结构化响应，并记录请求次数。
 * 生产配置不读这里的任何开关，网关仍走 ModelProviderHttpGateway.chat。
 */
function startFakeModelServer(
  baseUrl: string,
  caseNames: string[],
  cases: Record<string, unknown>,
): Promise<{ server: http.Server }> {
  const parsed = new URL(baseUrl)
  const remaining = [...caseNames]
  const requests: { path: string; model: string | null; apiKeyHeader: string | null }[] = []
  let index = 0

  const server = http.createServer((request, response) => {
    if (request.method === 'GET' && request.url === '/__e2e__/stats') {
      response.writeHead(200, { 'content-type': 'application/json' })
      response.end(JSON.stringify({ requests: requests.length, served_cases: index, remaining_cases: remaining }))
      return
    }
    if (request.method !== 'POST' || !(request.url ?? '').endsWith('/chat/completions')) {
      response.writeHead(404, { 'content-type': 'application/json' })
      response.end(JSON.stringify({ error: { message: 'not found' } }))
      return
    }

    const chunks: Buffer[] = []
    request.on('data', (chunk: Buffer) => chunks.push(chunk))
    request.on('end', () => {
      let body: Record<string, unknown> = {}
      try {
        body = JSON.parse(Buffer.concat(chunks).toString('utf8')) as Record<string, unknown>
      } catch {
        body = {}
      }
      const name = remaining.shift() ?? caseNames[caseNames.length - 1]
      const payload = cases[name]
      requests.push({
        path: request.url ?? '',
        model: typeof body.model === 'string' ? body.model : null,
        apiKeyHeader: (request.headers.authorization as string | undefined) ?? null,
      })
      if (payload === undefined) {
        response.writeHead(500, { 'content-type': 'application/json' })
        response.end(JSON.stringify({ error: { message: `unknown fixed case ${name}` } }))
        return
      }
      index += 1
      response.writeHead(200, { 'content-type': 'application/json' })
      response.end(JSON.stringify({
        id: `chatcmpl-e2e-${index}`,
        object: 'chat.completion',
        model: typeof body.model === 'string' ? body.model : 'e2e-fake-model',
        choices: [
          {
            index: 0,
            message: { role: 'assistant', content: JSON.stringify(payload) },
            finish_reason: 'stop',
          },
        ],
        usage: { prompt_tokens: 1, completion_tokens: 1, total_tokens: 2 },
      }))
    })
  })

  return new Promise((resolve, reject) => {
    server.once('error', reject)
    server.listen(Number(parsed.port), '127.0.0.1', () => {
      resolve({ server })
    })
  })
}


export default async function globalSetup() {
  console.log('Starting global setup for E2E tests...')

  const backendDir = path.resolve(__dirname, '../../../backend')
  const setupEnv = resolveE2EBackendEnvironment(process.env)
  const applicationEnv = resolveE2EApplicationEnvironment(process.env)
  const pythonBin = setupEnv.PYTHON_BIN ?? (process.platform === 'win32' ? 'python.exe' : 'python')
  const metadataEnabled = isMetadataAnalysisE2EEnabled(process.env)
  const globalScope = globalThis as E2EGlobal

  try {
    if (metadataEnabled) {
      const baseUrl = String(setupEnv.E2E_METADATA_FAKE_MODEL_BASE_URL)
      console.log(`Starting local fake metadata model server on ${baseUrl}...`)
      const fakeModel = await startFakeModelServer(
        baseUrl,
        resolveE2EMetadataFakeCases(process.env),
        loadFixedCases(backendDir),
      )
      globalScope.__E2E_FAKE_MODEL_SERVER__ = fakeModel.server
    }

    console.log('Preparing E2E PostgreSQL database...')
    const setupResult = spawnSync(pythonBin, ['tests/e2e_setup.py'], {
      cwd: backendDir,
      env: setupEnv,
      stdio: 'pipe',
      timeout: 180_000,
    })
    if (setupResult.status !== 0) {
      throw new Error(
        `E2E database setup failed with code ${setupResult.status}\n${setupResult.stdout?.toString() ?? ''}\n${setupResult.stderr?.toString() ?? ''}`,
      )
    }
    if (setupResult.stdout?.length) process.stdout.write(setupResult.stdout)

    if (metadataEnabled) {
      // 独立 worker 只消费专用队列；普通应用 worker 与生产 celery 配置都不改动。
      const queue = resolveE2EMetadataQueue(process.env)
      console.log(`Starting dedicated metadata Celery worker for queue ${queue}...`)
      const workerProcess = spawnTracked(
        'metadata worker',
        pythonBin,
        [
          '-m', 'celery',
          '-A', 'app.tasks.celery_app:celery_app',
          'worker',
          '-Q', queue,
          '--concurrency=1',
          '--pool=solo',
          '--loglevel=INFO',
          '--without-gossip',
          '--without-mingle',
          '--without-heartbeat',
          '-n', `metadata-e2e@${process.pid}`,
        ],
        { cwd: backendDir, env: setupEnv, stdio: 'pipe' },
      )
      await waitForOutput(workerProcess, /ready\./, 60_000, 'metadata worker')
      console.log('Dedicated metadata worker is ready.')
    }

    // Start the FastAPI backend（元数据模式下用测试启动器把任务路由到专用队列）。
    console.log('Starting FastAPI backend for E2E...')
    const backendArgs = metadataEnabled
      ? ['-m', 'tests.metadata_e2e_api']
      : ['-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', '8000']
    const backendProcess = spawnTracked('backend', pythonBin, backendArgs, {
      cwd: backendDir,
      env: applicationEnv,
      stdio: 'pipe',
    })

    await waitForOutput(backendProcess, /Application startup complete\./, 20_000, 'backend')

    // Store process to be killed in teardown
    globalScope.__BACKEND_PROCESS__ = backendProcess
    console.log('Backend started successfully on port 8000.')
  } catch (error) {
    await stopTrackedProcesses()
    globalScope.__E2E_FAKE_MODEL_SERVER__?.close()
    throw error
  }
}
