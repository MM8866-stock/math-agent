// 模块职责：前端自动化测试（frontend/tests/integration/import-center.test.tsx）。

import { act, screen, waitFor, within } from '@testing-library/react'
import { renderAsAdministrator as render } from '../helpers/authenticated-component-fixture'
import userEvent from '@testing-library/user-event'
import { delay, http, HttpResponse } from 'msw'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { ImportCenter } from '@/features/imports/ImportCenter'
import { usePolling } from '@/lib/hooks/usePolling'
import { server } from '../msw/server'


vi.mock('@/lib/hooks/usePolling', () => ({ usePolling: vi.fn() }))


const BASE = 'http://localhost:3000/api/v1'
const zjwSourceGate = { paused: false, reason: null, retry_after_seconds: 0, revision: 'import-center-gate' }
const runningJob = {
  id: 'import-1',
  batch_id: 'batch-1',
  paper_id: 'paper-1',
  paper_title: '2026年徐汇期末',
  source: 'zjw',
  status: 'running',
  stage: 'mineru',
  progress: 0.35,
  error_code: null,
  created_at: '2026-07-12T00:00:00Z',
  started_at: '2026-07-12T00:01:00Z',
  finished_at: null,
  retry_count: 0,
  cancel_requested: false,
  stage_states: {
    preparing_pdf: { status: 'succeeded' },
    mineru: { status: 'running', progress: 0.35 },
  },
}

const secondJob = {
  ...runningJob,
  id: 'import-2',
  paper_id: 'paper-2',
  paper_title: '2026年黄浦期末',
}

let cancelRequested = false
let slowRefresh = false
let failListRefresh = false
let failDetailRefresh = false

beforeEach(() => {
  vi.mocked(usePolling).mockClear()
  cancelRequested = false
  slowRefresh = false
  failListRefresh = false
  failDetailRefresh = false
  server.use(
    http.get(`${BASE}/imports`, async () => {
      if (slowRefresh) await delay(120)
      if (failListRefresh) {
        return HttpResponse.json(
          { error: { code: 'IMPORT_LIST_UNAVAILABLE', message: 'list unavailable' } },
          { status: 503 },
        )
      }
      return HttpResponse.json({ items: [runningJob], total: 1, page: 1, page_size: 20 })
    }),
    http.get(`${BASE}/imports/:jobId`, async ({ params }) => {
      if (params.jobId === 'zjw-source-gate') return HttpResponse.json(zjwSourceGate)
      if (slowRefresh) await delay(120)
      if (failDetailRefresh) {
        return HttpResponse.json(
          { error: { code: 'IMPORT_DETAIL_UNAVAILABLE', message: 'detail unavailable' } },
          { status: 503 },
        )
      }
      return HttpResponse.json(runningJob)
    }),
    http.post(`${BASE}/imports/:jobId/cancel`, () => {
      cancelRequested = true
      return HttpResponse.json({
        ...runningJob,
        status: 'cancelled',
        stage: null,
        cancel_requested: true,
        finished_at: '2026-07-12T00:02:00Z',
      })
    }),
  )
})

function activeJobPollTick() {
  const call = [...vi.mocked(usePolling).mock.calls].reverse().find(
    ([enabled, , options]) => enabled && options?.intervalMs === 2000,
  )
  expect(call).toBeDefined()
  return call![1]
}

async function runActiveJobPollTick() {
  let result: boolean | void = undefined
  await act(async () => {
    result = await activeJobPollTick()()
  })
  return result
}

