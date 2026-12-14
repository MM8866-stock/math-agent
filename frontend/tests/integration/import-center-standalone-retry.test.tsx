// 模块职责：前端自动化测试（frontend/tests/integration/import-center-standalone-retry.test.tsx）。
/**
 * 模块职责：验收 ?job= 独立定位任务（不在当前列表页）上的「重新审核失败题」：
 * 入口按该任务自身计数显示、提交后可继续轮询该任务详情，且不误用列表页其他任务的数据。
 */

import { act, screen, waitFor, within } from '@testing-library/react'
import { renderAsAdministrator as render } from '../helpers/authenticated-component-fixture'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { ImportCenter } from '@/features/imports/ImportCenter'
import { usePolling } from '@/lib/hooks/usePolling'
import { server } from '../msw/server'

vi.mock('@/lib/hooks/usePolling', () => ({ usePolling: vi.fn() }))

const BASE = 'http://localhost:3000/api/v1'

function job(over: Record<string, unknown> = {}) {
  return {
    id: 'import-9',
    batch_id: 'batch-9',
    paper_id: 'paper-9',
    paper_title: '历史任务',
    source: 'zjw',
    status: 'succeeded',
    stage: null,
    progress: 1,
    error_code: null,
    created_at: '2026-10-14T00:00:00Z',
    started_at: '2026-10-14T00:01:00Z',
    finished_at: '2026-10-14T00:05:00Z',
    retry_count: 0,
    cancel_requested: false,
    stage_states: {},
    ...over,
  }
}

const standalone = job({ ai_review_retryable_count: 3 })
const otherJob = job({
  id: 'import-1', paper_id: 'paper-1', paper_title: '当前页任务', ai_review_retryable_count: 1,
})

let standaloneJob = standalone
const posted: Array<Record<string, unknown>> = []

beforeEach(() => {
  vi.mocked(usePolling).mockClear()
  posted.length = 0
  standaloneJob = standalone
  server.use(
    // 独立定位的任务不在当前页：列表只返回另一条记录。
    http.get(`${BASE}/imports`, () => HttpResponse.json({ items: [otherJob], total: 1, page: 1, page_size: 20 })),
    http.get(`${BASE}/imports/:jobId`, ({ params }) =>
      HttpResponse.json(params.jobId === 'import-9' ? standaloneJob : otherJob)),
  )
})

async function runEnabledPollTicks() {
  const ticks = vi.mocked(usePolling).mock.calls.filter(([enabled]) => enabled).map(([, tick]) => tick)
  for (const tick of ticks) {
    await act(async () => { await tick() })
  }
  return ticks.length
}

