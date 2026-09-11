import { expect, test, type Page } from '@playwright/test'


const BASE = 'http://localhost:3000/api/v1'
const listUrl = 'https://zujuan.xkw.com/gzsx/shijuan/?grade=10'

test.beforeEach(async ({ page }) => {
  await page.route(`${BASE}/imports/split-options`, async (route) => route.fulfill({ json: {
    default_strategy: 'rule',
    strategies: [{ value: 'rule', available: true, reason_code: null }, { value: 'llm', available: false, reason_code: 'LLM_IMPORT_SPLIT_DISABLED' }],
    analyzer: null,
    limits: null,
  } }))
  await page.route(`${BASE}/settings/model-bindings/llm`, async (route) => route.fulfill({ json:
    ['llm_analyzer', 'llm_auditor'].map((purpose) => ({ purpose, mode: 'legacy', generation: 0, active: null, ready: null, draft: null, versions: [] })),
  }))
  await page.route(`${BASE}/settings/mineru-status`, async (route) => route.fulfill({ json: {
    purpose: 'mineru_ocr', read_only: true, source: 'deployment', configured: false, status: 'not_configured',
  } }))
})

async function mockEmptyImports(page: Page) {
  await page.route(`${BASE}/imports?**`, async (route) => {
    await route.fulfill({ json: { items: [], total: 0, page: 1, page_size: 20 } })
  })
}

test('Zujuan list import shows automatic pagination and duplicate skip results', async ({ page }) => {
  await mockEmptyImports(page)
  await page.route(`${BASE}/imports/zjw-batches`, async (route) => {
    await route.fulfill({
      status: 202,
      json: {
        batch_id: 'batch-1',
        status: 'running',
        scanned_pages: 0,
        discovered: 0,
        new: 0,
        skipped: 0,
        restricted: 0,
        reason: null,
        cancel_requested: false,
        polling_url: '/api/v1/imports/batches/batch-1',
        dispatch_pending: false,
      },
    })
  })
  await page.route(`${BASE}/imports/batches/batch-1`, async (route) => {
    await route.fulfill({
      json: {
        batch_id: 'batch-1',
        status: 'completed',
        scanned_pages: 3,
        discovered: 8,
        new: 6,
        skipped: 2,
        restricted: 0,
        reason: null,
        cancel_requested: false,
        polling_url: '/api/v1/imports/batches/batch-1',
        dispatch_pending: false,
      },
    })
  })

  await page.goto('/imports')
  await page.getByRole('button', { name: '新建导入' }).click()
  await page.getByLabel('组卷网链接').fill(listUrl)
  await expect(page.getByLabel('自动翻页')).toBeChecked()
  await page.getByRole('button', { name: '开始导入' }).click()

  const progress = page.getByRole('region', { name: '组卷网自动采集进度' })
  await expect(progress.getByText('自动采集已完成')).toBeVisible()
  await expect(progress.getByText('已扫描', { exact: true }).locator('..')).toContainText('3 页')
  await expect(progress.getByText('发现', { exact: true }).locator('..')).toContainText('8 张')
  await expect(progress.getByText('新增', { exact: true }).locator('..')).toContainText('6 张')
  await expect(progress.getByText('跳过', { exact: true }).locator('..')).toContainText('2 张')
})

