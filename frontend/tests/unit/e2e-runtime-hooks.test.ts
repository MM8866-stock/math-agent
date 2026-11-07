// Hooks only: supervisor and fixture reads are substituted. No process, socket,
// database or actual owner is exercised by these checks.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { readBrowserAccounts } from '../e2e/browser-auth-fixture'
import { requireControlledE2E, type E2EGrant } from '../e2e/control'
import globalSetup from '../e2e/global-setup'
import globalTeardown from '../e2e/global-teardown'

vi.mock('../e2e/control', () => ({ requireControlledE2E: vi.fn() }))
vi.mock('../e2e/browser-auth-fixture', () => ({ readBrowserAccounts: vi.fn() }))

const runId = 'a'.repeat(32)
const context: E2EGrant = {
  protocol: 2, run_id: runId, active: true, authorized_action: 'frontend-context',
  repo: '/fixture/repo', root: `/tmp/math-agent-e2e-${runId}`,
  storage: `/tmp/math-agent-e2e-${runId}/storage`, queue: `metadata-analysis-e2e-${runId}`,
  auth_bypass: '0', metadata: false, fake_url: 'http://127.0.0.1:28600/v1', fake_port: 28600,
  fake_cases: 'plain_with_source_tag', python: '/fixture/python', node: '/fixture/node',
}

beforeEach(() => {
  vi.resetAllMocks()
  vi.mocked(requireControlledE2E).mockReturnValue(context)
})
afterEach(() => vi.unstubAllGlobals())

describe('Python-owned auth-only frontend hooks', () => {
  it('performs only the frontend handshake and bound test-account validation', async () => {
    await expect(globalSetup()).resolves.toBeUndefined()
    expect(requireControlledE2E).toHaveBeenCalledOnce()
    expect(readBrowserAccounts).toHaveBeenCalledExactlyOnceWith(context)
  })

  it('does not read any test accounts if the live frontend proof is rejected', async () => {
    vi.mocked(requireControlledE2E).mockImplementation(() => { throw new Error('REJECTED_FRONTEND_PROOF') })
    await expect(globalSetup()).rejects.toThrow('REJECTED_FRONTEND_PROOF')
    expect(readBrowserAccounts).not.toHaveBeenCalled()
  })

  it.each([
    { ...context, auth_bypass: '1' as const },
    { ...context, metadata: true },
  ])('refuses bypassed or metadata slices before reading credentials', async (grant) => {
    vi.mocked(requireControlledE2E).mockReturnValue(grant)
    await expect(globalSetup()).rejects.toThrow('only the non-bypassed owned auth slice')
    expect(readBrowserAccounts).not.toHaveBeenCalled()
  })

  it('fails closed on a missing, corrupt or wrong-run setup fixture', async () => {
    vi.mocked(readBrowserAccounts).mockImplementation(() => { throw new Error('REJECTED_PRIVATE_FIXTURE') })
    await expect(globalSetup()).rejects.toThrow('REJECTED_PRIVATE_FIXTURE')
  })

  it('never kills legacy global children, closes servers or releases ownership in teardown', async () => {
    const child = { kill: vi.fn(), exitCode: null, signalCode: null }
    const server = { close: vi.fn(), listening: true }
    vi.stubGlobal('__BACKEND_PROCESS__', child)
    vi.stubGlobal('__E2E_CHILD_PROCESSES__', [child])
    vi.stubGlobal('__E2E_FAKE_MODEL_SERVER__', server)
    await expect(globalTeardown()).resolves.toBeUndefined()
    expect(child.kill).not.toHaveBeenCalled()
    expect(server.close).not.toHaveBeenCalled()
    expect(requireControlledE2E).not.toHaveBeenCalled()
    expect(readBrowserAccounts).not.toHaveBeenCalled()
  })
})
