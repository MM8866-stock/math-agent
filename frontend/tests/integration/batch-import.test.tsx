import { screen, waitFor, act } from '@testing-library/react'
import { renderAsAdministrator as render } from '../helpers/authenticated-component-fixture'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { beforeEach, expect, it, vi } from 'vitest'
import { ImportCenter } from '@/features/imports/ImportCenter'
import { usePolling } from '@/lib/hooks/usePolling'
import { server } from '../msw/server'

vi.mock('@/lib/hooks/usePolling', () => ({ usePolling: vi.fn() }))
const BASE = 'http://localhost:3000/api/v1'
const batch = {
  batch_id: 'restored', status: 'completed', execution_status: 'running', scanned_pages: 1,
  discovered: 1, new: 1, skipped: 0, restricted: 0, reason: null, cancel_requested: false,
  polling_url: '', dispatch_pending: false, counts: { running: 1 }, items: [],
}
beforeEach(() => {
  vi.mocked(usePolling).mockClear()
  server.use(http.get(`${BASE}/imports`, () => HttpResponse.json({ items: [], total: 0, page: 1, page_size: 20 })))
})
it('restores a batch after refresh, polls execution after discovery ends, and closes its URL', async () => {
  let calls = 0
  window.history.replaceState(null, '', '/imports?batch=restored')
  server.use(http.get(`${BASE}/imports/batches/restored`, () => { calls++; return HttpResponse.json(batch) }))
  const view = render(<ImportCenter />)
  expect(await screen.findByRole('region', { name: '采集批次清单' })).toBeVisible()
  const poll = [...vi.mocked(usePolling).mock.calls].reverse().find(([enabled, , options]) => enabled && options?.intervalMs === 1000)
  expect(poll).toBeDefined()
  await act(async () => { await poll![1]() })
  expect(calls).toBe(2)
  view.unmount()
  render(<ImportCenter />)
  expect(await screen.findByRole('button', { name: '取消处理' })).toBeVisible()
  expect(calls).toBe(3)
  await userEvent.click(screen.getByRole('button', { name: '关闭批次' }))
  expect(window.location.pathname + window.location.search).toBe('/imports')
  expect(screen.queryByRole('region', { name: '采集批次清单' })).not.toBeInTheDocument()
})
it('reopens persisted batches from the list and starts then cancels execution', async () => {
  server.use(
    http.get(`${BASE}/imports/batches`, () => HttpResponse.json({ items: [{ ...batch, execution_status: 'idle' }], total: 1, page: 1, page_size: 20 })),
    http.get(`${BASE}/imports/batches/restored`, () => HttpResponse.json({ ...batch, execution_status: 'idle' })),
    http.post(`${BASE}/imports/batches/restored/start`, () => HttpResponse.json(batch)),
    http.post(`${BASE}/imports/batches/restored/cancel-execution`, () => HttpResponse.json({ ...batch, execution_status: 'cancelled' })),
  )
  render(<ImportCenter />)
  await userEvent.click(screen.getByRole('button', { name: '采集批次' }))
  await userEvent.click(await screen.findByRole('button', { name: /restored/ }))
  expect(window.location.search).toBe('?batch=restored')
  await userEvent.click(await screen.findByRole('button', { name: '开始处理' }))
  await userEvent.click(await screen.findByRole('button', { name: '取消处理' }))
  await waitFor(() => expect(screen.queryByRole('button', { name: '取消处理' })).not.toBeInTheDocument())
})
it('reports failed restoration without a phantom manifest', async () => {
  window.history.replaceState(null, '', '/imports?batch=missing')
  server.use(http.get(`${BASE}/imports/batches/missing`, () => HttpResponse.json({ error: { code: 'RESOURCE_NOT_FOUND', message: '批次不存在' } }, { status: 404 })))
  render(<ImportCenter />)
  expect(await screen.findByRole('alert')).toBeVisible()
  expect(screen.queryByRole('region', { name: '采集批次清单' })).not.toBeInTheDocument()
})

it('submits resume from manifest and resumes polling from the server response', async () => {
  window.history.replaceState(null, '', '/imports?batch=restored')
  let resumed = false
  const paused = { ...batch, execution_status: 'paused', items: [{ paper_id: 'p1', job_id: 'j1', id: 'failed-item', source_order: 1, source_url: 'https://zujuan.xkw.com/test', status: 'failed', error_detail: { message: '识别失败' } }] }
  server.use(
    http.get(`${BASE}/imports/batches/restored`, () => HttpResponse.json(paused)),
    http.post(`${BASE}/imports/batches/restored/resume`, () => {
      resumed = true
      return HttpResponse.json(batch)
    }),
  )
  render(<ImportCenter />)
  await userEvent.click(await screen.findByRole('button', { name: '继续处理' }))
  await waitFor(() => expect(screen.queryByRole('button', { name: '继续处理' })).not.toBeInTheDocument())
  expect(await screen.findByRole('button', { name: '取消处理' })).toBeVisible()
  expect(resumed).toBe(true)
  expect(screen.queryByRole('button', { name: '重试' })).not.toBeInTheDocument()
  expect([...vi.mocked(usePolling).mock.calls].reverse().find(([enabled, , options]) => enabled && options?.intervalMs === 1000)).toBeDefined()
})

