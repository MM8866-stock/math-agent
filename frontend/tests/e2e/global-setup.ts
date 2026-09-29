// 模块职责：前端自动化测试（frontend/tests/e2e/global-setup.ts）。

import { type ChildProcess, spawn, spawnSync } from 'child_process'
import path from 'path'

import { resolveE2EBackendEnvironment } from './runtime'

type E2EGlobal = typeof globalThis & {
  __BACKEND_PROCESS__?: ChildProcess
}

export default async function globalSetup() {
  console.log('Starting global setup for E2E tests...')

  const backendDir = path.resolve(__dirname, '../../../backend')
  const pythonBin = process.env.PYTHON_BIN ?? (process.platform === 'win32' ? 'python.exe' : 'python')
  const setupEnv = resolveE2EBackendEnvironment(process.env)

  console.log('Preparing E2E PostgreSQL database...')
  const setupResult = spawnSync(pythonBin, ['tests/e2e_setup.py'], {
    cwd: backendDir,
    env: setupEnv,
    stdio: 'pipe',
    timeout: 60_000,
  })
  if (setupResult.status !== 0) {
    throw new Error(`E2E database setup failed with code ${setupResult.status}`)
  }

  // Start the FastAPI backend
  console.log('Starting FastAPI backend for E2E...')
  const backendProcess = spawn(pythonBin, ['-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', '8000'], {
    cwd: backendDir,
    env: setupEnv,
    stdio: 'pipe',
  })

  // Wait for backend to be ready
  await new Promise<void>((resolve, reject) => {
    let output = ''
    let settled = false

    const finish = (callback: () => void) => {
      if (settled) return
      settled = true
      clearTimeout(timeout)
      callback()
    }

    const timeout = setTimeout(() => {
      finish(() => reject(new Error('Timed out waiting for backend to start')))
    }, 10_000)

    backendProcess.stdout?.on('data', (data) => {
      output += data.toString()
      if (output.includes('Application startup complete.')) {
        finish(resolve)
      }
    })
    backendProcess.stderr?.on('data', (data) => {
      output += data.toString()
      if (output.includes('Application startup complete.')) {
        finish(resolve)
      }
    })
    backendProcess.once('error', (error) => finish(() => reject(error)))
    backendProcess.once('close', (code, signal) => {
      finish(() => reject(new Error(`Backend exited before startup (code ${code}, signal ${signal})`)))
    })
  })

  // Store process to be killed in teardown
  ;(globalThis as E2EGlobal).__BACKEND_PROCESS__ = backendProcess
  console.log('Backend started successfully on port 8000.')
}
