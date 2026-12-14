// 模块职责：前端自动化测试（frontend/tests/integration/import-center-batch-retry.test.tsx）。
/**
 * 模块职责：验收导入中心的三层「一键重试」体验：
 * 1) 列表行内快捷「重试」按钮（不展开详情直接重试，不可重试历史记录不显示）；
 * 2) 顶部「一键重试失败任务」（跨页扫描、去重、混排普通与清单项、部分失败汇总）；
 * 3) 全部失败项均不可重试时的友好提示；
 * 4) 勾选后批量操作栏「重试已选失败任务」对普通用户也可用。
 */

import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { ImportCenter } from '@/features/imports/ImportCenter'
import { usePolling } from '@/lib/hooks/usePolling'
import { renderAsAdministrator, renderWithAuth, testRegularUser } from '../helpers/authenticated-component-fixture'
import { server } from '../msw/server'

vi.mock('@/lib/hooks/usePolling', () => ({ usePolling: vi.fn() }))

const BASE = 'http://localhost:3000/api/v1'

function failedJob(id: string, over: Record<string, unknown> = {}) {
  return {
    id,
    batch_id: 'batch-1',
    paper_id: `paper-${id}`,
    paper_title: `试卷 ${id}`,
    source: 'zjw',
    status: 'failed',
    stage: 'extracting_questions',
    progress: 0.4,
    error_code: 'ZJW_QUESTION_FAILED',
    created_at: '2026-12-14T10:00:00Z',
    started_at: '2026-12-14T10:01:00Z',
    finished_at: '2026-12-14T10:02:00Z',
    retry_count: 0,
    cancel_requested: false,
    stage_states: {},
    retry_action: 'job',
    retry_target: null,
    ...over,
  }
}

beforeEach(() => {
  vi.mocked(usePolling).mockClear()
})