test('routes active, provisional and required questions to their approved views', async ({ page }) => {
  const active = question('question-active', '自动入库题目', 'active', 10001)
  const provisional = question('question-provisional', '建议复核题目', 'provisional', 10002)
  await page.route(`${BASE}/questions?**`, async (route) => {
    await route.fulfill({ json: { items: [active, provisional], total: 2, page: 1, page_size: 20 } })
  })
  await page.goto('/questions')
  await expect(page.getByRole('heading', { name: '自动入库题目' })).toBeVisible()
  await expect(page.getByRole('heading', { name: '建议复核题目' })).toBeVisible()
  await expect(page.getByRole('link', { name: /自动入库题目/ })).toContainText('已入库')
  await expect(page.getByRole('link', { name: /建议复核题目/ })).toContainText('建议复核')

  const requiredItem = reviewItem('candidate-required', 'required', '必须人工确认题目')
  const provisionalItem = reviewItem('candidate-provisional', 'provisional', '可选复核题目')
  await page.route(`${BASE}/reviews?**`, async (route) => {
    await route.fulfill({ json: { items: [requiredItem, provisionalItem], total: 2, page: 1, page_size: 20 } })
  })
  await page.route(`${BASE}/question-candidates/*/review-context`, async (route) => {
    const candidateId = route.request().url().split('/').at(-2) || 'candidate-required'
    await route.fulfill({ json: reviewContext(candidateId) })
  })
  await page.goto('/reviews')
  const mobileQueueTab = page.getByRole('button', { name: '队列' })
  if (await mobileQueueTab.isVisible()) await mobileQueueTab.click()
  await expect(page.getByText('必须审核 · 1')).toBeVisible()
  await expect(page.getByText('建议复核 · 1')).toBeVisible()
  if (await mobileQueueTab.isVisible()) await page.getByRole('button', { name: '编辑' }).click()
  await expect(page.getByLabel('候选题编辑')).toBeVisible()
  await expect(page.getByText('审核解析正文')).not.toBeVisible()
})

test('keeps one formal question linked to every source paper and raw question number', async ({ page }) => {
  await page.route(`${BASE}/questions/question-shared`, async (route) => route.fulfill({ json: question('question-shared', '跨试卷共享题目', 'active', 10231) }))
  await page.route(`${BASE}/questions/question-shared/papers`, async (route) => route.fulfill({ json: { items: [
    paperRelation('paper-xuhui', '2026年徐汇期末', '12'),
    paperRelation('paper-huangpu', '2026年黄浦期末', '8'),
  ] } }))
  await page.route(`${BASE}/questions/question-shared/duplicate-candidates`, async (route) => route.fulfill({ json: { items: [] } }))

  await page.goto('/questions/question-shared')
  await expect(page.getByText('2026年徐汇期末')).toBeVisible()
  await expect(page.getByText('2026年黄浦期末')).toBeVisible()
  await expect(page.getByText('原卷题号 12')).toBeVisible()
  await expect(page.getByText('原卷题号 8')).toBeVisible()
})

test('administrator can resplit a paper and delete a historical result', async ({ page }) => {
  const job = importJob('job-current')
  let resplitRequested = false
  let historyDeleted = false
  await page.route(`${BASE}/imports?**`, async (route) => route.fulfill({ json: { items: [job], total: 1, page: 1, page_size: 20 } }))
  await page.route(`${BASE}/imports/job-current`, async (route) => route.fulfill({ json: job }))
  await page.route(`${BASE}/imports/job-current/reprocess`, async (route) => {
    resplitRequested = (await route.request().postDataJSON()).mode === 'resplit'
    await route.fulfill({ json: { ...job, id: 'job-resplit', status: 'queued', stage: 'splitting', progress: 0 } })
  })
  await page.goto('/imports')
  await page.getByRole('button', { name: '重新切题' }).click()
  await page.getByRole('button', { name: '确认重新切题' }).click()
  await expect.poll(() => resplitRequested).toBe(true)
  await expect(page.getByText('已创建重新切题任务。')).toBeVisible()

  const paper = paperDto()
  await page.route(`${BASE}/papers/paper-1`, async (route) => route.fulfill({ json: paper }))
  await page.route(`${BASE}/papers/paper-1/questions`, async (route) => route.fulfill({ json: { items: [] } }))
  await page.route(`${BASE}/papers/paper-1/processing-history`, async (route) => route.fulfill({ json: { items: [
    historyItem('job-current', true, 'succeeded'),
    historyItem('job-old', false, 'failed'),
  ] } }))
  await page.route(`${BASE}/papers/paper-1/audit-events`, async (route) => route.fulfill({ json: { items: [] } }))
  await page.route(`${BASE}/import-jobs/job-old/result`, async (route) => {
    historyDeleted = true
    await route.fulfill({ json: { deleted: { artifacts: 2 } } })
  })
  await page.goto('/papers/paper-1')
  await page.getByRole('tab', { name: '处理记录' }).click()
  await expect(page.getByText('处理失败')).toBeVisible()
  await page.getByRole('button', { name: '删除结果' }).click()
  await page.getByRole('button', { name: '确认删除结果' }).click()
  await expect.poll(() => historyDeleted).toBe(true)
  await expect(page.getByText('处理失败')).not.toBeVisible()
})