describe('ImportCenter', () => {
  it('keeps old detail visible while refreshing', async () => {
    const user = userEvent.setup()
    render(<ImportCenter />)

    expect((await screen.findAllByText('2026年徐汇期末')).length).toBeGreaterThan(0)
    slowRefresh = true
    await user.click(screen.getByRole('button', { name: '刷新' }))

    expect(screen.getAllByText('2026年徐汇期末').length).toBeGreaterThan(0)
    expect(screen.getByRole('button', { name: '刷新中' })).toBeDisabled()
    await waitFor(() => expect(screen.getByRole('button', { name: '刷新' })).toBeEnabled())
  })

  it('confirms cancellation and maps it to the import cancel API', async () => {
    const user = userEvent.setup()
    render(<ImportCenter />)

    await user.click(await screen.findByRole('button', { name: '展开试卷 2026年徐汇期末 的任务详情' }))
    await user.click(await screen.findByRole('button', { name: '取消任务' }))
    expect(
      screen.getByText('取消后将停止当前及后续处理，已生成的排错信息会保留。'),
    ).toBeVisible()
    await user.click(screen.getByRole('button', { name: '确认取消' }))

    await waitFor(() => expect(cancelRequested).toBe(true))
    expect((await screen.findAllByText('已取消')).length).toBeGreaterThan(0)
  })

  it('ignores a stale detail response after another job is selected', async () => {
    server.use(
      http.get(`${BASE}/imports`, () =>
        HttpResponse.json({ items: [runningJob, secondJob], total: 2, page: 1, page_size: 20 }),
      ),
      http.get(`${BASE}/imports/:jobId`, async ({ params }) => {
        if (params.jobId === 'zjw-source-gate') return HttpResponse.json(zjwSourceGate)
        if (params.jobId === 'import-1') await delay(150)
        if (params.jobId === 'import-2') await delay(80)
        return HttpResponse.json(params.jobId === 'import-1' ? runningJob : secondJob)
      }),
    )
    const user = userEvent.setup()
    render(<ImportCenter />)

    await user.click(await screen.findByRole('button', { name: '展开试卷 2026年黄浦期末 的任务详情' }))
    expect(screen.queryByRole('heading', { name: '2026年徐汇期末' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '取消任务' })).not.toBeInTheDocument()
    expect(await screen.findByRole('heading', { name: '2026年黄浦期末' })).toBeVisible()
    await delay(180)

    expect(screen.getByRole('heading', { name: '2026年黄浦期末' })).toBeVisible()
    expect(screen.queryByRole('heading', { name: '2026年徐汇期末' })).not.toBeInTheDocument()
  })

  it('reports a list refresh failure to the polling backoff', async () => {
    render(<ImportCenter />)
    expect((await screen.findAllByText('2026年徐汇期末')).length).toBeGreaterThan(0)
    failListRefresh = true

    const result = await runActiveJobPollTick()

    expect(result).toBe(false)
    expect(await screen.findByRole('alert')).toBeVisible()
  })

  it('reports a detail refresh failure to the polling backoff', async () => {
    const user = userEvent.setup()
    render(<ImportCenter />)
    await user.click(await screen.findByRole('button', { name: '展开试卷 2026年徐汇期末 的任务详情' }))
    expect(await screen.findByRole('heading', { name: '2026年徐汇期末' })).toBeVisible()
    failDetailRefresh = true

    const result = await runActiveJobPollTick()

    expect(result).toBe(false)
    expect(await screen.findByRole('alert')).toBeVisible()
  })

  it('loads later pages and reports only counters supplied by the backend', async () => {
    server.use(
      http.get(`${BASE}/imports`, ({ request }) => {
        const page = Number(new URL(request.url).searchParams.get('page') || '1')
        const item = page === 1
          ? { ...runningJob, stage_states: { routing: { status: 'succeeded', candidate_count: 7, review_required_count: 2, created_count: 3, duplicate_count: 4 } } }
          : secondJob
        return HttpResponse.json({ items: [item], total: 21, page, page_size: 20 })
      }),
      http.get(`${BASE}/imports/:jobId`, ({ params }) =>
        HttpResponse.json(
          params.jobId === 'zjw-source-gate'
            ? zjwSourceGate
            : params.jobId === 'import-1' ? runningJob : secondJob,
        ),
      ),
    )
    const user = userEvent.setup()
    render(<ImportCenter />)

    expect(await screen.findByText('当前页已路由题')).toBeVisible()
    expect(screen.getByText('7')).toBeVisible()
    expect(screen.getByText('当前页待审核')).toBeVisible()
    expect(screen.getByText('当前页新增题')).toBeVisible()
    expect(screen.getByText('当前页重复复用')).toBeVisible()
    await user.click(screen.getByRole('button', { name: '下一页' }))

    expect(await screen.findByRole('button', { name: '展开试卷 2026年黄浦期末 的任务详情' })).toBeVisible()
    expect(screen.getByText('第 2 / 2 页 · 共 21 条')).toBeVisible()
  })

  it('opens the task passed by ?job= even when it is not on the current page', async () => {
    server.use(
      http.get(`${BASE}/imports/:jobId`, ({ params }) =>
        HttpResponse.json(
          params.jobId === 'zjw-source-gate'
            ? zjwSourceGate
            : params.jobId === 'import-9'
            ? {
                ...runningJob,
                id: 'import-9',
                paper_id: 'paper-9',
                paper_title: '历史任务',
                status: 'succeeded',
                stage: null,
                progress: 1,
                finished_at: '2026-07-12T00:05:00Z',
              }
            : runningJob,
        ),
      ),
    )
    render(<ImportCenter initialJobId="import-9" />)

    // 当前页的列表照常渲染，跳转进来的任务额外占一行并且已经展开。
    expect((await screen.findAllByText('2026年徐汇期末')).length).toBeGreaterThan(0)
    const expandedRow = await screen.findByRole('button', {
      name: '收起试卷 历史任务 的任务详情',
    })
    expect(expandedRow).toHaveAttribute('aria-expanded', 'true')
    expect(expandedRow).toHaveTextContent('历史任务')
  })

  it('closes the confirmation dialog and surfaces actionable error text when single import deletion fails with 409', async () => {
    const failedJob = {
      ...runningJob,
      id: 'failed-job-1',
      status: 'failed',
      stage: 'extracting_questions',
      progress: 0,
      error_code: 'ZJW_QUESTION_FAILED',
      retry_action: 'none',
    }
    server.use(
      http.get(`${BASE}/imports`, () => HttpResponse.json({ items: [failedJob], total: 1, page: 1, page_size: 20 })),
      http.get(`${BASE}/imports/failed-job-1`, () => HttpResponse.json(failedJob)),
      http.delete(`${BASE}/imports/failed-job-1`, () =>
        HttpResponse.json(
          {
            error: {
              code: 'RESOURCE_IN_USE',
              message: 'A reprocess of this import is still running',
              details: { reason: 'import_reprocess_running' },
            },
          },
          { status: 409 },
        ),
      ),
    )

    const user = userEvent.setup()
    render(<ImportCenter />)

    await user.click(await screen.findByRole('button', { name: '展开试卷 2026年徐汇期末 的任务详情' }))
    await user.click(await screen.findByRole('button', { name: '删除导入' }))
    const dialog = await screen.findByRole('dialog')
    await user.click(within(dialog).getByRole('button', { name: '确认删除导入' }))

    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(await screen.findByRole('alert')).toHaveTextContent(
      '该导入仍有进行中的重处理任务，请待其完成后再删除或等待系统自动清理。',
    )
  })
})
