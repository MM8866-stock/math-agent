// Timing control for the owned API only. It never fabricates an auth response
// and is not an issuer of supervisor/backend capabilities.
import fs from 'node:fs'
import path from 'node:path'

export interface BrowserLoginBarrier {
  readonly run_id: string
  readonly storage: string
  readonly token: string
}

const issued = new WeakSet<object>()
const released = new WeakSet<object>()
const LIMIT = 1024
function invalid(): never { throw new Error('E2E_LOGIN_BARRIER: invalid owned response timing control') }

function directory(storage: string): void {
  if (typeof process.getuid !== 'function' || !path.isAbsolute(storage)
      || path.resolve(storage) !== storage || fs.realpathSync(storage) !== storage) return invalid()
  const info = fs.lstatSync(storage)
  if (!info.isDirectory() || info.uid !== process.getuid() || (info.mode & 0o777) !== 0o700) return invalid()
}

function read(storage: string, name: string): Record<string, unknown> {
  directory(storage)
  let fd: number | undefined
  try {
    fd = fs.openSync(path.join(storage, name), fs.constants.O_RDONLY | fs.constants.O_NOFOLLOW)
    const before = fs.fstatSync(fd)
    if (!before.isFile() || before.uid !== process.getuid?.() || before.nlink !== 1
        || (before.mode & 0o777) !== 0o600 || before.size < 1 || before.size > LIMIT) return invalid()
    const bytes = Buffer.alloc(LIMIT + 1)
    let length = 0
    while (length < bytes.length) {
      const count = fs.readSync(fd, bytes, length, bytes.length - length, length)
      if (!count) break
      length += count
    }
    const after = fs.fstatSync(fd)
    if (length !== before.size || length > LIMIT || before.dev !== after.dev || before.ino !== after.ino
        || before.size !== after.size || before.mtimeMs !== after.mtimeMs || before.ctimeMs !== after.ctimeMs) return invalid()
    const value: unknown = JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(bytes.subarray(0, length)))
    if (!value || typeof value !== 'object' || Array.isArray(value)) return invalid()
    return value as Record<string, unknown>
  } finally { if (fd !== undefined) fs.closeSync(fd) }
}

function marker(barrier: BrowserLoginBarrier, phase: 'held' | 'release'): void {
  const value = read(barrier.storage, `login-response-${phase}.json`)
  if (Object.keys(value).sort().join(',') !== 'phase,protocol,run_id,token'
      || value.protocol !== 1 || value.run_id !== barrier.run_id || value.token !== barrier.token
      || value.phase !== phase) return invalid()
}

export function readLoginBarrier(context: { run_id: string; storage: string }): BrowserLoginBarrier {
  try {
    if (!/^[0-9a-f]{32}$/.test(context.run_id)) return invalid()
    const value = read(context.storage, 'browser-login-barrier.json')
    if (Object.keys(value).sort().join(',') !== 'protocol,run_id,token' || value.protocol !== 1
        || value.run_id !== context.run_id || typeof value.token !== 'string'
        || !/^[0-9a-f]{64}$/.test(value.token)) return invalid()
    const result = { run_id: context.run_id, storage: context.storage, token: value.token }
    Object.defineProperty(result, 'token', { enumerable: false })
    Object.freeze(result)
    issued.add(result)
    return result
  } catch { return invalid() }
}

export async function waitForLoginHeld(barrier: BrowserLoginBarrier): Promise<void> {
  if (!issued.has(barrier)) return invalid()
  const deadline = performance.now() + 8000
  while (performance.now() < deadline) {
    try { marker(barrier, 'held'); return } catch (error) {
      if ((error as NodeJS.ErrnoException).code !== 'ENOENT') return invalid()
    }
    await new Promise(resolve => setTimeout(resolve, 25))
  }
  return invalid()
}

export function releaseLoginBarrier(barrier: BrowserLoginBarrier): void {
  if (!issued.has(barrier) || released.has(barrier)) return invalid()
  let fd: number | undefined
  try {
    marker(barrier, 'held')
    directory(barrier.storage)
    const target = path.join(barrier.storage, 'login-response-release.json')
    const temporary = path.join(barrier.storage, 'login-response-release.pending')
    if (path.resolve(target) !== target || path.dirname(target) !== barrier.storage
        || path.resolve(temporary) !== temporary || path.dirname(temporary) !== barrier.storage
        || fs.existsSync(target) || fs.lstatSync(target, { throwIfNoEntry: false })) return invalid()
    fd = fs.openSync(temporary, fs.constants.O_WRONLY | fs.constants.O_CREAT | fs.constants.O_EXCL | fs.constants.O_NOFOLLOW, 0o600)
    const bytes = Buffer.from(JSON.stringify({ protocol: 1, run_id: barrier.run_id, token: barrier.token, phase: 'release' }))
    let offset = 0
    while (offset < bytes.length) {
      const count = fs.writeSync(fd, bytes, offset, bytes.length - offset)
      if (count <= 0) return invalid()
      offset += count
    }
    fs.fsyncSync(fd)
    fs.closeSync(fd)
    fd = undefined
    // Both absolute targets are fixed, canonical descendants of the verified
    // private directory; this is a single-writer test, not a same-UID sandbox.
    if (fs.lstatSync(target, { throwIfNoEntry: false })) return invalid()
    fs.renameSync(temporary, target)
    released.add(barrier)
  } catch { return invalid() } finally { if (fd !== undefined) fs.closeSync(fd) }
}
