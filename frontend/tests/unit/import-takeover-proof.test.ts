// Offline contract tests for the read-only takeover evidence helper
// (tests/e2e/import-takeover-proof.ts).
//
// The controlled grant and the child launch are substituted. Two extra cases use
// a private scratch Unix socket plus a real child process to observe the 3 s
// absolute deadline and the 65 536-byte budget. They never touch the canonical
// lease/control.sock, the application port, PostgreSQL, Celery or a browser, so
// nothing here proves a live supervisor or real takeover.
import { spawn, type ChildProcess } from 'node:child_process'
import fs from 'node:fs'
import path from 'node:path'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { readImportTakeover } from '../e2e/import-takeover-proof'

const controlled = vi.hoisted(() => vi.fn())
const seam = vi.hoisted(() => ({
  mode: 'canned' as 'canned' | 'real',
  socket: '',
  canned: null as unknown,
  calls: [] as Array<{ file: string; args: string[]; options: Record<string, unknown> }>,
}))

vi.mock('../e2e/control', () => ({ requireControlledE2E: controlled }))
vi.mock('node:child_process', async (importOriginal) => {
  const actual = await importOriginal<typeof import('node:child_process')>()
  const spawnSync = (file: string, args: readonly string[], options: Record<string, unknown>) => {
    seam.calls.push({ file, args: [...args], options })
    if (seam.mode === 'real') {
      const redirected = [...args]
      // Only the socket target is redirected to the private scratch fixture.
      redirected[2] = seam.socket
      return actual.spawnSync(file, redirected, options as never)
    }
    return seam.canned
  }
  return { ...actual, spawnSync, default: { ...actual, spawnSync } }
})

const RUN_ID = 'ab'.repeat(16)
const TOKEN = 'cd'.repeat(32)
const ACTION = 'frontend-takeover-read'
const CASE = 'import_worker_takeover'
const ERROR = 'E2E_CONTROL: invalid takeover evidence'
const SENTINEL = 'STUB_PRIVATE_VALUE'
const SOCKET = path.join(fs.realpathSync('/tmp'), 'math-agent-e2e-resource.lock', 'control.sock')

const JOB = '11111111-1111-4111-8111-111111111111'
const CANDIDATE_A = '22222222-2222-4222-9222-222222222222'
const CANDIDATE_B = '33333333-3333-4333-a333-333333333333'
const TASK_A = '44444444-4444-4444-b444-444444444444'
const TASK_B = '55555555-5555-4555-8555-555555555555'
const QUESTION_A = '66666666-6666-4666-8666-666666666666'
const QUESTION_B = '77777777-7777-4777-9777-777777777777'
const PAPER_QUESTION_A = '88888888-8888-4888-a888-888888888888'
const PAPER_QUESTION_B = '99999999-9999-4999-b999-999999999999'

const TAKEOVER_KEYS = [
  'phase', 'job_id', 'candidate_ids', 'task_ids', 'candidate_count', 'candidate_vector_count',
  'lease_expired', 'broker_dispatched', 'attempt_replaced', 'b_vectors_committed',
  'a_run_returned', 'candidate_vectors_unchanged',
]
const FORMAL_KEYS = [
  ...TAKEOVER_KEYS, 'question_ids', 'paper_question_ids', 'formal_question_count',
  'paper_question_count', 'formal_vector_count', 'formal_vectors_match_b',
]
const RESPONSE_KEYS = ['protocol', 'run_id', 'active', 'authorized_action', 'case', 'proof']
const BASELINE_FLAGS = [
  'lease_expired', 'broker_dispatched', 'attempt_replaced', 'b_vectors_committed',
  'a_run_returned', 'candidate_vectors_unchanged',
]

type Value = Record<string, unknown>

function grant(overrides: Value = {}): Value {
  return { run_id: RUN_ID, fake_cases: CASE, metadata: false, auth_bypass: '0', ...overrides }
}

