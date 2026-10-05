// 模块职责：组卷网批次两阶段串行导入前端验收——刷新恢复、重新进入与请求竞争。
import { act, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { delay, http, HttpResponse } from 'msw'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { ImportCenter } from '@/features/imports/ImportCenter'
import { usePolling } from '@/lib/hooks/usePolling'
import { server } from '../msw/server'

vi.mock('@/lib/hooks/usePolling', () => ({ usePolling: vi.fn() }))

const BASE = 'http://localhost:3000/api/v1'
const requests: string[] = []

server.events.on('request:start', ({ request }) => {
  requests.push(`${request.method} ${new URL(request.url).pathname}`)
})

type Overrides = Record<string, unknown>

const batchDetail = (id: string, over: Overrides = {}) => ({
  batch_id: id,
  status: 'completed',
  scanned_pages: 1,
  discovered: 2,
  new: 2,
  skipped: 0,
  restricted: 0,
  reason: null,
  cancel_requested: false,
  polling_url: '',
  dispatch_pending: false,
  ...over,
})

const batchSummary = (id: string, over: Overrides = {}) => ({
  batch_id: id,
  status: 'completed',
  execution_status: 'idle',
  created_at: '2026-10-05T03:00:00Z',
  discovered: 2,
  new: 2,
  skipped: 0,
  restricted: 0,
  reason: null,
  ...over,
})

const failedItem = {
  id: 'i1',
  source_order: 1,
  source_url: 'https://zujuan.xkw.com/p1',
  paper_title: '第一份',
  status: 'failed',
  error_code: 'RECOGNITION_REVIEW_FAILED',
  error_detail: { message: '识别处理失败' },
}

const emptyList = () => HttpResponse.json({ items: [], total: 0, page: 1, page_size: 20 })

beforeEach(() => {
  vi.mocked(usePolling).mockClear()
  requests.length = 0
  server.use(http.get(`${BASE}/imports`, emptyList))
})

function batchPollTick() {
  return [...vi.mocked(usePolling).mock.calls]
    .reverse()
    .find(([enabled, , options]) => enabled && options?.intervalMs === 1000)?.[1]
}

function requestCount(method: string, path: string) {
  return requests.filter((entry) => entry === `${method} ${path}`).length
}

function enabledBatchPolls() {
  return vi.mocked(usePolling).mock.calls.filter(
    ([enabled, , options]) => enabled && options?.intervalMs === 1000,
  )
}

async function runBatchPollTick() {
  const tick = batchPollTick()
  expect(tick).toBeDefined()
  await act(async () => {
    await tick!()
  })
}

describe('刷新恢复：批次详情与执行状态', () => {
  it('扫描中刷新：恢复扫描状态与采集入口，不重建批次', async () => {
    window.history.replaceState(null, '', '/imports?batch=scanning')
    server.use(
      http.get(`${BASE}/imports/batches/scanning`, () =>
        HttpResponse.json(
          batchDetail('scanning', {
            status: 'running',
            execution_status: 'idle',
            scanned_pages: 3,
            discovered: 12,
            new: 10,
            skipped: 2,
            counts: { discovered: 12 },
          }),
        ),
      ),
    )

    render(<ImportCenter />)

    expect(await screen.findByRole('heading', { name: '扫描中' })).toBeVisible()
    expect(screen.getByRole('button', { name: '取消自动采集' })).toBeEnabled()
    expect(screen.getByRole('button', { name: '开始处理' })).toBeDisabled()
    expect(screen.getByText('总试卷数：12')).toBeVisible()
    expect(batchPollTick()).toBeDefined()
    // 刷新只读取，不重新创建批次、不重新扫描、不重复识别。
    expect(requests.filter((entry) => entry.startsWith('POST'))).toEqual([])
    expect(requestCount('GET', '/api/v1/imports/batches/scanning')).toBe(1)
  })

  it('清单就绪未开始刷新：恢复清单、顺序与开始入口，且不派发识别', async () => {
    window.history.replaceState(null, '', '/imports?batch=ready')
    server.use(
      http.get(`${BASE}/imports/batches/ready`, () =>
        HttpResponse.json(
          batchDetail('ready', {
            execution_status: 'idle',
            counts: { discovered: 2 },
            items: [
              { id: 'i1', source_order: 1, source_url: 'https://zujuan.xkw.com/p1', paper_title: '第一份', status: 'discovered' },
              { id: 'i2', source_order: 2, source_url: 'https://zujuan.xkw.com/p2', paper_title: '第二份', status: 'duplicate' },
            ],
          }),
        ),
      ),
    )

    render(<ImportCenter />)

    expect(await screen.findByRole('heading', { name: '清单已就绪' })).toBeVisible()
    expect(screen.getByRole('button', { name: '开始处理' })).toBeEnabled()
    expect(screen.getByText('1. 第一份 · 待处理')).toBeVisible()
    expect(screen.getByText('2. 第二份 · 重复')).toBeVisible()
    expect(requests.filter((entry) => entry.startsWith('POST'))).toEqual([])
  })

  it('处理中刷新：恢复当前处理项并继续轮询执行状态', async () => {
    window.history.replaceState(null, '', '/imports?batch=running')
    server.use(
      http.get(`${BASE}/imports/batches/running`, () =>
        HttpResponse.json(
          batchDetail('running', {
            execution_status: 'running',
            counts: { queued: 1, running: 1 },
            current_item: {
              id: 'i1', source_order: 1, source_url: 'https://zujuan.xkw.com/p1', paper_title: '第一份', status: 'running',
            },
            items: [{ id: 'i1', source_order: 1, source_url: 'https://zujuan.xkw.com/p1', paper_title: '第一份', status: 'running' }],
          }),
        ),
      ),
    )

    render(<ImportCenter />)

    expect(await screen.findByText('当前处理项：第一份')).toBeVisible()
    expect(screen.getByRole('button', { name: '取消处理' })).toBeEnabled()
    expect(screen.queryByRole('button', { name: '开始处理' })).not.toBeInTheDocument()
    expect(batchPollTick()).toBeDefined()
  })

  it('失败暂停后刷新：恢复统计、当前项、失败原因与重试入口', async () => {
    window.history.replaceState(null, '', '/imports?batch=paused')
    server.use(
      http.get(`${BASE}/imports/batches/paused`, () =>
        HttpResponse.json(
          batchDetail('paused', {
            execution_status: 'paused',
            discovered: 3,
            counts: { failed: 1, queued: 2 },
            items: [failedItem, { id: 'i2', source_order: 2, source_url: 'https://zujuan.xkw.com/p2', paper_title: '第二份', status: 'queued' }],
            current_item: failedItem,
            execution_error: { code: 'ITEM_FAILED', message: '第 1 份处理失败，批次已暂停' },
          }),
        ),
      ),
    )

    render(<ImportCenter />)

    expect(await screen.findByRole('heading', { name: '已暂停' })).toBeVisible()
    expect(screen.getByText('当前处理项：第一份')).toBeVisible()
    expect(screen.getByText('1. 第一份 · 失败')).toBeVisible()
    expect(screen.getByText(/识别处理失败/)).toBeVisible()
    expect(screen.getByText('第 1 份处理失败，批次已暂停')).toBeVisible()
    expect(screen.getByRole('button', { name: '继续处理' })).toBeEnabled()
    expect(screen.getByRole('button', { name: '重试' })).toBeEnabled()
    expect(screen.getByRole('button', { name: '取消处理' })).toBeEnabled()
    // 暂停后不再自动推进，也不轮询执行状态。
    expect(enabledBatchPolls()).toHaveLength(0)
  })

  it.each(['completed', 'cancelled'] as const)('%s 后刷新：只读恢复且停止轮询', async (executionStatus) => {
    window.history.replaceState(null, '', `/imports?batch=${executionStatus}`)
    server.use(
      http.get(`${BASE}/imports/batches/${executionStatus}`, () =>
        HttpResponse.json(
          batchDetail(executionStatus, {
            execution_status: executionStatus,
            counts: { awaiting_review: 1, skipped: 1 },
            items: [
              { id: 'i1', source_order: 1, source_url: 'https://zujuan.xkw.com/p1', paper_title: '第一份', status: 'awaiting_review' },
              { id: 'i2', source_order: 2, source_url: 'https://zujuan.xkw.com/p2', paper_title: '第二份', status: 'skipped' },
            ],
          }),
        ),
      ),
    )

    render(<ImportCenter />)

    expect(await screen.findByRole('heading', { name: executionStatus === 'completed' ? '已完成' : '已取消' })).toBeVisible()
    expect(screen.getByText('1. 第一份 · 待人工审核')).toBeVisible()
    for (const label of ['开始处理', '取消处理', '继续处理', '重试']) {
      expect(screen.queryByRole('button', { name: label })).not.toBeInTheDocument()
    }
    expect(enabledBatchPolls()).toHaveLength(0)
  })

  it('批次详情加载失败：显示错误且不渲染幽灵清单', async () => {
    window.history.replaceState(null, '', '/imports?batch=missing')
    server.use(
      http.get(`${BASE}/imports/batches/missing`, () =>
        HttpResponse.json({ error: { code: 'RESOURCE_NOT_FOUND', message: '批次不存在' } }, { status: 404 }),
      ),
    )

    render(<ImportCenter />)

    expect(await screen.findByRole('alert')).toHaveTextContent('请求的数据不存在或已被删除。')
    expect(screen.queryByRole('region', { name: '采集批次清单' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '开始处理' })).not.toBeInTheDocument()
  })

  it('任务列表加载失败：显示错误而不是伪装成没有任务', async () => {
    server.use(
      http.get(`${BASE}/imports`, () =>
        HttpResponse.json({ error: { code: 'RATE_LIMITED', message: '任务列表暂时不可用' } }, { status: 503 }),
      ),
    )

    render(<ImportCenter />)

    expect(await screen.findByRole('alert')).toHaveTextContent('请求过于频繁，请稍后重试。')
    expect(screen.queryByText('还没有导入任务')).not.toBeInTheDocument()
  })
})

describe('重新进入：列表入口、直接 URL 与关闭一致性', () => {
  it('关闭批次后从「采集批次」入口重新打开同一批次', async () => {
    server.use(
      http.get(`${BASE}/imports/batches`, () =>
        HttpResponse.json({ items: [batchSummary('reopen', { execution_status: 'paused' })], total: 1, page: 1, page_size: 20 }),
      ),
      http.get(`${BASE}/imports/batches/reopen`, () =>
        HttpResponse.json(batchDetail('reopen', { execution_status: 'paused', counts: { failed: 1 }, items: [failedItem], current_item: failedItem })),
      ),
    )

    render(<ImportCenter />)
    await userEvent.click(screen.getByRole('button', { name: '采集批次' }))
    await userEvent.click(await screen.findByRole('button', { name: /reopen/ }))
    expect(await screen.findByRole('button', { name: '继续处理' })).toBeVisible()
    expect(window.location.pathname + window.location.search).toBe('/imports?batch=reopen')

    await userEvent.click(screen.getByRole('button', { name: '关闭批次' }))
    expect(window.location.pathname + window.location.search).toBe('/imports')
    expect(screen.queryByRole('region', { name: '采集批次清单' })).not.toBeInTheDocument()

    await userEvent.click(screen.getByRole('button', { name: '采集批次' }))
    await userEvent.click(await screen.findByRole('button', { name: /reopen/ }))
    expect(await screen.findByRole('button', { name: '继续处理' })).toBeVisible()
    expect(screen.getByText('当前处理项：第一份')).toBeVisible()
    expect(window.location.search).toBe('?batch=reopen')
  })

  it('关闭批次后迟到的执行轮询不复活清单，URL 保持一致', async () => {
    let release: (() => void) | undefined
    const gate = new Promise<void>((resolve) => { release = resolve })
    let detailCalls = 0
    window.history.replaceState(null, '', '/imports?batch=late')
    server.use(
      http.get(`${BASE}/imports/batches/late`, async () => {
        detailCalls += 1
        if (detailCalls > 1) await gate
        return HttpResponse.json(
          batchDetail('late', {
            execution_status: 'running',
            counts: { running: 1 },
            current_item: { id: 'i1', source_order: 1, source_url: 'https://zujuan.xkw.com/p1', paper_title: '第一份', status: 'running' },
          }),
        )
      }),
    )

    render(<ImportCenter />)
    expect(await screen.findByRole('button', { name: '取消处理' })).toBeVisible()

    const tick = batchPollTick()!
    let pending: Promise<unknown> | undefined
    await act(async () => { pending = Promise.resolve(tick()) })

    await userEvent.click(screen.getByRole('button', { name: '关闭批次' }))
    expect(window.location.pathname + window.location.search).toBe('/imports')

    await act(async () => {
      release!()
      await pending
      await new Promise((resolve) => setTimeout(resolve, 20))
    })

    expect(screen.queryByRole('region', { name: '采集批次清单' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '取消处理' })).not.toBeInTheDocument()
    expect(window.location.pathname + window.location.search).toBe('/imports')
  })
})

describe('快速切换批次：迟到响应不得覆盖当前批次', () => {
  const slowItem = { id: 'slow-1', source_order: 1, source_url: 'https://zujuan.xkw.com/slow', paper_title: '慢批次当前项', status: 'running' }
  const fastItem = { id: 'fast-1', source_order: 1, source_url: 'https://zujuan.xkw.com/fast', paper_title: '快批次当前项', status: 'running' }
  function serveTwoBatches(slowDetail: Parameters<typeof http.get>[1]) {
    server.use(
      http.get(`${BASE}/imports/batches`, () =>
        HttpResponse.json({
          items: [batchSummary('slow', { execution_status: 'running' }), batchSummary('fast', { execution_status: 'running' })],
          total: 2, page: 1, page_size: 20,
        }),
      ),
      http.get(`${BASE}/imports/batches/slow`, slowDetail as never),
      http.get(`${BASE}/imports/batches/fast`, () =>
        HttpResponse.json(batchDetail('fast', { execution_status: 'running', counts: { running: 1 }, current_item: fastItem, items: [fastItem] })),
      ),
    )
  }
  async function openFromList(id: string) {
    await userEvent.click(screen.getByRole('button', { name: '采集批次' }))
    await userEvent.click(await screen.findByRole('button', { name: new RegExp(id) }))
  }

  it('慢批次的迟到详情响应不覆盖后打开的批次', async () => {
    let release: (() => void) | undefined
    const gate = new Promise<void>((resolve) => { release = resolve })
    let calls = 0
    serveTwoBatches(async () => {
      calls += 1
      if (calls > 1) await gate
      return HttpResponse.json(batchDetail('slow', { execution_status: 'running', counts: { running: 1 }, current_item: slowItem, items: [slowItem] }))
    })

    render(<ImportCenter />)
    await openFromList('slow')
    await openFromList('fast')
    expect(await screen.findByText('当前处理项：快批次当前项')).toBeVisible()

    await act(async () => {
      release!()
      await new Promise((resolve) => setTimeout(resolve, 20))
    })

    expect(screen.getByText('当前处理项：快批次当前项')).toBeVisible()
    expect(screen.queryByText('当前处理项：慢批次当前项')).not.toBeInTheDocument()
    expect(window.location.search).toBe('?batch=fast')
  })

  it('旧批次的迟到执行轮询不覆盖新批次', async () => {
    let release: (() => void) | undefined
    const gate = new Promise<void>((resolve) => { release = resolve })
    let calls = 0
    serveTwoBatches(async () => {
      calls += 1
      if (calls > 1) await gate
      return HttpResponse.json(batchDetail('slow', { execution_status: 'running', counts: { running: 1 }, current_item: slowItem, items: [slowItem] }))
    })

    render(<ImportCenter />)
    await openFromList('slow')
    expect(await screen.findByText('当前处理项：慢批次当前项')).toBeVisible()

    const tick = batchPollTick()!
    let pending: Promise<unknown> | undefined
    await act(async () => { pending = Promise.resolve(tick()) })

    await openFromList('fast')
    expect(await screen.findByText('当前处理项：快批次当前项')).toBeVisible()

    await act(async () => {
      release!()
      await pending
      await new Promise((resolve) => setTimeout(resolve, 20))
    })

    expect(screen.getByText('当前处理项：快批次当前项')).toBeVisible()
    expect(screen.queryByText('当前处理项：慢批次当前项')).not.toBeInTheDocument()
    expect(window.location.search).toBe('?batch=fast')
  })

  it('旧批次的迟到动作响应不覆盖新批次', async () => {
    let release: (() => void) | undefined
    const gate = new Promise<void>((resolve) => { release = resolve })
    server.use(
      http.get(`${BASE}/imports/batches`, () =>
        HttpResponse.json({
          items: [batchSummary('idle-batch'), batchSummary('fast', { execution_status: 'running' })],
          total: 2, page: 1, page_size: 20,
        }),
      ),
      http.get(`${BASE}/imports/batches/idle-batch`, () =>
        HttpResponse.json(batchDetail('idle-batch', { execution_status: 'idle', counts: { discovered: 1 }, items: [{ id: 'i1', source_order: 1, source_url: 'https://zujuan.xkw.com/p1', paper_title: '慢批次第一份', status: 'discovered' }] })),
      ),
      http.get(`${BASE}/imports/batches/fast`, () =>
        HttpResponse.json(batchDetail('fast', { execution_status: 'running', counts: { running: 1 }, current_item: fastItem, items: [fastItem] })),
      ),
      http.post(`${BASE}/imports/batches/idle-batch/start`, async () => {
        await gate
        return HttpResponse.json(batchDetail('idle-batch', { execution_status: 'running', counts: { running: 1 }, current_item: { ...slowItem, paper_title: '慢批次已开始' } }))
      }),
    )

    render(<ImportCenter />)
    await openFromList('idle-batch')
    expect(await screen.findByRole('button', { name: '开始处理' })).toBeVisible()

    let pending: Promise<unknown> | undefined
    await act(async () => { pending = Promise.resolve(userEvent.click(screen.getByRole('button', { name: '开始处理' }))) })

    await openFromList('fast')
    expect(await screen.findByText('当前处理项：快批次当前项')).toBeVisible()

    await act(async () => {
      release!()
      await pending
      await new Promise((resolve) => setTimeout(resolve, 20))
    })

    expect(screen.getByText('当前处理项：快批次当前项')).toBeVisible()
    expect(screen.queryByText('当前处理项：慢批次已开始')).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: '取消处理' })).toBeEnabled()
    expect(window.location.search).toBe('?batch=fast')
  })
})

