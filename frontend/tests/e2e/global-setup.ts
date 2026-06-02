import { type ChildProcess, spawn, spawnSync } from 'child_process'
import path from 'path'

type E2EGlobal = typeof globalThis & {
  __BACKEND_PROCESS__?: ChildProcess
}

export default async function globalSetup() {
  console.log('Starting global setup for E2E tests...')

  const backendDir = path.resolve(__dirname, '../../../backend')

  const pythonBin = process.env.PYTHON_BIN ?? (process.platform === 'win32' ? 'python.exe' : 'python')
  const setupEnv = {
    ...process.env,
    DATABASE_URL_ASYNC: 'postgresql+asyncpg://postgres:postgres@localhost:5432/questionbank',
    DATABASE_URL_SYNC: 'postgresql://postgres:postgres@localhost:5432/questionbank',
  }

  console.log('Preparing E2E PostgreSQL database...')
  const setupResult = spawnSync(pythonBin, ['tests/e2e_setup.py'], {
    cwd: backendDir,
    env: setupEnv,
    stdio: 'inherit',
  })
  if (setupResult.status !== 0) {
    throw new Error(`E2E database setup failed with code ${setupResult.status}`)
  }

  process.env.E2E_TEST = '1'
  process.env.DATABASE_URL_ASYNC = 'postgresql+asyncpg://postgres:postgres@localhost:5432/questionbank_e2e'
  process.env.DATABASE_URL_SYNC = 'postgresql://postgres:postgres@localhost:5432/questionbank_e2e'

  // Start the FastAPI backend
  console.log('Starting FastAPI backend for E2E...')
  const backendProcess = spawn(pythonBin, ['-m', 'uvicorn', 'app.main:app', '--port', '8000'], {
    cwd: backendDir,
    stdio: 'pipe',
  })

  // Wait for backend to be ready
  await new Promise<void>((resolve, reject) => {
    let output = ''
    backendProcess.stdout?.on('data', (data) => {
      output += data.toString()
      if (output.includes('Application startup complete.')) {
        resolve()
      }
    })
    backendProcess.stderr?.on('data', (data) => {
      output += data.toString()
      if (output.includes('Application startup complete.')) {
        resolve()
      }
    })
    backendProcess.on('error', reject)
    backendProcess.on('close', (code) => {
      if (code !== 0 && code !== null) {
        reject(new Error(`Backend exited with code ${code}. Output:\n${output}`))
      }
    })

    // Timeout
    setTimeout(() => {
      reject(new Error('Timed out waiting for backend to start'))
    }, 10000)
  })

  // Store process to be killed in teardown
  ;(globalThis as E2EGlobal).__BACKEND_PROCESS__ = backendProcess
  console.log('Backend started successfully on port 8000.')
}
