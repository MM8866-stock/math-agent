import type { ChildProcess } from 'child_process'

type E2EGlobal = typeof globalThis & {
  __BACKEND_PROCESS__?: ChildProcess
}

export default async function globalTeardown() {
  console.log('Starting global teardown for E2E tests...')

  const backendProcess = (globalThis as E2EGlobal).__BACKEND_PROCESS__

  if (backendProcess) {
    console.log('Killing backend process...')
    backendProcess.kill('SIGINT') // Try graceful shutdown first

    await new Promise<void>((resolve) => {
      setTimeout(() => {
        if (!backendProcess.killed) {
          backendProcess.kill('SIGKILL')
        }
        resolve()
      }, 2000)
    })
    console.log('Backend process killed.')
  }
}