function baseline(): Value {
  return {
    job_id: JOB,
    candidate_ids: [CANDIDATE_A, CANDIDATE_B],
    task_ids: [TASK_A, TASK_B],
    candidate_count: 2,
    candidate_vector_count: 2,
    lease_expired: true,
    broker_dispatched: true,
    attempt_replaced: true,
    b_vectors_committed: true,
    a_run_returned: true,
    candidate_vectors_unchanged: true,
  }
}

function takeover(): Value {
  return { phase: 'takeover_complete', ...baseline() }
}

function formal(): Value {
  return {
    phase: 'formal_complete',
    ...baseline(),
    question_ids: [QUESTION_A, QUESTION_B],
    paper_question_ids: [PAPER_QUESTION_A, PAPER_QUESTION_B],
    formal_question_count: 2,
    paper_question_count: 2,
    formal_vector_count: 2,
    formal_vectors_match_b: true,
  }
}

function response(proof: unknown, overrides: Value = {}): Value {
  return {
    protocol: 2, run_id: RUN_ID, active: true, authorized_action: ACTION, case: CASE, proof, ...overrides,
  }
}

function answer(value: unknown): void {
  const stdout = JSON.stringify(value)
  seam.canned = { pid: 1, output: ['', stdout, ''], stdout, stderr: '', status: 0, signal: null }
}

function answerRaw(stdout: unknown, extra: Value = {}): void {
  seam.canned = { pid: 1, output: ['', stdout, ''], stdout, stderr: '', status: 0, signal: null, ...extra }
}

function mutateProof(mutator: (proof: Value) => void): Value {
  const proof = takeover()
  mutator(proof)
  return response(proof)
}

function expectInvalid(action: () => unknown): void {
  let thrown: unknown
  try {
    action()
  } catch (error) {
    thrown = error
  }
  expect(thrown).toBeInstanceOf(Error)
  expect((thrown as Error).message).toBe(ERROR)
  // The fixed boundary keeps neither the cause nor the rejected payload.
  expect((thrown as Error).cause).toBeUndefined()
  expect((thrown as Error).message).not.toContain(SENTINEL)
  expect((thrown as Error).stack ?? '').not.toContain(SENTINEL)
}

function expectValid(value: unknown, keys: readonly string[]): void {
  expect(value).toBeTypeOf('object')
  expect(Object.isFrozen(value)).toBe(true)
  expect(Object.keys(value as Value).sort()).toEqual([...keys].sort())
}

const temporaryDirectories: string[] = []
const servers: ChildProcess[] = []

const SERVER = String.raw`
const net = require('node:net')
const [socketPath, mode] = process.argv.slice(1)
const server = net.createServer((socket) => {
  socket.on('error', () => {})
  if (mode === 'silent') return
  if (mode === 'empty') { socket.end(); return }
  if (mode === 'partial') { socket.end('{"protocol":2,'); return }
  if (mode === 'oversize') { socket.write(Buffer.alloc(70000, 0x20)); return }
  if (mode === 'destroy') { socket.destroy(); return }
  socket.end(process.env.TAKEOVER_RESPONSE || '')
})
server.on('error', () => process.exit(2))
server.listen(socketPath, () => process.stdout.write('READY\n'))
`

function scratchSocket(): string {
  const base = fs.realpathSync(fs.mkdtempSync(path.join(fs.realpathSync('/tmp'), 'mathagent-takeover-proof-')))
  fs.chmodSync(base, 0o700)
  temporaryDirectories.push(base)
  return path.join(base, 'control.sock')
}

