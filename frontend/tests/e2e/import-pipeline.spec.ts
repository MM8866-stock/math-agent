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
import {
  FAILURE,
  ORIGIN,
  UUID,
  approvedCandidateId,
  asCount,
  asItems,
  asText,
  captureApproval,
  formalRow,
  importDetailProbe,
  login,
  matchMaterial,
  needsReview,
  postJson,
  projectConflict,
  projectDuplicateReceipt,
  projectFormalQuestion,
  projectReceipt,
  projectRetryAccepted,
  projectReviewContext,
  projectSkippedJob,
  readJson,
  replayBody,
  waitForCandidateApproved,
  waitForEmbeddingFailure,
  waitForQuestionReview,
  type ApprovalCapture,
} from './import-pipeline-helpers'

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
