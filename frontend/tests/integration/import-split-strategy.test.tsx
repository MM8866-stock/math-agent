import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'

import { NewImportDialog } from '@/features/imports/NewImportDialog'
import { ImportCenter } from '@/features/imports/ImportCenter'
import { JobTimeline } from '@/features/imports/JobTimeline'
import { SourceViewer } from '@/features/reviews/SourceViewer'
import type { ImportJobDto, ReviewContextDto } from '@/lib/api'
import { server } from '../msw/server'

const BASE = 'http://localhost:3000/api/v1'
let generation = 3
const options = () => ({ default_strategy: 'rule', strategies: [
  { value: 'rule', available: true, reason_code: null },
  { value: 'llm', available: true, reason_code: null },
], analyzer: { model_name: 'split-model', config_version: 2, generation,
  provider_name: '主服务商', fallback_provider_name: '备用服务商', fallback_model_name: 'backup-model' },
limits: { input_tokens: 8192, output_tokens: 4096, job_units: 100000, batch_units: 300000,
  actor_daily_units: 500000, global_daily_units: 2000000, window_deadline_ms: 60000,
  job_runtime_ms: 900000, max_windows: 20, max_questions: 500, max_attempts: 3,
  core_tokens: 5000, context_tokens: 1000, boundary_replans: 1 } })

const job: ImportJobDto = { id: 'job-1', batch_id: 'batch-1', paper_id: 'paper-1',
  paper_title: '策略测试卷', source: 'local_upload', status: 'failed', stage: 'splitting', progress: 0.4,
  error_code: 'SPLIT_BUDGET_EXHAUSTED', created_at: '2026-09-12T00:00:00Z',
  started_at: null, finished_at: null, retry_count: 0, cancel_requested: false,
  stage_states: { splitting: { status: 'failed', error: { retryable: false } } },
  split_strategy: 'llm', split_model: 'split-model', split_config_version: 2,
  split_usage: { validated_windows: 2, total_windows: 4, consumed_units: 12345,
    limit_units: 100000, runtime_ms: 1000, runtime_limit_ms: 900000, fallback_used: true } }

beforeEach(() => {
  generation = 3
  server.use(http.get(`${BASE}/imports/split-options`, () => HttpResponse.json(options())))
})
afterEach(() => vi.unstubAllEnvs())

it('requires explicit LLM authorization and submits the displayed generation for a PDF', async () => {
  let submitted = ''
  server.use(http.post(`${BASE}/imports/file`, async ({ request }) => {
    // Inspect the real multipart wire body: Node's undici File brand differs
    // from jsdom's File, so request.formData() fails before parsing our fields.
    submitted = await request.text()
    return HttpResponse.json({ duplicate: false, job_id: 'j', paper_id: 'p' })
  }))
  const user = userEvent.setup()
  render(<NewImportDialog open />)
  await user.click(screen.getByRole('button', { name: 'PDF 文件' }))
  await user.upload(screen.getByLabelText('选择 PDF 文件'), new File(['pdf'], 'paper.pdf', { type: 'application/pdf' }))
  expect(screen.getByRole('radio', { name: '规则切题' })).toBeChecked()
  await user.click(await screen.findByRole('radio', { name: '大模型切题' }))
  expect(screen.getByRole('button', { name: '开始导入' })).toBeDisabled()
  expect(screen.getByText(/备用服务商/)).toBeVisible()
  await user.click(screen.getByRole('checkbox', { name: /确认费用/ }))
  await user.click(screen.getByRole('button', { name: '开始导入' }))
  await waitFor(() => expect(submitted).toContain('name="split_strategy"\r\n\r\nllm'))
  expect(submitted).toContain('name="expected_analyzer_generation"\r\n\r\n3')
  expect(submitted).toContain('name="llm_cost_acknowledged"\r\n\r\ntrue')
})

