// Privacy counterexamples for the owned import pipeline spec. They exercise the
// real readJson/postJson seams and the real matcher-facing projections of that
// spec (formal rows, approval capture, duplicate receipt, review-context and
// the skipped job); they never start a service, browser, database, Redis,
// container or owner process.
import type { APIRequestContext, Response as BrowserResponse } from '@playwright/test'
import { describe, expect, it, vi } from 'vitest'

// The spec registers its single owned test at module scope; importing it here
// must not create a second Playwright test run.
vi.mock('@playwright/test', () => {
  const noop = (): void => {}
  const test = Object.assign(noop, {
    use: noop,
    skip: noop,
    setTimeout: noop,
    describe: Object.assign(noop, { configure: noop }),
  })
  return { test, expect: noop }
})

import {
  asItems,
  captureApproval,
  formalRow,
  matchMaterial,
  postJson,
  projectConflict,
  projectDuplicateReceipt,
  projectFormalQuestion,
  projectJob,
  projectReceipt,
  projectRetryAccepted,
  projectReviewContext,
  projectSkippedJob,
  readJson,
  replayBody,
} from '../e2e/import-pipeline.spec'

const SENTINELS = ['cookie=math_session', 'Bearer owned-test-token', '%PDF-1.7 source bytes']
const SECRET = SENTINELS.join(' ')
const FIXED_REQUEST = 'IMPORT_PIPELINE: controlled request could not be read'
const FIXED_BODY = 'IMPORT_PIPELINE: controlled response could not be read'
const FIXED_POST_REQUEST = 'IMPORT_PIPELINE: controlled post could not be read'
const FIXED_POST_BODY = 'IMPORT_PIPELINE: controlled post response could not be read'
const FIXED_CAPTURE = 'IMPORT_PIPELINE: approval payload did not match the review schema'
const FIXED_CAPTURE_READ = 'IMPORT_PIPELINE: approval payload could not be read'
const FIXED_DUPLICATE = 'IMPORT_PIPELINE: duplicate submission was not a skipped duplicate job'
const FIXED_REPLAY = 'IMPORT_PIPELINE: approval replay did not return the formal question'
const FIXED_RETRY = 'IMPORT_PIPELINE: retry of the failed import job was not accepted'

const ORIGIN = 'http://127.0.0.1:3000'
const BUNDLE = '1'.repeat(64)
const CONTENT = '2'.repeat(64)
const CANDIDATE = '11111111-2222-3333-4444-555555555555'
const PAPER = 'aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee'
const JOB = '99999999-8888-7777-6666-555555555555'
const BATCH = '12345678-1234-1234-1234-123456789012'
const QUESTION = '0f0f0f0f-0f0f-0f0f-0f0f-0f0f0f0f0f0f'

function leakingError(): Error {
  return new Error(`network failed: ${SECRET}`)
}

function rejectingRequest(error: Error): APIRequestContext {
  return { get: () => Promise.reject(error) } as unknown as APIRequestContext
}

function rejectingPost(error: Error): APIRequestContext {
  return { post: () => Promise.reject(error) } as unknown as APIRequestContext
}

type PostCall = { url: string; options: Record<string, unknown> }

function postingRequest(response: unknown, calls: PostCall[]): APIRequestContext {
  return {
    post: (url: string, options: Record<string, unknown>) => {
      calls.push({ url, options })
      return Promise.resolve(response)
    },
  } as unknown as APIRequestContext
}

function approveResponse(payload: unknown): BrowserResponse {
  return { request: () => ({ postDataJSON: () => payload }) } as unknown as BrowserResponse
}

function unreadableApproveResponse(error: Error): BrowserResponse {
  return {
    request: () => ({
      postDataJSON: () => {
        throw error
      },
    }),
  } as unknown as BrowserResponse
}

async function rejection(promise: Promise<unknown>): Promise<Error> {
  try {
    await promise
  } catch (error) {
    return error as Error
  }
  throw new Error('expected the call to reject')
}

function syncFailure(run: () => unknown): Error {
  try {
    run()
  } catch (error) {
    return error as Error
  }
  throw new Error('expected the call to throw')
}

function expectNoSentinel(text: string): void {
  for (const sentinel of SENTINELS) expect(text).not.toContain(sentinel)
}

