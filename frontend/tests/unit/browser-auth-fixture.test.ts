import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { parseBrowserAccounts, readBrowserAccounts } from '../e2e/browser-auth-fixture'

const runId = 'a'.repeat(32)
const secret = 'TEST_ONLY_NEVER_PRINT_' + 'a'.repeat(24)
function payload() {
  return {
    protocol: 1, run_id: runId,
    accounts: {
      admin: { id: '12345678-1234-4234-8234-123456789abc', username: 'e2e-admin', display_name: '测试管理员', role: 'admin', password: secret },
      user: { id: '12345678-1234-4234-8234-123456789abd', username: 'e2e-user', display_name: '测试普通用户', role: 'user', password: 'b'.repeat(32) },
    },
  }
}

const failure = 'E2E_AUTH_FIXTURE: invalid owned test accounts'

describe('owned browser account schema (not owner or authentication verification)', () => {
  it('returns immutable, distinct explicit roles without password diagnostic enumeration', () => {
    const accounts = parseBrowserAccounts(payload(), runId)
    expect(accounts.admin.role).toBe('admin')
    expect(accounts.user.role).toBe('user')
    expect(accounts.admin.password === secret).toBe(true)
    expect(Object.keys(accounts.admin)).not.toContain('password')
    expect(JSON.stringify(accounts)).not.toContain(secret)
    expect(Object.isFrozen(accounts)).toBe(true)
    expect(Object.isFrozen(accounts.admin)).toBe(true)
  })

  it.each([
    ['boolean version', (value: ReturnType<typeof payload>) => ({ ...value, protocol: true })],
    ['wrong run', (value: ReturnType<typeof payload>) => ({ ...value, run_id: 'b'.repeat(32) })],
    ['extra top-level secret', (value: ReturnType<typeof payload>) => ({ ...value, database_url: secret })],
    ['extra account', (value: ReturnType<typeof payload>) => ({ ...value, accounts: { ...value.accounts, extra: value.accounts.user } })],
    ['role substitution', (value: ReturnType<typeof payload>) => ({ ...value, accounts: { ...value.accounts, user: value.accounts.admin } })],
    ['non-v4 identifier', (value: ReturnType<typeof payload>) => ({ ...value, accounts: { ...value.accounts, admin: { ...value.accounts.admin, id: '12345678-1234-1234-8234-123456789abc' } } })],
    ['shared identifier', (value: ReturnType<typeof payload>) => ({ ...value, accounts: { ...value.accounts, user: { ...value.accounts.user, id: value.accounts.admin.id } } })],
    ['shared username', (value: ReturnType<typeof payload>) => ({ ...value, accounts: { ...value.accounts, user: { ...value.accounts.user, username: value.accounts.admin.username } } })],
    ['shared password', (value: ReturnType<typeof payload>) => ({ ...value, accounts: { ...value.accounts, user: { ...value.accounts.user, password: value.accounts.admin.password } } })],
    ['short password', (value: ReturnType<typeof payload>) => ({ ...value, accounts: { ...value.accounts, user: { ...value.accounts.user, password: 'x' } } })],
    ['control in display name', (value: ReturnType<typeof payload>) => ({ ...value, accounts: { ...value.accounts, user: { ...value.accounts.user, display_name: 'bad\nname' } } })],
  ])('rejects %s with a value-free diagnostic', (_name, change) => {
    expect(() => parseBrowserAccounts(change(payload()), runId)).toThrow(failure)
    try { parseBrowserAccounts(change(payload()), runId) } catch (error) {
      expect(String(error)).not.toContain(secret)
    }
  })

  it.each([null, [], {}, true, 'secret'])('rejects non-schema input', (value) => {
    expect(() => parseBrowserAccounts(value, runId)).toThrow(failure)
  })
})

describe('private file handling (temporary local files only)', () => {
  let root: string
  let storage: string
  let file: string
  const parent = fs.realpathSync(os.tmpdir())
  beforeEach(() => {
    root = fs.mkdtempSync(path.join(parent, 'mathagent-browser-accounts-'))
    storage = path.join(root, 'storage')
    fs.mkdirSync(storage, { mode: 0o700 })
    file = path.join(storage, 'browser-auth-accounts.json')
  })
  afterEach(() => {
    vi.restoreAllMocks()
    const target = fs.realpathSync(root)
    // Check the resolved exact test-owned target before recursive cleanup.
    if (path.dirname(target) !== parent || !path.basename(target).startsWith('mathagent-browser-accounts-')) {
      throw new Error('Refusing unexpected fixture cleanup target')
    }
    fs.rmSync(target, { recursive: true })
  })

  function write(text = JSON.stringify(payload()), mode = 0o600) {
    fs.writeFileSync(file, text, { flag: 'wx', mode })
    fs.chmodSync(file, mode)
  }

  it('reads an exclusive private file and closes the descriptor', () => {
    write()
    const close = vi.spyOn(fs, 'closeSync')
    const accounts = readBrowserAccounts({ storage, run_id: runId })
    expect(accounts.admin.username).toBe('e2e-admin')
    expect(close).toHaveBeenCalledOnce()
  })

  it('rejects missing, empty, oversized or malformed files without leaking contents', () => {
    expect(() => readBrowserAccounts({ storage, run_id: runId })).toThrow(failure)
    for (const text of ['', 'x'.repeat(16385), secret, JSON.stringify({ secret })]) {
      fs.writeFileSync(file, text, { mode: 0o600 })
      expect(() => readBrowserAccounts({ storage, run_id: runId })).toThrow(failure)
    }
  })

  it.each([0o644, 0o666, 0o400])('rejects mode %s', (mode) => {
    write(undefined, mode)
    expect(() => readBrowserAccounts({ storage, run_id: runId })).toThrow(failure)
  })

  it('rejects a final symlink rather than following the target', () => {
    const other = path.join(storage, 'other.json')
    fs.writeFileSync(other, JSON.stringify(payload()), { flag: 'wx', mode: 0o600 })
    fs.symlinkSync(other, file)
    expect(() => readBrowserAccounts({ storage, run_id: runId })).toThrow(failure)
  })

  it('rejects hard-linked fixture data', () => {
    write()
    fs.linkSync(file, path.join(storage, 'alias.json'))
    expect(() => readBrowserAccounts({ storage, run_id: runId })).toThrow(failure)
  })

  it('requires the current run even for a private well-formed file', () => {
    write()
    expect(() => readBrowserAccounts({ storage, run_id: 'b'.repeat(32) })).toThrow(failure)
  })
})