describe('清单窗口与执行轮询开销', () => {
  it('超出首屏窗口的失败项仍可见并提供重试入口', async () => {
    window.history.replaceState(null, '', '/imports?batch=long')
    const item201 = { ...failedItem, id: 'item-201', source_order: 201 }
    server.use(
      http.get(`${BASE}/imports/batches/long`, () =>
        HttpResponse.json(batchDetail('long', {
          execution_status: 'paused',
          items_truncated: true,
          discovered: 220,
          counts: { failed: 1, queued: 19 },
          items: [],
          current_item: item201,
        })),
      ),
      http.post(`${BASE}/imports/batch-items/item-201/retry`, () =>
        HttpResponse.json(batchDetail('long', { execution_status: 'running', counts: { queued: 19, running: 1 }, items_truncated: true, items: [], current_item: item201 })),
      ),
    )

    render(<ImportCenter />)

    expect(await screen.findByText('当前处理项：第一份')).toBeVisible()
    expect(screen.getByText(/识别处理失败/)).toBeVisible()
    expect(screen.getByText(/仅展示前 200 项/)).toBeVisible()

    await userEvent.click(screen.getByRole('button', { name: '重试' }))

    await waitFor(() => expect(requestCount('POST', '/api/v1/imports/batch-items/item-201/retry')).toBe(1))
    expect(await screen.findByRole('button', { name: '取消处理' })).toBeVisible()
    expect(screen.queryByRole('button', { name: '继续处理' })).not.toBeInTheDocument()
  })

  it('执行轮询只在批次状态变化时刷新任务列表，不每秒重拉列表', async () => {
    let slowList = false
    window.history.replaceState(null, '', '/imports?batch=steady')
    server.use(
      http.get(`${BASE}/imports`, async () => {
        if (slowList) await delay(150)
        return emptyList()
      }),
      http.get(`${BASE}/imports/batches/steady`, () =>
        HttpResponse.json(batchDetail('steady', { execution_status: 'running', counts: { running: 1 }, current_item: { ...failedItem, status: 'running' } })),
      ),
    )

    render(<ImportCenter />)
    expect(await screen.findByRole('button', { name: '取消处理' })).toBeVisible()
    const baseline = requestCount('GET', '/api/v1/imports')

    // 首次观察到该批次状态时允许刷新一次任务列表。
    await runBatchPollTick()
    const afterFirst = requestCount('GET', '/api/v1/imports')
    expect(afterFirst - baseline).toBeLessThanOrEqual(1)

    // 同一状态下的后续轮询不再重拉列表，也不会把清单操作置于禁用态。
    slowList = true
    const tick = batchPollTick()!
    let pending: Promise<unknown> | undefined
    await act(async () => {
      pending = Promise.resolve(tick())
      await new Promise((resolve) => setTimeout(resolve, 40))
    })
    expect(screen.getByRole('button', { name: '取消处理' })).toBeEnabled()
    await act(async () => { await pending })
    await runBatchPollTick()

    expect(requestCount('GET', '/api/v1/imports')).toBe(afterFirst)
    expect(screen.getByRole('button', { name: '取消处理' })).toBeEnabled()
  })

  it('开始处理后轮询一次即让派发的新任务出现在任务列表里', async () => {
    let phase: 'scanning' | 'ready' | 'running' = 'scanning'
    const dispatchedJob = {
      id: 'import-new',
      batch_id: 'idle-batch',
      paper_id: 'paper-new',
      paper_title: '新派发试卷',
      source: 'zjw',
      status: 'running',
      stage: 'mineru',
      progress: 0.1,
      error_code: null,
      created_at: '2026-10-05T03:10:00Z',
      started_at: '2026-10-05T03:10:01Z',
      finished_at: null,
      retry_count: 0,
      cancel_requested: false,
      stage_states: { mineru: { status: 'running', progress: 0.1 } },
    }
    window.history.replaceState(null, '', '/imports?batch=idle-batch')
    server.use(
      http.get(`${BASE}/imports`, () =>
        phase === 'running'
          ? HttpResponse.json({ items: [dispatchedJob], total: 1, page: 1, page_size: 20 })
          : emptyList()),
      http.get(`${BASE}/imports/batches/idle-batch`, () =>
        HttpResponse.json(batchDetail('idle-batch', phase === 'scanning'
          ? { status: 'running', execution_status: 'idle', counts: { discovered: 1 } }
          : {
              execution_status: phase === 'running' ? 'running' : 'idle',
              counts: phase === 'running' ? { running: 1 } : { discovered: 1 },
              items: [{ id: 'i1', source_order: 1, source_url: 'https://zujuan.xkw.com/p1', paper_title: '第一份', status: 'discovered' }],
            })),
      ),
      http.post(`${BASE}/imports/batches/idle-batch/start`, () => {
        phase = 'running'
        return HttpResponse.json(batchDetail('idle-batch', { execution_status: 'running', counts: { running: 1 } }))
      }),
    )

    render(<ImportCenter />)
    expect(await screen.findByRole('button', { name: '取消自动采集' })).toBeVisible()

    // 采集结束：轮询观察到 'completed:idle' 并刷新一次列表。
    phase = 'ready'
    await runBatchPollTick()
    await userEvent.click(await screen.findByRole('button', { name: '开始处理' }))
    expect(await screen.findByRole('button', { name: '取消处理' })).toBeVisible()

    // 执行开始：状态变化后再次刷新列表，派发的新任务出现在列表里。
    await runBatchPollTick()

    expect(await screen.findByRole('button', { name: /新派发试卷/ })).toBeVisible()
  })
})