function startServer(socket: string, mode: string, payload = ''): Promise<void> {
  const child = spawn(process.execPath, ['-e', SERVER, socket, mode], {
    env: { ...process.env, TAKEOVER_RESPONSE: payload },
    stdio: ['ignore', 'pipe', 'ignore'],
  })
  servers.push(child)
  return new Promise((resolve, reject) => {
    let settled = false
    const settle = (error?: Error): void => {
      if (settled) return
      settled = true
      clearTimeout(timer)
      if (error) reject(error)
      else resolve()
    }
    const timer = setTimeout(() => settle(new Error('scratch takeover server did not become ready')), 10_000)
    child.stdout?.on('data', (chunk: Buffer) => {
      if (chunk.toString('utf8').includes('READY')) settle()
    })
    child.on('exit', () => settle(new Error('scratch takeover server exited before readiness')))
  })
}

function realMode(socket: string): void {
  seam.mode = 'real'
  seam.socket = socket
}

beforeEach(() => {
  vi.stubEnv('E2E_FRONTEND_TOKEN', TOKEN)
  controlled.mockReset().mockReturnValue(grant())
  seam.mode = 'canned'
  seam.socket = ''
  seam.calls.length = 0
  answer(response(takeover()))
})

afterEach(() => {
  vi.unstubAllEnvs()
  for (const server of servers.splice(0)) {
    try { server.kill('SIGKILL') } catch { /* Best effort scratch cleanup. */ }
  }
  for (const directory of temporaryDirectories.splice(0)) {
    try { fs.rmSync(directory, { recursive: true, force: true }) } catch { /* Best effort scratch cleanup. */ }
  }
})

describe('strict six-key response envelope', () => {
  it('returns a frozen twelve-key takeover snapshot', () => {
    const value = readImportTakeover()
    expectValid(value, TAKEOVER_KEYS)
    const proof = value as Value
    expect(proof.phase).toBe('takeover_complete')
    expect(proof.job_id).toBe(JOB)
    expect(proof.candidate_ids).toEqual([CANDIDATE_A, CANDIDATE_B])
    expect(proof.task_ids).toEqual([TASK_A, TASK_B])
    for (const flag of BASELINE_FLAGS) expect(proof[flag]).toBe(true)
    // Each call builds a fresh frozen copy; the arrays are copies too.
    const again = readImportTakeover() as Value
    expect(again).not.toBe(value)
    expect(Object.isFrozen(again.candidate_ids)).toBe(true)
  })

  it('returns a frozen eighteen-key formal snapshot', () => {
    answer(response(formal()))
    const value = readImportTakeover()
    expectValid(value, FORMAL_KEYS)
    const proof = value as Value
    expect(proof.phase).toBe('formal_complete')
    expect(proof.question_ids).toEqual([QUESTION_A, QUESTION_B])
    expect(proof.paper_question_ids).toEqual([PAPER_QUESTION_A, PAPER_QUESTION_B])
    expect(proof.formal_question_count).toBe(2)
    expect(proof.paper_question_count).toBe(2)
    expect(proof.formal_vector_count).toBe(2)
    expect(proof.formal_vectors_match_b).toBe(true)
  })

  it('treats a null proof as not-yet-available, never as success', () => {
    answer(response(null))
    expect(readImportTakeover()).toBeNull()
    // A null proof still has to be the exact six-key envelope.
    answer({ protocol: 2, run_id: RUN_ID, active: true, authorized_action: ACTION, case: CASE })
    expectInvalid(readImportTakeover)
  })

  it.each(RESPONSE_KEYS)('rejects a response missing %s', (key) => {
    const value = response(takeover())
    delete value[key]
    answer(value)
    expectInvalid(readImportTakeover)
  })

  it('rejects an extra response key', () => {
    answer(response(takeover(), { extra: true }))
    expectInvalid(readImportTakeover)
  })

  it.each([
    ['protocol 1', { protocol: 1 }],
    ['protocol string', { protocol: '2' }],
    ['active false', { active: false }],
    ['active 1', { active: 1 }],
    ['wrong action', { authorized_action: 'frontend-context' }],
    ['wrong case', { case: 'import_pipeline' }],
    ['wrong run id', { run_id: 'ef'.repeat(16) }],
    ['non-string run id', { run_id: 42 }],
  ])('rejects %s', (_label, overrides) => {
    answer(response(takeover(), overrides))
    expectInvalid(readImportTakeover)
  })

  it.each([
    ['array response', []],
    ['null response', null],
    ['string response', 'ok'],
    ['number response', 2],
    ['boolean response', true],
  ])('rejects a non-object %s', (_label, value) => {
    answer(value)
    expectInvalid(readImportTakeover)
  })

  it.each([
    ['nonzero status', { status: 1 }],
    ['signal termination', { status: null, signal: 'SIGKILL' }],
    ['child error', { error: new Error('STUB_PRIVATE_VALUE') }],
    ['non-string stdout', { stdout: 42 }],
    ['missing stdout', { stdout: undefined }],
  ])('rejects a child result with %s', (_label, extra) => {
    answerRaw(JSON.stringify(response(takeover())), extra)
    expectInvalid(readImportTakeover)
  })

  it('rejects oversized stdout before parsing it', () => {
    answerRaw('x'.repeat(65_537))
    expectInvalid(readImportTakeover)
  })

  it('rejects unparseable output without keeping its text', () => {
    answerRaw(`{"protocol":2,"proof":"${SENTINEL}"`)
    expectInvalid(readImportTakeover)
  })
})

