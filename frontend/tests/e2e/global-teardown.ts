// 模块职责：前端自动化测试（frontend/tests/e2e/global-teardown.ts）。

import type { ChildProcess } from 'child_process'
import type http from 'node:http'

type E2EGlobal = typeof globalThis & {
  __BACKEND_PROCESS__?: ChildProcess
  __E2E_CHILD_PROCESSES__?: ChildProcess[]
  __E2E_FAKE_MODEL_SERVER__?: http.Server
}

async function stopProcess(label: string, child: ChildProcess): Promise<void> {
  if (child.exitCode !== null || child.signalCode !== null) return
  console.log(`Killing ${label} process...`)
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
  console.log(`${label} termination requested; durable ownership is retained until manual recovery.`)
}

export default async function globalTeardown() {
  console.log('Starting global teardown for E2E tests...')

  const scope = globalThis as E2EGlobal
  const children = new Set<ChildProcess>()
  for (const child of scope.__E2E_CHILD_PROCESSES__ ?? []) children.add(child)
  if (scope.__BACKEND_PROCESS__) children.add(scope.__BACKEND_PROCESS__)

  // Best effort for tracked direct children only. Neither these callbacks nor
  // the supervisor's process-group kill prove escaped descendants are gone.
  // Never release ownership here; the supervisor retains its durable lease.
  await Promise.all([...children].map((child) => stopProcess('E2E child', child)))

  const server = scope.__E2E_FAKE_MODEL_SERVER__
  if (server?.listening) {
    console.log('Closing local fake metadata model server...')
    await new Promise<void>((resolve) => server.close(() => resolve()))
  }

  scope.__E2E_CHILD_PROCESSES__ = []
  scope.__BACKEND_PROCESS__ = undefined
  scope.__E2E_FAKE_MODEL_SERVER__ = undefined
}