describe('批次详情加载失败后的恢复入口', () => {
  it('刷新会重试该批次：失败保持可见，恢复后显示清单', async () => {
    let failing = true
    window.history.replaceState(null, '', '/imports?batch=broken')
    server.use(
      http.get(`${BASE}/imports/batches/broken`, () =>
        failing
          ? HttpResponse.json({ error: { code: 'RESOURCE_NOT_FOUND', message: '批次不存在' } }, { status: 404 })
          : HttpResponse.json(batchDetail('broken', { execution_status: 'idle', counts: { discovered: 1 } })),
      ),
    )

    render(<ImportCenter />)
    expect(await screen.findByRole('alert')).toHaveTextContent('请求的数据不存在或已被删除。')

    await userEvent.click(screen.getByRole('button', { name: '刷新' }))
    await waitFor(() => expect(requestCount('GET', '/api/v1/imports/batches/broken')).toBe(2))
    expect(await screen.findByRole('alert')).toHaveTextContent('请求的数据不存在或已被删除。')
    expect(screen.queryByRole('region', { name: '采集批次清单' })).not.toBeInTheDocument()

    failing = false
    await waitFor(() => expect(screen.getByRole('button', { name: '刷新' })).toBeEnabled())
    await userEvent.click(screen.getByRole('button', { name: '刷新' }))

    expect(await screen.findByRole('button', { name: '开始处理' })).toBeVisible()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })
})