test('embedding rebuild keeps the old version active and switches after completion', async ({ page }) => {
  const provider = providerDto()
  const oldBinding = binding('binding-old', 1, 'active', 'Qwen/Qwen3-Embedding-8B')
  const newBinding = binding('binding-new', 2, 'ready', 'Qwen/Qwen3-Embedding-8B')
  let switched = false
  let latestRebuild: ReturnType<typeof rebuild> | null = null
  await page.route(`${BASE}/settings/model-providers`, async (route) => route.fulfill({ json: [provider] }))
  await page.route(`${BASE}/settings/model-bindings`, async (route) => route.fulfill({ json: [{
    purpose: 'question_embedding',
    mode: 'managed',
    generation: switched ? 2 : 1,
    active: switched ? { ...newBinding, status: 'active', enabled: true } : oldBinding,
    ready: switched ? null : newBinding,
    draft: null,
    versions: switched ? [{ ...oldBinding, status: 'retired', enabled: false }, { ...newBinding, status: 'active', enabled: true }] : [newBinding, oldBinding],
    latest_rebuild: latestRebuild,
  }] }))
  await page.route(`${BASE}/settings/model-bindings/binding-new/activate`, async (route) => {
    latestRebuild = rebuild('running', 0.5)
    await route.fulfill({ status: 202, json: {
      binding_id: 'binding-new', activated: false, rebuild: latestRebuild,
    } })
  })
  await page.route(`${BASE}/settings/embedding-rebuilds/rebuild-1`, async (route) => {
    switched = true
    latestRebuild = rebuild('completed', 1)
    await route.fulfill({ json: latestRebuild })
  })

  await page.goto('/settings/models')
  await page.getByRole('button', { name: '启用配置' }).click()
  await page.getByRole('button', { name: '确认启用' }).click()
  await expect(page.getByText('重新向量化')).toBeVisible()
  await expect(page.getByText('Qwen/Qwen3-Embedding-8B · 配置版本 2')).toBeVisible()
  await expect(page.getByRole('button', { name: '清理旧向量' })).toBeVisible()
})

test('normal users are sent to the unified settings denial view', async ({ page }) => {
  await page.goto('/forbidden')
  await expect(page.getByRole('heading', { name: '权限不足' })).toBeVisible()
  await expect(page.getByText('当前账号无法访问此页面。如需修改全局设置，请联系管理员。')).toBeVisible()
})

function question(id: string, stem: string, qualityStatus: string, number: number) {
  return { id, question_number: number, question_type: 'choice', stem_text: stem, quality_status: qualityStatus, subject: 'math', stage: 'high_school', grade: 'grade_10', difficulty_score: null, difficulty_label: null, paper_count: 2, version: 1, created_at: '2026-07-14T00:00:00Z', updated_at: '2026-07-14T00:00:00Z', options_json: { A: '1', B: '2' }, answer_text: 'A', solution_text: '解析正文', formulas: null, figures: null, content_fingerprint: 'a'.repeat(64), knowledge_points: [] }
}

function reviewItem(id: string, route: 'required' | 'provisional', stem: string) {
  return { id, review_route: route, status: route === 'required' ? 'review_required' : 'approved', question_type: 'choice', stem_text: stem, question_no: route === 'required' ? '12' : '13', paper_id: 'paper-1', paper_title: '2026年徐汇期末', question_id: route === 'required' ? null : 'question-provisional', quality_status: route === 'required' ? null : 'provisional', version: 1 }
}