it('preserves input on generation conflict and requires renewed authorization', async () => {
  const requests: Record<string, unknown>[] = []
  server.use(http.post(`${BASE}/imports/zjw-batches`, async ({ request }) => {
    requests.push(await request.json() as Record<string, unknown>)
    generation = 4
    return HttpResponse.json({ error: { code: 'VERSION_CONFLICT', message: 'private upstream detail' } }, { status: 409 })
  }))
  const user = userEvent.setup()
  render(<NewImportDialog open />)
  await user.type(screen.getByLabelText('组卷网链接'), 'https://zujuan.xkw.com/gzsx/shijuan/123p1.html')
  await user.click(await screen.findByRole('radio', { name: '大模型切题' }))
  await user.click(screen.getByRole('checkbox', { name: /确认费用/ }))
  await user.click(screen.getByRole('button', { name: '开始导入' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('重新确认')
  expect(screen.getByLabelText('组卷网链接')).toHaveValue('https://zujuan.xkw.com/gzsx/shijuan/123p1.html')
  await waitFor(() => expect(screen.getByRole('checkbox', { name: /确认费用/ })).not.toBeChecked())
  expect(screen.getByRole('button', { name: '开始导入' })).toBeDisabled()
  expect(requests).toHaveLength(1)
  await user.click(screen.getByRole('checkbox', { name: /确认费用/ }))
  await user.click(screen.getByRole('button', { name: '开始导入' }))
  await waitFor(() => expect(requests).toHaveLength(2))
  expect(requests[1].expected_analyzer_generation).toBe(4)
  expect(screen.queryByText('private upstream detail')).not.toBeInTheDocument()
})

it('never remembers LLM authorization after closing a form', async () => {
  const user = userEvent.setup()
  const view = render(<NewImportDialog open />)
  await user.click(await screen.findByRole('radio', { name: '大模型切题' }))
  await user.click(screen.getByRole('checkbox', { name: /确认费用/ }))
  view.rerender(<NewImportDialog open={false} />)
  view.rerender(<NewImportDialog open />)
  expect(screen.getByRole('radio', { name: '规则切题' })).toBeChecked()
  expect(screen.queryByRole('checkbox', { name: /确认费用/ })).not.toBeInTheDocument()
  expect(localStorage.length).toBe(0)
})

it('does not offer the LLM strategy to a regular user', async () => {
  vi.stubEnv('NEXT_PUBLIC_CURRENT_USER_ROLE', 'user')
  render(<NewImportDialog open />)
  expect(screen.getByRole('radio', { name: '规则切题' })).toBeChecked()
  expect(screen.queryByRole('radio', { name: '大模型切题' })).not.toBeInTheDocument()
})

it('reprocesses with fresh explicit selection while failed budgets have no retry button', async () => {
  let submitted: Record<string, unknown> | null = null
  server.use(
    http.get(`${BASE}/imports`, () => HttpResponse.json({ items: [job], total: 1, page: 1, page_size: 20 })),
    http.get(`${BASE}/imports/job-1`, () => HttpResponse.json(job)),
    http.post(`${BASE}/imports/job-1/reprocess`, async ({ request }) => {
      submitted = await request.json() as Record<string, unknown>
      return HttpResponse.json({ ...job, id: 'new-job' })
    }),
  )
  const user = userEvent.setup()
  render(<ImportCenter />)
  const detail = await screen.findByRole('region', { name: '任务详情' })
  expect(within(detail).queryByRole('button', { name: '重试失败阶段' })).not.toBeInTheDocument()
  await user.click(within(detail).getByRole('button', { name: '重新切题' }))
  const dialog = await screen.findByRole('dialog', { name: '重新切题？' })
  expect(within(dialog).getByRole('radio', { name: '规则切题' })).toBeChecked()
  await user.click(await within(dialog).findByRole('radio', { name: '大模型切题' }))
  await user.click(within(dialog).getByRole('checkbox', { name: /确认费用/ }))
  await user.click(within(dialog).getByRole('button', { name: '确认重新切题' }))
  await waitFor(() => expect(submitted).toEqual({ mode: 'resplit', split_strategy: 'llm', llm_cost_acknowledged: true, expected_analyzer_generation: 3 }))
})

it('shows verified progress, cumulative usage and actual fallback without implying partial success', () => {
  render(<JobTimeline job={job} />)
  expect(screen.getByText('大模型切题')).toBeVisible()
  expect(screen.getByText(/已验证窗口 2 \/ 4/)).toBeVisible()
  expect(screen.getByText(/12,345 \/ 100,000/)).toBeVisible()
  expect(screen.getByText(/已使用授权备用/)).toBeVisible()
  expect(screen.getByText(/未提交部分候选/)).toBeVisible()
})

it('provides ignored source ranges and a safe formula preview in review', async () => {
  const context: ReviewContextDto = { candidate: { id: 'candidate', status: 'review_required',
    question_type: 'unknown', stem_text: 'x', options_json: null, answer_text: null, solution_text: null,
    formulas: null, figures: null, content_fingerprint: 'a'.repeat(64), embedding_status: 'ready', version: 1,
    hard_gate_failed: true, duplicate_of_question_id: null, split_evidence: { strategy: 'llm',
      content_markdown: '$x^2$ <script>alert(1)</script>', excluded_ranges: [{ start: 0, end: 6, reason: 'unclassified' }],
      unmatched_answer_ranges: [{ start: 20, end: 26, question_no: null }] } },
    paper: { id: 'paper', paper_title: '来源测试', standard_file_id: null }, formal_question: null,
    source: { page_range: null, block_ids: null, markdown_span: { start: 6, end: 20 } }, relation_id: null }
  server.use(http.get(`${BASE}/question-candidates/candidate/split-evidence`, () => HttpResponse.json({
    items: [{ start: 0, end: 6, reason: 'unclassified', text: '<img src="https://evil.test/p"> 被忽略原文' }],
    total: 1, page: 1, page_size: 20,
  })))
  const user = userEvent.setup()
  const { container } = render(<SourceViewer context={context} />)
  expect(screen.getByText(/LLM 来源/)).toBeVisible()
  expect(container.querySelector('math')).not.toBeNull()
  expect(container.querySelector('script')).toBeNull()
  await user.click(screen.getByRole('button', { name: /查看被忽略的原文/ }))
  expect(await screen.findByText(/被忽略原文/)).toBeVisible()
  expect(container.querySelector('img')).toBeNull()
})

it('keeps retry payload empty and preserves the original strategy instead of offering a new model', async () => {
  const retryable = { ...job, error_code: 'UPSTREAM_TIMEOUT', stage_states: { splitting: { status: 'failed', error: { retryable: true } } } }
  let body: string | null = null
  server.use(
    http.get(`${BASE}/imports`, () => HttpResponse.json({ items: [retryable], total: 1, page: 1, page_size: 20 })),
    http.get(`${BASE}/imports/job-1`, () => HttpResponse.json(retryable)),
    http.post(`${BASE}/imports/job-1/retry`, async ({ request }) => { body = await request.text(); return HttpResponse.json(retryable) }),
  )
  const user = userEvent.setup()
  render(<ImportCenter />)
  await user.click(await screen.findByRole('button', { name: '重试失败阶段' }))
  const dialog = screen.getByRole('dialog', { name: '重试失败阶段？' })
  expect(within(dialog).queryByRole('radio')).not.toBeInTheDocument()
  await user.click(within(dialog).getByRole('button', { name: '确认重试' }))
  await waitFor(() => expect(body).toBe(''))
})

it('shows the actual old strategy for a duplicate PDF and provides explicit resplitting', async () => {
  server.use(
    http.get(`${BASE}/imports`, () => HttpResponse.json({ items: [], total: 0, page: 1, page_size: 20 })),
    http.post(`${BASE}/imports/file`, () => HttpResponse.json({ duplicate: true, batch_id: 'b', paper_id: 'paper-1',
      job_id: 'job-1', paper_title: '已存在试卷', job_status: 'succeeded', polling_url: '', split_strategy: 'rule' })),
  )
  const user = userEvent.setup()
  render(<ImportCenter />)
  await user.click(await screen.findByRole('button', { name: '新建导入' }))
  await user.click(screen.getByRole('button', { name: 'PDF 文件' }))
  await user.upload(screen.getByLabelText('选择 PDF 文件'), new File(['pdf'], 'paper.pdf', { type: 'application/pdf' }))
  await user.click(await screen.findByRole('radio', { name: '大模型切题' }))
  await user.click(screen.getByRole('checkbox', { name: /确认费用/ }))
  await user.click(screen.getByRole('button', { name: '开始导入' }))
  expect(await screen.findByText(/实际保留策略：规则切题；本次未执行新的切题模型/)).toBeVisible()
  expect(screen.getByRole('button', { name: '更换策略并重新切题' })).toBeEnabled()
})
