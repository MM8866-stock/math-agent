import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { http, HttpResponse } from 'msw'
import { expect, it, vi } from 'vitest'

import { SheetPreviewProvider } from '@/features/learning/SheetPreview'
import { StudentWorkPanel } from '@/features/learning/StudentWorkPanel'
import type { GradingRun } from '@/lib/api/learningGrading'
import { server } from '../msw/server'

const base = 'http://localhost:3000/api/v1/learning/students/s/gradings/w'
const submitted: GradingRun = {
  id: 'w', version: 2, status: 'submitted', paper_id: null, paper_title: null, exam_id: null, exam_name: null,
  created_at: '2026-12-22T08:00:00Z', error: null, page_count: 2, work_kind: 'homework', work_date: '2026-12-22',
  work_title: '函数作业', published_at: null, return_note: null, items: [],
}

function renderPanel(run: GradingRun, dirty = false) {
  const onUpdated = vi.fn()
  render(
    <SheetPreviewProvider studentId="s" run={run} file={null}>
      <StudentWorkPanel studentId="s" run={run} dirty={dirty} busyGlobal={false}
        onUpdated={onUpdated} onRequestDiscard={vi.fn()} onBusyChange={vi.fn()} />
    </SheetPreviewProvider>,
  )
  return onUpdated
}

it('已提交的学生上传可开始批改，退回须填写原因', async () => {
  const bodies: unknown[] = []
  server.use(
    http.post(`${base}/grade`, async ({ request }) => {
      bodies.push(await request.json())
      return HttpResponse.json({ ...submitted, status: 'queued', version: 3 }, { status: 202 })
    }),
    http.post(`${base}/return`, async ({ request }) => {
      bodies.push(await request.json())
      return HttpResponse.json({ ...submitted, status: 'returned', return_note: '重拍', version: 3 })
    }),
  )
  const onUpdated = renderPanel(submitted)
  expect(screen.getByText(/学生已提交，尚未批改/)).toBeVisible()
  fireEvent.click(screen.getByRole('button', { name: '开始批改' }))
  await waitFor(() => expect(onUpdated).toHaveBeenCalledWith(expect.objectContaining({ status: 'queued' }), 's'))

  fireEvent.click(screen.getByRole('button', { name: '退回学生' }))
  const confirm = screen.getByRole('button', { name: '退回' })
  expect(confirm).toBeDisabled()
  fireEvent.change(screen.getByRole('textbox', { name: /退回原因/ }), { target: { value: ' 重拍 ' } })
  fireEvent.click(confirm)
  await waitFor(() => expect(bodies).toEqual([{ version: 2 }, { version: 2, note: '重拍' }]))
})

it('待核对结果有未保存修改时不能发布，已发布的可撤回', async () => {
  const ready: GradingRun = { ...submitted, status: 'ready' }
  renderPanel(ready, true)
  expect(screen.getByRole('button', { name: '发布给学生' })).toBeDisabled()
  expect(screen.getByRole('button', { name: '重新批改' })).toBeDisabled()
  expect(screen.getByText(/尚未发布/)).toBeVisible()
})

it('已发布的结果只能撤回，不能重新批改或退回', async () => {
  let withdrawn = false
  server.use(http.delete(`${base}/publish`, () => {
    withdrawn = true
    return HttpResponse.json({ ...submitted, status: 'ready', published_at: null })
  }))
  renderPanel({ ...submitted, status: 'ready', published_at: '2026-12-22T09:00:00Z' })
  expect(screen.queryByRole('button', { name: '重新批改' })).toBeNull()
  expect(screen.queryByRole('button', { name: '退回学生' })).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: '撤回发布' }))
  await waitFor(() => expect(withdrawn).toBe(true))
})
