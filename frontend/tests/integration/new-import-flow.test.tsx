// 模块职责：前端自动化测试（frontend/tests/integration/new-import-flow.test.tsx）。

import { screen, waitFor } from '@testing-library/react'
import { renderAsAdministrator as render } from '../helpers/authenticated-component-fixture'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { beforeEach, expect, it } from 'vitest'

import { ImportCenter } from '@/features/imports/ImportCenter'
import { server } from '../msw/server'


const BASE = 'http://localhost:3000/api/v1'
let submittedPayload: Record<string, unknown> | null
const importedJob = {
  id: 'job-1',
  batch_id: 'batch-1',
  paper_id: 'paper-1',
  paper_title: '退避后出现的试卷',
  source: 'zjw',
  status: 'succeeded',
  stage: null,
  progress: 1,
  error_code: null,
  created_at: '2026-07-27T00:00:00Z',
  started_at: '2026-07-27T00:00:01Z',
  finished_at: '2026-07-27T00:00:02Z',
  retry_count: 0,
  cancel_requested: false,
  stage_states: {},
}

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
    // 提交成功后导入中心会轮询该批次；显式补上，避免把未处理请求当成测试噪音。
    http.get(`${BASE}/imports/batches/batch-1`, () =>
      HttpResponse.json({
        batch_id: 'batch-1',
        status: 'completed',
        scanned_pages: 1,
        discovered: 1,
        new: 1,
        skipped: 0,
        restricted: 0,
        reason: null,
        cancel_requested: false,
        polling_url: '/api/v1/imports/batches/batch-1',
        dispatch_pending: false,
      }),
    ),
  )
})

it('submits a Zujuan batch with mathematics and automatic pagination defaults', async () => {
  const user = userEvent.setup()
  render(<ImportCenter />)
  await screen.findByText('暂无组卷网的其他任务')

  await user.click(screen.getByRole('button', { name: '新建导入' }))
  await user.type(
    screen.getByLabelText('组卷网链接'),
    'https://zujuan.xkw.com/gzsx/shijuan/123p1.html',
  )
  await user.click(screen.getByRole('button', { name: '开始导入' }))

  // 组卷网入口固定走逐题新流程：主视觉识别 + 独立 AI 异常审核，不再有整卷 MinerU 路径。
  await waitFor(() =>
    expect(submittedPayload).toEqual({
      urls: ['https://zujuan.xkw.com/gzsx/shijuan/123p1.html'],
      subject: 'math',
      auto_paginate: true,
      recognition_mode: 'vision_llm',
      pipeline_version: 'zjw-question-llm-v1',
      review_mode: 'automatic',
      source_edition: 'annotated',
      metadata_course_scope: null,
    }),
  )
  expect(await screen.findByText('已提交组卷网采集任务。')).toBeVisible()
  expect(screen.queryByRole('dialog', { name: '新建导入' })).not.toBeInTheDocument()
})

it('retries a failed task refresh before committing terminal discovery state', async () => {
  let listRequests = 0
  let batchPollRequests = 0
  let terminalRefreshFailures = 0
  server.use(
    http.get(`${BASE}/imports`, () => {
      listRequests += 1
      // 分组切换也会刷新列表；故障只注入终态轮询后的首次刷新。
      if (batchPollRequests < 2) {
        return HttpResponse.json({ items: [], total: 0, page: 1, page_size: 20 })
      }
      if (terminalRefreshFailures === 0) {
        terminalRefreshFailures += 1
        return HttpResponse.json(
          { error: { code: 'IMPORT_LIST_UNAVAILABLE', message: 'list unavailable' } },
          { status: 503 },
        )
      }
      return HttpResponse.json({
        items: [importedJob],
        total: 1,
        page: 1,
        page_size: 20,
      })
    }),
    http.get(`${BASE}/imports/job-1`, () => HttpResponse.json(importedJob)),
    http.get(`${BASE}/imports/batches/batch-1`, () => {
      batchPollRequests += 1
      return HttpResponse.json({
        batch_id: 'batch-1',
        status: batchPollRequests === 1 ? 'pending' : 'completed',
        scanned_pages: 1,
        discovered: 1,
        new: 1,
        skipped: 0,
        restricted: 0,
        reason: null,
        cancel_requested: false,
        polling_url: '/api/v1/imports/batches/batch-1',
        dispatch_pending: false,
      })
    }),
  )
  const user = userEvent.setup()
  render(<ImportCenter />)
  await screen.findByText('暂无组卷网的其他任务')

  await user.click(screen.getByRole('button', { name: '新建导入' }))
  await user.type(
    screen.getByLabelText('组卷网链接'),
    'https://zujuan.xkw.com/gzsx/shijuan/123p1.html',
  )
  await user.click(screen.getByRole('button', { name: '开始导入' }))

  expect(await screen.findByText('已提交组卷网采集任务。')).toBeVisible()
  await waitFor(() => {
    expect(listRequests).toBeGreaterThanOrEqual(3)
    expect(terminalRefreshFailures).toBe(1)
    expect(batchPollRequests).toBe(3)
    expect(screen.getByText('自动采集已完成')).toBeVisible()
    expect(screen.getByRole('button', { name: '展开试卷 退避后出现的试卷 的任务详情' })).toBeVisible()
  }, { timeout: 8_000 })
}, 10_000)
