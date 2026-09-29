// 模块职责：前端自动化测试（frontend/tests/e2e/global-teardown.ts）。

import type { ChildProcess } from 'child_process'

type E2EGlobal = typeof globalThis & {
  __BACKEND_PROCESS__?: ChildProcess
}

export default async function globalTeardown() {
  console.log('Starting global teardown for E2E tests...')

  const backendProcess = (globalThis as E2EGlobal).__BACKEND_PROCESS__

  if (
    backendProcess
    && backendProcess.exitCode === null
    && backendProcess.signalCode === null
  ) {
    console.log('Killing backend process...')
    backendProcess.kill('SIGINT')

    await new Promise<void>((resolve) => {
      const timeout = setTimeout(() => {
        if (backendProcess.exitCode === null) backendProcess.kill('SIGKILL')
      }, 2_000)
      backendProcess.once('close', () => {
        clearTimeout(timeout)
        resolve()
      })
    })
    console.log('Backend process killed.')
  }
}
