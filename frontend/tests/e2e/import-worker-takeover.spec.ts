// The single owned import_worker_takeover case.
//
// Every request in this test reaches the real Next proxy and the real API and
// worker: the PDF is passed as in-memory bytes, the job is observed through
// real GETs, the review is approved through the rendered UI, and the takeover
// evidence is read back through the read-only frontend capability. No
// route.fulfill, forged session or API response, direct database write,
// frontend reconcile/release, or lease edit stands in for the rendered flow.
import { expect, test } from '@playwright/test'

import {
  IMPORT_DETAIL_REGION_NAME,
  IMPORT_DETAIL_REVIEW_LINK_NAME,
  ensureImportDetailExpanded,
  importDetailSectionSelector,
} from '../unit/import-detail-expansion'
import { readBrowserAccounts } from './browser-auth-fixture'
import { requireControlledE2E } from './control'
import { readImportSource } from './import-source-fixture'
import { readImportTakeover, type ImportTakeoverProof } from './import-takeover-proof'
import {
  FAILURE,
  ORIGIN,
  UUID,
  approvedCandidateId,
  asItems,
  asText,
  captureApproval,
  formalRow,
  importDetailProbe,
  login,
  needsReview,
  projectReceipt,
  readJson,
  waitForCandidateApproved,
  waitForQuestionReview,
  type ApprovalCapture,
} from './import-pipeline-helpers'

const CASE = 'import_worker_takeover'
const POLL_INTERVAL_MS = 500
const EVIDENCE_DEADLINE_MS = 60_000

type TakeoverCheckpoint = 'sign-in' | 'upload' | 'review-pending' | 'takeover-proof' |
  'review-approval' | 'formal-proof' | 'formal-read'

function checkpoint(phase: TakeoverCheckpoint): Promise<void> {
  // A native step lets the controlled reporter see this phase without exposing
  // test errors, request contents, or application output.
  return test.step(`OWNED_TAKEOVER_CHECKPOINT:${phase}`, async () => {})
}

// Only validated scalars reach assertion diagnostics; raw response fields stay
// inside this projection even when a successful GET returns an invalid body.
function projectQuestion(value: unknown): { id: string; paperCount: number | null; version: number | null } {
  const body = typeof value === 'object' && value !== null && !Array.isArray(value)
    ? value as Record<string, unknown> : null
  const id = body?.id
  const paperCount = body?.paper_count
  const version = body?.version
  return {
    id: typeof id === 'string' && UUID.test(id) ? id : '',
    paperCount: typeof paperCount === 'number' && Number.isInteger(paperCount) && paperCount >= 0
      ? paperCount : null,
    version: typeof version === 'number' && Number.isInteger(version) && version >= 1
      ? version : null,
  }
}

function baseline(proof: ImportTakeoverProof): Omit<ImportTakeoverProof, 'phase'> {
  return {
    job_id: proof.job_id,
    candidate_ids: proof.candidate_ids,
    task_ids: proof.task_ids,
    candidate_count: proof.candidate_count,
    candidate_vector_count: proof.candidate_vector_count,
    lease_expired: proof.lease_expired,
    broker_dispatched: proof.broker_dispatched,
    attempt_replaced: proof.attempt_replaced,
    b_vectors_committed: proof.b_vectors_committed,
    a_run_returned: proof.a_run_returned,
    candidate_vectors_unchanged: proof.candidate_vectors_unchanged,
  }
}

async function waitForTakeover(phase: ImportTakeoverProof['phase']): Promise<ImportTakeoverProof> {
  const deadline = Date.now() + EVIDENCE_DEADLINE_MS
  while (Date.now() < deadline) {
    const snapshot = readImportTakeover()
    if (snapshot !== null && snapshot.phase === phase) return snapshot
    await new Promise((resolve) => setTimeout(resolve, POLL_INTERVAL_MS))
  }
  throw new Error(`${FAILURE}takeover evidence did not reach the expected phase`)
}

test.use({
  baseURL: ORIGIN,
  storageState: { cookies: [], origins: [] },
  trace: 'off',
  video: 'off',
  screenshot: 'off',
  serviceWorkers: 'block',
})

