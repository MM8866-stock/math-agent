// Real private temporary files, substituted live grant; no browser or server.
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import type { TestError, TestResult } from '@playwright/test/reporter'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const controlled = vi.hoisted(() => vi.fn())
vi.mock('../e2e/control', () => ({ requireControlledE2E: controlled }))
import FailureMetadataReporter from '../e2e/failure-metadata-reporter'

let root: string
let storage: string
const runId = '8a'.repeat(16)
beforeEach(() => {
  root = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), 'mathagent-pw-metadata-unit-')))
  storage = path.join(root, 'storage')
  fs.mkdirSync(storage, { mode: 0o700 })
  controlled.mockReset().mockReturnValue({ run_id: runId, root, storage })
})
afterEach(() => {
  const resolved = fs.realpathSync(root)
  expect(path.dirname(resolved)).toBe(fs.realpathSync(os.tmpdir()))
  expect(path.basename(resolved).startsWith('mathagent-pw-metadata-unit-')).toBe(true)
  fs.rmSync(resolved, { recursive: true, force: false })
})
const output = () => path.join(storage, 'frontend-failure.json')
const read = () => JSON.parse(fs.readFileSync(output(), 'utf8'))

describe('private controlled browser failure metadata', () => {
  it('retains only fixed class and allowlisted source frame coordinates, never messages or values', () => {
    const error: TestError = {
      stack: `Error: STUB_PRIVATE_VALUE\n    at run (${root}/frontend/tests/e2e/global-setup.ts:6:7)\n`
        + '    at secret (/unowned/STUB_PRIVATE_VALUE.ts:3:4)\n',
      location: { file: `${root}/frontend/tests/e2e/control.ts`, line: 8, column: 9 },
    }
    Object.defineProperty(error, 'message', { get: () => { throw new Error('Message must not be read') } })
    new FailureMetadataReporter().onError(error)
    expect(read()).toEqual({ protocol: 1, run_id: runId, purpose: 'frontend', error_type: 'Error',
      frames: [{ file: 'control.ts', line: 8, column: 9 }, { file: 'global-setup.ts', line: 6, column: 7 }] })
    const text = fs.readFileSync(output(), 'utf8')
    expect(text).not.toContain('STUB_PRIVATE_VALUE')
    expect(text).not.toContain(root)
    expect(fs.statSync(output()).mode & 0o777).toBe(0o600)
  })

  it('records the extracted helper frame but no unlisted sibling or foreign root', () => {
    new FailureMetadataReporter().onError({
      stack: 'Error: STUB_PRIVATE_VALUE\n'
        + `    at helper (${root}/frontend/tests/e2e/import-pipeline-helpers.ts:12:34)\n`
        + `    at sibling (${root}/frontend/tests/e2e/import-pipeline-other.ts:5:6)\n`
        + '    at foreign (/elsewhere/frontend/tests/e2e/import-pipeline-helpers.ts:7:8)\n',
    })
    expect(read()).toEqual({ protocol: 1, run_id: runId, purpose: 'frontend', error_type: 'Error',
      frames: [{ file: 'import-pipeline-helpers.ts', line: 12, column: 34 }] })
    const text = fs.readFileSync(output(), 'utf8')
    expect(text).not.toContain('STUB_PRIVATE_VALUE')
    expect(text).not.toContain(root)
    expect(fs.statSync(output()).mode & 0o777).toBe(0o600)
  })

  it('keeps the first failure and never follows a preexisting final symlink', () => {
    const reporter = new FailureMetadataReporter()
    reporter.onError({ stack: 'TypeError: STUB_PRIVATE_VALUE' })
    reporter.onError({ stack: 'Error: another failure' })
    expect(read().error_type).toBe('TypeError')
    expect(fs.realpathSync(output())).toBe(path.join(root, 'storage', 'frontend-failure.json'))
    fs.unlinkSync(output())
    const untouched = path.join(root, 'untouched')
    fs.writeFileSync(untouched, 'UNCHANGED')
    fs.symlinkSync(untouched, output())
    expect(() => reporter.onError({ stack: 'Error: STUB_PRIVATE_VALUE' })).not.toThrow()
    expect(fs.readFileSync(untouched, 'utf8')).toBe('UNCHANGED')
  })

  it('ignores unapproved names, paths, coordinates and oversized arbitrary class values', () => {
    new FailureMetadataReporter().onError({ stack: 'STUB_PRIVATE_VALUE: discarded',
      location: { file: `${root}/frontend/../global-setup.ts`, line: 1, column: 1 } })
    expect(read()).toEqual({ protocol: 1, run_id: runId, purpose: 'frontend', error_type: 'Unknown', frames: [] })
  })

  it('does not write into an unsafe storage directory or change an error outcome', () => {
    fs.chmodSync(storage, 0o755)
    expect(() => new FailureMetadataReporter().onError({ stack: 'Error: discarded' })).not.toThrow()
    expect(fs.existsSync(output())).toBe(false)
  })

  it('records test-result errors through the same no-message path', () => {
    const result = { errors: [{ stack: 'TimeoutError: discarded' }] } as TestResult
    new FailureMetadataReporter().onTestEnd(undefined, result)
    expect(read().error_type).toBe('TimeoutError')
  })

  it('cannot construct itself without the independent live frontend proof', () => {
    controlled.mockImplementation(() => { throw new Error('CONTROLLED_REFUSAL') })
    expect(() => new FailureMetadataReporter()).toThrow('CONTROLLED_REFUSAL')
    expect(fs.existsSync(output())).toBe(false)
  })

  it('allows exact owned spec names and rejects their siblings and foreign roots', () => {
    new FailureMetadataReporter().onError({
      stack: 'TypeError: STUB_PRIVATE_VALUE\n'
        + `    at proof (${root}/frontend/tests/e2e/import-takeover-proof.ts:12:34)\n`
        + `    at spec (${root}/frontend/tests/e2e/import-worker-takeover.spec.ts:56:7)\n`
        + `    at sibling (${root}/frontend/tests/e2e/import-takeover-proof-other.ts:1:1)\n`
        + `    at expiry (${root}/frontend/tests/e2e/browser-session-expiry.spec.ts:23:4)\n`
        + `    at siblingSpec (${root}/frontend/tests/e2e/browser-session-expiry.spec.other.ts:1:1)\n`
        + `    at takeoverSibling (${root}/frontend/tests/e2e/import-worker-takeover.spec.other.ts:1:1)\n`
        + '    at foreign (/elsewhere/frontend/tests/e2e/import-takeover-proof.ts:7:8)\n',
    })
    expect(read()).toEqual({ protocol: 1, run_id: runId, purpose: 'frontend', error_type: 'TypeError',
      frames: [
        { file: 'import-takeover-proof.ts', line: 12, column: 34 },
        { file: 'import-worker-takeover.spec.ts', line: 56, column: 7 },
        { file: 'browser-session-expiry.spec.ts', line: 23, column: 4 },
      ] })
    const text = fs.readFileSync(output(), 'utf8')
    expect(text).not.toContain('STUB_PRIVATE_VALUE')
    expect(text).not.toContain(root)
    expect(fs.statSync(output()).mode & 0o777).toBe(0o600)
  })
})