describe('采集批次列表入口', () => {
  it('列表加载失败显示错误与重试入口，重试成功后展示批次', async () => {
    let failing = true
    server.use(
      http.get(`${BASE}/imports/batches`, () =>
        failing
          ? HttpResponse.json({ error: { code: 'RATE_LIMITED', message: '稍后重试' } }, { status: 503 })
          : HttpResponse.json({ items: [batchSummary('listed')], total: 1, page: 1, page_size: 20 })),
    )

    render(<ImportCenter />)
    await userEvent.click(screen.getByRole('button', { name: '采集批次' }))

    expect(await screen.findByRole('alert')).toHaveTextContent('请求过于频繁，请稍后重试。')
    expect(screen.queryByText('暂无采集批次')).not.toBeInTheDocument()

    failing = false
    await userEvent.click(screen.getByRole('button', { name: '重试加载' }))

    expect(await screen.findByRole('button', { name: /listed/ })).toBeVisible()
  })

  it('列表按 total 控制翻页并在翻页后展示第二页批次', async () => {
    server.use(
      http.get(`${BASE}/imports/batches`, ({ request }) => {
        const page = Number(new URL(request.url).searchParams.get('page') ?? '1')
        return HttpResponse.json({
          items: [batchSummary(page === 1 ? 'first-page' : 'second-page')],
          total: 21, page, page_size: 20,
        })
      }),
    )

    render(<ImportCenter />)
    await userEvent.click(screen.getByRole('button', { name: '采集批次' }))

    expect(await screen.findByRole('button', { name: /first-page/ })).toBeVisible()
    expect(screen.getByRole('button', { name: '上一页' })).toBeDisabled()

    await userEvent.click(screen.getByRole('button', { name: '下一页' }))

    expect(await screen.findByRole('button', { name: /second-page/ })).toBeVisible()
    expect(screen.getByRole('button', { name: '上一页' })).toBeEnabled()
    expect(screen.queryByRole('button', { name: /first-page/ })).not.toBeInTheDocument()
  })
})
