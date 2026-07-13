import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { beforeEach, expect, it } from 'vitest'

import { ImportCenter } from '@/features/imports/ImportCenter'
import { server } from '../msw/server'


const BASE = 'http://127.0.0.1:8000/api/v1'
let submittedPayload: Record<string, unknown> | null

beforeEach(() => {
  localStorage.clear()
  submittedPayload = null
  server.use(
    http.get(`${BASE}/imports`, () =>
      HttpResponse.json({ items: [], total: 0, page: 1, page_size: 20 }),
    ),
    http.post(`${BASE}/imports/zjw-batches`, async ({ request }) => {
      submittedPayload = (await request.json()) as Record<string, unknown>
      return HttpResponse.json({
        batch_id: 'batch-1',
        status: 'pending',
        scanned_pages: 0,
        discovered: 0,
        new: 0,
        skipped: 0,
        restricted: 0,
        reason: null,
        cancel_requested: false,
        polling_url: '/api/v1/imports/batches/batch-1',
        dispatch_pending: false,
      })
    }),
  )
})

it('submits a Zujuan batch with mathematics and automatic pagination defaults', async () => {
  const user = userEvent.setup()
  render(<ImportCenter />)
  await screen.findByText('还没有导入任务')

  await user.click(screen.getByRole('button', { name: '新建导入' }))
  await user.type(
    screen.getByLabelText('组卷网链接'),
    'https://zujuan.xkw.com/gzsx/shijuan/123p1.html',
  )
  await user.click(screen.getByRole('button', { name: '开始导入' }))

  await waitFor(() =>
    expect(submittedPayload).toEqual({
      urls: ['https://zujuan.xkw.com/gzsx/shijuan/123p1.html'],
      subject: 'math',
      auto_paginate: true,
    }),
  )
  expect(await screen.findByText('已提交组卷网采集任务。')).toBeVisible()
  expect(screen.queryByRole('dialog', { name: '新建导入' })).not.toBeInTheDocument()
})