it('reports conflict refresh guidance when stale batch item retry is rejected from job detail', async () => {
  window.history.replaceState(null, '', '/imports?job=job-stale')
  const staleJob = {
    id: 'job-stale',
    batch_id: 'restored',
    paper_id: 'paper-1',
    paper_title: '冲突试卷',
    source: 'zjw',
    status: 'failed',
    stage: 'extracting_questions',
    progress: 0.4,
    error_code: 'ZJW_QUESTION_FAILED',
    created_at: '2026-10-14T00:00:00Z',
    started_at: '2026-10-14T00:01:00Z',
    finished_at: '2026-10-14T00:05:00Z',
    retry_count: 0,
    cancel_requested: false,
    stage_states: {},
    retry_action: 'batch_item',
    retry_target: {
      batch_id: 'restored',
      item_id: 'deleted',
      failure_at: '2026-10-14T00:05:00Z',
      requires_confirmation: false,
      resumes_batch: true,
    },
  }
  server.use(
    http.get(`${BASE}/imports/job-stale`, () => HttpResponse.json(staleJob)),
    http.post(`${BASE}/imports/batch-items/deleted/retry`, () =>
      HttpResponse.json({ error: { code: 'IDEMPOTENCY_CONFLICT', message: '原任务关联已变化，请刷新后重试' } }, { status: 409 }),
    ),
  )
  render(<ImportCenter initialJobId="job-stale" />)
  await userEvent.click(await screen.findByRole('button', { name: '重试失败阶段' }))
  await userEvent.click(await screen.findByRole('button', { name: '确认重试' }))
  expect(await screen.findByRole('alert')).toHaveTextContent(/刷新/)
})

it('keeps a failed start retryable and does not resurrect a closed batch from a late action', async () => {
  window.history.replaceState(null, '', '/imports?batch=restored')
  let fail = true
  let finish: (() => void) | undefined
  server.use(
    http.get(`${BASE}/imports/batches/restored`, () => HttpResponse.json({ ...batch, execution_status: 'idle' })),
    http.post(`${BASE}/imports/batches/restored/start`, async () => {
      if (fail) return HttpResponse.json({ error: { code: 'IDEMPOTENCY_CONFLICT', message: '稍后重试' } }, { status: 409 })
      await new Promise<void>((resolve) => { finish = resolve })
      return HttpResponse.json(batch)
    }),
  )
  render(<ImportCenter />)
  await userEvent.click(await screen.findByRole('button', { name: '开始处理' }))
  expect(await screen.findByRole('alert')).toBeVisible()
  expect(screen.getByRole('button', { name: '开始处理' })).toBeEnabled()
  fail = false
  await userEvent.click(screen.getByRole('button', { name: '开始处理' }))
  await waitFor(() => expect(finish).toBeDefined())
  await userEvent.click(screen.getByRole('button', { name: '关闭批次' }))
  await act(async () => { finish!(); await new Promise((resolve) => setTimeout(resolve, 50)) })
  expect(screen.queryByRole('region', { name: '采集批次清单' })).not.toBeInTheDocument()
})

it('FIX-A sends paused cancel through the existing endpoint with a truncated manifest', async () => {
  window.history.replaceState(null, '', '/imports?batch=restored')
  let submitted = false
  const paused = {
    ...batch, execution_status: 'paused', items_truncated: true,
    current_item: { id: 'item-201', source_order: 201, source_url: 'https://zujuan.xkw.com/test', status: 'failed', job_id: 'job-201', error_detail: { message: '识别失败' } },
  }
  server.use(
    http.get(`${BASE}/imports/batches/restored`, () => HttpResponse.json(paused)),
    http.post(`${BASE}/imports/batches/restored/cancel-execution`, () => {
      submitted = true
      return HttpResponse.json({ ...batch, execution_status: 'cancelled' })
    }),
  )
  render(<ImportCenter />)
  expect(await screen.findByRole('link', { name: '查看任务' })).toHaveAttribute('href', '/imports?job=job-201')
  expect(screen.queryByRole('button', { name: '重试' })).not.toBeInTheDocument()
  await userEvent.click(await screen.findByRole('button', { name: '取消处理' }))
  await waitFor(() => expect(screen.queryByRole('button', { name: '继续处理' })).not.toBeInTheDocument())
  expect(submitted).toBe(true)
  expect(screen.queryByRole('button', { name: '取消处理' })).not.toBeInTheDocument()
})

