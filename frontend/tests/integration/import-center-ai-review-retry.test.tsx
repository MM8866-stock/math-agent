// 模块职责：前端自动化测试（frontend/tests/integration/import-center-ai-review-retry.test.tsx）。
/**
 * 模块职责：验收「重新审核失败题」的组件合同——确认文案、提交 operation_id、
 * 失败重提保持同一 UUID、成功后清空并刷新轮询、忙碌不可重复提交、不进入批量动作。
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
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i

function job(over: Record<string, unknown> = {}) {
  return {
    id: 'import-1',
    batch_id: 'batch-1',
    paper_id: 'paper-1',
    paper_title: '2026年徐汇期末',
    source: 'zjw',
    status: 'succeeded',
    stage: null,
    progress: 1,
    error_code: null,
    created_at: '2026-10-15T00:00:00Z',
    started_at: '2026-10-15T00:01:00Z',
    finished_at: '2026-10-15T00:05:00Z',
    retry_count: 0,
    cancel_requested: false,
    stage_states: {},
    ...over,
  }
}

const terminalJob = job({ ai_review_retryable_count: 2 })
const runningJob = job({ status: 'running', stage: 'extracting_questions', progress: 0.6, finished_at: null, ai_review_retryable_count: 2 })

let listJob = terminalJob
let detailJob = terminalJob
const posted: Array<Record<string, unknown>> = []
const calls: string[] = []

beforeEach(() => {
  vi.mocked(usePolling).mockClear()
  posted.length = 0
  calls.length = 0
  listJob = terminalJob
  detailJob = terminalJob
  server.use(
    http.get(`${BASE}/imports`, () => {
      calls.push('GET /imports')
      return HttpResponse.json({ items: [listJob], total: 1, page: 1, page_size: 20 })
    }),
    http.get(`${BASE}/imports/:jobId`, ({ params }) => {
      if (params.jobId === 'zjw-source-gate') {
        return HttpResponse.json({ paused: false, reason: null, retry_after_seconds: 0, revision: 'ai-review-gate' })
      }
      calls.push('GET /imports/:jobId')
      return HttpResponse.json(detailJob)
    }),
  )
})

/** 执行当前所有已启用的轮询回调；不依赖轮询注册顺序。 */
async function runEnabledPollTicks() {
  const ticks = vi.mocked(usePolling).mock.calls.filter(([enabled]) => enabled).map(([, tick]) => tick)
  for (const tick of ticks) {
    await act(async () => { await tick() })
  }
  return ticks.length
}

function enabledPollCount() {
  return vi.mocked(usePolling).mock.calls.filter(([enabled]) => enabled).length
}

async function expandJob(user: ReturnType<typeof userEvent.setup>) {
  await user.click(await screen.findByRole('button', { name: '展开试卷 2026年徐汇期末 的任务详情' }))
  expect(await screen.findByRole('heading', { name: '2026年徐汇期末' })).toBeVisible()
}

async function openRetryConfirm(user: ReturnType<typeof userEvent.setup>) {
  await user.click(screen.getByRole('button', { name: '重新审核失败题' }))
  return await screen.findByRole('dialog')
}

const confirmIn = (dialog: HTMLElement) => within(dialog).getByRole('button', { name: '重新审核失败题' })

