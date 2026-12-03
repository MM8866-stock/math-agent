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

it.each(['resume', 'retry'])('submits %s and resumes polling from the server response', async (action) => {
  window.history.replaceState(null, '', '/imports?batch=restored')
  let submitted = false
  const paused = { ...batch, execution_status: 'paused', items: [{ id: 'failed-item', source_order: 1, source_url: 'https://zujuan.xkw.com/test', status: 'failed', error_detail: { message: '识别失败' } }] }
  server.use(
    http.get(`${BASE}/imports/batches/restored`, () => HttpResponse.json(paused)),
    http.post(action === 'resume' ? `${BASE}/imports/batches/restored/resume` : `${BASE}/imports/batch-items/failed-item/retry`, () => {
      submitted = true
      return HttpResponse.json(batch)
    }),
  )
  render(<ImportCenter />)
  await userEvent.click(await screen.findByRole('button', { name: action === 'resume' ? '继续处理' : '重试' }))
  await waitFor(() => expect(screen.queryByRole('button', { name: '继续处理' })).not.toBeInTheDocument())
  expect(await screen.findByRole('button', { name: '取消处理' })).toBeVisible()
  expect(submitted).toBe(true)
  expect([...vi.mocked(usePolling).mock.calls].reverse().find(([enabled, , options]) => enabled && options?.intervalMs === 1000)).toBeDefined()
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

it.each(['cancel', 'retry'])('FIX-A/FIX-B sends paused %s through the existing endpoint with a truncated manifest', async (action) => {
  window.history.replaceState(null, '', '/imports?batch=restored')
  let submitted = false
  const paused = {
    ...batch, execution_status: 'paused', items_truncated: true,
    current_item: { id: 'item-201', source_order: 201, source_url: 'https://zujuan.xkw.com/test', status: 'failed' },
  }
  server.use(
    http.get(`${BASE}/imports/batches/restored`, () => HttpResponse.json(paused)),
    http.post(action === 'cancel' ? `${BASE}/imports/batches/restored/cancel-execution` : `${BASE}/imports/batch-items/item-201/retry`, () => {
      submitted = true
      return HttpResponse.json({ ...batch, execution_status: action === 'cancel' ? 'cancelled' : 'running' })
    }),
  )
  render(<ImportCenter />)
  await userEvent.click(await screen.findByRole('button', { name: action === 'cancel' ? '取消处理' : '重试' }))
  await waitFor(() => expect(screen.queryByRole('button', { name: '继续处理' })).not.toBeInTheDocument())
  expect(submitted).toBe(true)
  expect(screen.queryByRole('button', { name: '重试' })).not.toBeInTheDocument()
  if (action === 'cancel') expect(screen.queryByRole('button', { name: '取消处理' })).not.toBeInTheDocument()
  else expect(screen.getByRole('button', { name: '取消处理' })).toBeVisible()
})
