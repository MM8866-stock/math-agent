import { createHmac } from 'node:crypto'
import { spawnSync } from 'node:child_process'
import path from 'node:path'
import { readFileSync } from 'node:fs'

import { expect, test, type APIRequestContext } from '@playwright/test'
import type { FileImportDto, ImportJobDto, LlmBindingDto, LlmBindingPurposeDto, ModelBindingDto, ModelBindingPurposeDto, ModelCallPageDto, ModelMetricsDto, ModelProviderDto, ReviewContextDto, ReviewItemDto, SplitOptionsDto } from '../../src/lib/api/types'

import { E2E_JWT_SECRET } from './runtime'


const backendE2EEnabled = process.env.E2E_START_BACKEND === '1'
const fakeProviderEnabled = process.env.E2E_START_FAKE_PROVIDER === '1'

interface ReviewPolicyResponse {
  version: number
  auto_approve_enabled: boolean
  auto_approve_min_confidence: number
  provisional_min_confidence: number
  random_sample_rate: number
  similar_candidate_threshold: number
  auto_duplicate_threshold: number
}


function createRegularUserToken() {
  const encodedHeader = Buffer.from(JSON.stringify({ alg: 'HS256', typ: 'JWT' })).toString('base64url')
  const encodedPayload = Buffer.from(JSON.stringify({
    user_id: '00000000-0000-0000-0000-000000000002',
    role: 'user',
    exp: Math.floor(Date.now() / 1000) + 300,
  })).toString('base64url')
  const signed = `${encodedHeader}.${encodedPayload}`
  const signature = createHmac('sha256', E2E_JWT_SECRET).update(signed).digest('base64url')
  return `${signed}.${signature}`
}

function fixture(command: 'reset-diagnostics' | 'inspect-job' | 'revoke-revision', jobId?: string) {
  const result = spawnSync(process.env.PYTHON_BIN!, ['-m', 'tests.model_hub_e2e_runtime', command, ...(jobId ? [jobId] : [])], {
    cwd: path.resolve(__dirname, '../../../backend'), env: process.env, encoding: 'utf8', timeout: 15_000,
  })
  expect(result.status, `fixture ${command} failed`).toBe(0)
  return command === 'inspect-job' ? JSON.parse(result.stdout) as { llm_attempts: number; actual_models: string[]; fallback_attempts: number; candidate_ids: string[]; window_states: string[] } : null
}

async function post<T>(request: APIRequestContext, url: string, data: unknown): Promise<T> {
  const response = await request.post(`/api/v1${url}`, { data })
  expect(response.ok(), `${url}: ${await response.text()}`).toBeTruthy()
  return await response.json() as T
}

async function provider(request: APIRequestContext, name: string) {
  const existing = await (await request.get('/api/v1/settings/model-providers')).json() as ModelProviderDto[]
  return existing.find((item) => item.name === name) || await post<ModelProviderDto>(request, '/settings/model-providers', {
    name, provider_type: 'openai-compatible', target_id: 'e2e-production-provider', api_key: '',
  })
}

async function analyzer(request: APIRequestContext, model: string, fallback = false) {
  const primary = await provider(request, 'E2E production primary')
  const backup = fallback ? await provider(request, 'E2E production backup') : null
  const draft = await post<LlmBindingDto>(request, '/settings/model-bindings/llm_analyzer/drafts', {
    provider_id: primary.id, model_name: model,
    ...(backup ? { fallback: { provider_id: backup.id, model_name: 'e2e-split-ok' }, fallback_data_transfer_authorized: true } : {}),
  })
  await post(request, `/settings/model-bindings/${draft.id}/test`, { version: draft.config_version })
  const purposes = await (await request.get('/api/v1/settings/model-bindings/llm')).json() as LlmBindingPurposeDto[]
  const purpose = purposes.find((value) => value.purpose === 'llm_analyzer')!
  await post(request, `/settings/model-bindings/${draft.id}/activate`, { version: draft.config_version,
    expected_generation: purpose.generation, expected_active_binding_id: purpose.active?.id || null,
    idempotency_key: `e2e-activate-${draft.id}` })
  return draft
}