describe('takeover proof schema', () => {
  it.each(TAKEOVER_KEYS.filter(key => key !== 'phase'))('rejects a proof missing %s', (key) => {
    answer(mutateProof((proof) => { delete proof[key] }))
    expectInvalid(readImportTakeover)
  })

  it.each(['question_ids', 'paper_question_ids', 'formal_question_count', 'paper_question_count',
    'formal_vector_count', 'formal_vectors_match_b'])('rejects a takeover proof carrying %s', (key) => {
    answer(mutateProof((proof) => { proof[key] = (formal() as Value)[key] }))
    expectInvalid(readImportTakeover)
  })

  it('rejects an unknown extra proof key', () => {
    answer(mutateProof((proof) => { proof.extra = true }))
    expectInvalid(readImportTakeover)
  })

  it.each([
    ['takeover', 'takeover'],
    ['formal', 'formal'],
    ['empty', ''],
    ['number', 1],
    ['null', null],
  ])('rejects a %s phase value', (_label, phase) => {
    answer(mutateProof((proof) => { proof.phase = phase }))
    expectInvalid(readImportTakeover)
  })

  it.each([
    ['array', []],
    ['string', 'proof'],
    ['number', 2],
    ['boolean', true],
  ])('rejects a non-object %s proof', (_label, proof) => {
    answer(response(proof))
    expectInvalid(readImportTakeover)
  })

  it.each([
    ['uppercase', 'AAAAAAAA-AAAA-4AAA-8AAA-AAAAAAAAAAAA'],
    ['version 1', '11111111-1111-1111-8111-111111111111'],
    ['version 3', '11111111-1111-3111-8111-111111111111'],
    ['bad variant', '11111111-1111-4111-7111-111111111111'],
    ['short', '11111111-1111-4111-8111-11111111111'],
    ['non-hex', 'zzzzzzzz-1111-4111-8111-111111111111'],
    ['number', 42],
    ['null', null],
  ])('rejects a %s job id', (_label, jobId) => {
    answer(mutateProof((proof) => { proof.job_id = jobId }))
    expectInvalid(readImportTakeover)
  })

  it.each([
    ['not an array', 'pair'],
    ['one element', [CANDIDATE_A]],
    ['three elements', [CANDIDATE_A, CANDIDATE_B, JOB]],
    ['duplicate', [CANDIDATE_A, CANDIDATE_A]],
    ['invalid element', [CANDIDATE_A, 'not-a-uuid']],
    ['null element', [CANDIDATE_A, null]],
  ])('rejects candidate ids that are %s', (_label, ids) => {
    answer(mutateProof((proof) => { proof.candidate_ids = ids }))
    expectInvalid(readImportTakeover)
  })

  it('rejects duplicate task ids', () => {
    answer(mutateProof((proof) => { proof.task_ids = [TASK_A, TASK_A] }))
    expectInvalid(readImportTakeover)
  })

  it('does not force cross-group ids to be mutually exclusive', () => {
    answer(mutateProof((proof) => {
      proof.task_ids = [CANDIDATE_A, CANDIDATE_B]
    }))
    expect(readImportTakeover()).not.toBeNull()
  })

  it.each([
    ['three candidates', { candidate_count: 3 }],
    ['one candidate', { candidate_count: 1 }],
    ['string count', { candidate_count: '2' }],
    ['fractional count', { candidate_count: 2.5 }],
    ['boolean count', { candidate_count: true }],
    ['null count', { candidate_count: null }],
    ['three vectors', { candidate_vector_count: 3 }],
    ['missing vectors', { candidate_vector_count: 0 }],
  ])('rejects %s', (_label, overrides) => {
    answer(mutateProof((proof) => Object.assign(proof, overrides)))
    expectInvalid(readImportTakeover)
  })

  it.each(BASELINE_FLAGS)('rejects %s that is not exactly true', (flag) => {
    for (const value of [false, 1, 'true', null, undefined]) {
      answer(mutateProof((proof) => { proof[flag] = value }))
      expectInvalid(readImportTakeover)
    }
  })
})