describe('readJson privacy seam', () => {
  it('replaces a network failure with a fixed error that keeps no secret', async () => {
    const original = leakingError()
    const error = await rejection(readJson(rejectingRequest(original), '/api/v1/imports/x'))

    expect(error).toBeInstanceOf(Error)
    expect(error.message).toBe(FIXED_REQUEST)
    expectNoSentinel(error.message)
    expectNoSentinel(String(error.stack))
    expect(error.cause).toBeUndefined()
    expect(error).not.toBe(original)
  })

  it('replaces an unreadable response body with a fixed error that keeps no secret', async () => {
    const response = {
      status: () => 200,
      json: () => Promise.reject(leakingError()),
    }
    const request = { get: () => Promise.resolve(response) } as unknown as APIRequestContext
    const error = await rejection(readJson(request, '/api/v1/imports/x'))

    expect(error.message).toBe(FIXED_BODY)
    expectNoSentinel(error.message)
    expectNoSentinel(String(error.stack))
    expect(error.cause).toBeUndefined()
  })

  it('keeps the real status and body of a readable response unchanged', async () => {
    const body = { items: [{ id: 'unit-only' }] }
    const response = { status: () => 200, json: () => Promise.resolve(body) }
    const request = { get: () => Promise.resolve(response) } as unknown as APIRequestContext

    await expect(readJson(request, '/api/v1/papers/x/questions')).resolves.toEqual({ status: 200, body })
  })
})

describe('matcher-facing item projections', () => {
  const hostile = {
    id: 'cookie=math_session',
    source_order: 1,
    stem_text: SECRET,
    quality_status: SECRET,
    question_id: 'Bearer owned-test-token',
    candidate_id: SECRET,
    candidate_status: 'approved',
  }

  it('projects a hostile formal row to a count, a boolean and no id', () => {
    const row = formalRow(hostile)

    expect(row.order).toBe(1)
    expect(row.questionId).toBe('')
    expect(row.candidateId).toBe('')
    expect(row.approved).toBe(true)
    expectNoSentinel(JSON.stringify(row))
  })

  it('keeps only validated UUIDs of a well-formed formal row', () => {
    const id = '11111111-2222-3333-4444-555555555555'
    const row = formalRow({
      source_order: 2, question_id: id, candidate_id: id,
      candidate_status: 'approved', stem_text: SECRET, quality_status: SECRET,
    })

    expect(row).toEqual({ order: 2, questionId: id, candidateId: id, approved: true })
    expectNoSentinel(JSON.stringify(row))
  })

  it('turns raw items into plain counts instead of arrays of source text', () => {
    const one = asItems({ items: [hostile] }).length
    const three = asItems({ items: [hostile, hostile, hostile] }).length

    expect(typeof one).toBe('number')
    expect(typeof three).toBe('number')
    expect(one).toBe(1)
    expect(three).toBe(3)
    expectNoSentinel(String(one))
    expectNoSentinel(String(three))
  })
})

describe('postJson privacy seam', () => {
  it('replaces a transport failure with a fixed error that keeps no secret', async () => {
    const original = leakingError()
    const error = await rejection(
      postJson(rejectingPost(original), `/api/v1/question-candidates/${CANDIDATE}/approve`, { version: 3 }))

    expect(error.message).toBe(FIXED_POST_REQUEST)
    expectNoSentinel(error.message)
    expectNoSentinel(String(error.stack))
    expect(error.cause).toBeUndefined()
    expect(error).not.toBe(original)
  })

  it('replaces an unreadable post body with a fixed error that keeps no secret', async () => {
    const response = { status: () => 409, json: () => Promise.reject(leakingError()) }
    const error = await rejection(
      postJson(postingRequest(response, []), '/api/v1/question-candidates/x/approve', { version: 3 }))

    expect(error.message).toBe(FIXED_POST_BODY)
    expectNoSentinel(error.message)
    expectNoSentinel(String(error.stack))
    expect(error.cause).toBeUndefined()
  })

  it('keeps the real status and body of a readable post unchanged', async () => {
    const body = { error: { code: 'VERSION_CONFLICT' } }
    const response = { status: () => 409, json: () => Promise.resolve(body) }
    const calls: PostCall[] = []
    const request = postingRequest(response, calls)

    await expect(postJson(request, '/api/v1/question-candidates/x/approve', { version: 3 }))
      .resolves.toEqual({ status: 409, body })
  })

  it('sends only the real origin, the two CSRF headers and the payload', async () => {
    const response = { status: () => 200, json: () => Promise.resolve({ id: QUESTION }) }
    const calls: PostCall[] = []
    await postJson(postingRequest(response, calls), '/api/v1/question-candidates/x/approve', { version: 4 })

    expect(calls.length).toBe(1)
    expect(calls[0].url).toBe(`${ORIGIN}/api/v1/question-candidates/x/approve`)
    expect(calls[0].options.data).toEqual({ version: 4 })
    expect(calls[0].options.headers).toEqual({ Origin: ORIGIN, 'X-CSRF-Request': '1' })
    expectNoSentinel(JSON.stringify(calls[0].options.headers))
  })
})