describe('?job= 独立定位任务的重审入口', () => {
  it('按被定位任务自身的计数显示入口，不借用列表页其他任务', async () => {
    render(<ImportCenter initialJobId="import-9" />)

    expect(await screen.findByRole('button', { name: '收起试卷 历史任务 的任务详情' })).toHaveAttribute('aria-expanded', 'true')
    // 两条任务都有可重审题，但入口只在各自展开的详情里各出现一次。
    expect(screen.getAllByRole('button', { name: '重新审核失败题' })).toHaveLength(1)
    expect(screen.getByRole('button', { name: '展开试卷 当前页任务 的任务详情' })).toBeVisible()
  })

  it('被定位任务没有可重审题时不显示入口', async () => {
    standaloneJob = job({ ai_review_retryable_count: 0 })
    render(<ImportCenter initialJobId="import-9" />)

    await screen.findByRole('button', { name: '收起试卷 历史任务 的任务详情' })
    expect(screen.queryByRole('button', { name: '重新审核失败题' })).not.toBeInTheDocument()
  })

  it('提交后刷新被定位任务详情，并在其回到运行中时继续轮询', async () => {
    const running = job({ ai_review_retryable_count: 3, status: 'running', stage: 'extracting_questions', progress: 0.4, finished_at: null })
    server.use(http.post(`${BASE}/imports/:jobId/ai-review/retry`, async ({ request }) => {
      posted.push((await request.json()) as Record<string, unknown>)
      standaloneJob = running
      return HttpResponse.json(running)
    }))
    const user = userEvent.setup()
    render(<ImportCenter initialJobId="import-9" />)

    await screen.findByRole('button', { name: '收起试卷 历史任务 的任务详情' })
    await user.click(screen.getByRole('button', { name: '重新审核失败题' }))
    const dialog = await screen.findByRole('dialog')
    await user.click(within(dialog).getByRole('button', { name: '重新审核失败题' }))

    await waitFor(() => expect(posted).toHaveLength(1))
    expect(posted[0].operation_id).toEqual(expect.any(String))
    // 被定位任务回到运行中：详情显示可取消，说明轮询会继续更新它。
    expect(await screen.findByRole('button', { name: '取消任务' })).toBeVisible()
    const enabled = await runEnabledPollTicks()
    expect(enabled).toBeGreaterThan(0)

    // 轮询到终态且服务端不再给出可重审题后入口消失。
    standaloneJob = job({ ai_review_retryable_count: 0 })
    await runEnabledPollTicks()
    await waitFor(() => expect(screen.queryByRole('button', { name: '重新审核失败题' })).not.toBeInTheDocument())
  })

  it('清单失败任务直接在任务详情通过「重试失败阶段」委派条目重试，不跳转清单', async () => {
    const batchItemCalls: Array<Record<string, string | null>> = []
    const failureAt = '2026-12-14T15:51:40+00:00'
    const failedManifestJob = job({
      id: 'import-9',
      batch_id: 'batch-9',
      status: 'failed',
      stage: 'extracting_questions',
      error_code: 'ZJW_VISION_RESULT_UNKNOWN',
      retry_action: 'batch_item',
      retry_target: {
        batch_id: 'batch-9',
        item_id: 'item-9',
        failure_at: failureAt,
        requires_confirmation: true,
        resumes_batch: true,
      },
    })
    standaloneJob = failedManifestJob
    server.use(
      http.post(`${BASE}/imports/batch-items/:itemId/retry`, async ({ params, request }) => {
        const url = new URL(request.url)
        batchItemCalls.push({
          itemId: String(params.itemId),
          acknowledged_failure_at: url.searchParams.get('acknowledged_failure_at'),
          expected_job_id: url.searchParams.get('expected_job_id'),
        })
        standaloneJob = job({
          id: 'import-9',
          batch_id: 'batch-9',
          status: 'failed',
          retry_action: 'none',
          retry_target: null,
        })
        return HttpResponse.json({
          batch_id: 'batch-9',
          status: 'completed',
          execution_status: 'running',
          scanned_pages: 1,
          discovered: 1,
          new: 1,
          skipped: 0,
          restricted: 0,
          reason: null,
          cancel_requested: false,
          polling_url: '',
          dispatch_pending: false,
          counts: { queued: 1 },
          items: [],
        })
      }),
    )

    const user = userEvent.setup()
    render(<ImportCenter initialJobId="import-9" />)

    await screen.findByRole('button', { name: '收起试卷 历史任务 的任务详情' })
    await user.click(screen.getByRole('button', { name: '重试失败阶段' }))
    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByText(/恢复该批次调度/)).toBeVisible()
    expect(within(dialog).getByText(/高风险异常/)).toBeVisible()
    await user.click(within(dialog).getByRole('button', { name: '确认核对并重试' }))

    await waitFor(() => expect(batchItemCalls).toEqual([
      {
        itemId: 'item-9',
        acknowledged_failure_at: failureAt,
        expected_job_id: 'import-9',
      },
    ]))
    expect(await screen.findByText('已重新加入批次重试队列。')).toBeVisible()
    await waitFor(() => expect(screen.queryByRole('button', { name: '重试失败阶段' })).not.toBeInTheDocument())
  })
})