describe('formal proof schema', () => {
  it.each(['question_ids', 'paper_question_ids', 'formal_question_count', 'paper_question_count',
    'formal_vector_count', 'formal_vectors_match_b'])('rejects a formal proof missing %s', (key) => {
    const proof = formal()
    delete proof[key]
    answer(response(proof))
    expectInvalid(readImportTakeover)
  })

  it.each(TAKEOVER_KEYS.filter(key => key !== 'phase'))('rejects a formal proof missing %s', (key) => {
    const proof = formal()
    delete proof[key]
    answer(response(proof))
    expectInvalid(readImportTakeover)
  })

  it('rejects an unknown extra formal key', () => {
    const proof = formal()
    proof.extra = true
    answer(response(proof))
    expectInvalid(readImportTakeover)
  })

  it.each([
    ['duplicate question ids', { question_ids: [QUESTION_A, QUESTION_A] }],
    ['duplicate paper question ids', { paper_question_ids: [PAPER_QUESTION_A, PAPER_QUESTION_A] }],
    ['three questions', { question_ids: [QUESTION_A, QUESTION_B, JOB] }],
    ['one paper question', { paper_question_ids: [PAPER_QUESTION_A] }],
    ['formal count three', { formal_question_count: 3 }],
    ['paper question count zero', { paper_question_count: 0 }],
    ['formal vector count three', { formal_vector_count: 3 }],
    ['formal match false', { formal_vectors_match_b: false }],
    ['formal match string', { formal_vectors_match_b: 'true' }],
  ])('rejects %s', (_label, overrides) => {
    const proof = formal()
    Object.assign(proof, overrides)
    answer(response(proof))
    expectInvalid(readImportTakeover)
  })

  it('allows question and paper-question ids to coincide across groups', () => {
    const proof = formal()
    proof.paper_question_ids = [QUESTION_A, QUESTION_B]
    answer(response(proof))
    expect(readImportTakeover()).not.toBeNull()
  })
})

describe('controlled grant precedes any child launch', () => {
  it('refuses without a controlled grant', () => {
    controlled.mockImplementation(() => { throw new Error('CONTROLLED_REFUSAL') })
    expectInvalid(readImportTakeover)
    expect(seam.calls).toHaveLength(0)
  })

  it.each([
    ['another case', { fake_cases: 'import_pipeline' }],
    ['case prefix', { fake_cases: 'import_worker_takeover_x' }],
    ['metadata enabled', { metadata: true }],
    ['auth bypass enabled', { auth_bypass: '1' }],
  ])('refuses %s before launching a child', (_label, overrides) => {
    controlled.mockReturnValue(grant(overrides))
    expectInvalid(readImportTakeover)
    expect(seam.calls).toHaveLength(0)
  })
})

