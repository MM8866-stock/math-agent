// 模块职责：前端自动化测试（frontend/tests/unit/import-list-usage-entry.test.tsx）。
/**
 * 覆盖导入列表标题下的「消耗明细」入口：复用设置页的任务用量抽屉，
 * 传当前行 job.id，且不触发行展开与勾选。
 */

import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { describe, expect, it, vi, type Mock } from 'vitest'

import { ImportList } from '@/features/imports/ImportList'
import type { ImportJobDto } from '@/lib/api/types'
import type { ImportAction } from '@/features/imports/ImportActions'
import { server } from '../msw/server'


const BASE = 'http://localhost:3000/api/v1'

function job(overrides: Partial<ImportJobDto> = {}): ImportJobDto {
  return {
    id: 'job-1',
    batch_id: 'batch',
    paper_id: 'paper',
    paper_title: '高三一模数学',
    source: 'local_upload',
    status: 'running',
    stage: 'embedding',
    progress: 0.55,
    error_code: null,
    created_at: '2026-09-27T12:41:00Z',
    started_at: '2026-09-27T12:41:00Z',
    finished_at: null,
    retry_count: 0,
    cancel_requested: false,
    stage_states: {},
    pipeline_version: 'mineru-region-v1',
    ...overrides,
  }
}

const usageTask = {
  task_id: 'job-1',
  title: '高三一模数学',
  task_exists: true,
  status: 'succeeded',
  calls: 12, priced_calls: 6,
  failed_calls: 0,
  unknown_usage_calls: 0,
  input_tokens: 1000,
  output_tokens: 200,
  total_tokens: 1200,
  cost_micros: 1800,
  first_call_at: '2026-10-04T10:00:00+08:00',
  last_call_at: '2026-10-04T12:00:00+08:00',
}

/** 记录抽屉实际请求的任务 ID；不同任务返回不同标题，避免误判命中。 */
function serveUsage(titles: Record<string, string>, overrides: Partial<typeof usageTask> = {}) {
  const requested: string[] = []
  server.use(
    http.get(`${BASE}/settings/model-usage/tasks/:taskId`, ({ params }) => {
      const taskId = String(params.taskId)
      requested.push(taskId)
      return HttpResponse.json({
        task: { ...usageTask, task_id: taskId, title: titles[taskId] ?? `任务 ${taskId}`, ...overrides },
        by_purpose: [],
        calls: [],
        truncated: false,
      })
    }),
  )
  return requested
}

interface ListSpies {
  onToggleExpanded: Mock<(jobId: string) => void>
  onToggleSelected: Mock<(jobId: string) => void>
  onToggleAll: Mock<() => void>
  onAction: Mock<(action: ImportAction, jobId: string) => void>
}

function renderList(options: { jobs?: ImportJobDto[]; admin?: boolean; expandedId?: string | null } = {}): ListSpies {
  const jobs = options.jobs ?? [job()]
  const spies: ListSpies = {
    onToggleExpanded: vi.fn(),
    onToggleSelected: vi.fn(),
    onToggleAll: vi.fn(),
    onAction: vi.fn(),
  }
  render(
    <ImportList
      jobs={jobs}
      expandedId={options.expandedId ?? null}
      selectedIds={new Set()}
      detail={null}
      detailLoading={false}
      detailError={null}
      admin={options.admin ?? true}
      busyAction={null}
      onToggleExpanded={spies.onToggleExpanded}
      onToggleSelected={spies.onToggleSelected}
      onToggleAll={spies.onToggleAll}
      onAction={spies.onAction}
    />,
  )
  return spies
}