describe('approval capture', () => {
  it('keeps only the four schema fields of the real approve payload', () => {
    const capture = captureApproval(approveResponse({
      version: 3,
      question_version: 2,
      bundle_hash: BUNDLE,
      content_hash: CONTENT,
      actor_user_id: SECRET,
      stem_text: SECRET,
      cookie: SENTINELS[0],
    }), CANDIDATE)

    expect(capture).toEqual({
      candidateId: CANDIDATE, version: 3, questionVersion: 2, bundleHash: BUNDLE, contentHash: CONTENT,
    })
    expectNoSentinel(JSON.stringify(capture))
  })

  it('treats an omitted question_version as absent when rebuilding the payload', () => {
    const capture = captureApproval(approveResponse({
      version: 3, bundle_hash: BUNDLE, content_hash: CONTENT,
    }), CANDIDATE)

    expect(capture.questionVersion).toBeNull()
    expect(replayBody(capture, 4)).toEqual({ version: 4, bundle_hash: BUNDLE, content_hash: CONTENT })
    expectNoSentinel(JSON.stringify(replayBody(capture, 4)))
  })

  it('rebuilds the payload with the given version and keeps a recorded question_version', () => {
    const capture = { candidateId: CANDIDATE, version: 3, questionVersion: 2, bundleHash: BUNDLE, contentHash: CONTENT }

    expect(replayBody(capture, 5)).toEqual({
      version: 5, question_version: 2, bundle_hash: BUNDLE, content_hash: CONTENT,
    })
  })

  it('rejects a payload that does not match the review schema with a fixed error', () => {
    const payloads: unknown[] = [
      null,
      SENTINELS[0],
      { version: 0, bundle_hash: BUNDLE, content_hash: CONTENT },
      { version: '3', bundle_hash: BUNDLE, content_hash: CONTENT },
      { version: 3, bundle_hash: SENTINELS[1], content_hash: CONTENT },
      { version: 3, bundle_hash: BUNDLE, content_hash: SENTINELS[2] },
      { version: 3, question_version: 0, bundle_hash: BUNDLE, content_hash: CONTENT },
    ]
    for (const payload of payloads) {
      const error = syncFailure(() => captureApproval(approveResponse(payload), CANDIDATE))
      expect(error.message).toBe(FIXED_CAPTURE)
      expectNoSentinel(error.message)
      expectNoSentinel(String(error.stack))
      expect(error.cause).toBeUndefined()
    }
  })

  it('rejects an unreadable approve request with a fixed error that keeps no secret', () => {
    const error = syncFailure(() => captureApproval(unreadableApproveResponse(leakingError()), CANDIDATE))

    expect(error.message).toBe(FIXED_CAPTURE_READ)
    expectNoSentinel(error.message)
    expectNoSentinel(String(error.stack))
    expect(error.cause).toBeUndefined()
  })
})

