// Pure client contract tests: lease/files, child process and socket exchange are
// substituted. Nothing here proves an actual owner or process/network isolation.
import { spawnSync } from 'node:child_process'
import { createHash } from 'node:crypto'
import fs from 'node:fs'
import path from 'node:path'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { requireControlledE2E } from '../e2e/control'

vi.mock('node:child_process', () => {
  const spawnSync = vi.fn()
  return { spawnSync, default: { spawnSync } }
})

const runId = 'a'.repeat(32)
const token = 'b'.repeat(64)
const root = `/tmp/math-agent-e2e-${runId}`
const grant = {
  protocol: 2, run_id: runId, active: true, authorized_action: 'frontend-context',
  repo: '/fixture/repo', root, storage: `${root}/storage`, queue: `metadata-analysis-e2e-${runId}`,
  auth_bypass: '0', metadata: false, fake_url: 'http://127.0.0.1:28600/v1', fake_port: 28600,
  fake_cases: 'plain_with_source_tag', python: '/fixture/python', node: '/fixture/node',
}
const hashes = {
  frontend: createHash('sha256').update(token).digest('hex'), setup: 'c'.repeat(64),
  api: 'd'.repeat(64), worker: 'e'.repeat(64),
}
const record = { protocol: 2, run_id: runId, repo: grant.repo, token_hashes: hashes }

function response(value: unknown) {
  const stdout = JSON.stringify(value)
  // node's overloaded API uses string stdout with encoding:'utf8'; this fake
  // models that overload, not the implementation of a child process.
  vi.mocked(spawnSync).mockReturnValue({
    pid: 1, output: ['', stdout, ''], stdout, stderr: '', status: 0, signal: null,
  } as unknown as ReturnType<typeof spawnSync>)
}

beforeEach(() => {
  vi.stubEnv('E2E_FRONTEND_TOKEN', token)
  for (const key of ['E2E_CONTROL_TOKEN', 'E2E_BACKEND_TOKEN', 'E2E_BACKEND_PURPOSE']) vi.stubEnv(key, '')
  vi.stubEnv('E2E_STORAGE_ROOT', grant.storage)
  vi.stubEnv('AUTH_BYPASS_FOR_TEST', grant.auth_bypass)
  vi.stubEnv('E2E_METADATA_QUEUE', grant.queue)
  vi.stubEnv('ENV', 'testing')
  vi.stubEnv('E2E_ALLOW_RESET', '1')
  vi.spyOn(process, 'cwd').mockReturnValue(path.join(root, 'frontend'))
  vi.spyOn(fs, 'realpathSync').mockImplementation(value => String(value))
  vi.spyOn(fs, 'lstatSync').mockImplementation(value => ({
    isDirectory: () => String(value) === '/tmp/math-agent-e2e-resource.lock',
    isFile: () => String(value).endsWith('/lease.json'), uid: process.getuid?.(),
    mode: String(value).endsWith('/lease.json') ? 0o600 : 0o700, nlink: 1,
  } as fs.Stats))
  vi.spyOn(fs, 'readFileSync').mockReturnValue(JSON.stringify(record))
  response(grant)
})

afterEach(() => {
  vi.restoreAllMocks()
  vi.unstubAllEnvs()
  vi.mocked(spawnSync).mockReset()
})

describe('frontend-only supervisor handshake', () => {
  it('accepts only the strict public runtime context and forwards only the frontend proof', () => {
    expect(requireControlledE2E()).toEqual(grant)
    expect(spawnSync).toHaveBeenCalledOnce()
    const call = vi.mocked(spawnSync).mock.calls[0]
    expect(call[0]).toBe(process.execPath)
    expect(call[2]?.env).toEqual({ NODE_ENV: 'test', E2E_FRONTEND_TOKEN: token })
    expect(call[2]?.timeout).toBe(5_000)
    expect(call[2]?.maxBuffer).toBe(65_536)
    expect(Object.keys(grant)).not.toContain('capability')
  })

  it('rejects old or mixed-purpose credentials before any lease I/O or child launch', () => {
    for (const key of ['E2E_CONTROL_TOKEN', 'E2E_BACKEND_TOKEN', 'E2E_BACKEND_PURPOSE']) {
      vi.stubEnv(key, key === 'E2E_BACKEND_PURPOSE' ? 'api' : 'c'.repeat(64))
      vi.mocked(fs.lstatSync).mockClear()
      expect(() => requireControlledE2E()).toThrow('frontend requires only its independent')
      expect(fs.lstatSync).not.toHaveBeenCalled()
      expect(spawnSync).not.toHaveBeenCalled()
      vi.stubEnv(key, '')
    }
  })

  it('rejects v1 or obsolete/extra lease hashes before a subprocess can run', () => {
    for (const invalid of [
      { ...record, protocol: 1 }, { ...record, token_hash: hashes.frontend },
      { ...record, token_hashes: { ...hashes, other: 'f'.repeat(64) } },
      { ...record, token_hashes: { ...hashes, frontend: 'f'.repeat(64) } },
    ]) {
      vi.mocked(fs.readFileSync).mockReturnValue(JSON.stringify(invalid))
      expect(() => requireControlledE2E()).toThrow('versioned durable lease')
      expect(spawnSync).not.toHaveBeenCalled()
    }
  })

  it('rejects backend material, additional fields, or obsolete runtime envelopes', () => {
    for (const invalid of [
      { ...grant, database_async: 'STUB_PRIVATE_URL' }, { ...grant, redis: 'STUB_PRIVATE_URL' },
      { ...grant, capability: { password: 'STUB_SECRET' } }, { ...grant, protocol: 1 },
      { ...grant, active: false }, { ...grant, authorized_action: 'claim-api' },
      { ...grant, run_id: 'c'.repeat(32) }, { ...grant, repo: '/other/repo' },
    ]) {
      response(invalid)
      expect(() => requireControlledE2E()).toThrow('exact non-private context')
    }
  })

  it('rejects changed local process bindings and child failures instead of falling back', () => {
    vi.stubEnv('AUTH_BYPASS_FOR_TEST', '1')
    expect(() => requireControlledE2E()).toThrow('exact non-private context')
    vi.stubEnv('AUTH_BYPASS_FOR_TEST', '0')
    vi.mocked(process.cwd).mockReturnValue('/fixture/outside')
    expect(() => requireControlledE2E()).toThrow('exact non-private context')
    vi.mocked(process.cwd).mockReturnValue(path.join(root, 'frontend'))
    vi.mocked(spawnSync).mockReturnValue({ status: 1, error: new Error('STUB_FAILURE') } as ReturnType<typeof spawnSync>)
    expect(() => requireControlledE2E()).toThrow('live frontend capability was rejected')
  })
})