function reviewContext(candidateId: string) {
  return { candidate: { id: candidateId, status: 'review_required', question_type: 'choice', stem_text: '必须人工确认题目', options_json: { A: '1', B: '2' }, answer_text: 'A', solution_text: '审核解析正文', formulas: null, figures: null, content_fingerprint: 'b'.repeat(64), embedding_status: 'ready', version: 1, hard_gate_failed: true, duplicate_of_question_id: null, question_no: '12', page_range: { start: 1, end: 1 }, markdown_span: { start: 0, end: 20 }, block_ids: ['block-1'], split_evidence: { content_markdown: '## 12\n必须人工确认题目', hard_gate_reasons: ['missing_options'] }, duplicate_evidence: null }, paper: { id: 'paper-1', paper_title: '2026年徐汇期末', standard_file_id: null }, formal_question: null, source: { page_range: { start: 1, end: 1 }, markdown_span: { start: 0, end: 20 }, block_ids: ['block-1'] }, relation_id: null }
}

function paperRelation(paperId: string, paperTitle: string, questionNo: string) {
  return { paper_id: paperId, paper_title: paperTitle, source_order: 1, question_no: questionNo, source_citation: paperTitle, exam_year: 2026, region: paperTitle.includes('徐汇') ? '徐汇' : '黄浦', exam_type: '期末' }
}

function importJob(id: string) {
  return { id, batch_id: 'batch-1', paper_id: 'paper-1', paper_title: '2026年徐汇期末', source: 'zjw', status: 'succeeded', stage: 'routing', progress: 1, error_code: null, created_at: '2026-07-14T00:00:00Z', started_at: '2026-07-14T00:01:00Z', finished_at: '2026-07-14T00:02:00Z', retry_count: 0, cancel_requested: false, stage_states: { preparing_pdf: { status: 'succeeded' }, mineru: { status: 'succeeded' }, splitting: { status: 'succeeded' }, embedding: { status: 'succeeded' }, deduplicating: { status: 'succeeded' }, routing: { status: 'succeeded' } } }
}

function paperDto() {
  return { id: 'paper-1', paper_title: '2026年徐汇期末', source_provider: 'zjw', subject: 'math', stage: 'high_school', grade: 'grade_10', semester: null, exam_year: 2026, region: '徐汇', exam_type: '期末', source_citation: '2026年徐汇期末', question_count: 20, current_result_job_id: 'job-current', version: 1, created_at: '2026-07-14T00:00:00Z', updated_at: '2026-07-14T00:00:00Z', source_info: null }
}

function historyItem(id: string, current: boolean, status: string) {
  return { id, job_type: 'initial_import', status, stage: 'routing', progress: status === 'succeeded' ? 1 : 0.5, error_code: status === 'failed' ? 'SPLIT_FAILED' : null, parent_job_id: null, is_current_result: current, started_at: '2026-07-14T00:00:00Z', finished_at: '2026-07-14T00:01:00Z', created_at: '2026-07-14T00:00:00Z' }
}

function providerDto() {
  return { id: 'provider-1', name: '硅基流动', provider_type: 'siliconflow', api_url: 'https://api.siliconflow.cn/v1', enabled: true, has_api_key: true, key_mask: '****1234', connection_status: 'succeeded', last_connection_tested_at: '2026-07-14T00:00:00Z', version: 1, created_at: '2026-07-14T00:00:00Z', updated_at: '2026-07-14T00:00:00Z' }
}

function binding(id: string, version: number, status: string, modelName: string) {
  return { id, purpose: 'question_embedding', provider_id: 'provider-1', model_name: modelName, parameters: { dimension: 1024, encoding_format: 'float', batch_size: 16, max_concurrency: 2, timeout_seconds: 60, max_attempts: 3, max_input_tokens: 8192, batch_token_budget: 24000, vector_text_version: 'question-v1', api_path: '/embeddings' }, config_version: version, status, namespace_state: 'trusted', enabled: status === 'active', created_at: '2026-07-14T00:00:00Z', updated_at: '2026-07-14T00:00:00Z' }
}

function rebuild(status: string, progress: number) {
  return { id: 'rebuild-1', old_binding_id: 'binding-old', new_binding_id: 'binding-new', status, total_count: 10, processed_count: Math.round(progress * 10), failed_count: 0, progress, current_error: null, cancel_requested: false, retry_count: 0, started_at: '2026-07-14T00:00:00Z', completed_at: status === 'completed' ? '2026-07-14T00:01:00Z' : null }
}