describe('duplicate receipt and skipped job projections', () => {
  const receipt = {
    duplicate: true,
    batch_id: BATCH,
    paper_id: PAPER,
    job_id: JOB,
    paper_title: SECRET,
    job_status: 'skipped_duplicate',
    polling_url: `/api/v1/imports/${JOB}`,
    trace_id: SECRET,
  }

  it('keeps only validated ids of a real skipped-duplicate receipt', () => {
    expect(projectDuplicateReceipt(receipt, 200)).toEqual({ jobId: JOB, paperId: PAPER, batchId: BATCH })
    expectNoSentinel(JSON.stringify(projectDuplicateReceipt(receipt, 200)))
  })

  it('rejects a receipt that still looks like a new job', () => {
    const hostile = [
      { ...receipt, duplicate: false },
      { ...receipt, job_status: 'queued' },
      { ...receipt, polling_url: `/api/v1/imports/${PAPER}` },
      { ...receipt, job_id: SENTINELS[0] },
      { ...receipt, paper_id: SENTINELS[1] },
      { ...receipt, batch_id: SENTINELS[2] },
    ]
    for (const payload of hostile) {
      const error = syncFailure(() => projectDuplicateReceipt(payload, 200))
      expect(error.message).toBe(FIXED_DUPLICATE)
      expectNoSentinel(error.message)
      expectNoSentinel(String(error.stack))
    }
    expect(() => projectDuplicateReceipt(receipt, 202)).toThrow(FIXED_DUPLICATE)
  })

  it('still accepts only a 202 duplicate=false receipt for a new job', () => {
    const fresh = { ...receipt, duplicate: false, job_status: 'queued', polling_url: `/api/v1/imports/${JOB}` }

    expect(projectReceipt(fresh, 202)).toEqual({ jobId: JOB, paperId: PAPER, batchId: BATCH, paperTitle: SECRET })
    expect(() => projectReceipt(fresh, 200)).toThrow('IMPORT_PIPELINE: import submission was not accepted as a new job')
    expect(() => projectReceipt({ ...fresh, duplicate: true }, 202))
      .toThrow('IMPORT_PIPELINE: import submission was not accepted as a new job')
    expect(() => projectReceipt({ ...fresh, batch_id: undefined }, 202))
      .toThrow('IMPORT_PIPELINE: import submission was not accepted as a new job')
  })

  it('projects a skipped job to a terminal state with no stage', () => {
    expect(projectSkippedJob({
      id: JOB, batch_id: BATCH, paper_id: PAPER, status: 'skipped_duplicate',
      stage: null, stage_states: {}, paper_title: SECRET, error_code: null,
    })).toEqual({
      id: JOB, batchId: BATCH, paperId: PAPER, statusSkipped: true, stageNull: true,
      stageStatesObject: true, stageStateCount: 0,
    })
  })

  it('does not read a running job as a skipped duplicate', () => {
    const job = projectSkippedJob({
      id: JOB, batch_id: BATCH, paper_id: PAPER, status: 'running',
      stage: 'mineru', stage_states: { mineru: { status: 'running' } }, paper_title: SECRET,
    })

    expect(job.statusSkipped).toBe(false)
    expect(job.stageNull).toBe(false)
    expect(job.stageStatesObject).toBe(true)
    expect(job.stageStateCount).toBe(1)
    expectNoSentinel(JSON.stringify(job))
  })

  it('drops unvalidated ids of a hostile job payload', () => {
    const job = projectSkippedJob({
      id: SENTINELS[0], batch_id: SENTINELS[1], paper_id: SENTINELS[2],
      status: 'skipped_duplicate', stage: null, stage_states: {},
    })

    expect(job).toEqual({
      id: '', batchId: '', paperId: '', statusSkipped: true, stageNull: true,
      stageStatesObject: true, stageStateCount: 0,
    })
    expectNoSentinel(JSON.stringify(job))
  })

  it('does not read a missing, null or array stage_states as zero keys', () => {
    // The former expression `Object.keys(asObject(stage_states) ?? {}).length`
    // reported 0 for every one of these, so a job with correct ids but no real
    // stage_states object still passed the "0 keys" acceptance.
    const legacyCount = (value: unknown): number => Object.keys(
      typeof value === 'object' && value !== null && !Array.isArray(value) ? value as object : {},
    ).length
    const payloads = [
      { id: JOB, batch_id: BATCH, paper_id: PAPER, status: 'skipped_duplicate', stage: null },
      { id: JOB, batch_id: BATCH, paper_id: PAPER, status: 'skipped_duplicate', stage: null, stage_states: null },
      { id: JOB, batch_id: BATCH, paper_id: PAPER, status: 'skipped_duplicate', stage: null, stage_states: [] },
    ]

    for (const payload of payloads) {
      expect(legacyCount(payload.stage_states)).toBe(0)
      const job = projectSkippedJob(payload)
      expect(job.stageStatesObject).toBe(false)
      expect(job.stageStateCount).toBeNull()
      // The strict acceptance the spec now uses must reject each of them.
      expect(() => expect(job).toEqual({
        id: JOB, batchId: BATCH, paperId: PAPER, statusSkipped: true, stageNull: true,
        stageStatesObject: true, stageStateCount: 0,
      })).toThrow()
    }
  })
})

