import { act, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { beforeEach, expect, it } from 'vitest'

import { ModelServiceSettings } from '@/features/settings/ModelServiceSettings'
import type { LlmBindingDto } from '@/lib/api'
import { server } from '../msw/server'

const BASE = 'http://localhost:3000/api/v1'
const jobId = '00000000-0000-0000-0000-000000000101'
const id = (value: number) => `00000000-0000-0000-0000-${String(value).padStart(12, '0')}`
const row = (value: number) => ({
  attempt_id: id(value), logical_call_id: id(value + 100), purpose: 'llm_analyzer', call_kind: 'production_split',
  binding_id: id(300), revision_id: id(301), model: 'backup-model', operation: 'production_split', status: 'succeeded',
  logical_status: 'succeeded', duration_ms: 20, token_usage: 30, usage_estimated: false,
  fallback_reason: 'primary_timeout', task_id: jobId, created_at: new Date(Date.now() - 1000).toISOString(),
})
function metrics() {
  const end = new Date()
  return {
    window: '24h', purpose: null, generated_at: end.toISOString(), window_end: end.toISOString(),
    window_start: new Date(end.getTime() - 86_400_000).toISOString(),
    groups: [{ purpose: 'llm_analyzer', call_kind: 'production_split', logical_calls: 3, completed_calls: 2,
      succeeded_calls: 1, failed_calls: 1, cancelled_calls: 0, rejected_calls: 1, unknown_outcome_calls: 1,
      attempts: 4, success_rate: 0.5, avg_duration_ms: 30, p95_duration_ms: 80, total_tokens: 80,
      input_tokens: null, output_tokens: null, known_usage_count: 3, unknown_usage_count: 1, estimated_usage_count: 1 }],
    recent_calls: [row(1), { ...row(2), logical_call_id: id(101), model: 'primary-model', status: 'upstream_http_5xx', token_usage: null, usage_estimated: true, fallback_reason: null },
      { ...row(3), logical_status: 'unknown', token_usage: 50, usage_estimated: true },
      { ...row(4), logical_status: 'failed', status: 'upstream_http_4xx', token_usage: 0 }],
    next_cursor: null as string | null,
    tasks: [{ task_id: jobId, logical_calls: 3, attempts: 4, total_tokens: 80, unknown_usage_count: 1, estimated_usage_count: 1, last_call_at: end.toISOString() }],
  }
}

beforeEach(() => {
  Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' })
  server.use(
    http.get(`${BASE}/settings/model-providers`, () => HttpResponse.json([])),
    http.get(`${BASE}/settings/model-bindings`, () => HttpResponse.json([])),
    http.get(`${BASE}/settings/model-bindings/llm`, () => HttpResponse.json([])),
    http.get(`${BASE}/settings/mineru-status`, () => HttpResponse.json({ purpose: 'mineru_ocr', read_only: true, source: 'deployment', configured: false, status: 'not_configured' })),
    http.get(`${BASE}/settings/model-metrics`, () => HttpResponse.json(metrics())),
  )
})

async function openMetrics() {
  const user = userEvent.setup()
  render(<ModelServiceSettings />)
  await user.click(await screen.findByRole('tab', { name: '监控与审计' }))
  await screen.findByRole('region', { name: '模型调用指标' })
  return user
}

it('separates logical calls, actual attempts, unknown outcomes and partial usage', async () => {
  await openMetrics()
  const kpis = screen.getByRole('region', { name: '模型调用指标' })
  expect(within(kpis).getByText('逻辑调用', { selector: 'dt' }).parentElement).toHaveTextContent('3')
  expect(within(kpis).getByText('实际尝试', { selector: 'dt' }).parentElement).toHaveTextContent('4')
  expect(within(kpis).getByText('逻辑成功率', { selector: 'dt' }).parentElement).toHaveTextContent('50.0%')
  expect(within(kpis).getByText('已知 Token 总量', { selector: 'dt' }).parentElement).toHaveTextContent('80')
  expect(screen.getByText(/1 次结果未知/)).toBeVisible()
  expect(screen.getByText(/1 次用量未知/)).toBeVisible()
  expect(screen.getByText(/输入.*输出分项未采集/)).toBeVisible()
  const table = screen.getByRole('table', { name: '模型调用流水' })
  expect(within(table).getAllByText('主模型超时')).toHaveLength(3)
  expect(within(table).getByText('上游拒绝请求（4xx）')).toBeVisible()
  expect(within(table).getAllByText('结果未知')).toHaveLength(1)
  expect(screen.getByText('最后更新').parentElement?.querySelector('time')).toHaveAttribute('dateTime')
  expect(screen.queryByText(/试卷数/)).not.toBeInTheDocument()
})

it('shows model activation in history without calling a configuration a published question', async () => {
  const active: LlmBindingDto = {
    id: id(300), purpose: 'llm_analyzer', provider_id: id(302), provider_revision_id: id(301),
    model_name: 'active-split-model', config_version: 1, status: 'active', enabled: true, namespace_state: 'trusted',
    parameters: { schema_version: 1, temperature: 0.1, max_tokens: 4096, timeout_seconds: 30, response_format: { type: 'json_object' } },
    prompt_version: 'model-hub-split-v1', output_schema_version: 'production-split-v1', fallback: null,
    created_at: '2026-09-13T00:00:00Z', updated_at: '2026-09-13T00:00:00Z',
  }
  const ready = { ...active, id: id(303), status: 'ready', config_version: 2 }
  server.use(http.get(`${BASE}/settings/model-bindings/llm`, () => HttpResponse.json([
    { purpose: 'llm_analyzer', mode: 'managed', generation: 1, active, ready, draft: null, versions: [active, ready] },
  ])))
  await openMetrics()
  const history = screen.getByRole('region', { name: '变更记录' })
  expect(within(history).getByText('切题大模型 · 配置版本 1').closest('article')).toHaveTextContent('已启用')
  expect(within(history).getByText('切题大模型 · 配置版本 2').closest('article')).toHaveTextContent('待启用')
  expect(within(history).queryByText('已入库')).not.toBeInTheDocument()
})

it('loads cursor pages with the original filters and resets them when the purpose changes', async () => {
  const initial = metrics()
  initial.recent_calls = Array.from({ length: 50 }, (_, i) => ({ ...row(i + 1), model: `page-${i + 1}` }))
  initial.next_cursor = 'opaque-signed-cursor'
  initial.groups[0] = { ...initial.groups[0], logical_calls: 52, completed_calls: 52, succeeded_calls: 52, failed_calls: 0, unknown_outcome_calls: 0, attempts: 52, known_usage_count: 52, unknown_usage_count: 0, estimated_usage_count: 0, total_tokens: 1560, success_rate: 1, avg_duration_ms: 20, p95_duration_ms: 20 }
  initial.tasks[0] = { ...initial.tasks[0], logical_calls: 52, attempts: 52, total_tokens: 1560, unknown_usage_count: 0, estimated_usage_count: 0 }
  let params: URLSearchParams | null = null
  server.use(
    http.get(`${BASE}/settings/model-metrics`, ({ request }) => HttpResponse.json(new URL(request.url).searchParams.has('purpose') ? { ...metrics(), purpose: 'mineru_ocr', groups: [], recent_calls: [], tasks: [] } : initial)),
    http.get(`${BASE}/settings/model-call-attempts`, ({ request }) => {
      params = new URL(request.url).searchParams
      return HttpResponse.json({ window: '24h', purpose: null, window_start: initial.window_start, window_end: initial.window_end,
        items: [{ ...row(51), model: 'next-page-model' }, { ...row(52), model: 'last-page-model' }], next_cursor: null })
    }),
  )
  const user = await openMetrics()
  await user.click(screen.getByRole('button', { name: '加载更多调用' }))
  expect(await screen.findByText('next-page-model')).toBeVisible()
  expect(params!.get('cursor')).toBe('opaque-signed-cursor')
  expect(params!.get('window')).toBe('24h')
  expect(screen.getByText(/流水快照已固定/)).toBeVisible()
  await user.selectOptions(screen.getByRole('combobox', { name: '模型用途筛选' }), 'mineru_ocr')
  expect(await screen.findByText('暂无调用记录')).toBeVisible()
  expect(screen.queryByText('next-page-model')).not.toBeInTheDocument()
  expect(screen.queryByText('100.0%')).not.toBeInTheDocument()
})

it('keeps the previous snapshot stale on a failed refresh and never displays server secrets', async () => {
  await openMetrics()
  server.use(http.get(`${BASE}/settings/model-metrics`, () => HttpResponse.json({ error: { code: 'CONFIG_UNAVAILABLE', message: 'secret-url-canary' } }, { status: 503 })))
  await act(async () => {
    Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'hidden' })
    document.dispatchEvent(new Event('visibilitychange'))
    Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' })
    document.dispatchEvent(new Event('visibilitychange'))
  })
  expect(await screen.findByRole('alert')).toHaveTextContent('监控数据暂不可用')
  expect(screen.getByText(/数据可能已过期/)).toBeVisible()
  expect(screen.getByRole('region', { name: '模型调用指标' })).toBeVisible()
  expect(screen.queryByText('secret-url-canary')).not.toBeInTheDocument()
})

