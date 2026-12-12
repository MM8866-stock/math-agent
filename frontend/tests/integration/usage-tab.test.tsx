// 模块职责：前端自动化测试（frontend/tests/integration/usage-tab.test.tsx）。

import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { beforeEach, describe, expect, it } from 'vitest'

import { ModelServiceSettings } from '@/features/settings/ModelServiceSettings'
import { renderAsAdministrator } from '../helpers/authenticated-component-fixture'
import { UsageTab } from '@/features/settings/UsageTab'
import { server } from '../msw/server'


const BASE = 'http://localhost:3000/api/v1'

const task = {
  task_id: 'job-1',
  title: '高三一模数学.pdf',
  task_exists: true,
  task_kind: 'import',
  status: 'succeeded',
  calls: 37, priced_calls: 28,
  failed_calls: 1,
  unknown_usage_calls: 0,
  input_tokens: 1000,
  output_tokens: 200,
  total_tokens: 1200,
  cost_micros: 1800,
  first_call_at: '2026-10-04T10:00:00+08:00',
  last_call_at: '2026-10-04T12:00:00+08:00',
}

const summary = {
  window: '7d',
  window_start: '2026-09-28T00:00:00+08:00',
  window_end: '2026-10-04T23:59:59+08:00',
  summary: {
    calls: 412, priced_calls: 309,
    failed_calls: 9,
    unknown_usage_calls: 6,
    unpriced_calls: 30,
    input_tokens: 1830000,
    output_tokens: 412000,
    total_tokens: 2242000,
    cost_micros: 3412000,
  },
  series_granularity: 'day',
  series: [{ bucket: '2026-10-04', calls: 37, input_tokens: 1000, output_tokens: 200, cost_micros: 1800 }],
  by_purpose: [
    {
      purpose: 'question_split',
      label: '切题模型',
      calls: 20, priced_calls: 12,
      input_tokens: 900000,
      output_tokens: 200000,
      total_tokens: 1100000,
      cost_micros: 1700000,
    },
  ],
  by_model: [
    {
      provider_model_id: 'pm-1', provider_id: 'p-1', rate: null,
      provider_name: 'workbuddy',
      model: 'global:deepseek-v4.1-flash',
      calls: 400, priced_calls: 308,
      total_tokens: 2242000,
      cost_micros: 3412000,
    },
  ],
}

const taskPage = { total: 21, page: 1, page_size: 20, sort: 'recent', items: [task] }

let summaryQueries: URLSearchParams[] = []
let taskQueries: URLSearchParams[] = []
let callQueries: URLSearchParams[] = []

beforeEach(() => {
  summaryQueries = []
  taskQueries = []
  callQueries = []
  server.use(
    http.get(`${BASE}/settings/model-usage/summary`, ({ request }) => {
      summaryQueries.push(new URL(request.url).searchParams)
      return HttpResponse.json(summary)
    }),
    http.get(`${BASE}/settings/model-usage/tasks`, ({ request }) => {
      taskQueries.push(new URL(request.url).searchParams)
      return HttpResponse.json(taskPage)
    }),
    http.get(`${BASE}/settings/model-usage/tasks/:taskId`, () =>
      HttpResponse.json({
        task,
        by_purpose: summary.by_purpose,
        calls: [
          {
            attempt_id: 'attempt-1',
            logical_call_id: 'logical-1',
            created_at: '2026-10-04T12:00:00+08:00',
            purpose: 'question_split',
            label: '切题模型',
            model: 'global:deepseek-v4.1-flash',
            status: 'succeeded',
            attempt: 1,
            duration_ms: 2500,
            input_tokens: 900,
            output_tokens: 200,
            cost_micros: 1700, cost_status: 'known',
          },
          {
            attempt_id: 'attempt-2',
            logical_call_id: 'logical-2',
            created_at: '2026-10-04T12:05:00+08:00',
            purpose: 'question_split',
            label: '切题模型',
            model: 'global:deepseek-v4.1-flash',
            status: 'cancelled',
            attempt: 1,
            duration_ms: 800,
            input_tokens: null,
            output_tokens: null,
            cost_micros: null, cost_status: 'missing_usage',
          },
        ],
        truncated: false,
      }),
    ),
    http.get(`${BASE}/settings/model-usage/calls`, ({ request }) => {
      const query = new URL(request.url).searchParams
      callQueries.push(query)
      const trace = query.get('page') === '2' ? 'second-call' : 'first-call'
      return HttpResponse.json({ page: Number(query.get('page')), page_size: 20, total: 21, items: [{
        attempt_id: trace, logical_call_id: 'logical-4', model: 'embedding-demo', label: '题目向量',
        purpose: 'question_embedding', status: 'succeeded', attempt: 1, duration_ms: 100, task_id: null,
        created_at: '2026-10-04T10:00:00+08:00', total_tokens: 3, input_tokens: 3, output_tokens: null,
        cost_micros: null, cost_status: 'missing_rate', fallback_reason: null, trace_id: null, operation: 'production_embedding',
      }] })
    }),
  )
})