describe('失败任务一键重试', () => {
  it('行内快捷「重试」不展开详情即可弹窗提交，不可重试记录不显示行内「重试」', async () => {
    const retryable = failedJob('job-1', {
      paper_title: '可重试试卷',
      retry_action: 'batch_item',
      retry_target: {
        batch_id: 'batch-1',
        item_id: 'item-1',
        failure_at: '2026-12-14T10:02:00Z',
        requires_confirmation: false,
        resumes_batch: true,
      },
    })
    const stale = failedJob('job-2', {
      paper_title: '已被替代旧记录',
      retry_action: 'none',
      retry_target: null,
    })

    const detailFetches: string[] = []
    const itemRetries: Array<Record<string, string | null>> = []
    let items = [retryable, stale]

    server.use(
      http.get(`${BASE}/imports`, () => HttpResponse.json({
        items,
        total: items.length,
        summary: { active_count: 0, awaiting_crop_count: 0, review_pending_count: 0, failed_count: items.length, completed_count: 0 },
      })),
      http.get(`${BASE}/imports/:jobId`, ({ params }) => {
        if (params.jobId === 'job-1' || params.jobId === 'job-2') {
          detailFetches.push(String(params.jobId))
        }
        return HttpResponse.json(retryable)
      }),
      http.post(`${BASE}/imports/batch-items/:itemId/retry`, ({ params, request }) => {
        const url = new URL(request.url)
        itemRetries.push({
          itemId: String(params.itemId),
          acknowledged_failure_at: url.searchParams.get('acknowledged_failure_at'),
          expected_job_id: url.searchParams.get('expected_job_id'),
        })
        items = [stale]
        return HttpResponse.json({
          batch_id: 'batch-1',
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
    renderAsAdministrator(<ImportCenter />)

    const retryableRow = (await screen.findByText('可重试试卷')).closest('tr')!
    const staleRow = screen.getByText('已被替代旧记录').closest('tr')!

    expect(within(retryableRow).getByRole('button', { name: '重试' })).toBeVisible()
    expect(within(staleRow).queryByRole('button', { name: '重试' })).not.toBeInTheDocument()
    expect(within(staleRow).getByRole('button', { name: '排查失败' })).toBeVisible()

    await user.click(within(retryableRow).getByRole('button', { name: '重试' }))
    expect(detailFetches).toEqual([])
    const dialog = await screen.findByRole('dialog')
    await user.click(within(dialog).getByRole('button', { name: '确认重试' }))

    await waitFor(() => expect(itemRetries).toEqual([
      {
        itemId: 'item-1',
        acknowledged_failure_at: '2026-12-14T10:02:00Z',
        expected_job_id: 'job-1',
      },
    ]))
    expect(await screen.findByText('已重新加入批次重试队列。')).toBeVisible()
  })

  it('顶部「一键重试失败任务」跨页扫描、去重、混排重试并汇总部分失败', async () => {
    const job1 = failedJob('job-a', {
      paper_id: 'paper-shared',
      paper_title: '试卷 A（最新）',
      retry_action: 'job',
    })
    const job1DuplicatePaper = failedJob('job-a-older', {
      paper_id: 'paper-shared',
      paper_title: '试卷 A（较旧）',
      retry_action: 'job',
    })
    const staleNone = failedJob('job-none', {
      paper_title: '历史失败不重跑',
      retry_action: 'none',
    })
    const batchItemFail = failedJob('job-b', {
      paper_id: 'paper-b',
      paper_title: '试卷 B（清单失败）',
      retry_action: 'batch_item',
      retry_target: {
        batch_id: 'batch-1',
        item_id: 'item-b',
        failure_at: '2026-12-14T11:00:00Z',
        requires_confirmation: true,
        resumes_batch: true,
      },
    })

    const submitted: string[] = []
    server.use(
      http.get(`${BASE}/imports`, ({ request }) => {
        const url = new URL(request.url)
        const page = Number(url.searchParams.get('page') || '1')
        const pageSize = Number(url.searchParams.get('page_size') || '20')
        if (pageSize === 100 && url.searchParams.get('status') === 'failed') {
          if (page === 1) {
            return HttpResponse.json({
              items: [job1, staleNone],
              total: 102,
              summary: { active_count: 0, awaiting_crop_count: 0, review_pending_count: 0, failed_count: 4, completed_count: 0 },
            })
          }
          return HttpResponse.json({
            items: [job1DuplicatePaper, batchItemFail],
            total: 102,
            summary: { active_count: 0, awaiting_crop_count: 0, review_pending_count: 0, failed_count: 4, completed_count: 0 },
          })
        }
        return HttpResponse.json({
          items: [job1, batchItemFail],
          total: 2,
          summary: { active_count: 0, awaiting_crop_count: 0, review_pending_count: 0, failed_count: 2, completed_count: 0 },
        })
      }),
      http.post(`${BASE}/imports/:jobId/retry`, ({ params }) => {
        submitted.push(`job:${params.jobId}`)
        return HttpResponse.json({ ...job1, status: 'queued' })
      }),
      http.post(`${BASE}/imports/batch-items/:itemId/retry`, ({ params }) => {
        submitted.push(`item:${params.itemId}`)
        return HttpResponse.json(
          { error: { code: 'IDEMPOTENCY_CONFLICT', message: '原任务关联已变化，请刷新后重试' } },
          { status: 409 },
        )
      }),
    )

    const user = userEvent.setup()
    renderAsAdministrator(<ImportCenter />)

    await user.click(await screen.findByRole('button', { name: '一键重试失败任务' }))
    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByRole('heading', { name: '确认一键重试 2 条失败任务？' })).toBeVisible()
    expect(within(dialog).getByText(/高风险失败/)).toBeVisible()
    await user.click(within(dialog).getByRole('button', { name: '确认核对并一键重试' }))

    await waitFor(() => expect(submitted).toEqual(['job:job-a', 'item:item-b']))
    expect(await screen.findByText(/批量重试完成：成功 1 项 \/ 失败 1 项。/)).toBeVisible()
    expect(screen.getByText('试卷 B（清单失败）：原任务关联已变化，请刷新后重试')).toBeVisible()
  })

  it('全部失败记录均不可重试时，点击顶部按钮不弹窗且不发起写请求', async () => {
    const staleOnly = failedJob('job-stale', {
      paper_title: '历史已替代',
      retry_action: 'none',
    })
    let writeCalls = 0
    server.use(
      http.get(`${BASE}/imports`, () => HttpResponse.json({
        items: [staleOnly],
        total: 1,
        summary: { active_count: 0, awaiting_crop_count: 0, review_pending_count: 0, failed_count: 1, completed_count: 0 },
      })),
      http.post(`${BASE}/imports/:jobId/retry`, () => {
        writeCalls += 1
        return HttpResponse.json(staleOnly)
      }),
      http.post(`${BASE}/imports/batch-items/:itemId/retry`, () => {
        writeCalls += 1
        return HttpResponse.json({})
      }),
    )

    const user = userEvent.setup()
    renderAsAdministrator(<ImportCenter />)

    await user.click(await screen.findByRole('button', { name: '一键重试失败任务' }))
    expect(await screen.findByText(/当前筛选范围内没有可重试的失败任务/)).toBeVisible()
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(writeCalls).toBe(0)
  })

  it('普通用户勾选失败任务后可通过「重试已选失败任务」直接批量重试', async () => {
    const j1 = failedJob('job-u1', { paper_title: '普通用户试卷 1', retry_action: 'job' })
    const j2 = failedJob('job-u2', {
      paper_title: '普通用户试卷 2',
      retry_action: 'batch_item',
      retry_target: {
        batch_id: 'batch-u',
        item_id: 'item-u2',
        failure_at: null,
        requires_confirmation: false,
        resumes_batch: false,
      },
    })
    const calls: string[] = []
    server.use(
      http.get(`${BASE}/imports`, () => HttpResponse.json({
        items: [j1, j2],
        total: 2,
        summary: { active_count: 0, awaiting_crop_count: 0, review_pending_count: 0, failed_count: 2, completed_count: 0 },
      })),
      http.post(`${BASE}/imports/:jobId/retry`, ({ params }) => {
        calls.push(`job:${params.jobId}`)
        return HttpResponse.json({ ...j1, status: 'queued' })
      }),
      http.post(`${BASE}/imports/batch-items/:itemId/retry`, ({ params }) => {
        calls.push(`item:${params.itemId}`)
        return HttpResponse.json({
          batch_id: 'batch-u',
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
    renderWithAuth(<ImportCenter />, testRegularUser)

    await user.click(await screen.findByRole('checkbox', { name: '选择试卷 普通用户试卷 1' }))
    await user.click(screen.getByRole('checkbox', { name: '选择试卷 普通用户试卷 2' }))
    expect(screen.queryByRole('button', { name: '批量删除导入' })).not.toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: '重试已选失败任务 (2)' }))
    const dialog = await screen.findByRole('dialog')
    await user.click(within(dialog).getByRole('button', { name: '确认一键重试' }))

    await waitFor(() => expect(calls).toEqual(['job:job-u1', 'item:item-u2']))
    expect(await screen.findByText('批量重试完成：成功 2 项 / 失败 0 项。')).toBeVisible()
  })

  it('展开详情发现任务已在处理中时，同步更新列表行状态与进度并激活列表轮询', async () => {
    const staleFailedRow = failedJob('job-desync', {
      paper_title: '大境中学高三5月调研',
      progress: 0,
      stage: 'extracting_questions',
      stage_states: { extracting_questions: { status: 'failed', finished_count: 20, question_count: 21 } },
      retry_action: 'batch_item',
      retry_target: {
        batch_id: 'batch-1',
        item_id: 'item-desync',
        failure_at: '2026-12-14T10:02:00Z',
        requires_confirmation: false,
        resumes_batch: true,
      },
    })
    const liveRunningDetail = {
      ...staleFailedRow,
      status: 'running',
      stage: 'routing',
      progress: 0.55,
      error_code: null,
      finished_at: null,
      retry_action: 'none',
      retry_target: null,
      stage_states: {
        extracting_questions: { status: 'succeeded', elapsed_ms: 12000 },
        routing: { status: 'running' },
      },
    }

    server.use(
      http.get(`${BASE}/imports`, () => HttpResponse.json({
        items: [staleFailedRow],
        total: 1,
        summary: { active_count: 0, awaiting_crop_count: 0, review_pending_count: 0, failed_count: 1, completed_count: 0 },
      })),
      http.get(`${BASE}/imports/job-desync`, () => HttpResponse.json(liveRunningDetail)),
    )

    const user = userEvent.setup()
    renderAsAdministrator(<ImportCenter />)

    const expandButton = await screen.findByRole('button', { name: '展开试卷 大境中学高三5月调研 的任务详情' })
    const row = expandButton.closest('tr')!
    expect(within(row).getByText('处理失败')).toBeVisible()

    await user.click(expandButton)

    await waitFor(() => expect(within(row).getByText('处理中')).toBeVisible())
    expect(within(row).getByText('55%')).toBeVisible()
    expect(within(row).queryByText('处理失败')).not.toBeInTheDocument()
    expect(within(row).queryByRole('button', { name: '重试' })).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: '取消任务' })).toBeVisible()

    const calls = vi.mocked(usePolling).mock.calls
    const batchIdx = calls.findLastIndex(([, , options]) => options?.intervalMs === 1000)
    expect(batchIdx).toBeGreaterThanOrEqual(0)
    expect(Boolean(calls[batchIdx + 1]?.[0])).toBe(true)
    expect(Boolean(calls[batchIdx + 2]?.[0])).toBe(true)
  })

  it('batch_retry_queued 为 true 时显示排队重试中且隐藏重试入口并保持轮询', async () => {
    const queuedRetryJob = failedJob('job-queued-retry', {
      paper_title: '队列等待重试试卷',
      progress: 0,
      error_code: 'ZJW_QUESTION_FAILED',
      retry_action: 'none',
      retry_target: null,
      batch_retry_queued: true,
    })

    server.use(
      http.get(`${BASE}/imports`, () => HttpResponse.json({
        items: [queuedRetryJob],
        total: 1,
        summary: { active_count: 1, awaiting_crop_count: 0, review_pending_count: 0, failed_count: 0, completed_count: 0 },
      })),
      http.get(`${BASE}/imports/job-queued-retry`, () => HttpResponse.json(queuedRetryJob)),
    )

    const user = userEvent.setup()
    renderAsAdministrator(<ImportCenter />)

    const expandButton = await screen.findByRole('button', { name: '展开试卷 队列等待重试试卷 的任务详情' })
    const row = expandButton.closest('tr')!
    expect(within(row).getByText('排队重试中')).toBeVisible()
    expect(within(row).getByText('等待批次调度')).toBeVisible()
    expect(within(row).getByText('排队中')).toBeVisible()
    expect(within(row).queryByText('处理失败')).not.toBeInTheDocument()
    expect(within(row).queryByRole('button', { name: '重试' })).not.toBeInTheDocument()
    expect(within(row).getByRole('button', { name: '查看详情' })).toBeVisible()

    await user.click(within(row).getByRole('button', { name: '查看详情' }))
    expect(await screen.findByText(/已重新加入批次重试队列，正等待批次依次启动/)).toBeVisible()
    expect(screen.queryByRole('button', { name: '重试失败阶段' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '删除导入' })).not.toBeInTheDocument()

    const calls = vi.mocked(usePolling).mock.calls
    const batchIdx = calls.findLastIndex(([, , options]) => options?.intervalMs === 1000)
    expect(batchIdx).toBeGreaterThanOrEqual(0)
    expect(Boolean(calls[batchIdx + 1]?.[0])).toBe(true)
    expect(Boolean(calls[batchIdx + 2]?.[0])).toBe(true)
  })
})