it('shows an unavailable state rather than fabricated empty metrics on initial failure', async () => {
  server.use(http.get(`${BASE}/settings/model-metrics`, () => HttpResponse.json({ error: { code: 'INTERNAL_ERROR', message: 'secret-body-canary' } }, { status: 500 })))
  const user = userEvent.setup()
  render(<ModelServiceSettings />)
  await user.click(await screen.findByRole('tab', { name: '监控与审计' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('监控数据暂不可用')
  expect(screen.queryByText('暂无调用记录')).not.toBeInTheDocument()
  expect(screen.queryByRole('region', { name: '模型调用指标' })).not.toBeInTheDocument()
  expect(screen.queryByText('secret-body-canary')).not.toBeInTheDocument()
})

it('reads related tasks only through the existing authorized import endpoint', async () => {
  let reads = 0
  server.use(http.get(`${BASE}/imports/${jobId}`, () => {
    reads += 1
    return HttpResponse.json({ id: jobId, batch_id: id(401), paper_id: id(402), paper_title: '关联试卷', source: 'local_upload', status: 'failed', stage: 'splitting', progress: 0.5,
      created_at: new Date().toISOString(), started_at: new Date().toISOString(), finished_at: new Date().toISOString(), retry_count: 0, cancel_requested: false,
      split_strategy: 'llm', split_model: 'split-model', split_config_version: 1, error_code: 'SPLIT_BUDGET_EXHAUSTED', stage_states: {}, split_usage: null })
  }))
  const user = await openMetrics()
  const trigger = screen.getAllByRole('button', { name: `查看关联任务 ${jobId}` })[0]
  await user.click(trigger)
  const dialog = await screen.findByRole('dialog', { name: '关联导入任务' })
  expect(await within(dialog).findByText('关联试卷')).toBeVisible()
  expect(within(dialog).getByText(/未提交部分候选/)).toBeVisible()
  expect(reads).toBe(1)
  await user.keyboard('{Escape}')
  await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
  expect(trigger).toHaveFocus()
})

it('does not fetch metrics before the tab opens or for a nonadministrator', async () => {
  let calls = 0
  server.use(http.get(`${BASE}/settings/model-metrics`, () => { calls += 1; return HttpResponse.json(metrics()) }))
  const { unmount } = render(<ModelServiceSettings />)
  await screen.findByRole('tab', { name: '模型用途' })
  expect(calls).toBe(0)
  unmount()
  render(<ModelServiceSettings user={{ id: 'user', name: '用户', role: 'user' }} />)
  expect(screen.queryByRole('tab', { name: '监控与审计' })).not.toBeInTheDocument()
  expect(calls).toBe(0)
})

it('marks an old server snapshot stale even when the request succeeds', async () => {
  const old = metrics()
  const end = new Date(Date.now() - 60_000)
  old.generated_at = old.window_end = end.toISOString()
  old.window_start = new Date(end.getTime() - 86_400_000).toISOString()
  old.recent_calls = old.recent_calls.map((call) => ({ ...call, created_at: new Date(end.getTime() - 1000).toISOString() }))
  server.use(http.get(`${BASE}/settings/model-metrics`, () => HttpResponse.json(old)))
  await openMetrics()
  expect(screen.getByText(/数据可能已过期/)).toBeVisible()
  expect(screen.queryByRole('alert')).not.toBeInTheDocument()
})

it('changes the statistics window without carrying the previous cursor forward', async () => {
  const queries: string[] = []
  server.use(http.get(`${BASE}/settings/model-metrics`, ({ request }) => {
    queries.push(new URL(request.url).search)
    return HttpResponse.json({ ...metrics(), window: new URL(request.url).searchParams.get('window') })
  }))
  const user = await openMetrics()
  await user.selectOptions(screen.getByRole('combobox', { name: '统计窗口' }), '7d')
  await waitFor(() => expect(queries).toEqual(['?window=24h', '?window=7d']))
})