describe('重新审核失败题的确认与提交', () => {
  it('确认框说明只重审技术失败并保留既有结论、次数与费用，提交带 UUID 的 operation_id', async () => {
    listJob = detailJob = job({ status: 'failed', stage: 'embedding', ai_review_retryable_count: 2,
      stage_states: { ai_review: { status: 'failed', finished_count: 1, question_count: 3 } } })
    server.use(http.post(`${BASE}/imports/:jobId/ai-review/retry`, async ({ request }) => {
      posted.push((await request.json()) as Record<string, unknown>)
      return HttpResponse.json(runningJob)
    }))
    const user = userEvent.setup()
    render(<ImportCenter />)
    await expandJob(user)

    const dialog = await openRetryConfirm(user)
    expect(dialog).toHaveTextContent('仅重新审核网络、超时或返回格式等技术失败题')
    expect(dialog).toHaveTextContent('不重审正常通过题或语义疑问题')
    expect(dialog).toHaveTextContent('保留已有裁剪、主识别结果和人工结论')
    expect(dialog).toHaveTextContent('不重新调用 MinerU')
    expect(dialog).toHaveTextContent('本次可重审 2 题')
    expect(dialog).toHaveTextContent('最多尝试 5 次（含首次）')
    expect(dialog).toHaveTextContent('等待 10 秒')
    expect(dialog).toHaveTextContent('初审使用当前启用的审核模型和超时设置')
    expect(dialog).toHaveTextContent('可能产生模型调用费用')

    await user.click(confirmIn(dialog))

    await waitFor(() => expect(posted).toHaveLength(1))
    expect(Object.keys(posted[0])).toEqual(['operation_id'])
    expect(String(posted[0].operation_id)).toMatch(UUID)
    expect(await screen.findByText('技术失败题已提交重新审核，将自动刷新任务状态。')).toBeVisible()
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  })

  it('网络失败后重新打开确认框仍复用同一 operation_id，成功后新操作才换 UUID', async () => {
    let mode: 'fail' | 'ok' = 'fail'
    server.use(http.post(`${BASE}/imports/:jobId/ai-review/retry`, async ({ request }) => {
      posted.push((await request.json()) as Record<string, unknown>)
      if (mode === 'fail') {
        return HttpResponse.json(
          { error: { code: 'RPC_UNAVAILABLE', message: 'rpc unavailable' } },
          { status: 503 },
        )
      }
      return HttpResponse.json(runningJob)
    }))
    const user = userEvent.setup()
    render(<ImportCenter />)
    await expandJob(user)

    // 失败时关闭弹窗，避免遮挡尚未确认操作结果的提示。
    let dialog = await openRetryConfirm(user)
    await user.click(confirmIn(dialog))
    expect(await screen.findByRole('alert')).toHaveTextContent('处理服务暂时不可用，尚未确认操作结果。')
    expect(screen.queryByText('技术失败题已提交重新审核，将自动刷新任务状态。')).not.toBeInTheDocument()

    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    dialog = await openRetryConfirm(user)
    // 失败后重新确认，仍使用同一操作标识。
    await user.click(confirmIn(dialog))
    await waitFor(() => expect(posted).toHaveLength(2))
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    dialog = await openRetryConfirm(user)

    // 关闭确认再开：仍是同一操作标识。
    await user.click(within(dialog).getByRole('button', { name: '返回' }))
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    dialog = await openRetryConfirm(user)
    await user.click(confirmIn(dialog))
    await waitFor(() => expect(posted).toHaveLength(3))
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    dialog = await openRetryConfirm(user)

    expect(posted[1].operation_id).toBe(posted[0].operation_id)
    expect(posted[2].operation_id).toBe(posted[0].operation_id)

    // 成功响应后释放操作标识；服务端已无可重审题时入口消失。
    mode = 'ok'
    listJob = job({ ai_review_retryable_count: 0 })
    detailJob = job({ ai_review_retryable_count: 0 })
    await user.click(confirmIn(dialog))
    await waitFor(() => expect(posted).toHaveLength(4))
    expect(posted[3].operation_id).toBe(posted[0].operation_id)
    expect(await screen.findByText('技术失败题已提交重新审核，将自动刷新任务状态。')).toBeVisible()
    await waitFor(() => expect(screen.queryByRole('button', { name: '重新审核失败题' })).not.toBeInTheDocument())

    // 终态再次出现时属于新的操作：必须换新 UUID，不能复用已成功的标识。
    listJob = terminalJob
    detailJob = terminalJob
    await user.click(screen.getByRole('button', { name: '刷新' }))
    const nextDialog = await openRetryConfirm(user)
    await user.click(confirmIn(nextDialog))
    await waitFor(() => expect(posted).toHaveLength(5))
    expect(posted[4].operation_id).not.toBe(posted[0].operation_id)
    expect(String(posted[4].operation_id)).toMatch(UUID)
  })

  it('成功后刷新列表与详情，并对运行中的任务继续轮询到终态', async () => {
    server.use(http.post(`${BASE}/imports/:jobId/ai-review/retry`, async ({ request }) => {
      posted.push((await request.json()) as Record<string, unknown>)
      return HttpResponse.json(runningJob)
    }))
    const user = userEvent.setup()
    render(<ImportCenter />)
    await expandJob(user)
    const listCallsBefore = calls.filter((entry) => entry === 'GET /imports').length
    // 重审被接纳后服务端会回到运行中：轮询必须重新启用。
    listJob = runningJob
    detailJob = runningJob

    await user.click(confirmIn(await openRetryConfirm(user)))

    await waitFor(() => expect(calls.filter((entry) => entry === 'GET /imports').length).toBeGreaterThan(listCallsBefore))
    expect(await screen.findByRole('button', { name: '取消任务' })).toBeVisible()
    await waitFor(() => expect(enabledPollCount()).toBeGreaterThan(0))

    // 轮询到终态且服务端不再给出可重审题时，入口消失。
    listJob = job({ ai_review_retryable_count: 0 })
    detailJob = job({ ai_review_retryable_count: 0 })
    await runEnabledPollTicks()
    await waitFor(() => expect(screen.queryByRole('button', { name: '重新审核失败题' })).not.toBeInTheDocument())
  })

  it('提交进行中不可重复点击', async () => {
    let release: (() => void) | null = null
    const gate = new Promise<void>((resolve) => { release = resolve })
    server.use(http.post(`${BASE}/imports/:jobId/ai-review/retry`, async ({ request }) => {
      posted.push((await request.json()) as Record<string, unknown>)
      await gate
      return HttpResponse.json(runningJob)
    }))
    const user = userEvent.setup()
    render(<ImportCenter />)
    await expandJob(user)
    const dialog = await openRetryConfirm(user)

    const confirm = confirmIn(dialog)
    // 同一批次内连续点击两次：只允许一次提交。
    act(() => {
      confirm.dispatchEvent(new MouseEvent('click', { bubbles: true }))
      confirm.dispatchEvent(new MouseEvent('click', { bubbles: true }))
    })
    await waitFor(() => expect(posted).toHaveLength(1))
    expect(within(dialog).getByRole('button', { name: '提交中' })).toBeDisabled()
    // 行内入口同时进入忙碌态，再点一次也不会产生第二个付费操作。
    const rowBusy = screen.getAllByRole('button', { name: '提交中' })
    expect(rowBusy).toHaveLength(2)
    for (const button of rowBusy) {
      expect(button).toBeDisabled()
      button.click()
    }
    expect(posted).toHaveLength(1)

    await act(async () => { release?.(); await gate })
    await waitFor(() => expect(posted).toHaveLength(1))
  })

  it('批量选择区只提供删除，不把重审扩大为批量范围', async () => {
    const user = userEvent.setup()
    render(<ImportCenter />)
    await expandJob(user)
    await user.click(screen.getByRole('checkbox', { name: '选择试卷 2026年徐汇期末' }))

    const batch = within(await screen.findByRole('region', { name: '批量操作' }))
    expect(batch.getByRole('button', { name: '批量删除导入' })).toBeVisible()
    expect(batch.queryByRole('button', { name: '重新审核失败题' })).not.toBeInTheDocument()
    expect(screen.getAllByRole('button', { name: '重新审核失败题' })).toHaveLength(1)
  })
})

describe('历史响应缺少可重审计数', () => {
  it('缺字段或为 0 时不出现入口', async () => {
    listJob = job()
    detailJob = job()
    const user = userEvent.setup()
    render(<ImportCenter />)
    await expandJob(user)
    expect(screen.queryByRole('button', { name: '重新审核失败题' })).not.toBeInTheDocument()

    listJob = job({ ai_review_retryable_count: 0 })
    detailJob = job({ ai_review_retryable_count: 0 })
    await user.click(screen.getByRole('button', { name: '刷新' }))
    await waitFor(() => expect(calls.filter((entry) => entry === 'GET /imports').length).toBeGreaterThan(1))
    expect(screen.queryByRole('button', { name: '重新审核失败题' })).not.toBeInTheDocument()
  })
})