describe('review-context and replay projections', () => {
  it('projects a fresh version, the captured hashes and the linked formal question', () => {
    const context = projectReviewContext({
      candidate: {
        id: CANDIDATE, status: 'approved', version: 4,
        bundle_hash: BUNDLE, content_hash: CONTENT, stem_text: SECRET,
      },
      formal_question: { id: QUESTION, stem_text: SECRET },
      source: { markdown_span: SECRET },
      paper: { paper_title: SECRET },
    })

    expect(context).toEqual({
      candidateId: CANDIDATE, approved: true, version: 4,
      bundleHash: BUNDLE, contentHash: CONTENT, formalQuestionId: QUESTION,
    })
    expectNoSentinel(JSON.stringify(context))
  })

  it('drops hostile review-context fields and unvalidated ids', () => {
    const context = projectReviewContext({
      candidate: {
        id: SENTINELS[0], status: 'review_required', version: '4',
        bundle_hash: SENTINELS[1], content_hash: SENTINELS[2],
      },
      formal_question: { id: SENTINELS[0] },
      source: { block_ids: [SECRET] },
    })

    expect(context).toEqual({
      candidateId: '', approved: false, version: 0, bundleHash: '', contentHash: '', formalQuestionId: '',
    })
    expectNoSentinel(JSON.stringify(context))
    expect(projectReviewContext({ candidate: { id: CANDIDATE, status: 'approved', version: 4 } }).formalQuestionId).toBe('')
  })

  it('recognizes only a 409 VERSION_CONFLICT conflict projection', () => {
    expect(projectConflict({ error: { code: 'VERSION_CONFLICT', message: SECRET } }, 409))
      .toEqual({ status: 409, versionConflict: true })
    expect(projectConflict({ error: { code: 'VERSION_CONFLICT' } }, 200).versionConflict).toBe(false)
    expect(projectConflict({ error: { code: 'INTERNAL_ERROR' } }, 409).versionConflict).toBe(false)
    expect(projectConflict(SENTINELS[0], 409).versionConflict).toBe(false)
    expectNoSentinel(JSON.stringify(projectConflict({ error: { code: 'VERSION_CONFLICT', message: SECRET } }, 409)))
  })

  it('accepts only a 200 replay answer naming the published formal question', () => {
    expect(projectFormalQuestion({ id: QUESTION, stem_text: SECRET }, 200)).toBe(QUESTION)
    expect(() => projectFormalQuestion({ id: QUESTION }, 409)).toThrow(FIXED_REPLAY)
    expect(() => projectFormalQuestion({ id: SENTINELS[0] }, 200)).toThrow(FIXED_REPLAY)
    expect(() => projectFormalQuestion({ formal_question: { id: QUESTION } }, 200)).toThrow(FIXED_REPLAY)
  })
})

describe('material comparison projection', () => {
  // Two distinct, valid 64-hex values: what a real bundle/content hash looks like.
  const capturedBundle = 'a'.repeat(64)
  const freshBundle = 'b'.repeat(64)
  const capturedContent = 'c'.repeat(64)
  const freshContent = 'd'.repeat(64)

  it('keeps both real hashes out of a failing comparison', () => {
    // Vitest truncates printed strings, so the legacy equality style leaks the
    // identifying 32-hex prefix of each real 64-hex value. That is still the
    // captured payload; the fixed projection must leak no hex at all.
    const legacy = syncFailure(() => expect(freshBundle).toBe(capturedBundle))
    expect(legacy.message).toContain(capturedBundle.slice(0, 32))
    expect(legacy.message).toContain(freshBundle.slice(0, 32))

    const fixed = syncFailure(() => expect(matchMaterial(
      { bundleHash: capturedBundle, contentHash: capturedContent },
      { bundleHash: freshBundle, contentHash: freshContent },
    )).toEqual({ bundleHashMatches: true, contentHashMatches: true }))

    for (const hash of [capturedBundle, freshBundle, capturedContent, freshContent]) {
      expect(fixed.message).not.toContain(hash.slice(0, 32))
    }
    expect(fixed.message).not.toMatch(/[0-9a-f]{16}/)
    expect(fixed.message).toContain('bundleHashMatches')
  })

  it('reports a match as booleans only', () => {
    expect(matchMaterial(
      { bundleHash: capturedBundle, contentHash: capturedContent },
      { bundleHash: capturedBundle, contentHash: capturedContent },
    )).toEqual({ bundleHashMatches: true, contentHashMatches: true })

    expect(matchMaterial(
      { bundleHash: capturedBundle, contentHash: capturedContent },
      { bundleHash: '', contentHash: '' },
    )).toEqual({ bundleHashMatches: false, contentHashMatches: false })
  })
})

