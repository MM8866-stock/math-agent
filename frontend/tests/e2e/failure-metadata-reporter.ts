// Diagnostic metadata only. Never records messages, argument values, test
// titles, arbitrary filenames, screenshots, source snippets, stdout or stderr.
import fs from 'node:fs'
import path from 'node:path'
import type { Reporter, TestCase, TestError, TestResult, TestStep } from '@playwright/test/reporter'
import { requireControlledE2E } from './control'

const FILES = new Set([
  'browser-auth.spec.ts', 'browser-auth-fixture.ts', 'browser-session-expiry.spec.ts', 'control.ts',
  'import-pipeline.spec.ts', 'import-pipeline-helpers.ts', 'import-source-fixture.ts',
  'import-takeover-proof.ts', 'import-worker-takeover.spec.ts',
  'global-setup.ts', 'global-teardown.ts', 'playwright.config.ts',
])
const TYPES = new Set(['Error', 'TypeError', 'SyntaxError', 'ReferenceError', 'AssertionError', 'TimeoutError'])
type Frame = { file: string; line: number; column: number }

export default class FailureMetadataReporter implements Reporter {
  private readonly grant = requireControlledE2E()

  private record(error: TestError): void {
    let descriptor: number | undefined
    try {
      const directory = this.grant.storage
      const info = fs.lstatSync(directory)
      if (!info.isDirectory() || info.uid !== process.getuid?.() || (info.mode & 0o777) !== 0o700) return
      const frames: Frame[] = []
      const add = (file: unknown, line: unknown, column: unknown) => {
        if (typeof file !== 'string' || !Number.isInteger(line) || !Number.isInteger(column)
            || Number(line) < 1 || Number(column) < 1 || Number(line) > 1_000_000 || Number(column) > 1_000_000) return
        const normalized = path.resolve(file.startsWith('file://') ? file.slice(7) : file)
        if (!normalized.startsWith(this.grant.root + '/frontend/')) return
        const name = path.basename(normalized)
        if (!FILES.has(name) || frames.length >= 12) return
        const frame = { file: name, line: Number(line), column: Number(column) }
        if (!frames.some(value => value.file === frame.file && value.line === frame.line && value.column === frame.column)) {
          frames.push(frame)
        }
      }
      const stack = typeof error.stack === 'string' ? error.stack.slice(0, 16_384) : ''
      if (error.location) add(error.location.file, error.location.line, error.location.column)
      for (const entry of stack.split('\n').slice(1, 33)) {
        const match = entry.match(/\(?((?:file:\/\/)?\/[^\n]+?):(\d+):(\d+)\)?$/)
        if (match) add(match[1], Number(match[2]), Number(match[3]))
      }
      const name = stack.split(':', 1)[0]
      const value = { protocol: 1, run_id: this.grant.run_id, purpose: 'frontend',
        error_type: TYPES.has(name) ? name : 'Unknown', frames }
      const bytes = Buffer.from(JSON.stringify(value) + '\n', 'utf8')
      if (bytes.length > 8192) return
      descriptor = fs.openSync(path.join(directory, 'frontend-failure.json'),
        fs.constants.O_WRONLY | fs.constants.O_CREAT | fs.constants.O_EXCL | fs.constants.O_NOFOLLOW, 0o600)
      fs.writeFileSync(descriptor, bytes)
      fs.fsyncSync(descriptor)
    } catch {
      // A missing/unsafe directory, earlier evidence or diagnostic I/O error must
      // not hide the original Playwright error or change its exit/teardown policy.
    } finally {
      if (descriptor !== undefined) {
        try { fs.closeSync(descriptor) } catch { /* Diagnostic-only descriptor. */ }
      }
    }
  }

  onStepBegin(test: TestCase, _result: TestResult, step: TestStep): void {
    if (this.grant.fake_cases !== 'import_worker_takeover' || step.category !== 'test.step' ||
        test.location.file !== path.join(this.grant.root, 'frontend/tests/e2e/import-worker-takeover.spec.ts')) return
    const marker = /^OWNED_TAKEOVER_CHECKPOINT:(sign-in|upload|review-pending|takeover-proof|review-approval|formal-proof|formal-read)$/.exec(step.title)
    if (marker === null || marker[0] !== step.title) return
    try {
      // Delimit from the list reporter's interactive progress. Only this exact
      // enum can reach the owner's bounded child-output parser.
      fs.writeSync(1, `\n${marker[0]}\n`)
    } catch { /* Diagnostic delivery cannot change the test outcome. */ }
  }

  onError(error: TestError): void { this.record(error) }
  onTestEnd(_test: unknown, result: TestResult): void {
    for (const error of result.errors) this.record(error)
  }
}
