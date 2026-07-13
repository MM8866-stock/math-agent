import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { delay, http, HttpResponse } from 'msw'
import { beforeEach, describe, expect, it } from 'vitest'

import { ImportCenter } from '@/features/imports/ImportCenter'
import { server } from '../msw/server'


const BASE = 'http://127.0.0.1:8000/api/v1'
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

let cancelRequested = false
let slowRefresh = false

beforeEach(() => {
  cancelRequested = false
  slowRefresh = false
  server.use(
    http.get(`${BASE}/imports`, async () => {
      if (slowRefresh) await delay(120)
      return HttpResponse.json({ items: [runningJob], total: 1, page: 1, page_size: 20 })
    }),
    http.get(`${BASE}/imports/:jobId`, async () => {
      if (slowRefresh) await delay(120)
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

    await user.click(await screen.findByRole('button', { name: '取消任务' }))
    expect(
      screen.getByText('取消后将停止当前及后续处理，已生成的排错信息会保留。'),
    ).toBeVisible()
    await user.click(screen.getByRole('button', { name: '确认取消' }))

    await waitFor(() => expect(cancelRequested).toBe(true))
    expect((await screen.findAllByText('已取消')).length).toBeGreaterThan(0)
  })
})
