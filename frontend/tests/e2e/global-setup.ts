import { type ChildProcess, spawn, spawnSync } from 'child_process'
import path from 'path'

import {
  createE2EDiagnosticPrefix,
  resolveE2EBackendEnvironment,
  resolveE2EModelHubEnvironment,
} from './runtime'


type E2EGlobal = typeof globalThis & {
  __BACKEND_PROCESS__?: ChildProcess
  __FAKE_PROVIDER_PROCESS__?: ChildProcess
  __E2E_DIAGNOSTIC_REDIS_URL__?: string
  __E2E_DIAGNOSTIC_REDIS_PREFIX__?: string
  __E2E_PYTHON_BIN__?: string
}


function waitForFakeProviderPort(process: ChildProcess): Promise<number> {
  return new Promise((resolve, reject) => {
    let output = ''
    let settled = false
    const finish = (callback: () => void) => {
      if (settled) return
      settled = true
      clearTimeout(timeout)
      callback()
    }
    const consume = (data: Buffer) => {
      output += data.toString()
      const match = output.match(/FAKE_PROVIDER_READY port=(\d+)/)
      if (!match) return
      const port = Number(match[1])
      if (!Number.isInteger(port) || port < 1 || port > 65_535) {
        finish(() => reject(new Error('Fake provider reported an invalid loopback port')))
        return
      }
      finish(() => resolve(port))
    }
    const timeout = setTimeout(() => {
      finish(() => reject(new Error('Timed out waiting for the E2E fake provider to start')))
    }, 10_000)

    process.stdout?.on('data', consume)
    process.stderr?.on('data', consume)
    process.once('error', (error) => finish(() => reject(error)))
    process.once('close', (code, signal) => {
      finish(() => reject(new Error(`Fake provider exited before startup (code ${code}, signal ${signal})`)))
    })
  })
}


async function startFakeProvider(
  pythonBin: string,
  backendDir: string,
): Promise<{ process: ChildProcess; port: number }> {
  const fakeProviderProcess = spawn(pythonBin, [
    'tests/model_hub_fake_provider.py',
    '--host', '127.0.0.1',
    '--port', '0',
    '--fail-after', '4',
  ], {
    cwd: backendDir,
    // The fake process is intentionally isolated from runner credentials. It
    // only needs the standard library and must never read a model secret.
    env: {
      NODE_ENV: 'test',
      PATH: process.env.PATH,
      PYTHONIOENCODING: 'utf-8',
    },
    stdio: 'pipe',
  })
  const port = await waitForFakeProviderPort(fakeProviderProcess)
  return { process: fakeProviderProcess, port }
}


function prepareDatabase(
  pythonBin: string,
  backendDir: string,
  environment: NodeJS.ProcessEnv,
) {
  console.log('Preparing E2E PostgreSQL database...')
  const setupResult = spawnSync(pythonBin, ['tests/e2e_setup.py'], {
    cwd: backendDir,
    env: environment,
    stdio: 'pipe',
    timeout: 60_000,
  })
  if (setupResult.status !== 0) {
    throw new Error(`E2E database setup failed with code ${setupResult.status}`)
  }
}


function waitForBackend(process: ChildProcess): Promise<void> {
  return new Promise((resolve, reject) => {
    let output = ''
    let settled = false
    const finish = (callback: () => void) => {
      if (settled) return
      settled = true
      clearTimeout(timeout)
      callback()
    }
    const consume = (data: Buffer) => {
      output += data.toString()
      if (output.includes('Application startup complete.')) finish(resolve)
    }
    const timeout = setTimeout(() => {
      finish(() => reject(new Error('Timed out waiting for backend to start')))
    }, 10_000)

    process.stdout?.on('data', consume)
    process.stderr?.on('data', consume)
    process.once('error', (error) => finish(() => reject(error)))
    process.once('close', (code, signal) => {
      finish(() => reject(new Error(`Backend exited before startup (code ${code}, signal ${signal})`)))
    })
  })
}


async function stopAfterSetupFailure(process: ChildProcess | undefined) {
  if (!process || process.exitCode !== null || process.signalCode !== null) return
  process.kill('SIGTERM')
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


export default async function globalSetup() {
  console.log('Starting global setup for E2E tests...')

  const backendDir = path.resolve(__dirname, '../../../backend')
  const pythonBin = process.env.PYTHON_BIN ?? (process.platform === 'win32' ? 'python.exe' : 'python')
  const fakeProviderEnabled = process.env.E2E_START_FAKE_PROVIDER === '1'
  let fakeProviderProcess: ChildProcess | undefined
  let backendProcess: ChildProcess | undefined

  try {
    let setupEnv = resolveE2EBackendEnvironment(process.env)
    if (fakeProviderEnabled) {
      console.log('Starting loopback fake provider for model hub E2E...')
      const fakeProvider = await startFakeProvider(pythonBin, backendDir)
      fakeProviderProcess = fakeProvider.process
      setupEnv = resolveE2EModelHubEnvironment(process.env, {
        fakeProviderPort: fakeProvider.port,
        diagnosticPrefix: createE2EDiagnosticPrefix(),
      })
    }

    prepareDatabase(pythonBin, backendDir, setupEnv)

    console.log('Starting FastAPI backend for E2E...')
    backendProcess = spawn(
      pythonBin,
      ['-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', '8000'],
      { cwd: backendDir, env: setupEnv, stdio: 'pipe' },
    )
    await waitForBackend(backendProcess)

    const e2eGlobal = globalThis as E2EGlobal
    e2eGlobal.__BACKEND_PROCESS__ = backendProcess
    e2eGlobal.__FAKE_PROVIDER_PROCESS__ = fakeProviderProcess
    e2eGlobal.__E2E_DIAGNOSTIC_REDIS_URL__ = setupEnv.MODEL_HUB_TEST_REDIS_URL
    e2eGlobal.__E2E_DIAGNOSTIC_REDIS_PREFIX__ = setupEnv.MODEL_HUB_DIAGNOSTIC_REDIS_PREFIX
    e2eGlobal.__E2E_PYTHON_BIN__ = pythonBin
    console.log('Backend started successfully on port 8000.')
  } catch (error) {
    await stopAfterSetupFailure(backendProcess)
    await stopAfterSetupFailure(fakeProviderProcess)
    throw error
  }
}
