import { screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { expect, it, vi } from 'vitest'

import { ZjwSolutionBackfillSettings } from '@/features/settings/ZjwSolutionBackfillSettings'
import type { ZjwSolutionBackfillStatusDto } from '@/lib/api'
import { renderAsAdministrator, renderWithAuth, testRegularUser } from '../helpers/authenticated-component-fixture'
import { server } from '../msw/server'

const endpoint = 'http://localhost:3000/api/v1/settings/zjw-solution-backfill'

const baseStatus: ZjwSolutionBackfillStatusDto = {
  enabled: false,
  daily_limit: 1000,
  min_interval_seconds: 25,
  max_interval_seconds: 45,
  cooldown_hours: 24,
  circuit_state: 'closed',
  circuit_opened_at: null,
  circuit_until: null,
  circuit_reason: null,
  last_fetch_at: null,
  updated_at: '2026-12-14T14:20:00Z',
  today_quota_date: '2026-12-14',
  today_used: 12,
  today_succeeded: 11,
  today_failed: 1,
  backlog: {
    total_questions: 1200,
    total_papers: 58,
    rate_limited_questions: 934,
    student_questions: 266,
  },
  recent_runs: [
    {
      id: 'run-1',
      candidate_id: 'cand-1',
      import_job_id: 'job-1',
      paper_title: '上海市七宝中学2023届高三5月第一次模拟练习数学试题',
      question_no: '14',
      question_key: 'q0014',
      status: 'succeeded',
      error_code: null,
      error_message: null,
      counted_against_quota: true,
      started_at: '2026-12-14T14:10:00Z',
      finished_at: '2026-12-14T14:10:12Z',
    },
  ],
}

it('renders backlog stats, updates partial config only for modified fields, toggles switch, runs once, and resets circuit', async () => {
  const user = userEvent.setup()
  let current = { ...baseStatus }

  const putSpy = vi.fn(async ({ request }: { request: Request }) => {
    expect(request.headers.get('X-CSRF-Request')).toBe('1')
    const patch = (await request.json()) as Record<string, unknown>
    current = { ...current, ...patch }
    return HttpResponse.json(current)
  })
  const runOnceSpy = vi.fn(async ({ request }: { request: Request }) => {
    expect(request.headers.get('X-CSRF-Request')).toBe('1')
    current = {
      ...current,
      circuit_state: 'open_rate_limited',
      circuit_until: '2026-12-15T14:25:00Z',
      circuit_reason: '组卷网解析接口返回“访问过于频繁”，已自动熔断冷却',
      today_used: 13,
      today_failed: 2,
    }
    return HttpResponse.json({
      result: {
        executed: false,
        status: 'rate_limited',
        reason: 'ZJW_RATE_LIMITED',
        message: current.circuit_reason,
      },
      status: current,
    })
  })
  const resetSpy = vi.fn(async ({ request }: { request: Request }) => {
    expect(request.headers.get('X-CSRF-Request')).toBe('1')
    current = {
      ...current,
      circuit_state: 'closed',
      circuit_until: null,
      circuit_reason: null,
    }
    return HttpResponse.json(current)
  })

  server.use(
    http.get(endpoint, () => HttpResponse.json(current)),
    http.put(endpoint, putSpy),
    http.post(`${endpoint}/run-once`, runOnceSpy),
    http.post(`${endpoint}/reset-circuit`, resetSpy),
  )

  renderAsAdministrator(<ZjwSolutionBackfillSettings />)

  expect(await screen.findByText('组卷网解析慢速自动补全')).toBeVisible()
  expect(screen.getByText('1200 题 / 58 份试卷')).toBeVisible()
  expect(screen.getByText('934 题')).toBeVisible()
  expect(screen.getByText('266 题')).toBeVisible()
  expect(screen.getByText('12 / 1000 题')).toBeVisible()
  expect(screen.getByText('上海市七宝中学2023届高三5月第一次模拟练习数学试题')).toBeVisible()

  await user.click(screen.getByRole('button', { name: '开启自动慢补' }))
  await waitFor(() => expect(putSpy).toHaveBeenCalledTimes(1))
  expect(await screen.findByText('自动运行中')).toBeVisible()

  const dailyInput = screen.getByLabelText('每日补解析上限（1–1000 题）')
  await user.clear(dailyInput)
  await user.type(dailyInput, '600')
  await user.click(screen.getByRole('button', { name: '保存设置' }))
  await waitFor(() => expect(putSpy).toHaveBeenCalledTimes(2))
  expect(await screen.findByText('12 / 600 题')).toBeVisible()

  await user.click(screen.getByRole('button', { name: '试跑 1 题' }))
  await waitFor(() => expect(runOnceSpy).toHaveBeenCalledOnce())
  expect(await screen.findByText('风控冷却中')).toBeVisible()
  expect(await screen.findByText('已触发解析风控熔断冷却')).toBeVisible()

  await user.click(screen.getByRole('button', { name: '解除熔断' }))
  await waitFor(() => expect(resetSpy).toHaveBeenCalledOnce())
  expect(await screen.findByText('正常待命')).toBeVisible()
})

it('validates daily_limit upper bound of 1000 and hides card for non-admin users', async () => {
  const user = userEvent.setup()
  server.use(http.get(endpoint, () => HttpResponse.json(baseStatus)))
  renderAsAdministrator(<ZjwSolutionBackfillSettings />)

  const dailyInput = await screen.findByLabelText('每日补解析上限（1–1000 题）')
  await user.clear(dailyInput)
  await user.type(dailyInput, '1500')
  await user.click(screen.getByRole('button', { name: '保存设置' }))
  expect(await screen.findByText('每日补解析上限必须是 1 到 1000 之间的整数。')).toBeVisible()

  renderWithAuth(<ZjwSolutionBackfillSettings />, testRegularUser)
  expect(screen.getAllByText('组卷网解析慢速自动补全')).toHaveLength(1)
})
