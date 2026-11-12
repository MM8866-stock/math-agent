// Fixed owned import_pipeline case. Every request below reaches the real Next
// proxy and the real API/worker processes; the only substitute is the MinerU
// and model transport already wired into the owned round. No route.fulfill,
// identity mock, direct database write or hidden handler is used: the PDF is
// passed as in-memory bytes, progress is observed through real GETs, and the
// first review is approved through the rendered UI button.
//
// After that real UI approval and the two formal relation GETs, this case
// replays the captured approval payload through the same browser session: once
// with the stale candidate version (expected 409 VERSION_CONFLICT) and once
// with the fresh version read back from review-context (expected 200 and the
// same formal question). Those replay POSTs are the only review writes issued
// at API level; they never stand in for the UI approval that created the
// formal relation. A second real upload of the same in-memory PDF follows and
// must be answered as a skipped duplicate.
import {
  expect,
  test,
  type APIRequestContext,
  type APIResponse,
  type Page,
  type Response as BrowserResponse,
} from '@playwright/test'

import {
  IMPORT_DETAIL_REGION_NAME,
  IMPORT_DETAIL_REVIEW_LINK_NAME,
  IMPORT_LIST_REGION_NAME,
  ensureImportDetailExpanded,
  importDetailSectionSelector,
  importDetailToggleSelector,
  type ImportDetailProbe,
} from '../unit/import-detail-expansion'
import { readBrowserAccounts, type BrowserAccount } from './browser-auth-fixture'
import { requireControlledE2E } from './control'
import { readImportSource } from './import-source-fixture'

const ORIGIN = 'http://127.0.0.1:3000'
const FAILURE = 'IMPORT_PIPELINE: '
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/
const PIPELINE_VERSION = 'mineru-region-v1'
const JOB_DEADLINE_MS = 150_000
const APPROVAL_DEADLINE_MS = 60_000
const POLL_INTERVAL_MS = 500

type Json = Record<string, unknown>

function asObject(value: unknown): Json | null {
  return typeof value === 'object' && value !== null && !Array.isArray(value) ? value as Json : null
}

function asText(value: unknown): string | null {
  return typeof value === 'string' ? value : null
}

