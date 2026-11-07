// Declared launcher-contract checks only; mocked defineConfig/devices do not
// prove a live supervisor, Next compiler, browser or server/network boundary.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const controlled = vi.hoisted(() => vi.fn())
vi.mock('../e2e/control', () => ({ requireControlledE2E: controlled }))
vi.mock('@playwright/test', () => ({
  defineConfig: (value: unknown) => value,
  devices: { 'Desktop Chrome': {}, 'Pixel 7': {} },
}))

beforeEach(() => {
  vi.resetModules()
  controlled.mockReset().mockReturnValue({ root: '/private/owned-test', node: '/reviewed/node' })
  vi.stubEnv('E2E_START_BACKEND', '1')
})
afterEach(() => vi.unstubAllEnvs())

describe('controlled Playwright declared launcher', () => {
  it('uses supported Webpack for the owned copy with dependencies outside its filesystem root', async () => {
    const config = (await import('../../playwright.config')).default
    const server = config.webServer
    if (!server || Array.isArray(server)) throw new Error('Expected one explicit owned web server')
    expect(server.command).toContain('next dev --webpack --hostname 127.0.0.1 --port 3000')
    expect(server.reuseExistingServer).toBe(false)
    expect(server.url).toBe('http://127.0.0.1:3000')
    expect(server.env).toEqual({ BACKEND_INTERNAL_URL: 'http://127.0.0.1:8000' })
    expect(config.outputDir).toBe('/private/owned-test/frontend/test-results')
    expect(config.preserveOutput).toBe('never')
    expect(config.use?.baseURL).toBe('http://127.0.0.1:3000')
    expect(config.reporter).toEqual([['list'], ['./tests/e2e/failure-metadata-reporter.ts']])
    expect(controlled).toHaveBeenCalledOnce()
  })

  it('still refuses loading configuration without its live frontend proof', async () => {
    controlled.mockImplementation(() => { throw new Error('CONTROLLED_REFUSAL') })
    await expect(import('../../playwright.config')).rejects.toThrow('CONTROLLED_REFUSAL')
  })

  it('does not fall back to partial uncontrolled backend mode', async () => {
    vi.stubEnv('E2E_START_BACKEND', '0')
    await expect(import('../../playwright.config')).rejects.toThrow('partial controlled mode is forbidden')
  })
})
