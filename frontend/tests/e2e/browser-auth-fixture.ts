// Only reads test accounts created inside the current owned run. This parser is
// not a capability issuer and does not authenticate a supervisor or Docker owner.
import fs from 'node:fs'
import path from 'node:path'

export interface BrowserAccount {
  readonly id: string
  readonly username: string
  readonly display_name: string
  readonly role: 'admin' | 'user'
  readonly password: string
}

export interface BrowserAccounts {
  readonly admin: BrowserAccount
  readonly user: BrowserAccount
}

const MAX_BYTES = 16 * 1024
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/

function invalid(): never {
  // Never include a rejected value or the file contents in the exception.
  throw new Error('E2E_AUTH_FIXTURE: invalid owned test accounts')
}

function object(value: unknown, keys: string[]): Record<string, unknown> {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return invalid()
  if (Object.keys(value).sort().join(',') !== [...keys].sort().join(',')) return invalid()
  return value as Record<string, unknown>
}

export function parseBrowserAccounts(value: unknown, runId: string): BrowserAccounts {
  if (!/^[0-9a-f]{32}$/.test(runId)) return invalid()
  const root = object(value, ['protocol', 'run_id', 'accounts'])
  if (root.protocol !== 1 || root.run_id !== runId) return invalid()
  const accounts = object(root.accounts, ['admin', 'user'])

  function account(role: 'admin' | 'user'): BrowserAccount {
    const item = object(accounts[role], ['id', 'username', 'display_name', 'role', 'password'])
    if (item.role !== role || typeof item.id !== 'string' || !UUID.test(item.id)
      || typeof item.username !== 'string' || !/^[A-Za-z0-9_-]{1,64}$/.test(item.username)
      || typeof item.display_name !== 'string' || !item.display_name.trim()
      || Array.from(item.display_name).length > 100 || /[\x00-\x1f\x7f]/.test(item.display_name)
      || typeof item.password !== 'string' || !/^[A-Za-z0-9_-]{24,128}$/.test(item.password)) return invalid()
    const result: BrowserAccount = {
      id: item.id, username: item.username, display_name: item.display_name,
      role, password: item.password,
    }
    // Explicit form submission can read the credential; ordinary diagnostic
    // JSON/object inspection should not casually print the random test password.
    Object.defineProperty(result, 'password', { enumerable: false })
    return Object.freeze(result)
  }

  const admin = account('admin')
  const user = account('user')
  if (admin.id === user.id || admin.username === user.username || admin.password === user.password) return invalid()
  return Object.freeze({ admin, user })
}

export function readBrowserAccounts(context: { run_id: string; storage: string }): BrowserAccounts {
  const file = path.join(context.storage, 'browser-auth-accounts.json')
  let fd: number | undefined
  try {
    if (typeof process.getuid !== 'function') return invalid()
    fd = fs.openSync(file, fs.constants.O_RDONLY | fs.constants.O_NOFOLLOW)
    const before = fs.fstatSync(fd)
    if (!before.isFile() || before.uid !== process.getuid() || before.nlink !== 1
      || (before.mode & 0o777) !== 0o600 || before.size < 1 || before.size > MAX_BYTES) return invalid()
    const buffer = Buffer.alloc(MAX_BYTES + 1)
    let length = 0
    while (length < buffer.length) {
      const count = fs.readSync(fd, buffer, length, buffer.length - length, length)
      if (!count) break
      length += count
    }
    const after = fs.fstatSync(fd)
    if (length !== before.size || length > MAX_BYTES || after.dev !== before.dev
      || after.ino !== before.ino || after.size !== before.size
      || after.mtimeMs !== before.mtimeMs || after.ctimeMs !== before.ctimeMs) return invalid()
    const text = buffer.subarray(0, length).toString('utf8')
    if (text.includes('\uFFFD')) return invalid()
    return parseBrowserAccounts(JSON.parse(text), context.run_id)
  } catch {
    return invalid()
  } finally {
    if (fd !== undefined) fs.closeSync(fd)
  }
}
