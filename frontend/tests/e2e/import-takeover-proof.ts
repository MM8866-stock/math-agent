// Read-only takeover evidence for the single owned import_worker_takeover case.
//
// The proof is the worker's statement about what happened to the owned run, not
// an independent PostgreSQL or Celery authority: PostgreSQL remains the review
// gate and the formal paper questions are still checked over the real API. This
// helper never sends a job id, UUID, path, timestamp or TTL — the wire request
// is the fixed action only, and the response must be the exact six-key reply.
import { spawnSync } from 'node:child_process'
import fs from 'node:fs'
import path from 'node:path'

import { requireControlledE2E } from './control'

const ACTION = 'frontend-takeover-read'
const CASE = 'import_worker_takeover'
const ERROR = 'E2E_CONTROL: invalid takeover evidence'
const UUID4 = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/

const RESPONSE_KEYS = ['protocol', 'run_id', 'active', 'authorized_action', 'case', 'proof'].sort()
const TAKEOVER_KEYS = [
  'phase',
  'job_id',
  'candidate_ids',
  'task_ids',
  'candidate_count',
  'candidate_vector_count',
  'lease_expired',
  'broker_dispatched',
  'attempt_replaced',
  'b_vectors_committed',
  'a_run_returned',
  'candidate_vectors_unchanged',
].sort()
const FORMAL_KEYS = [
  ...TAKEOVER_KEYS,
  'question_ids',
  'paper_question_ids',
  'formal_question_count',
  'paper_question_count',
  'formal_vector_count',
  'formal_vectors_match_b',
].sort()

export type ImportTakeoverBaseline = {
  readonly job_id: string
  readonly candidate_ids: readonly [string, string]
  readonly task_ids: readonly [string, string]
  readonly candidate_count: 2
  readonly candidate_vector_count: 2
  readonly lease_expired: true
  readonly broker_dispatched: true
  readonly attempt_replaced: true
  readonly b_vectors_committed: true
  readonly a_run_returned: true
  readonly candidate_vectors_unchanged: true
}

export type ImportTakeoverProof =
  | ({ readonly phase: 'takeover_complete' } & ImportTakeoverBaseline)
  | ({ readonly phase: 'formal_complete' } & ImportTakeoverBaseline & {
    readonly question_ids: readonly [string, string]
    readonly paper_question_ids: readonly [string, string]
    readonly formal_question_count: 2
    readonly paper_question_count: 2
    readonly formal_vector_count: 2
    readonly formal_vectors_match_b: true
  })

function invalid(): never {
  throw new Error(ERROR)
}

function record(value: unknown): Record<string, unknown> {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) return invalid()
  return value as Record<string, unknown>
}

function keySet(value: Record<string, unknown>, keys: readonly string[]): void {
  if (Object.keys(value).sort().join(',') !== keys.join(',')) return invalid()
}

function uuid4(value: unknown): string {
  if (typeof value !== 'string' || !UUID4.test(value)) return invalid()
  return value
}

function pair(value: unknown): readonly [string, string] {
  if (!Array.isArray(value) || value.length !== 2) return invalid()
  const first = uuid4(value[0])
  const second = uuid4(value[1])
  if (first === second) return invalid()
  return Object.freeze([first, second] as const)
}

function exactCount(value: unknown): 2 {
  if (typeof value !== 'number' || value !== 2) return invalid()
  return 2
}

function exactFlag(value: unknown): true {
  if (value !== true) return invalid()
  return true
}

function baseline(raw: Record<string, unknown>): ImportTakeoverBaseline {
  return {
    job_id: uuid4(raw.job_id),
    candidate_ids: pair(raw.candidate_ids),
    task_ids: pair(raw.task_ids),
    candidate_count: exactCount(raw.candidate_count),
    candidate_vector_count: exactCount(raw.candidate_vector_count),
    lease_expired: exactFlag(raw.lease_expired),
    broker_dispatched: exactFlag(raw.broker_dispatched),
    attempt_replaced: exactFlag(raw.attempt_replaced),
    b_vectors_committed: exactFlag(raw.b_vectors_committed),
    a_run_returned: exactFlag(raw.a_run_returned),
    candidate_vectors_unchanged: exactFlag(raw.candidate_vectors_unchanged),
  }
}

function proof(value: unknown): ImportTakeoverProof {
  const raw = record(value)
  if (raw.phase !== 'takeover_complete' && raw.phase !== 'formal_complete') return invalid()
  keySet(raw, raw.phase === 'formal_complete' ? FORMAL_KEYS : TAKEOVER_KEYS)
  if (raw.phase === 'takeover_complete') {
    const snapshot: ImportTakeoverProof = { phase: 'takeover_complete', ...baseline(raw) }
    return Object.freeze(snapshot)
  }
  const snapshot: ImportTakeoverProof = {
    phase: 'formal_complete',
    ...baseline(raw),
    question_ids: pair(raw.question_ids),
    paper_question_ids: pair(raw.paper_question_ids),
    formal_question_count: exactCount(raw.formal_question_count),
    paper_question_count: exactCount(raw.paper_question_count),
    formal_vector_count: exactCount(raw.formal_vector_count),
    formal_vectors_match_b: exactFlag(raw.formal_vectors_match_b),
  }
  return Object.freeze(snapshot)
}

export function readImportTakeover(): ImportTakeoverProof | null {
  try {
    const grant = requireControlledE2E()
    if (grant.fake_cases !== CASE || grant.metadata !== false || grant.auth_bypass !== '0') return invalid()
    const token = process.env.E2E_FRONTEND_TOKEN ?? ''
    const socket = path.join(fs.realpathSync('/tmp'), 'math-agent-e2e-resource.lock', 'control.sock')
    const program = `
const net = require('node:net');
const socket = net.createConnection(process.argv[1]);
let bytes = 0;
let completed = false;
const chunks = [];
function fail() {
  clearTimeout(deadline);
  socket.destroy();
  process.exitCode = 2;
}
const deadline = setTimeout(fail, 3000);
socket.on('connect', () => {
  socket.write(JSON.stringify({ protocol: 2, token: process.env.E2E_FRONTEND_TOKEN, action: '${ACTION}' }) + '\\n');
});
socket.on('data', (data) => {
  bytes += data.length;
  if (bytes > 65536) return fail();
  chunks.push(data);
});
socket.on('end', () => {
  if (process.exitCode === 2 || bytes === 0) return fail();
  completed = true;
  clearTimeout(deadline);
  process.stdout.write(Buffer.concat(chunks, bytes));
});
socket.on('error', fail);
socket.on('close', () => {
  if (!completed) fail();
});
`
    const result = spawnSync(process.execPath, ['-e', program, socket], {
      env: { NODE_ENV: 'test', E2E_FRONTEND_TOKEN: token },
      encoding: 'utf8',
      timeout: 5_000,
      maxBuffer: 65536,
    })
    if (result.status !== 0 || result.error || typeof result.stdout !== 'string') return invalid()
    if (Buffer.byteLength(result.stdout, 'utf8') > 65536) return invalid()
    const response = record(JSON.parse(result.stdout))
    keySet(response, RESPONSE_KEYS)
    if (response.protocol !== 2 || response.active !== true) return invalid()
    if (response.authorized_action !== ACTION || response.case !== CASE) return invalid()
    if (typeof response.run_id !== 'string' || response.run_id !== grant.run_id) return invalid()
    if (response.proof === null) return null
    return proof(response.proof)
  } catch {
    return invalid()
  }
}
