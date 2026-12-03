// Shared owned import-pipeline helpers. Importing this module registers no tests.
import {
  expect,
  type APIRequestContext,
  type APIResponse,
  type Page,
  type Response as BrowserResponse,
} from '@playwright/test'

import {
  IMPORT_DETAIL_REVIEW_LINK_NAME,
  IMPORT_LIST_REGION_NAME,
  importDetailSectionSelector,
  importDetailToggleSelector,
  type ImportDetailProbe,
} from '../unit/import-detail-expansion'
import type { BrowserAccount } from './browser-auth-fixture'

export const ORIGIN = 'http://127.0.0.1:3000'
export const FAILURE = 'IMPORT_PIPELINE: '
export const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/
const PIPELINE_VERSION = 'mineru-region-v1'
const JOB_DEADLINE_MS = 150_000
const APPROVAL_DEADLINE_MS = 60_000
const POLL_INTERVAL_MS = 500

type Json = Record<string, unknown>

function asObject(value: unknown): Json | null {
  return typeof value === 'object' && value !== null && !Array.isArray(value) ? value as Json : null
}

export function asText(value: unknown): string | null {
  return typeof value === 'string' ? value : null
}

export function asCount(value: unknown): number | null {
  return typeof value === 'number' && Number.isInteger(value) && value >= 0 ? value : null
}

function asPositiveInt(value: unknown): number | null {
  return typeof value === 'number' && Number.isInteger(value) && value >= 1 ? value : null
}

const HASH = /^[0-9a-f]{64}$/

function asHash(value: unknown): string | null {
  return typeof value === 'string' && HASH.test(value) ? value : null
}

const TOKEN = /^[A-Za-z][A-Za-z0-9_-]{0,63}$/

/**
 * A fixed-alphabet protocol token (status, stage, error code, mode). Anything
 * else collapses to the empty string so no server text reaches an assertion.
 */
function asToken(value: unknown): string {
  const text = asText(value)
  return text !== null && TOKEN.test(text) ? text : ''
}

export function asItems(value: unknown): Json[] {
  const items = asObject(value)?.items
  return Array.isArray(items)
    ? items.flatMap((item) => {
        const entry = asObject(item)
        return entry ? [entry] : []
      })
    : []
}

type FormalRow = { order: number | null; questionId: string; candidateId: string; approved: boolean }

/**
 * Matcher-facing projection of a formal PaperQuestion row: a count, a boolean
 * and validated UUIDs only. Unverified API strings (stem text, quality status,
 * malformed ids) never reach an assertion message.
 */
export function formalRow(item: Json): FormalRow {
  const questionId = asText(item.question_id) ?? ''
  const candidateId = asText(item.candidate_id) ?? ''
  return {
    order: asCount(item.source_order),
    questionId: UUID.test(questionId) ? questionId : '',
    candidateId: UUID.test(candidateId) ? candidateId : '',
    approved: asText(item.candidate_status) === 'approved',
  }
}

type JsonReply = { status: number; body: unknown }

/**
 * Fixed-error boundary for every real GET: a transport failure keeps no cause,
 * stack or message of its own (Playwright call logs carry cookies and request
 * headers), and an unreadable body is a fixed failure instead of a silent null.
 */
export async function readJson(request: APIRequestContext, path: string): Promise<JsonReply> {
  let response: APIResponse
  try {
    response = await request.get(`${ORIGIN}${path}`)
  } catch {
    throw new Error(`${FAILURE}controlled request could not be read`)
  }
  let body: unknown
  try {
    body = await response.json()
  } catch {
    throw new Error(`${FAILURE}controlled response could not be read`)
  }
  return { status: response.status(), body }
}

/**
 * Fixed-error boundary for the controlled review POST, peer of readJson: only
 * the real origin and the two CSRF headers are set, cookies come from the
 * browser context, and neither a transport failure nor an unreadable body
 * keeps the payload, headers or source of the failed call.
 */
export async function postJson(
  request: APIRequestContext, path: string, payload: unknown,
): Promise<JsonReply> {
  let response: APIResponse
  try {
    response = await request.post(`${ORIGIN}${path}`, {
      data: payload,
      headers: { Origin: ORIGIN, 'X-CSRF-Request': '1' },
    })
  } catch {
    throw new Error(`${FAILURE}controlled post could not be read`)
  }
  let body: unknown
  try {
    body = await response.json()
  } catch {
    throw new Error(`${FAILURE}controlled post response could not be read`)
  }
  return { status: response.status(), body }
}