describe('embedding failure and retry projections', () => {
  const failedJob = {
    id: JOB,
    status: 'failed',
    stage: 'embedding',
    error_code: 'EMBEDDING_REQUEST_FAILED',
    retry_count: 0,
    error_detail: { message: SECRET, retryable: true },
    pipeline_version: 'mineru-region-v1',
    review_mode: 'automatic',
    stage_states: {
      extracting_questions: {
        status: 'succeeded',
        attempt_token: QUESTION,
        question_count: 2,
        model_calls: 5,
        questions: { q0001: { stem_text: SECRET } },
      },
      embedding: {
        status: 'failed',
        error: { code: 'EMBEDDING_REQUEST_FAILED', message: SECRET, retryable: true },
      },
    },
  }

  it('projects a failed embedding job to fixed scalars only', () => {
    const job = projectJob(failedJob)

    expect(job).not.toBeNull()
    expect(job?.status).toBe('failed')
    expect(job?.stage).toBe('embedding')
    expect(job?.errorCode).toBe('EMBEDDING_REQUEST_FAILED')
    expect(job?.retryCount).toBe(0)
    expect(job?.embeddingFailed).toBe(true)
    expect(job?.embeddingRetryable).toBe(true)
    expect(job?.errorCleared).toBe(false)
    expect(job?.extraction).toEqual({
      status: 'succeeded', attemptToken: QUESTION, questionCount: 2, modelCalls: 5,
    })
    expectNoSentinel(JSON.stringify(job))
  })

  it('never keeps an unverified stage identity or a hostile count', () => {
    const job = projectJob({
      id: SENTINELS[0],
      status: SECRET,
      stage: SECRET,
      error_code: SECRET,
      retry_count: SECRET,
      stage_states: {
        extracting_questions: {
          status: SECRET, attempt_token: SECRET, question_count: SECRET, model_calls: SECRET,
        },
      },
    })

    expect(job?.jobId).toBe('')
    expect(job?.retryCount).toBe(-1)
    expect(job?.extraction.attemptToken).toBe('')
    expect(job?.extraction.questionCount).toBe(-1)
    expect(job?.extraction.modelCalls).toBe(-1)
    expect(job?.embeddingFailed).toBe(false)
    expect(job?.embeddingRetryable).toBe(false)
    expectNoSentinel(JSON.stringify(job))
  })

  it('reads a cleared failure only from an absent job error and stage error', () => {
    const cleared = projectJob({
      ...failedJob,
      status: 'running',
      error_code: null,
      retry_count: 1,
      stage_states: {
        ...failedJob.stage_states,
        embedding: { status: 'succeeded', error: null },
      },
    })

    expect(cleared?.errorCleared).toBe(true)
    expect(cleared?.retryCount).toBe(1)
    expect(cleared?.embeddingSucceeded).toBe(true)
    expect(cleared?.embeddingFailed).toBe(false)
    expect(cleared?.extraction).toEqual({
      status: 'succeeded', attemptToken: QUESTION, questionCount: 2, modelCalls: 5,
    })
    expectNoSentinel(JSON.stringify(cleared))
  })

  it('accepts only a 202 retry answer for the same job with exactly one retry', () => {
    expect(projectRetryAccepted({ id: JOB, retry_count: 1 }, 202)).toEqual({ jobId: JOB, retryCount: 1 })

    const rejected: [unknown, number][] = [
      [{ id: JOB, retry_count: 1 }, 200],
      [{ id: JOB, retry_count: 0 }, 202],
      [{ id: JOB, retry_count: 2 }, 202],
      [{ id: SENTINELS[0], retry_count: 1 }, 202],
      [{ retry_count: 1 }, 202],
      [null, 202],
    ]
    for (const [body, status] of rejected) {
      const error = syncFailure(() => projectRetryAccepted(body, status))
      expect(error.message).toBe(FIXED_RETRY)
      expectNoSentinel(error.message)
      expectNoSentinel(String(error.stack))
      expect(error.cause).toBeUndefined()
    }
  })

  it('keeps the raw retry payload out of the accepted projection', () => {
    const accepted = projectRetryAccepted({
      ...failedJob,
      retry_count: 1,
      error_code: null,
      error_detail: { message: SECRET, retryable: true },
    }, 202)

    expect(accepted).toEqual({ jobId: JOB, retryCount: 1 })
    expectNoSentinel(JSON.stringify(accepted))
  })
})
