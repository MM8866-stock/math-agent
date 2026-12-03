import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { afterEach, beforeEach, describe, expect, it } from 'vitest'

import { readLoginBarrier, releaseLoginBarrier, waitForLoginHeld } from '../e2e/browser-auth-barrier-fixture'

const runId = '1234567890abcdef1234567890abcdef'
const token = 'a'.repeat(64)
let root: string
function write(name: string, value: unknown) {
  fs.writeFileSync(path.join(root, name), JSON.stringify(value), { mode: 0o600, flag: 'wx' })
}
function proof() { return { protocol: 1, run_id: runId, token } }
function read() { return readLoginBarrier({ run_id: runId, storage: root }) }

beforeEach(() => {
  root = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), 'mathagent-barrier-fixture-')))
  fs.chmodSync(root, 0o700)
})
afterEach(() => {
  const canonical = fs.realpathSync(root)
  if (canonical !== root || path.dirname(root) !== fs.realpathSync(os.tmpdir())
      || !path.basename(root).startsWith('mathagent-barrier-fixture-')) throw new Error('Refuse unsafe fixture cleanup')
  fs.rmSync(root, { force: true, recursive: true })
})

describe('owned login response barrier file contract (not owner or HTTP authorization)', () => {
  it('reads only the private proof and excludes the token from casual JSON inspection', () => {
    write('browser-login-barrier.json', proof())
    const barrier = read()
    expect(barrier.token === token).toBe(true)
    expect(Object.isFrozen(barrier)).toBe(true)
    expect(JSON.stringify(barrier).includes(token)).toBe(false)
  })

  it.each([
    { ...proof(), protocol: true }, { ...proof(), token: 'INVALID_PROBE' },
    { ...proof(), run_id: '0'.repeat(32) }, { ...proof(), extra: true }, [], null,
  ])('rejects an untrusted proof shape without retaining its value', value => {
    write('browser-login-barrier.json', value)
    expect(read).toThrow('E2E_LOGIN_BARRIER: invalid owned response timing control')
  })

  it.each(['symlink', 'hardlink', 'mode', 'directory', 'oversized', 'empty'] as const)(
    'rejects unsafe proof filesystem metadata: %s', kind => {
      const file = path.join(root, 'browser-login-barrier.json')
      if (kind === 'symlink' || kind === 'hardlink') {
        write('untouched.json', proof())
        if (kind === 'symlink') fs.symlinkSync(path.join(root, 'untouched.json'), file)
        else fs.linkSync(path.join(root, 'untouched.json'), file)
      } else if (kind === 'directory') fs.mkdirSync(file, { mode: 0o700 })
      else {
        fs.writeFileSync(file, kind === 'empty' ? '' : kind === 'oversized' ? 'x'.repeat(1025) : JSON.stringify(proof()), { mode: 0o600 })
        if (kind === 'mode') fs.chmodSync(file, 0o644)
      }
      expect(read).toThrow('E2E_LOGIN_BARRIER: invalid owned response timing control')
    })

  it('requires the held marker before atomically publishing one release and refuses a duplicate', async () => {
    write('browser-login-barrier.json', proof())
    const barrier = read()
    expect(() => releaseLoginBarrier(barrier)).toThrow('E2E_LOGIN_BARRIER')
    expect(fs.existsSync(path.join(root, 'login-response-release.json'))).toBe(false)
    write('login-response-held.json', { ...proof(), phase: 'held' })
    await waitForLoginHeld(barrier)
    releaseLoginBarrier(barrier)
    const target = path.join(root, 'login-response-release.json')
    expect(JSON.parse(fs.readFileSync(target, 'utf8'))).toEqual({ ...proof(), phase: 'release' })
    expect(fs.statSync(target).mode & 0o777).toBe(0o600)
    expect(fs.statSync(target).nlink).toBe(1)
    expect(fs.existsSync(path.join(root, 'login-response-release.pending'))).toBe(false)
    expect(() => releaseLoginBarrier(barrier)).toThrow('E2E_LOGIN_BARRIER')
  })

  it.each(['run_id', 'token', 'phase', 'extra'] as const)('rejects a mismatched held marker: %s', async key => {
    write('browser-login-barrier.json', proof())
    const barrier = read()
    write('login-response-held.json', { ...proof(), phase: 'held', [key]: 'INVALID_PROBE' })
    await expect(waitForLoginHeld(barrier)).rejects.toThrow('E2E_LOGIN_BARRIER')
    expect(() => releaseLoginBarrier(barrier)).toThrow('E2E_LOGIN_BARRIER')
    expect(fs.existsSync(path.join(root, 'login-response-release.json'))).toBe(false)
  })

  it('refuses an existing release symlink without modifying its target', () => {
    write('browser-login-barrier.json', proof())
    const barrier = read()
    write('login-response-held.json', { ...proof(), phase: 'held' })
    write('untouched.json', { safe: true })
    fs.symlinkSync(path.join(root, 'untouched.json'), path.join(root, 'login-response-release.json'))
    expect(() => releaseLoginBarrier(barrier)).toThrow('E2E_LOGIN_BARRIER')
    expect(JSON.parse(fs.readFileSync(path.join(root, 'untouched.json'), 'utf8'))).toEqual({ safe: true })
  })

  it('rejects a forged object or a changed private directory', async () => {
    const forged = { run_id: runId, storage: root, token }
    expect(() => releaseLoginBarrier(forged)).toThrow('E2E_LOGIN_BARRIER')
    await expect(waitForLoginHeld(forged)).rejects.toThrow('E2E_LOGIN_BARRIER')
    write('browser-login-barrier.json', proof())
    fs.chmodSync(root, 0o755)
    expect(read).toThrow('E2E_LOGIN_BARRIER')
    fs.chmodSync(root, 0o700)
  })
})