type StageIdentity = {
  status: string
  attemptToken: string
  questionCount: number
  modelCalls: number
}

/**
 * Identity of an already finished stage reduced to validated scalars: the
 * status text, a validated UUID attempt token and two counts. Stage messages,
 * payloads and hashes never reach an assertion.
 */
function stageIdentity(states: Json, key: string): StageIdentity {
  const state = asObject(states[key]) ?? {}
  const token = asText(state.attempt_token) ?? ''
  return {
    status: asToken(state.status),
    attemptToken: UUID.test(token) ? token : '',
    questionCount: asCount(state.question_count) ?? -1,
    modelCalls: asCount(state.model_calls) ?? -1,
  }
}

type JobProjection = {
  jobId: string
  status: string
  stage: string
  errorCode: string
  retryCount: number
  pipelineVersion: string
  reviewMode: string
  routingSucceeded: boolean
  reviewPending: boolean
  pendingCount: number
  extractionSucceeded: boolean
  extraction: StageIdentity
  embeddingSucceeded: boolean
  embeddingFailed: boolean
  embeddingRetryable: boolean
  errorCleared: boolean
}

/**
 * Reduce a job response to fixed booleans/counts; raw payload never escapes.
 * `errorCleared` is the failure-cleanup contract: no error code left on the job
 * and no error object left on the embedding stage.
 */
export function projectJob(value: unknown): JobProjection | null {
  const job = asObject(value)
  if (!job) return null
  const jobId = asText(job.id) ?? ''
  const states = asObject(job.stage_states) ?? {}
  const routing = asObject(states.routing)
  const review = asObject(states.question_review)
  const extraction = asObject(states.extracting_questions)
  const embedding = asObject(states.embedding)
  const embeddingError = asObject(embedding?.error)
  return {
    jobId: UUID.test(jobId) ? jobId : '',
    status: asToken(job.status),
    stage: asToken(job.stage),
    errorCode: asToken(job.error_code),
    retryCount: asCount(job.retry_count) ?? -1,
    pipelineVersion: asToken(job.pipeline_version),
    reviewMode: asToken(job.review_mode),
    routingSucceeded: routing?.status === 'succeeded',
    reviewPending: review?.status === 'pending',
    pendingCount: asCount(review?.pending_count) ?? 0,
    extractionSucceeded: extraction?.status === 'succeeded',
    extraction: stageIdentity(states, 'extracting_questions'),
    embeddingSucceeded: embedding?.status === 'succeeded',
    embeddingFailed: embedding?.status === 'failed',
    embeddingRetryable: embeddingError?.retryable === true,
    errorCleared: !asText(job.error_code) && embeddingError === null,
  }
}

type RetryAcceptance = { jobId: string; retryCount: number }

/**
 * The real retry POST answers 202 for the same failed job and moves the retry
 * counter to exactly one. The transient queued state is deliberately not
 * asserted: the worker may already have resumed the job when the reply is
 * serialised.
 */
export function projectRetryAccepted(value: unknown, status: number): RetryAcceptance {
  const job = projectJob(value)
  if (status !== 202 || !job || !job.jobId || job.retryCount !== 1) {
    throw new Error(`${FAILURE}retry of the failed import job was not accepted`)
  }
  return { jobId: job.jobId, retryCount: job.retryCount }
}

type ImportReceipt = { jobId: string; paperId: string; batchId: string; paperTitle: string }

/**
 * The original new-job acceptance is unchanged: 202, duplicate=false, a valid
 * job/paper id and a title. The batch id is added only as a validated UUID so
 * the duplicate upload can be proven to land in a different batch.
 */
export function projectReceipt(value: unknown, status: number): ImportReceipt {
  const body = asObject(value)
  const jobId = asText(body?.job_id)
  const paperId = asText(body?.paper_id)
  const paperTitle = asText(body?.paper_title)
  const batchId = asText(body?.batch_id)
  if (status !== 202 || body?.duplicate !== false || !jobId || !UUID.test(jobId)
      || !paperId || !UUID.test(paperId) || !batchId || !UUID.test(batchId) || !paperTitle) {
    throw new Error(`${FAILURE}import submission was not accepted as a new job`)
  }
  return { jobId, paperId, batchId, paperTitle }
}

export type ApprovalCapture = {
  candidateId: string
  version: number
  questionVersion: number | null
  bundleHash: string
  contentHash: string
}