test.describe('owned import worker takeover (Chromium desktop)', () => {
  test.describe.configure({ mode: 'serial', retries: 0 })
  test.skip(({ browserName, isMobile }) => browserName !== 'chromium' || isMobile,
    'The owned takeover slice explicitly covers desktop Chromium only')

  test('real PDF import survives an owned worker takeover before review', async ({ page, context }) => {
    test.setTimeout(180_000)
    const grant = requireControlledE2E()
    if (grant.fake_cases !== CASE || grant.metadata !== false || grant.auth_bypass !== '0') {
      throw new Error(`${FAILURE}controlled takeover case changed`)
    }
    await checkpoint('sign-in')
    const accounts = readBrowserAccounts(grant)
    await login(page, accounts.user)

    await checkpoint('upload')
    await page.getByRole('button', { name: '新建导入', exact: true }).click()
    const dialog = page.getByRole('dialog', { name: '新建导入' })
    await expect(dialog).toBeVisible()
    await dialog.getByRole('button', { name: 'PDF 文件', exact: true }).click()

    const sourceGrant = requireControlledE2E()
    if (sourceGrant.fake_cases !== CASE || sourceGrant.run_id !== grant.run_id) {
      throw new Error(`${FAILURE}controlled takeover case changed`)
    }
    const source = readImportSource(sourceGrant)
    try {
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

    await checkpoint('review-pending')
    const reviewPending = await waitForQuestionReview(context.request, receipt.jobId)
    expect(reviewPending.jobId).toBe(receipt.jobId)
    expect(reviewPending.reviewPending).toBe(true)
    expect(reviewPending.pendingCount).toBeGreaterThanOrEqual(1)

    // The worker's statement must arrive before any approval, and it must name
    // the real job plus the two real candidates in their real source order.
    await checkpoint('takeover-proof')
    const takeover = await waitForTakeover('takeover_complete')
    expect(takeover.job_id).toBe(receipt.jobId)

    await checkpoint('review-approval')
    const candidatesReply = await readJson(context.request,
      `/api/v1/reviews/papers/${receipt.paperId}/candidates?status=all&page=1&page_size=20`)
    expect(candidatesReply.status).toBe(200)
    const candidates = asItems(candidatesReply.body)
    expect(candidates.length).toBe(2)
    expect(candidates.map((item) => item.source_order)).toEqual([1, 2])
    const orderedCandidateIds = candidates.map((item) => asText(item.id) ?? '')
    expect(orderedCandidateIds.every((id) => UUID.test(id))).toBe(true)
    expect(new Set(orderedCandidateIds).size).toBe(2)
    expect(takeover.candidate_ids).toEqual(orderedCandidateIds)

    const pendingIds = new Set(candidates.filter(needsReview).map((item) => asText(item.id) ?? ''))
    expect(pendingIds.size).toBeGreaterThanOrEqual(1)
    const initialPending = pendingIds.size

    await ensureImportDetailExpanded(importDetailProbe(page), {
      jobId: receipt.jobId,
      paperId: receipt.paperId,
    }, ORIGIN)
    const detail = page.locator(importDetailSectionSelector(receipt.jobId))
    await expect(detail).toHaveAccessibleName(IMPORT_DETAIL_REGION_NAME)
    await detail.getByRole('link', { name: IMPORT_DETAIL_REVIEW_LINK_NAME, exact: true }).click()
    await expect(page).toHaveURL(`${ORIGIN}/reviews?paper=${receipt.paperId}`)

    const before = await readJson(context.request, `/api/v1/papers/${receipt.paperId}/questions`)
    expect(before.status).toBe(200)
    expect(asItems(before.body).length).toBe(0)

    // The same two candidates, in the same source order, still gate the review.
    const reviewCandidates = await readJson(context.request,
      `/api/v1/reviews/papers/${receipt.paperId}/candidates?status=all&page=1&page_size=20`)
    expect(reviewCandidates.status).toBe(200)
    const reviewItems = asItems(reviewCandidates.body)
    expect(reviewItems.map((item) => item.source_order)).toEqual([1, 2])
    expect(reviewItems.map((item) => asText(item.id) ?? '')).toEqual(orderedCandidateIds)

    const captured: ApprovalCapture[] = []
    while (pendingIds.size > 0) {
      const reviewButton = page.getByRole('button', { name: '审核题目', exact: true }).first()
      await expect(reviewButton).toBeVisible({ timeout: 60_000 })
      await reviewButton.click()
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
      captured.push(captureApproval(approved, candidateId))
      expect(pendingIds.delete(candidateId)).toBe(true)
      await waitForCandidateApproved(context.request, receipt.paperId, candidateId)
      if (pendingIds.size > 0) {
        await page.goto(`${ORIGIN}/reviews?paper=${receipt.paperId}`)
      }
    }
    expect(captured.length).toBe(initialPending)

    await checkpoint('formal-proof')
    const formal = await waitForTakeover('formal_complete')
    if (formal.phase !== 'formal_complete') {
      throw new Error(`${FAILURE}takeover evidence had an unexpected phase`)
    }
    expect(formal.job_id).toBe(receipt.jobId)
    expect(baseline(formal)).toEqual(baseline(takeover))
    expect(formal.formal_vectors_match_b).toBe(true)

    await checkpoint('formal-read')
    const after = await readJson(context.request, `/api/v1/papers/${receipt.paperId}/questions`)
    expect(after.status).toBe(200)
    const rows = asItems(after.body).map(formalRow)
    expect(rows.length).toBe(2)
    expect(rows.map((row) => row.order)).toEqual([1, 2])
    expect(rows.map((row) => row.candidateId)).toEqual(orderedCandidateIds)
    expect(rows.every((row) => row.approved)).toBe(true)
    expect(rows.every((row) => UUID.test(row.questionId))).toBe(true)
    const questionIds = rows.map((row) => row.questionId)
    expect(new Set(questionIds).size).toBe(2)
    expect(formal.question_ids).toEqual(questionIds)
    expect(formal.formal_question_count).toBe(2)
    expect(formal.paper_question_count).toBe(2)
    expect(formal.formal_vector_count).toBe(2)

    // Relation IDs and their exact rows are verified by the worker's fresh PG
    // observation. This API exposes candidate/question/order, not relation IDs;
    // /questions has no paper_id filter, so verify each actual question instead.
    expect(new Set(formal.paper_question_ids).size).toBe(2)
    const questionVersions: number[] = []
    for (const questionId of questionIds) {
      const question = await readJson(context.request, `/api/v1/questions/${questionId}`)
      expect(question.status).toBe(200)
      const projected = projectQuestion(question.body)
      expect(projected.id).toBe(questionId)
      expect(projected.paperCount).toBe(1)
      const version = projected.version
      if (typeof version !== 'number' || !Number.isInteger(version) || version < 1) {
        throw new Error(`${FAILURE}formal question had an invalid version`)
      }
      questionVersions.push(version)
    }

    // An independent second read must confirm the same formal identities.
    const repeatedQuestions = await readJson(context.request,
      `/api/v1/papers/${receipt.paperId}/questions`)
    expect(repeatedQuestions.status).toBe(200)
    const repeatedRows = asItems(repeatedQuestions.body).map(formalRow)
    expect(repeatedRows.map((row) => row.questionId)).toEqual(questionIds)
    expect(repeatedRows.map((row) => row.candidateId)).toEqual(orderedCandidateIds)
    expect(repeatedRows.map((row) => row.order)).toEqual([1, 2])
    expect(repeatedRows.every((row) => row.approved)).toBe(true)
    for (const [index, questionId] of questionIds.entries()) {
      const question = await readJson(context.request, `/api/v1/questions/${questionId}`)
      expect(question.status).toBe(200)
      const projected = projectQuestion(question.body)
      expect(projected.id).toBe(questionId)
      expect(projected.paperCount).toBe(1)
      expect(projected.version).toBe(questionVersions[index])
    }
  })
})
