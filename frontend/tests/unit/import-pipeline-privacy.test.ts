// Privacy counterexamples for the owned import pipeline spec. They exercise the
// real readJson seam and the real matcher-facing projections of that spec; they
// never start a service, browser, database, Redis, container or owner process.
import type { APIRequestContext } from '@playwright/test'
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

import { asItems, formalRow, readJson } from '../e2e/import-pipeline.spec'

const SENTINELS = ['cookie=math_session', 'Bearer owned-test-token', '%PDF-1.7 source bytes']
const SECRET = SENTINELS.join(' ')
const FIXED_REQUEST = 'IMPORT_PIPELINE: controlled request could not be read'
const FIXED_BODY = 'IMPORT_PIPELINE: controlled response could not be read'

function leakingError(): Error {
  return new Error(`network failed: ${SECRET}`)
}

function rejectingRequest(error: Error): APIRequestContext {
  return { get: () => Promise.reject(error) } as unknown as APIRequestContext
}

async function rejection(promise: Promise<unknown>): Promise<Error> {
  try {
    await promise
  } catch (error) {
    return error as Error
  }
  throw new Error('expected the call to reject')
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