/**
 * Reads the payload the rendered approve button really sent and keeps only the
 * four schema fields plus the candidate UUID taken from the request path.
 * Nothing else from the request (headers, cookies, source text) is retained,
 * and a payload that does not match the schema is a fixed failure.
 */
export function captureApproval(response: BrowserResponse, candidateId: string): ApprovalCapture {
  let value: unknown
  try {
    value = response.request().postDataJSON()
  } catch {
    throw new Error(`${FAILURE}approval payload could not be read`)
  }
  const body = asObject(value)
  const version = asPositiveInt(body?.version)
  const rawQuestionVersion = body?.question_version
  const questionVersion = rawQuestionVersion === undefined || rawQuestionVersion === null
    ? null
    : asPositiveInt(rawQuestionVersion)
  const bundleHash = asHash(body?.bundle_hash)
  const contentHash = asHash(body?.content_hash)
  if (!UUID.test(candidateId) || version === null || bundleHash === null || contentHash === null
      || (questionVersion === null && rawQuestionVersion !== undefined && rawQuestionVersion !== null)) {
    throw new Error(`${FAILURE}approval payload did not match the review schema`)
  }
  return { candidateId, version, questionVersion, bundleHash, contentHash }
}

type ApprovalReplayBody = {
  version: number
  question_version?: number
  bundle_hash: string
  content_hash: string
}

/** Rebuilds the captured payload with only the candidate version replaced. */
export function replayBody(capture: ApprovalCapture, version: number): ApprovalReplayBody {
  return {
    version,
    ...(capture.questionVersion === null ? {} : { question_version: capture.questionVersion }),
    bundle_hash: capture.bundleHash,
    content_hash: capture.contentHash,
  }
}

type ConflictProjection = { status: number; versionConflict: boolean }

/** A stale replay is reduced to a status code and one boolean. */
export function projectConflict(value: unknown, status: number): ConflictProjection {
  const error = asObject(asObject(value)?.error)
  return { status, versionConflict: status === 409 && asText(error?.code) === 'VERSION_CONFLICT' }
}

type DuplicateReceipt = { jobId: string; paperId: string; batchId: string }

/**
 * A duplicate upload must be a 200 skipped_duplicate receipt whose polling URL
 * points at its own job; anything that still looks like a new job is a fixed
 * failure. Only validated UUIDs survive the projection.
 */
export function projectDuplicateReceipt(value: unknown, status: number): DuplicateReceipt {
  const body = asObject(value)
  const jobId = asText(body?.job_id)
  const paperId = asText(body?.paper_id)
  const batchId = asText(body?.batch_id)
  const pollingUrl = asText(body?.polling_url)
  if (status !== 200 || body?.duplicate !== true || asText(body?.job_status) !== 'skipped_duplicate'
      || !jobId || !UUID.test(jobId) || !paperId || !UUID.test(paperId)
      || !batchId || !UUID.test(batchId) || pollingUrl !== `/api/v1/imports/${jobId}`) {
    throw new Error(`${FAILURE}duplicate submission was not a skipped duplicate job`)
  }
  return { jobId, paperId, batchId }
}

type ReviewContext = {
  candidateId: string
  approved: boolean
  version: number
  bundleHash: string
  contentHash: string
  formalQuestionId: string
}

/** Total projection of review-context; malformed values become empty/zero. */
export function projectReviewContext(value: unknown): ReviewContext {
  const root = asObject(value) ?? {}
  const candidate = asObject(root.candidate) ?? {}
  const question = asObject(root.formal_question)
  const candidateId = asText(candidate.id) ?? ''
  const questionId = asText(question?.id) ?? ''
  const version = asCount(candidate.version)
  return {
    candidateId: UUID.test(candidateId) ? candidateId : '',
    approved: asText(candidate.status) === 'approved',
    version: version !== null && version >= 1 ? version : 0,
    bundleHash: asHash(asText(candidate.bundle_hash)) ?? '',
    contentHash: asHash(asText(candidate.content_hash)) ?? '',
    formalQuestionId: UUID.test(questionId) ? questionId : '',
  }
}

type SkippedJob = {
  id: string
  batchId: string
  paperId: string
  statusSkipped: boolean
  stageNull: boolean
  stageStatesObject: boolean
  stageStateCount: number | null
}