function asCount(value: unknown): number | null {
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

type ApprovalCapture = {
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
async function waitForQuestionReview(request: APIRequestContext, jobId: string): Promise<JobProjection> {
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
async function waitForEmbeddingFailure(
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
async function waitForCandidateApproved(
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

function approvedCandidateId(url: string): string {
  const match = /^\/api\/v1\/question-candidates\/([0-9a-f-]{36})\/approve$/.exec(new URL(url).pathname)
  return match ? match[1] : ''
}

/** Mirrors the list UI: a provisional approval still needs the review gate. */
function needsReview(item: Json): boolean {
  const status = asText(item.status)
  return status === 'review_required'
    || (status === 'approved' && asText(item.review_route) === 'provisional')
}

async function login(page: Page, account: BrowserAccount): Promise<void> {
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
function importDetailProbe(page: Page): ImportDetailProbe {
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

// Artifact options are worker-scoped in pinned Playwright: file scope only.
test.use({
  baseURL: ORIGIN,
  storageState: { cookies: [], origins: [] },
  trace: 'off', video: 'off', screenshot: 'off', serviceWorkers: 'block',
})

test.describe('owned import pipeline (Chromium desktop)', () => {
  // A retry must be a NEW owned round with a fresh database and source.
  test.describe.configure({ mode: 'serial', retries: 0 })
  test.skip(({ browserName, isMobile }) => browserName !== 'chromium' || isMobile,
    'The owned import pipeline slice explicitly covers desktop Chromium only')

  test('real PDF upload reaches reviewed formal paper questions', async ({ page, context }) => {
    test.setTimeout(180_000)
    const grant = requireControlledE2E()
    const accounts = readBrowserAccounts(grant)
    await login(page, accounts.user)

    await page.getByRole('button', { name: '新建导入', exact: true }).click()
    const dialog = page.getByRole('dialog', { name: '新建导入' })
    await expect(dialog).toBeVisible()
    await dialog.getByRole('button', { name: 'PDF 文件', exact: true }).click()

    // Source integrity is not a controller capability: re-handshake for the
    // exact fixed case immediately before selecting the in-memory payload.
    const sourceGrant = requireControlledE2E()
    if (sourceGrant.fake_cases !== 'import_pipeline' || sourceGrant.run_id !== grant.run_id) {
      throw new Error(`${FAILURE}controlled import case changed`)
    }
    const source = readImportSource(sourceGrant)
    try {
      // The frozen payload goes straight to the input: Playwright reads the
      // non-enumerable Buffer explicitly, so no enumerable copy of the bytes
      // is built and no path is read.
      await dialog.locator('input[aria-label="选择 PDF 文件"]').setInputFiles(source)
    } catch {
      throw new Error(`${FAILURE}owned source could not be selected`)
    }
    await expect(dialog.getByText('已选 1 份 PDF')).toBeVisible()

    const submission = page.waitForResponse((response) =>
      response.url() === `${ORIGIN}/api/v1/imports/file` && response.request().method() === 'POST')
    const submit = dialog.getByRole('button', { name: '开始导入', exact: true })
    await expect(submit).toBeEnabled()
    await submit.click()
    const reply = await submission
    const receipt = projectReceipt(await reply.json().catch(() => null), reply.status())
    await expect(dialog).toBeHidden({ timeout: 30_000 })

    // The owned worker answers the first valid embedding request with one 503.
    const failed = await waitForEmbeddingFailure(context.request, receipt.jobId)
    // route.py refuses to start routing before embedding succeeded, so there is
    // no prior routing success to preserve at this point; extraction already
    // succeeded and its identity must survive the retry untouched.
    expect(failed.routingSucceeded).toBe(false)
    const extractionBefore = failed.extraction
    expect(extractionBefore.attemptToken).not.toBe('')

    // Real UI retry from the failed detail: no retry API call, no route.fulfill.
    const probe = importDetailProbe(page)
    const toggle = await probe.toggle(receipt.jobId)
    expect(toggle.count).toBe(1)
    expect(toggle.visible).toBe(true)
    if (toggle.expanded === 'false') await probe.clickToggle(receipt.jobId)
    expect(await probe.waitExpanded(receipt.jobId)).toBe(true)
    expect(await probe.detailVisible(receipt.jobId)).toBe(true)
    const detail = page.locator(importDetailSectionSelector(receipt.jobId))
    const retryButton = detail.getByRole('button', { name: '重试失败阶段', exact: true })
    // The list refreshes on its own poll cadence; wait for the failed detail.
    await expect(retryButton).toBeVisible({ timeout: 60_000 })

    const retryReply = page.waitForResponse((response) =>
      response.url() === `${ORIGIN}/api/v1/imports/${receipt.jobId}/retry`
      && response.request().method() === 'POST')
    await retryButton.click()
    const confirmation = page.getByRole('dialog', { name: '重试失败阶段？' })
    await expect(confirmation).toBeVisible()
    await confirmation.getByRole('button', { name: '确认重试', exact: true }).click()
    const retried = await retryReply
    const accepted = projectRetryAccepted(await retried.json().catch(() => null), retried.status())
    expect(accepted.jobId).toBe(receipt.jobId)

    const reviewed = await waitForQuestionReview(context.request, receipt.jobId)
    // Same job, exactly one retry, the failure is cleared and the finished
    // extraction stage keeps the identity it had before the retry.
    expect(reviewed.jobId).toBe(receipt.jobId)
    expect(reviewed.retryCount).toBe(1)
    expect(reviewed.errorCleared).toBe(true)
    expect(reviewed.extraction).toEqual(extractionBefore)

    // A fresh submission selects the new job as preferred, so the row may
    // already be expanded and its toggle may read 「收起」. Check the aria
    // contract (aria-controls/aria-expanded) instead of assuming the label.
    await ensureImportDetailExpanded(importDetailProbe(page), {
      jobId: receipt.jobId, paperId: receipt.paperId,
    }, ORIGIN)
    const reviewLink = page.locator(importDetailSectionSelector(receipt.jobId))
      .getByRole('link', { name: IMPORT_DETAIL_REVIEW_LINK_NAME, exact: true })
    await expect(page.locator(importDetailSectionSelector(receipt.jobId)))
      .toHaveAccessibleName(IMPORT_DETAIL_REGION_NAME)
    await reviewLink.click()
    await expect(page).toHaveURL(`${ORIGIN}/reviews?paper=${receipt.paperId}`)

    // Formal PaperQuestion↔Question rows must not exist before the review gate.
    const before = await readJson(context.request, `/api/v1/papers/${receipt.paperId}/questions`)
    expect(before.status).toBe(200)
    expect(asItems(before.body).length).toBe(0)

    const candidatesReply = await readJson(context.request,
      `/api/v1/reviews/papers/${receipt.paperId}/candidates?status=all&page=1&page_size=20`)
    expect(candidatesReply.status).toBe(200)
    const candidates = asItems(candidatesReply.body)
    expect(candidates.length).toBe(2)
    expect(candidates.map((item) => asCount(item.source_order))).toEqual([1, 2])
    const candidateIds = new Set(candidates.map((item) => {
      const id = asText(item.id) ?? ''
      return UUID.test(id) ? id : ''
    }))
    expect(candidateIds.size).toBe(2)
    expect([...candidateIds].every((id) => UUID.test(id))).toBe(true)
    const pendingIds = new Set(candidates.filter(needsReview).map((item) => {
      const id = asText(item.id) ?? ''
      return UUID.test(id) ? id : ''
    }))
    expect(pendingIds.size).toBeGreaterThanOrEqual(1)
    const initialPending = pendingIds.size

    let approvals = 0
    const captured: ApprovalCapture[] = []
    while (pendingIds.size > 0) {
      const open = page.getByRole('button', { name: '审核题目', exact: true }).first()
      await expect(open).toBeVisible({ timeout: 60_000 })
      await open.click()
      // Readiness includes real image decode, bundle summary and sourceReady.
      await expect(page.getByRole('region', { name: '确认材料对照' })).toBeVisible({ timeout: 60_000 })
      const approve = page.getByRole('button', { name: '通过并保存', exact: true })
      await expect(approve).toBeEnabled({ timeout: 120_000 })
      const approval = page.waitForResponse((response) =>
        response.request().method() === 'POST'
        && /^\/api\/v1\/question-candidates\/[0-9a-f-]{36}\/approve$/.test(new URL(response.url()).pathname))
      await approve.click()
      const approved = await approval
      expect(approved.status()).toBe(200)
      const candidateId = approvedCandidateId(approved.url())
      expect(UUID.test(candidateId)).toBe(true)
      // Keep only the schema fields the rendered button really submitted.
      captured.push(captureApproval(approved, candidateId))
      expect(pendingIds.delete(candidateId)).toBe(true)
      approvals += 1
      await waitForCandidateApproved(context.request, receipt.paperId, candidateId)
      if (pendingIds.size > 0) await page.goto(`${ORIGIN}/reviews?paper=${receipt.paperId}`)
    }
    expect(approvals).toBe(initialPending)
    expect(captured.length).toBe(initialPending)

    const after = await readJson(context.request, `/api/v1/papers/${receipt.paperId}/questions`)
    expect(after.status).toBe(200)
    const questions = asItems(after.body)
    expect(questions.length).toBe(2)
    const rows = questions.map(formalRow)
    expect(rows.map((row) => row.order)).toEqual([1, 2])
    expect(rows.every((row) => row.questionId !== '' && row.candidateId !== '')).toBe(true)
    expect(rows.every((row) => row.approved)).toBe(true)
    expect(rows.every((row) => candidateIds.has(row.candidateId))).toBe(true)
    const questionIds = rows.map((row) => row.questionId)
    const linkedCandidateIds = rows.map((row) => row.candidateId)
    expect(new Set(questionIds).size).toBe(2)
    expect(new Set(linkedCandidateIds).size).toBe(2)

    // An independent second GET must still expose the same formal rows.
    const repeated = await readJson(context.request, `/api/v1/papers/${receipt.paperId}/questions`)
    expect(repeated.status).toBe(200)
    const repeatedRows = asItems(repeated.body).map(formalRow)
    expect(repeatedRows.length).toBe(2)
    expect(repeatedRows.map((row) => row.order)).toEqual([1, 2])
    expect(repeatedRows.every((row) => row.questionId !== '' && row.candidateId !== '')).toBe(true)
    expect(repeatedRows.every((row) => row.approved)).toBe(true)
    expect(repeatedRows.map((row) => row.questionId)).toEqual(questionIds)
    expect(repeatedRows.map((row) => row.candidateId)).toEqual(linkedCandidateIds)

    const expectFormalRowsUnchanged = async (): Promise<void> => {
      const reply = await readJson(context.request, `/api/v1/papers/${receipt.paperId}/questions`)
      expect(reply.status).toBe(200)
      const current = asItems(reply.body).map(formalRow)
      expect(current.length).toBe(2)
      expect(current.map((row) => row.order)).toEqual([1, 2])
      expect(current.map((row) => row.questionId)).toEqual(questionIds)
      expect(current.map((row) => row.candidateId)).toEqual(linkedCandidateIds)
      expect(current.every((row) => row.approved)).toBe(true)
    }

    // ---- replay of the captured approval now that the relation is formal ----
    const formalByCandidate = new Map<string, string>()
    for (const row of rows) formalByCandidate.set(row.candidateId, row.questionId)

    for (const replay of captured) {
      const linkedQuestionId = formalByCandidate.get(replay.candidateId) ?? ''
      expect(UUID.test(linkedQuestionId)).toBe(true)

      // The stale version is rejected before any idempotent content match.
      const stale = await postJson(context.request,
        `/api/v1/question-candidates/${replay.candidateId}/approve`,
        replayBody(replay, replay.version))
      expect(projectConflict(stale.body, stale.status)).toEqual({ status: 409, versionConflict: true })
      await expectFormalRowsUnchanged()

      const contextReply = await readJson(context.request,
        `/api/v1/question-candidates/${replay.candidateId}/review-context`)
      expect(contextReply.status).toBe(200)
      const reviewContext = projectReviewContext(contextReply.body)
      expect(reviewContext.candidateId).toBe(replay.candidateId)
      expect(reviewContext.approved).toBe(true)
      expect(reviewContext.version).toBeGreaterThan(replay.version)
      // Only booleans reach the matcher; the two hashes stay in memory.
      expect(matchMaterial(replay, reviewContext))
        .toEqual({ bundleHashMatches: true, contentHashMatches: true })
      expect(reviewContext.formalQuestionId).toBe(linkedQuestionId)

      // Only the candidate version changes; the replay stays idempotent.
      const replayReply = await postJson(context.request,
        `/api/v1/question-candidates/${replay.candidateId}/approve`,
        replayBody(replay, reviewContext.version))
      expect(projectFormalQuestion(replayReply.body, replayReply.status)).toBe(linkedQuestionId)
      await expectFormalRowsUnchanged()
    }

    // ---- a second real upload of the same PDF is a skipped duplicate ----
    await page.getByRole('navigation', { name: '控制台主导航' })
      .getByRole('link', { name: '导入中心', exact: true }).click()
    await expect(page).toHaveURL(`${ORIGIN}/imports`)

    await page.getByRole('button', { name: '新建导入', exact: true }).click()
    const duplicateDialog = page.getByRole('dialog', { name: '新建导入' })
    await expect(duplicateDialog).toBeVisible()
    await duplicateDialog.getByRole('button', { name: 'PDF 文件', exact: true }).click()

    // Same case, same run, same frozen in-memory payload: no host path and no
    // upload API call stands in for the rendered form.
    const duplicateGrant = requireControlledE2E()
    if (duplicateGrant.fake_cases !== 'import_pipeline' || duplicateGrant.run_id !== grant.run_id) {
      throw new Error(`${FAILURE}controlled import case changed`)
    }
    try {
      await duplicateDialog.locator('input[aria-label="选择 PDF 文件"]').setInputFiles(source)
    } catch {
      throw new Error(`${FAILURE}owned source could not be selected`)
    }
    await expect(duplicateDialog.getByText('已选 1 份 PDF')).toBeVisible()

    const duplicateSubmission = page.waitForResponse((response) =>
      response.url() === `${ORIGIN}/api/v1/imports/file` && response.request().method() === 'POST')
    const duplicateSubmit = duplicateDialog.getByRole('button', { name: '开始导入', exact: true })
    await expect(duplicateSubmit).toBeEnabled()
    await duplicateSubmit.click()
    const duplicateReply = await duplicateSubmission
    const duplicate = projectDuplicateReceipt(
      await duplicateReply.json().catch(() => null), duplicateReply.status())
    await expect(duplicateDialog).toBeHidden({ timeout: 30_000 })

    expect(duplicate.paperId).toBe(receipt.paperId)
    expect(duplicate.jobId).not.toBe(receipt.jobId)
    expect(duplicate.batchId).not.toBe(receipt.batchId)

    // The rendered notice and the real paper link the user can follow.
    await expect(page.getByText('检测到重复试卷，本次未重复导入。', { exact: true })).toBeVisible()
    const existingPaper = page.locator(`a[href="/papers/${duplicate.paperId}"]`)
    await expect(existingPaper).toBeVisible()
    expect((await existingPaper.innerText()).trim().length).toBeGreaterThan(0)

    const skippedReply = await readJson(context.request, `/api/v1/imports/${duplicate.jobId}`)
    expect(skippedReply.status).toBe(200)
    const skipped = projectSkippedJob(skippedReply.body)
    expect(skipped).toEqual({
      id: duplicate.jobId,
      batchId: duplicate.batchId,
      paperId: duplicate.paperId,
      statusSkipped: true,
      stageNull: true,
      stageStatesObject: true,
      stageStateCount: 0,
    })

    await expectFormalRowsUnchanged()

    // A second independent GET must show the same terminal skipped state.
    const skippedAgain = await readJson(context.request, `/api/v1/imports/${duplicate.jobId}`)
    expect(skippedAgain.status).toBe(200)
    expect(projectSkippedJob(skippedAgain.body)).toEqual(skipped)
  })
})