describe('fixed no-argument wire', () => {
  it('launches the fixed builtin program with only the independent token and no target', () => {
    readImportTakeover()
    expect(seam.calls).toHaveLength(1)
    const [{ file, args, options }] = seam.calls
    expect(file).toBe(process.execPath)
    expect(args).toHaveLength(3)
    expect(args[0]).toBe('-e')
    expect(args[2]).toBe(SOCKET)
    const program = args[1]
    expect(program).toContain("action: 'frontend-takeover-read'")
    expect(program).toContain('protocol: 2')
    expect(program).toContain('process.env.E2E_FRONTEND_TOKEN')
    expect(program).toContain('setTimeout(fail, 3000)')
    expect(program).toContain('bytes > 65536')
    // The request is the fixed action only: no job, run, task, candidate, path,
    // timestamp or TTL is ever interpolated into the child program.
    for (const forbidden of [TOKEN, RUN_ID, 'job_id', 'run_id', 'task_id', 'candidate', 'paper',
      'ttl', 'expiry', 'timestamp', 'Date.now']) {
      expect(program).not.toContain(forbidden)
    }
    expect(options.env).toEqual({ NODE_ENV: 'test', E2E_FRONTEND_TOKEN: TOKEN })
    expect(options.timeout).toBe(5_000)
    expect(options.maxBuffer).toBe(65_536)
    expect(options.encoding).toBe('utf8')
  })

  it('passes the token through the environment only', () => {
    vi.stubEnv('E2E_FRONTEND_TOKEN', 'ef'.repeat(32))
    readImportTakeover()
    const [{ args, options }] = seam.calls
    expect(options.env).toEqual({ NODE_ENV: 'test', E2E_FRONTEND_TOKEN: 'ef'.repeat(32) })
    expect(args[1]).not.toContain('ef'.repeat(32))
  })
})

describe('private scratch Unix socket with a real child', () => {
  it('reads a real takeover reply from its own socket, not the canonical lease', async () => {
    const socket = scratchSocket()
    expect(socket).not.toBe(SOCKET)
    await startServer(socket, 'reply', JSON.stringify(response(takeover())))
    realMode(socket)
    const value = readImportTakeover()
    expectValid(value, TAKEOVER_KEYS)
    expect(seam.calls[0].args[2]).toBe(SOCKET)
  }, 20_000)

  it('fails at the 3 s absolute deadline when the peer never replies', async () => {
    const socket = scratchSocket()
    await startServer(socket, 'silent')
    realMode(socket)
    const started = Date.now()
    expectInvalid(readImportTakeover)
    const elapsed = Date.now() - started
    expect(elapsed).toBeGreaterThanOrEqual(2_900)
    expect(elapsed).toBeLessThan(5_000)
    expect(seam.calls[0].options.timeout).toBe(5_000)
  }, 20_000)

  it('rejects a reply above the 65 536-byte budget', async () => {
    const socket = scratchSocket()
    await startServer(socket, 'oversize')
    realMode(socket)
    const started = Date.now()
    expectInvalid(readImportTakeover)
    expect(Date.now() - started).toBeLessThan(5_000)
  }, 20_000)

  it('rejects an empty reply', async () => {
    const socket = scratchSocket()
    await startServer(socket, 'empty')
    realMode(socket)
    expectInvalid(readImportTakeover)
  }, 20_000)

  it('rejects a partial reply that ends early', async () => {
    const socket = scratchSocket()
    await startServer(socket, 'partial')
    realMode(socket)
    expectInvalid(readImportTakeover)
  }, 20_000)

  it('rejects an abruptly closed connection', async () => {
    const socket = scratchSocket()
    await startServer(socket, 'destroy')
    realMode(socket)
    expectInvalid(readImportTakeover)
  }, 20_000)
})