/** Counts keys only for a real plain object; null/missing/array is not zero keys. */
function asKeyCount(value: unknown): number | null {
  const object = asObject(value)
  return object === null ? null : Object.keys(object).length
}

/** A skipped duplicate job is terminal: no stage and no stage state at all. */
export function projectSkippedJob(value: unknown): SkippedJob {
  const job = asObject(value) ?? {}
  const id = asText(job.id) ?? ''
  const batchId = asText(job.batch_id) ?? ''
  const paperId = asText(job.paper_id) ?? ''
  return {
    id: UUID.test(id) ? id : '',
    batchId: UUID.test(batchId) ? batchId : '',
    paperId: UUID.test(paperId) ? paperId : '',
    statusSkipped: asText(job.status) === 'skipped_duplicate',
    stageNull: job.stage === null,
    stageStatesObject: asObject(job.stage_states) !== null,
    stageStateCount: asKeyCount(job.stage_states),
  }
}

type MaterialMatch = { bundleHashMatches: boolean; contentHashMatches: boolean }

/**
 * Compares the captured material hashes with the review-context ones and
 * returns only booleans, so a failed expectation can never print either hash.
 */
export function matchMaterial(
  capture: { bundleHash: string; contentHash: string },
  context: { bundleHash: string; contentHash: string },
): MaterialMatch {
  return {
    bundleHashMatches: capture.bundleHash.length > 0 && context.bundleHash === capture.bundleHash,
    contentHashMatches: capture.contentHash.length > 0 && context.contentHash === capture.contentHash,
  }
}

/** The replay must answer 200 with the already published formal question id. */
export function projectFormalQuestion(value: unknown, status: number): string {
  const id = asText(asObject(value)?.id) ?? ''
  if (status !== 200 || !UUID.test(id)) {
    throw new Error(`${FAILURE}approval replay did not return the formal question`)
  }
  return id
}

/**
 * Bounded poll of the real job endpoint. It returns only after the routing
 * stage succeeded and the question-review gate is pending; a failed or
 * cancelled job ends the wait immediately with a fixed error.
 */
export async function waitForQuestionReview(request: APIRequestContext, jobId: string): Promise<JobProjection> {
  const deadline = Date.now() + JOB_DEADLINE_MS
  for (;;) {
    const reply = await readJson(request, `/api/v1/imports/${jobId}`)
    if (reply.status !== 200) throw new Error(`${FAILURE}import progress could not be read`)
    const job = projectJob(reply.body)
    if (!job) throw new Error(`${FAILURE}import progress was not understood`)
    if (job.status === 'failed' || job.status === 'cancelled' || job.errorCode) {
      throw new Error(`${FAILURE}import job stopped before question review`)
    }
    if (job.routingSucceeded && job.reviewPending && job.pendingCount >= 1) {
      if (job.pipelineVersion !== PIPELINE_VERSION || job.reviewMode !== 'automatic'
          || !job.extractionSucceeded || !job.embeddingSucceeded) {
        throw new Error(`${FAILURE}import pipeline contract was not satisfied`)
      }
      return job
    }
    if (Date.now() >= deadline) throw new Error(`${FAILURE}question review was not reached in time`)
    await new Promise((resolve) => setTimeout(resolve, POLL_INTERVAL_MS))
  }
}

/**
 * Bounded poll for the exact embedding failure contract the owned worker
 * produces for its single budgeted 503: the job is failed on the embedding
 * stage, the error code is fixed, the stage error is retryable, the retry
 * counter is still zero and extraction already succeeded. Routing has not run
 * yet (route.py refuses to start it before embedding succeeded), so only
 * extraction identity is carried out of this wait.
 */
export async function waitForEmbeddingFailure(
  request: APIRequestContext, jobId: string,
): Promise<JobProjection> {
  const deadline = Date.now() + JOB_DEADLINE_MS
  for (;;) {
    const reply = await readJson(request, `/api/v1/imports/${jobId}`)
    if (reply.status !== 200) throw new Error(`${FAILURE}import progress could not be read`)
    const job = projectJob(reply.body)
    if (!job) throw new Error(`${FAILURE}import progress was not understood`)
    if (job.status === 'failed') {
      if (job.stage !== 'embedding' || job.errorCode !== 'EMBEDDING_REQUEST_FAILED'
          || !job.embeddingFailed || !job.embeddingRetryable || job.retryCount !== 0
          || job.embeddingSucceeded || !job.extractionSucceeded) {
        throw new Error(`${FAILURE}embedding failure contract was not satisfied`)
      }
      return job
    }
    if (job.status === 'cancelled' || job.errorCode || job.routingSucceeded) {
      throw new Error(`${FAILURE}import job did not stop at the embedding stage`)
    }
    if (Date.now() >= deadline) throw new Error(`${FAILURE}embedding failure was not observed in time`)
    await new Promise((resolve) => setTimeout(resolve, POLL_INTERVAL_MS))
  }
}