async function splitSelection(request: APIRequestContext) {
  const options = await (await request.get('/api/v1/imports/split-options')).json() as SplitOptionsDto
  expect(options.strategies.find((item) => item.value === 'llm')?.available).toBeTruthy()
  return { split_strategy: 'llm', llm_cost_acknowledged: true, expected_analyzer_generation: options.analyzer!.generation }
}

async function finishedJob(request: APIRequestContext, id: string, status = 'succeeded') {
  let job: ImportJobDto | null = null
  await expect.poll(async () => { job = await (await request.get(`/api/v1/imports/${id}`)).json(); return ['succeeded', 'failed', 'cancelled'].includes(job?.status || '') }, { timeout: 60_000 }).toBe(true)
  expect(job!.status, `job ${id}: stage=${job!.stage}, error=${job!.error_code}`).toBe(status)
  return job as unknown as ImportJobDto
}


test.describe('模型服务中心隔离端到端链路', () => {
  test.describe.configure({ mode: 'serial' })
  test.skip(
    !backendE2EEnabled || !fakeProviderEnabled,
    '需要显式启动隔离后端和 loopback fake provider',
  )

  test.beforeEach(() => { fixture('reset-diagnostics') })

  test('管理员完成模板、发现、草稿和试算；普通用户被真实接口拒绝', async ({ page, request }) => {
    const forbidden = await request.get(
      'http://127.0.0.1:8000/api/v1/settings/model-providers',
      { headers: { Authorization: `Bearer ${createRegularUserToken()}` } },
    )
    expect(forbidden.status()).toBe(403)
    await expect(forbidden.json()).resolves.toMatchObject({
      error: { code: 'PERMISSION_DENIED' },
    })

    const currentPolicyResponse = await request.get('/api/v1/settings/review-policy')
    expect(currentPolicyResponse.status()).toBe(200)
    const currentPolicy = await currentPolicyResponse.json() as ReviewPolicyResponse
    const updatedPolicyResponse = await request.put('/api/v1/settings/review-policy', {
      data: {
        ...currentPolicy,
        version: currentPolicy.version,
        similar_candidate_threshold: 0.6,
        auto_duplicate_threshold: 0.7,
      },
    })
    expect(updatedPolicyResponse.status()).toBe(200)
    await expect(updatedPolicyResponse.json()).resolves.toMatchObject({
      version: currentPolicy.version + 1,
      similar_candidate_threshold: 0.6,
      auto_duplicate_threshold: 0.7,
    })

    await page.setViewportSize({ width: 1280, height: 900 })
    await page.goto('/settings/models')
    await expect(page.getByRole('heading', { name: '模型服务' })).toBeVisible()

    await page.getByRole('tab', { name: '服务商连接' }).click()
    await page.getByRole('button', { name: '添加服务商' }).click()
    await page.getByLabel('服务商模板').selectOption('target:e2e-fake-provider')
    await expect(page.getByText('已选择部署目标：e2e-fake-provider。浏览器不会提交地址、端口或 IP。')).toBeVisible()
    await page.getByRole('button', { name: '保存', exact: true }).click()
    await expect(page.getByText('服务商已添加。请执行连接测试确认可用性。')).toBeVisible()
    await expect(page.getByRole('heading', { name: 'E2E Fake Provider' })).toBeVisible()

    const connectionTestResponse = page.waitForResponse((response) => (
      response.request().method() === 'POST'
      && /\/api\/v1\/settings\/model-providers\/[^/]+\/test$/.test(response.url())
    ))
    await page.getByRole('button', { name: '测试连接' }).click()
    await expect((await connectionTestResponse).json()).resolves.toMatchObject({ status: 'success' })
    await expect(page.getByText('连接测试成功。')).toBeVisible()
    await page.getByRole('button', { name: '发现模型' }).click()
    const discovery = page.getByRole('dialog', { name: '可用模型 · E2E Fake Provider' })
    await expect(discovery.getByText('e2e-embedding-1024')).toBeVisible()
    await discovery.getByRole('button', { name: '关闭' }).click()

    await page.getByRole('tab', { name: '模型用途' }).click()
    await page.getByRole('button', { name: '编辑配置' }).click()
    await page.getByRole('button', { name: '保存草稿' }).click()
    await expect(page.getByText('待启用配置')).toBeVisible()
    await expect(page.getByText('配置草稿')).toBeVisible()
    await page.getByRole('button', { name: '测试当前草稿' }).click()
    await expect(page.getByText('可启用', { exact: true })).toBeVisible()

    await page.getByRole('tab', { name: '在线调试' }).click()
    await page.getByLabel('样本 A').fill('求解方程 2x + 3 = 7')
    await page.getByLabel('样本 B').fill('解方程 2x + 3 等于 7')
    await page.getByRole('button', { name: '计算相似度' }).click()
    const result = page.getByRole('region', { name: '试算结果' })
    await expect(result).toBeVisible()
    await expect(result).toContainText('阈值：建议复核 0.6000 · 自动重复 0.7000')
    await expect(page.getByText('仅试算，未修改题库。')).toBeVisible()

    // The fake provider is configured to fail after the first four accepted
    // upstream operations. The UI must surface that distinct failure safely.
    await page.getByRole('button', { name: '计算相似度' }).click()
    await expect(page.getByText('模型服务暂时不可用，请稍后重试。', { exact: true })).toBeVisible()

    // This sixth diagnostic request is stopped by the isolated Redis limiter
    // before any further fake-provider request can be sent.
    await page.getByRole('button', { name: '计算相似度' }).click()
    await expect(page.getByText('请求过于频繁，请稍后重试。', { exact: true })).toBeVisible()

    await page.setViewportSize({ width: 375, height: 844 })
    await page.getByRole('tab', { name: '服务商连接' }).click()
    await expect(page.getByRole('heading', { name: '服务商连接' })).toBeVisible()
    await expect(page.getByRole('heading', { name: 'E2E Fake Provider' })).toBeVisible()
  })

  test('正式PDF与组卷网子任务经真实worker切题、向量化及人工审核，旧快照不漂移', async ({ page, request }, testInfo) => {
    test.setTimeout(120_000)
    const production = await provider(request, 'E2E production primary')
    const embedding = await post<ModelBindingDto>(request, '/settings/model-bindings/question-embedding/drafts', { provider_id: production.id })
    await post(request, `/settings/model-bindings/${embedding.id}/test`, { version: embedding.config_version })
    const purposes = await (await request.get('/api/v1/settings/model-bindings')).json() as ModelBindingPurposeDto[]
    const vector = purposes.find((item) => item.purpose === 'question_embedding')!
    await post(request, `/settings/model-bindings/${embedding.id}/activate`, { version: embedding.config_version,
      expected_generation: vector.generation || 0, expected_active_binding_id: vector.active?.id || null,
      idempotency_key: `e2e-vector-${embedding.id}` })
    const active = await analyzer(request, 'e2e-split-fallback-trigger', true)

    await page.goto('/imports')
    await page.getByRole('button', { name: '新建导入' }).click()
    await page.getByRole('button', { name: 'PDF 文件' }).click()
    await page.getByLabel('选择 PDF 文件').setInputFiles(process.env.E2E_FIXTURE_PDF_PATH!)
    await expect(page.getByRole('radio', { name: '规则切题' })).toBeChecked()
    await page.getByRole('radio', { name: '大模型切题' }).check()
    await expect(page.getByRole('button', { name: '开始导入' })).toBeDisabled()
    await page.getByRole('checkbox', { name: '确认费用及原文传输授权' }).check()
    const submitted = page.waitForResponse((response) => response.request().method() === 'POST' && response.url().endsWith('/imports/file'))
    await page.getByRole('button', { name: '开始导入' }).click()
    const pdf = await (await submitted).json() as FileImportDto
    const job = await finishedJob(request, pdf.job_id)
    expect(job.split_strategy).toBe('llm')
    expect(job.split_usage).toMatchObject({ validated_windows: 1, total_windows: 1, fallback_used: true })
    const evidence = fixture('inspect-job', job.id)!
    expect(evidence.actual_models).toEqual(['e2e-split-fallback-trigger', 'e2e-split-fallback-trigger', 'e2e-split-ok'])
    expect(evidence.candidate_ids).toHaveLength(2)
    expect(evidence.fallback_attempts).toBe(1)

    const reviews = await (await request.get(`/api/v1/reviews?paper_id=${pdf.paper_id}`)).json() as { items: ReviewItemDto[] }
    expect(reviews.items).toHaveLength(2)
    expect(reviews.items.every((item) => item.status === 'review_required')).toBeTruthy()
    await page.goto('/reviews')
    await page.getByRole('button', { name: /Evaluate/ }).click()
    await expect(page.getByText('LLM 来源 · 必须人工确认原文覆盖与答案关联')).toBeVisible()
    await expect(page.locator('[aria-label="来源对照"] math').first()).toBeVisible()
    await expect(page.locator('[aria-label="来源对照"] img')).toHaveCount(1)
    await page.getByRole('button', { name: /查看被忽略的原文/ }).click()
    await expect(page.getByText('Fixture paper instructions.')).toBeVisible()
    await page.screenshot({ path: testInfo.outputPath('llm-review-desktop.png'), fullPage: true })
    await page.setViewportSize({ width: 390, height: 844 })
    await page.getByRole('button', { name: '来源', exact: true }).click()
    await expect(page.getByText('LLM 来源 · 必须人工确认原文覆盖与答案关联')).toBeVisible()
    await page.screenshot({ path: testInfo.outputPath('llm-review-mobile.png'), fullPage: true })
    const sourceCandidate = reviews.items.find((item) => item.question_no === '1')!
    const context = await (await request.get(`/api/v1/question-candidates/${sourceCandidate.id}/review-context`)).json() as ReviewContextDto
    expect(context.candidate.hard_gate_failed).toBeTruthy()
    await post(request, `/question-candidates/${context.candidate.id}/approve`, { version: context.candidate.version })

    // A real Celery discovery task accepts a direct paper URL. Fetch/OCR are
    // local fixtures; all model HTTP, snapshot and publication logic stays real.
    const batch = await post<{ batch_id: string }>(request, '/imports/zjw-batches', {
      urls: ['https://zujuan.xkw.com/gzsx/shijuan/987654321p1.html'], auto_paginate: false,
      ...(await splitSelection(request)),
    })
    fixture('reset-diagnostics')
    const replacement = await analyzer(request, 'e2e-split-ok')
    expect(replacement.id).not.toBe(active.id)
    let child: ImportJobDto | undefined
    await expect.poll(async () => {
      const listing = await (await request.get('/api/v1/imports?page_size=100')).json() as { items: ImportJobDto[] }
      child = listing.items.find((item) => item.batch_id === batch.batch_id)
      return child?.status
    }, { timeout: 60_000 }).toBe('succeeded')
    expect(child?.split_model).toBe('e2e-split-fallback-trigger')
    expect(child?.split_config_version).toBe(active.config_version)
    expect(fixture('inspect-job', child!.id)!.fallback_attempts).toBe(1)

    // The browser sees safe final DOM even for malicious source Markdown.
    await page.goto('/settings/models')
    await page.getByRole('tab', { name: '在线调试' }).click()
    await page.getByRole('button', { name: '大模型切题测试' }).click()
    await page.getByLabel('试卷文本').fill('1. $x^2$ <script>window.__unsafe=1</script> ![remote](https://evil.invalid/pixel)')
    await page.getByRole('button', { name: '试算切题' }).click()
    const preview = page.getByRole('region', { name: '切题试算结果' })
    await expect(preview.getByText('结构校验通过')).toBeVisible()
    await expect(preview.locator('script, img, iframe')).toHaveCount(0)
    await expect(preview.locator('math').first()).toBeVisible()
    expect(await page.evaluate(() => (window as Window & { __unsafe?: number }).__unsafe)).toBeUndefined()
  })

  test('截断与取消不提交候选，重新切题保留旧结果，规则路径不调用LLM', async ({ page, request }) => {
    test.setTimeout(120_000)
    const listing = await (await request.get('/api/v1/imports?page_size=100')).json() as { items: ImportJobDto[] }
    const original = listing.items.find((item) => item.source === 'local_upload' && item.status === 'succeeded')!
    expect(original).toBeTruthy()
    await analyzer(request, 'e2e-split-truncated')
    const failed = await post<ImportJobDto>(request, `/imports/${original.id}/reprocess`, { mode: 'resplit', ...(await splitSelection(request)) })
    const result = await finishedJob(request, failed.id, 'failed')
    expect(result.error_code).toBe('OUTPUT_TRUNCATED')
    expect(fixture('inspect-job', failed.id)!.candidate_ids).toEqual([])
    const retry = await request.post(`/api/v1/imports/${failed.id}/retry`)
    expect(retry.status()).toBe(422)
    await expect(retry.json()).resolves.toMatchObject({ error: { code: 'TASK_NOT_RETRYABLE' } })
    await page.goto('/imports')
    await expect(page.getByText(/未提交部分候选/)).toBeVisible()
    expect(fixture('inspect-job', original.id)!.candidate_ids).toHaveLength(2)

    const slow = await analyzer(request, 'e2e-split-slow')
    const cancelling = await post<ImportJobDto>(request, `/imports/${original.id}/reprocess`, { mode: 'resplit', ...(await splitSelection(request)) })
    await expect.poll(async () => (await (await request.get(`/api/v1/imports/${cancelling.id}`)).json() as ImportJobDto).stage_states.splitting?.status).toBe('running')
    await post(request, `/imports/${cancelling.id}/cancel`, {})
    await finishedJob(request, cancelling.id, 'cancelled')
    expect(fixture('inspect-job', cancelling.id)!.candidate_ids).toEqual([])
    const rule = await post<ImportJobDto>(request, `/imports/${original.id}/reprocess`, { mode: 'resplit', split_strategy: 'rule' })
    expect((await finishedJob(request, rule.id)).split_strategy).toBe('rule')
    expect(fixture('inspect-job', rule.id)!.llm_attempts).toBe(0)
    expect(slow.model_name).toBe('e2e-split-slow')
  })

  test('生产预算耗尽、401及配置撤销均失败关闭，不切换策略或提交部分候选', async ({ page, request }) => {
    test.setTimeout(120_000)
    await analyzer(request, 'e2e-split-budget')
    const selection = await splitSelection(request)
    const response = await request.post('/api/v1/imports/file', { multipart: {
      file: { name: 'budget.pdf', mimeType: 'application/pdf', buffer: readFileSync(process.env.E2E_FIXTURE_BUDGET_PDF_PATH!) },
      split_strategy: selection.split_strategy, llm_cost_acknowledged: String(selection.llm_cost_acknowledged),
      expected_analyzer_generation: String(selection.expected_analyzer_generation),
    } })
    expect(response.status()).toBe(202)
    const submitted = await response.json() as FileImportDto
    const exhausted = await finishedJob(request, submitted.job_id, 'failed')
    expect(exhausted.error_code).toBe('SPLIT_BUDGET_EXHAUSTED')
    expect(exhausted.split_usage!.validated_windows).toBeGreaterThan(0)
    expect(fixture('inspect-job', exhausted.id)!.candidate_ids).toEqual([])
    await page.goto('/imports')
    await expect(page.getByText(/累计预算或尝试次数已用尽/)).toBeVisible()

    const jobs = await (await request.get('/api/v1/imports?page_size=100')).json() as { items: ImportJobDto[] }
    const original = jobs.items.find((item) => item.status === 'succeeded')!
    await analyzer(request, 'e2e-split-401', true)
    const unauthorized = await post<ImportJobDto>(request, `/imports/${original.id}/reprocess`, { mode: 'resplit', ...(await splitSelection(request)) })
    await finishedJob(request, unauthorized.id, 'failed')
    expect(fixture('inspect-job', unauthorized.id)).toMatchObject({ llm_attempts: 1, fallback_attempts: 0, candidate_ids: [] })

    fixture('reset-diagnostics')
    const revisionToRevoke = await analyzer(request, 'e2e-split-ok')
    const revocationSelection = await splitSelection(request)
    const revocation = await request.post('/api/v1/imports/file', { multipart: {
      file: { name: 'revocation.pdf', mimeType: 'application/pdf', buffer: readFileSync(process.env.E2E_FIXTURE_REVOCATION_PDF_PATH!) },
      split_strategy: 'llm', llm_cost_acknowledged: 'true', expected_analyzer_generation: String(revocationSelection.expected_analyzer_generation),
    } })
    expect(revocation.status()).toBe(202)
    const revoked = await revocation.json() as FileImportDto
    await expect.poll(async () => (await (await request.get(`/api/v1/imports/${revoked.job_id}`)).json() as ImportJobDto).stage).toBe('mineru')
    const primary = await provider(request, 'E2E production primary')
    // Active bindings are correctly protected from the ordinary disable API.
    const protectedDisable = await request.post(`/api/v1/settings/model-providers/${primary.id}/disable`, { data: { version: primary.version } })
    expect(protectedDisable.status()).toBe(409)
    // Simulate the documented privileged revision-revocation state only in the
    // guarded disposable DB; there is no production test API for this action.
    fixture('revoke-revision', revisionToRevoke.provider_revision_id)
    await finishedJob(request, revoked.job_id, 'failed')
    expect(fixture('inspect-job', revoked.job_id)).toMatchObject({ llm_attempts: 0, candidate_ids: [] })
  })

  test('监控读取真实调用口径、稳定分页及关联任务，并仅在当前标签轮询', async ({ page, request }, testInfo) => {
    test.setTimeout(90_000)
    for (const endpoint of ['model-metrics', 'model-call-attempts']) {
      const denied = await request.get(`http://127.0.0.1:8000/api/v1/settings/${endpoint}`, { headers: { Authorization: `Bearer ${createRegularUserToken()}` } })
      expect(denied.status()).toBe(403)
    }
    const firstPage = await (await request.get('/api/v1/settings/model-call-attempts?window=7d&purpose=llm_analyzer&limit=1')).json() as ModelCallPageDto
    expect(firstPage.items).toHaveLength(1)
    expect(firstPage.next_cursor).toBeTruthy()
    const nextQuery = new URLSearchParams({ window: '7d', purpose: 'llm_analyzer', limit: '1', cursor: firstPage.next_cursor! })
    const secondPage = await (await request.get(`/api/v1/settings/model-call-attempts?${nextQuery}`)).json() as ModelCallPageDto
    expect(secondPage.items[0].attempt_id).not.toBe(firstPage.items[0].attempt_id)
    expect(secondPage.window_end).toBe(firstPage.window_end)

    const timestamps: number[] = []
    const isMetrics = (url: string) => new URL(url).pathname === '/api/v1/settings/model-metrics'
    page.on('request', (value) => { if (isMetrics(value.url())) timestamps.push(Date.now()) })
    await page.setViewportSize({ width: 1280, height: 900 })
    await page.goto('/settings/models')
    await expect(page.getByRole('tab', { name: '模型用途' })).toBeVisible()
    expect(timestamps).toHaveLength(0)
    const initialResponse = page.waitForResponse((value) => isMetrics(value.url()))
    await page.getByRole('tab', { name: '监控与审计' }).click()
    const payload = await (await initialResponse).json() as ModelMetricsDto
    const production = payload.groups.find((group) => group.call_kind === 'production_split')!
    expect(production.attempts).toBeGreaterThan(production.logical_calls)
    expect(production.succeeded_calls).toBeGreaterThan(0)
    expect(production.input_tokens).toBeNull()
    expect(production.output_tokens).toBeNull()
    await expect(page.getByRole('region', { name: '模型调用指标' })).toBeVisible()
    await expect(page.getByRole('table', { name: '模型调用流水' }).getByText('e2e-split-ok', { exact: true }).first()).toBeVisible()
    // The development server runs React Strict Mode's mount/cleanup/remount.
    // The cancelled initial fetch is still a browser request event; measure
    // the periodic tick from the last settled mount, not between those events.
    const initialRequests = timestamps.length
    const lastInitialRequest = timestamps.at(-1)!
    await page.waitForRequest((value) => isMetrics(value.url()), { timeout: 22_000 })
    const periodicIntervalMs = timestamps.at(-1)! - lastInitialRequest
    expect(periodicIntervalMs).toBeGreaterThanOrEqual(14_000)
    await testInfo.attach('metrics-polling-timing', { body: JSON.stringify({ initialRequests, periodicIntervalMs }), contentType: 'application/json' })

    await page.getByRole('combobox', { name: '统计窗口' }).selectOption('7d')
    const filtered = page.waitForResponse((value) => isMetrics(value.url()) && new URL(value.url()).searchParams.get('purpose') === 'llm_analyzer')
    await page.getByRole('combobox', { name: '模型用途筛选' }).selectOption('llm_analyzer')
    expect((await (await filtered).json() as ModelMetricsDto).groups.every((group) => group.purpose === 'llm_analyzer')).toBeTruthy()
    await expect(page.getByRole('region', { name: '变更记录' })).toContainText('切题大模型 · 配置版本')
    await expect(page.getByRole('region', { name: '变更记录' })).toContainText('已启用')
    await expect(page.getByRole('region', { name: '变更记录' })).not.toContainText('已入库')
    await page.screenshot({ path: testInfo.outputPath('model-metrics-desktop.png'), fullPage: true })
    await page.getByRole('button', { name: /^查看关联任务 / }).first().click()
    const dialog = page.getByRole('dialog', { name: '关联导入任务' })
    await expect(dialog.getByText(/只读快照/)).toBeVisible()
    await expect(dialog.getByRole('list', { name: '处理阶段' })).toBeVisible()
    await dialog.getByRole('button', { name: '关闭', exact: true }).click()

    await page.setViewportSize({ width: 390, height: 844 })
    await page.getByRole('heading', { name: '调用监控', exact: true }).scrollIntoViewIfNeeded()
    await expect(page.getByRole('region', { name: '模型调用指标' })).toBeVisible()
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBeTruthy()
    await page.screenshot({ path: testInfo.outputPath('model-metrics-mobile.png'), fullPage: true })
    await page.getByRole('combobox', { name: '模型用途筛选' }).selectOption('mineru_ocr')
    await expect(page.getByText('暂无调用记录', { exact: true })).toBeVisible()
    await page.getByRole('tab', { name: '服务商连接' }).click()
    await expect(page.waitForRequest((value) => isMetrics(value.url()), { timeout: 16_000 })).rejects.toThrow(/Timeout/)
  })
})