describe('UsageTab', () => {
  it('opens the administrator call ledger from its settings URL', async () => {
    window.history.replaceState(null, '', '/settings/models?tab=usage')
    try {
      renderAsAdministrator(<ModelServiceSettings />)
      expect(await screen.findByText('embedding-demo · 题目向量')).toBeVisible()
      expect(screen.getByRole('button', { name: '调用明细' })).toHaveAttribute('aria-current', 'page')
    } finally {
      window.history.replaceState(null, '', '/settings/models')
    }
  })

  it.each([true, false])('traces metadata runs without an import link (exists=%s)', async (exists) => {
    const user = userEvent.setup()
    const metadataTask = { ...task, task_id: 'metadata-run-1', task_kind: exists ? 'metadata' : null, title: exists ? '题目 12 的元数据分析' : '已删除的任务', task_exists: exists, cost_micros: null }
    const purposes = ['metadata_analyze', 'metadata_review'].map((purpose) => ({ ...summary.by_purpose[0], purpose, label: purpose === 'metadata_analyze' ? '元数据分析模型' : '元数据复核模型', cost_micros: null }))
    server.use(
      http.get(`${BASE}/settings/model-usage/tasks`, () => HttpResponse.json({ ...taskPage, items: [metadataTask] })),
      http.get(`${BASE}/settings/model-usage/tasks/metadata-run-1`, () => HttpResponse.json({
        task: metadataTask, by_purpose: purposes, calls: [], truncated: false,
      })),
    )
    render(<UsageTab />)
    await user.click(await screen.findByRole('button', { name: metadataTask.title }))
    const dialog = await screen.findByRole('dialog')
    expect(await within(dialog).findByText('分析运行 ID：metadata-run-1')).toBeVisible()
    expect(within(dialog).getByText('元数据分析模型')).toBeVisible()
    expect(within(dialog).getByText('元数据复核模型')).toBeVisible()
    expect(within(dialog).getAllByText('暂无可核算费用')).toHaveLength(3)
    expect(within(dialog).queryByText('¥0.0000')).toBeNull()
    expect(within(dialog).queryByRole('link', { name: /导入中心/ })).toBeNull()
    if (!exists) expect(within(dialog).getByText('该任务已被删除，用量记录仍然保留。')).toBeVisible()
  })

  it('shows totals, groups and tasks, then reloads with the chosen window and sort', async () => {
    const user = userEvent.setup()
    render(<UsageTab />)

    expect(await screen.findByText('切题模型')).toBeVisible()
    expect(screen.getByText('高三一模数学.pdf')).toBeVisible()
    expect(screen.getAllByText('¥3.4120').length).toBeGreaterThan(0)
    expect(summaryQueries[0].get('window')).toBe('all')
    expect(summaryQueries[0].get('include_tests')).toBeNull()

    await user.click(screen.getByRole('button', { name: '近 7 天' }))
    await waitFor(() => expect(summaryQueries.at(-1)?.get('window')).toBe('7d'))

    await user.click(screen.getByRole('button', { name: 'Token 用量' }))
    await waitFor(() => expect(taskQueries.at(-1)?.get('sort')).toBe('tokens'))
    // 排序变化后回到第一页，避免停留在越界页码。
    expect(taskQueries.at(-1)?.get('page')).toBe('1')
  })

  it('sends the test-call switch to the backend', async () => {
    const user = userEvent.setup()
    render(<UsageTab />)

    await screen.findByText('切题模型')
    await user.click(screen.getByLabelText('包含测试调用'))

    await waitFor(() => expect(summaryQueries.at(-1)?.get('include_tests')).toBe('true'))
  })

  it('warns about unknown usage and unpriced calls', async () => {
    render(<UsageTab />)

    expect(await screen.findByText('6 次调用上游未返回总用量，未计入总 Token。')).toBeVisible()
    expect(screen.getByText('309 / 412 次已核算')).toBeVisible()
    expect(screen.getByText('30 次调用有输入和输出用量，缺少核算金额。')).toBeVisible()
  })

  it('opens the task drawer and closes it with Escape', async () => {
    const user = userEvent.setup()
    render(<UsageTab />)

    await user.click(await screen.findByRole('button', { name: '高三一模数学.pdf' }))
    const dialog = await screen.findByRole('dialog')
    expect(await within(dialog).findByText('调用明细（2 次）')).toBeVisible()
    expect(within(dialog).getAllByText('切题模型').length).toBeGreaterThan(0)
    // 上游没有返回用量时显示具体原因。
    expect(within(dialog).getByText('已取消')).toBeVisible()
    expect(within(dialog).getByText('上游未返回用量')).toBeVisible()

    fireEvent(dialog, new Event('cancel', { cancelable: true }))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
  })

  it('lists calls without a task and pages their individual IDs', async () => {
    const user = userEvent.setup()
    render(<UsageTab />)
    const calls = await screen.findByRole('region', { name: '逐次调用' })
    const model = await within(calls).findByText('embedding-demo · 题目向量')
    expect(within(calls).getByText('暂无适用的系统 API 单价')).toBeVisible()
    await user.click(model)
    expect(within(calls).getByText('first-call')).toBeVisible()
    expect(within(calls).queryByRole('button', { name: '任务明细' })).toBeNull()
    await user.click(within(calls).getByRole('button', { name: '下一页' }))
    expect(await within(calls).findByText('second-call')).toBeInTheDocument()
    await user.click(screen.getByLabelText('包含测试调用'))
    await waitFor(() => expect(callQueries.at(-1)?.get('include_tests')).toBe('true'))
    expect(callQueries.at(-1)?.get('page')).toBe('1')
  })

  it('shows published native-currency prices and provenance without any rate editor', async () => {
    const publicRate = { canonical_model: 'gpt-6.2-astra', currency: 'USD', input_price: '8', output_price: '40',
      cny_per_unit: '6.674357', fx_date: '2026-12-09', catalog_date: '2026-12-10',
      tier_note: '单次输入超过 272000 Token 时整次按长上下文价计算',
      source_name: 'OpenAI', source_url: 'https://developers.openai.com/api/docs/pricing' }
    server.use(http.get(`${BASE}/settings/model-usage/summary`, () => HttpResponse.json({
      ...summary, by_model: [
        { ...summary.by_model[0], model: 'codex-aeon/gpt-6.2-astra', rate: publicRate },
        { ...summary.by_model[0], model: 'private-model', rate: null },
      ],
    })))
    render(<UsageTab />)
    const group = within(await screen.findByRole('region', { name: '按模型' }))
    expect(group.getByText('每百万 Token · 输入 8 / 输出 40 USD')).toBeVisible()
    expect(group.getByRole('link', { name: 'OpenAI API 价目' })).toHaveAttribute('href', publicRate.source_url)
    expect(group.getByText(/6.674357/)).toBeVisible()
    expect(group.getByText(/272000/)).toBeVisible()
    expect(group.getByText('暂未收录该模型的公开 API 单价')).toBeVisible()
    expect(group.queryByRole('button')).toBeNull()
    expect(group.queryByRole('textbox')).toBeNull()
  })

  it('shows the empty state when the window has no calls', async () => {
    server.use(
      http.get(`${BASE}/settings/model-usage/summary`, () =>
        HttpResponse.json({
          ...summary,
          summary: { ...summary.summary, calls: 0, failed_calls: 0, unknown_usage_calls: 0, unpriced_calls: 0 },
          by_purpose: [],
          by_model: [],
          series: [],
        }),
      ),
      http.get(`${BASE}/settings/model-usage/tasks`, () =>
        HttpResponse.json({ ...taskPage, total: 0, items: [] }),
      ),
    )
    render(<UsageTab />)

    expect(await screen.findByText('该时间段内没有模型调用记录')).toBeVisible()
  })

  it('shows the backend error text instead of raw upstream data', async () => {
    server.use(
      http.get(`${BASE}/settings/model-usage/summary`, () =>
        HttpResponse.json(
          { error: { code: 'CONFIG_UNAVAILABLE', message: '用量统计暂时不可用' } },
          { status: 503 },
        ),
      ),
    )
    render(<UsageTab />)

    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent('模型配置暂时不可用，请稍后重试。')
  })

  it('shows the purpose label returned by the backend', async () => {
    const labelled = {
      ...summary.by_purpose[0],
      purpose: 'question_recognize_independent',
      label: '独立视觉识别模型',
    }
    server.use(
      http.get(`${BASE}/settings/model-usage/summary`, () =>
        HttpResponse.json({ ...summary, by_purpose: [labelled] }),
      ),
      http.get(`${BASE}/settings/model-usage/tasks`, () =>
        HttpResponse.json({ ...taskPage, total: 0, items: [] }),
      ),
    )
    render(<UsageTab />)

    // 该用途不在前端兜底映射里，只能来自后端返回的 label。
    expect(await screen.findByText('独立视觉识别模型')).toBeVisible()
    expect(screen.queryByText('其他用途')).toBeNull()
  })
})