/** Bounded poll until the real approval transaction is visible to the API. */
export async function waitForCandidateApproved(
  request: APIRequestContext, paperId: string, candidateId: string,
): Promise<void> {
  const deadline = Date.now() + APPROVAL_DEADLINE_MS
  const path = `/api/v1/reviews/papers/${paperId}/candidates?status=all&page=1&page_size=20`
  for (;;) {
    const reply = await readJson(request, path)
    if (reply.status !== 200) throw new Error(`${FAILURE}review candidates could not be read`)
    const item = asItems(reply.body).find((candidate) => asText(candidate.id) === candidateId)
    const status = item ? asText(item.status) : null
    if (status === 'approved' && item && !needsReview(item)) return
    if (status === 'rejected' || status === 'superseded') {
      throw new Error(`${FAILURE}approved candidate left the review queue unexpectedly`)
    }
    if (Date.now() >= deadline) throw new Error(`${FAILURE}candidate approval was not persisted in time`)
    await new Promise((resolve) => setTimeout(resolve, POLL_INTERVAL_MS))
  }
}

export function approvedCandidateId(url: string): string {
  const match = /^\/api\/v1\/question-candidates\/([0-9a-f-]{36})\/approve$/.exec(new URL(url).pathname)
  return match ? match[1] : ''
}

/** Mirrors the list UI: a provisional approval still needs the review gate. */
export function needsReview(item: Json): boolean {
  const status = asText(item.status)
  return status === 'review_required'
    || (status === 'approved' && asText(item.review_route) === 'provisional')
}

export async function login(page: Page, account: BrowserAccount): Promise<void> {
  await page.goto(`${ORIGIN}/login?returnTo=%2Fimports`)
  await expect(page.getByRole('button', { name: '登录', exact: true })).toBeEnabled()
  await page.getByLabel('用户名', { exact: true }).fill(account.username)
  // A failed action must not place the random test password in a reporter log.
  try {
    await page.getByLabel('密码', { exact: true }).fill(account.password)
  } catch {
    throw new Error(`${FAILURE}credential field could not be filled`)
  }
  await page.getByRole('button', { name: '登录', exact: true }).click()
  await expect(page).toHaveURL(`${ORIGIN}/imports`)
  await expect(page.getByRole('navigation', { name: '控制台主导航' })).toBeVisible()
}

/** Drives the rendered list by its aria contract, never by the toggle label. */
export function importDetailProbe(page: Page): ImportDetailProbe {
  const list = page.getByRole('region', { name: IMPORT_LIST_REGION_NAME })
  const toggle = (jobId: string) => list.locator(importDetailToggleSelector(jobId))
  const detail = (jobId: string) => page.locator(importDetailSectionSelector(jobId))
  return {
    async toggle(jobId) {
      const target = toggle(jobId)
      await expect(target.first()).toBeAttached({ timeout: 30_000 })
      const first = target.first()
      return {
        count: await target.count(),
        visible: await first.isVisible(),
        expanded: await first.getAttribute('aria-expanded'),
      }
    },
    async clickToggle(jobId) {
      await toggle(jobId).first().click()
    },
    async waitExpanded(jobId) {
      try {
        await expect(toggle(jobId).first()).toHaveAttribute('aria-expanded', 'true', { timeout: 30_000 })
        return true
      } catch {
        return false
      }
    },
    async detailVisible(jobId) {
      try {
        // Expanding may fetch the detail; keep the bounded wait the old code had.
        await expect(detail(jobId)).toBeVisible({ timeout: 30_000 })
        return true
      } catch {
        return false
      }
    },
    async reviewHref(jobId) {
      const link = detail(jobId).getByRole('link', { name: IMPORT_DETAIL_REVIEW_LINK_NAME, exact: true })
      try {
        // Question review is reached asynchronously; keep the old 60s tolerance.
        await expect(link).toHaveCount(1, { timeout: 60_000 })
      } catch {
        return null
      }
      return link.getAttribute('href')
    },
  }
}