describe('导入列表的消耗明细入口', () => {
  it('标题下有不展开也能点的入口，打开抽屉并请求当前任务的用量', async () => {
    const requested = serveUsage({ 'job-1': '高三一模数学' })
    const spies = renderList({ expandedId: null })
    const user = userEvent.setup()

    const trigger = screen.getByRole('button', { name: '查看 高三一模数学 的消耗明细' })
    expect(trigger).toHaveTextContent('消耗明细')
    // 不要求先展开行，入口在标题下始终可见。
    expect(screen.queryByRole('region', { name: '任务详情' })).toBeNull()

    await user.click(trigger)

    const dialog = await screen.findByRole('dialog')
    expect(await within(dialog).findByText('任务 ID：job-1')).toBeVisible()
    expect(within(dialog).getByRole('heading', { name: '高三一模数学' })).toBeVisible()
    expect(requested).toEqual(['job-1'])
    // 打开抽屉不等同于展开行或勾选。
    expect(spies.onToggleExpanded).not.toHaveBeenCalled()
    expect(spies.onToggleSelected).not.toHaveBeenCalled()
  })

  it('每个任务用自己的 job.id 请求，不会复用上一行的用量', async () => {
    const requested = serveUsage({ 'job-1': '第一份试卷', 'job-2': '第二份试卷' })
    renderList({
      jobs: [job({ id: 'job-1', paper_title: '第一份试卷' }), job({ id: 'job-2', paper_title: '第二份试卷' })],
    })
    const user = userEvent.setup()

    await user.click(screen.getByRole('button', { name: '查看 第二份试卷 的消耗明细' }))
    const dialog = await screen.findByRole('dialog')
    expect(await within(dialog).findByText('任务 ID：job-2')).toBeVisible()
    expect(within(dialog).getByRole('heading', { name: '第二份试卷' })).toBeVisible()
    expect(requested).toEqual(['job-2'])

    await user.click(within(dialog).getByRole('button', { name: '关闭' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())

    await user.click(screen.getByRole('button', { name: '查看 第一份试卷 的消耗明细' }))
    const dialog2 = await screen.findByRole('dialog')
    expect(await within(dialog2).findByText('任务 ID：job-1')).toBeVisible()
    expect(requested).toEqual(['job-2', 'job-1'])
  })

  it('普通用户没有入口，抽屉也打不开', () => {
    renderList({ admin: false })
    expect(screen.queryByRole('button', { name: /消耗明细/ })).toBeNull()
    expect(screen.queryByRole('button', { name: '查看 高三一模数学 的消耗明细' })).toBeNull()
  })

  it('点击入口不触发行展开、勾选或行内动作', async () => {
    serveUsage({ 'job-1': '高三一模数学' })
    const spies = renderList({ expandedId: null })
    const user = userEvent.setup()

    await user.click(screen.getByRole('button', { name: '查看 高三一模数学 的消耗明细' }))
    await screen.findByRole('dialog')

    expect(spies.onToggleExpanded).not.toHaveBeenCalled()
    expect(spies.onToggleSelected).not.toHaveBeenCalled()
    expect(spies.onToggleAll).not.toHaveBeenCalled()
    expect(spies.onAction).not.toHaveBeenCalled()
  })

  it('已展开的行打开再关闭抽屉，展开状态与勾选都不变', async () => {
    serveUsage({ 'job-1': '高三一模数学' })
    const spies = renderList({ expandedId: 'job-1' })
    const user = userEvent.setup()

    await user.click(screen.getByRole('button', { name: '查看 高三一模数学 的消耗明细' }))
    const dialog = await screen.findByRole('dialog')
    await user.click(within(dialog).getByRole('button', { name: '关闭' }))

    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(spies.onToggleExpanded).not.toHaveBeenCalled()
    expect(spies.onToggleSelected).not.toHaveBeenCalled()
    // 行本身仍处于展开态，标题按钮的 aria-expanded 不因抽屉变化。
    expect(screen.getByRole('button', { name: '收起试卷 高三一模数学 的任务详情' })).toHaveAttribute('aria-expanded', 'true')
  })

  it('Esc 关闭后焦点回到触发按钮', async () => {
    serveUsage({ 'job-1': '高三一模数学' })
    renderList()
    const user = userEvent.setup()

    const trigger = screen.getByRole('button', { name: '查看 高三一模数学 的消耗明细' })
    await user.click(trigger)
    await screen.findByRole('dialog')

    fireEvent(screen.getByRole('dialog'), new Event('cancel', { cancelable: true }))

    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    await waitFor(() => expect(trigger).toHaveFocus())
  })

  it('点关闭按钮后焦点同样回到触发按钮', async () => {
    serveUsage({ 'job-1': '高三一模数学' })
    renderList()
    const user = userEvent.setup()

    const trigger = screen.getByRole('button', { name: '查看 高三一模数学 的消耗明细' })
    await user.click(trigger)
    const dialog = await screen.findByRole('dialog')
    await user.click(within(dialog).getByRole('button', { name: '关闭' }))

    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    await waitFor(() => expect(trigger).toHaveFocus())
  })

  it('抽屉加载失败时提示错误，入口仍可再次打开', async () => {
    server.use(
      http.get(`${BASE}/settings/model-usage/tasks/:taskId`, () =>
        HttpResponse.json({ error: { code: 'RESOURCE_NOT_FOUND', message: '任务不存在' } }, { status: 404 })),
    )
    renderList()
    const user = userEvent.setup()

    await user.click(screen.getByRole('button', { name: '查看 高三一模数学 的消耗明细' }))
    const dialog = await screen.findByRole('dialog')
    expect(await within(dialog).findByRole('alert')).toHaveTextContent('请求的数据不存在或已被删除。')

    fireEvent(screen.getByRole('dialog'), new Event('cancel', { cancelable: true }))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    await user.click(screen.getByRole('button', { name: '查看 高三一模数学 的消耗明细' }))
    expect(await screen.findByRole('dialog')).toBeVisible()
  })
  it('尚未产生模型调用、task_exists=false 的现存任务不被误报为已删除', async () => {
    // 后台对无 usage 汇总的现存任务也会返回 task_exists=false；入口带行标题才能区分。
    serveUsage({ 'job-1': '高三一模数学' }, {
      task_exists: false, calls: 0, priced_calls: 0, failed_calls: 0, unknown_usage_calls: 0,
      input_tokens: 0, output_tokens: 0, total_tokens: 0, cost_micros: 0,
      first_call_at: undefined, last_call_at: undefined,
    })
    renderList()
    const user = userEvent.setup()

    await user.click(screen.getByRole('button', { name: '查看 高三一模数学 的消耗明细' }))
    const dialog = await screen.findByRole('dialog')

    expect(await within(dialog).findByText('该任务暂无模型调用记录。')).toBeVisible()
    expect(within(dialog).queryByText(/已被删除/)).toBeNull()
    expect(within(dialog).queryByText('在导入中心打开 →')).toBeNull()
    // 标题用真实行标题，不用后台给已删除任务的占位标题。
    expect(within(dialog).getByRole('heading', { name: '高三一模数学' })).toBeVisible()
    expect(within(dialog).getByText('任务 ID：job-1')).toBeVisible()
  })

  it('有调用记录但任务已被删除时仍提示已删除', async () => {
    serveUsage({ 'job-1': '高三一模数学' }, { task_exists: false, calls: 5, title: '已删除的任务 (job-1)' })
    renderList()
    const user = userEvent.setup()

    await user.click(screen.getByRole('button', { name: '查看 高三一模数学 的消耗明细' }))
    const dialog = await screen.findByRole('dialog')

    expect(await within(dialog).findByText('该任务已被删除，用量记录仍然保留。')).toBeVisible()
    expect(within(dialog).queryByText('该任务暂无模型调用记录。')).toBeNull()
  })
})


describe('导入列表行的 AI 图文审核进度', () => {
  const aiJob = (aiReview: Record<string, unknown>) => job({
    stage: 'embedding',
    progress: 0.55,
    recognition_strategy: 'rule-assembly-ai-review-v1',
    review_policy: 'ai-exception-review-v1',
    review_mode: 'automatic',
    stage_states: { ai_review: aiReview },
  })
  const rowOf = (title: string) => screen.getByRole('button', { name: `展开试卷 ${title} 的任务详情` }).closest('tr')

  it('running 时列表显示 AI 审核阶段与真实计数百分比，不再显示整卷 55%', () => {
    renderList({ jobs: [aiJob({ status: 'running', finished_count: 10, question_count: 47 })] })
    const row = rowOf('高三一模数学')
    expect(row?.textContent).toContain('AI 图文一致性审核')
    expect(row?.textContent).toContain('已审核 10/47')
    expect(row?.textContent).toContain('21%')
    expect(row?.textContent).not.toContain('55%')
    expect(row?.textContent).not.toContain('向量化')
  })

  it('计数缺失时列表给不定进度提示，不显示伪造百分比', () => {
    renderList({ jobs: [aiJob({ status: 'running' })] })
    const row = rowOf('高三一模数学')
    expect(row?.textContent).toContain('AI 图文一致性审核')
    expect(row?.textContent).toContain('正在获取审核进度')
    expect(row?.textContent).toContain('审核中')
    expect(row?.textContent).not.toContain('55%')
    expect(row?.textContent).not.toMatch(/\d+%/)
  })

  it('审核结束后列表回到常规阶段，不再显示审核计数', () => {
    renderList({ jobs: [aiJob({ status: 'succeeded', finished_count: 47, question_count: 47 })] })
    const row = rowOf('高三一模数学')
    expect(row?.textContent).not.toContain('AI 图文一致性审核')
    expect(row?.textContent).not.toContain('已审核')
    expect(row?.textContent).toContain('55%')
  })
})