it('deletes a cancelled batch from the batch list with confirmation and closes open manifest', async () => {
  window.history.replaceState(null, '', '/imports?batch=cancelled-batch')
  let batches = [
    { ...batch, batch_id: 'cancelled-batch', status: 'cancelled', execution_status: 'idle' },
    { ...batch, batch_id: 'active-batch', status: 'completed', execution_status: 'idle' },
  ]
  let deleteCalls = 0
  server.use(
    http.get(`${BASE}/imports/batches`, () => HttpResponse.json({ items: batches, total: batches.length, page: 1, page_size: 20 })),
    http.get(`${BASE}/imports/batches/cancelled-batch`, () => HttpResponse.json(batches[0])),
    http.delete(`${BASE}/imports/batches/cancelled-batch`, () => {
      deleteCalls += 1
      batches = batches.filter((item) => item.batch_id !== 'cancelled-batch')
      return HttpResponse.json({ batch_id: 'cancelled-batch', deleted_batches: 1, deleted_items: 0, deleted_papers: 0 })
    }),
  )
  render(<ImportCenter />)
  expect(await screen.findByRole('region', { name: '采集批次清单' })).toBeVisible()
  await userEvent.click(screen.getByRole('button', { name: '采集批次' }))
  expect(await screen.findByRole('button', { name: '删除批次 cancelled-batch' })).toBeVisible()
  expect(screen.queryByRole('button', { name: '删除批次 active-batch' })).not.toBeInTheDocument()

  await userEvent.click(screen.getByRole('button', { name: '删除批次 cancelled-batch' }))
  await userEvent.click(await screen.findByRole('button', { name: '确认删除批次' }))

  await waitFor(() => expect(deleteCalls).toBe(1))
  expect(screen.queryByRole('region', { name: '采集批次清单' })).not.toBeInTheDocument()
  expect(window.location.pathname + window.location.search).toBe('/imports')
  expect(await screen.findByText('已删除取消的采集批次。')).toBeVisible()
})

it('shows backend error when deleting a cancelled batch from manifest fails', async () => {
  window.history.replaceState(null, '', '/imports?batch=cancelled-in-use')
  server.use(
    http.get(`${BASE}/imports/batches/cancelled-in-use`, () => HttpResponse.json({ ...batch, batch_id: 'cancelled-in-use', execution_status: 'cancelled' })),
    http.delete(`${BASE}/imports/batches/cancelled-in-use`, () => HttpResponse.json({
      error: {
        code: 'RESOURCE_IN_USE',
        message: '该批次仍关联已产出结果的导入任务',
        details: { reason: 'batch_has_retained_jobs', job_count: 1 },
      },
    }, { status: 409 })),
  )
  render(<ImportCenter />)
  await userEvent.click(await screen.findByRole('button', { name: '删除批次' }))
  await userEvent.click(await screen.findByRole('button', { name: '确认删除批次' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('该批次仍关联 1 条已产出结果的导入任务，请先在导入任务列表中删除相关任务后再删除批次。')
  expect(screen.getByRole('region', { name: '采集批次清单' })).toBeVisible()
})


it('distinguishes completed items from awaiting_review items in batch manifest', async () => {
  window.history.replaceState(null, '', '/imports?batch=completed-vs-review')
  server.use(
    http.get(`${BASE}/imports/batches/completed-vs-review`, () => HttpResponse.json({
      ...batch,
      batch_id: 'completed-vs-review',
      execution_status: 'completed',
      discovered: 2,
      new: 2,
      counts: { completed: 1, awaiting_review: 1 },
      items: [
        { id: 'item-1', source_order: 1, source_url: 'https://zujuan.xkw.com/p1', paper_title: '已完成试卷', status: 'completed', job_id: 'job-1' },
        { id: 'item-2', source_order: 2, source_url: 'https://zujuan.xkw.com/p2', paper_title: '待审试卷', status: 'awaiting_review', job_id: 'job-2' },
      ],
    })),
  )
  render(<ImportCenter />)
  expect(await screen.findByRole('region', { name: '采集批次清单' })).toBeVisible()
  expect(await screen.findByText(/1\. 已完成试卷 · 已完成/)).toBeVisible()
  expect(await screen.findByText(/2\. 待审试卷 · 待人工审核/)).toBeVisible()
})
