import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { describe, expect, it } from 'vitest'

import { NewImportDialog } from '@/features/imports/NewImportDialog'
import { JobTimeline } from '@/features/imports/JobTimeline'
import type { ImportJobDto } from '@/lib/api'
import { importStatusView } from '@/lib/view-models/imports'
import { server } from '../msw/server'
import { pdfUploadLimits } from '../msw/handlers'

const BASE = 'http://localhost:3000/api/v1'
const URL = 'https://zujuan.xkw.com/11p10001.html'

function serveOptions(cookieAvailable = true, available = true) {
  server.use(http.get(`${BASE}/imports/recognition-options`, () => HttpResponse.json({
    pdf_upload_limits: pdfUploadLimits,
    layout: { available: false, reason: '未配置定位模型', model_name: null, shared: false },
    modes: [], default_mode: null,
    zjw_question: {
      pipeline_version: 'zjw-question-llm-v1', recognition_mode: 'vision_llm',
      available, reason: available ? null : '视觉模型未就绪', model_name: '视觉模型',
      cookie_available: cookieAvailable,
    },
  })))
}

describe('组卷网逐题最小入口', () => {
  it('无需定位或MinerU，固定视觉识别并进入人工审核', async () => {
    serveOptions()
    const payloads: unknown[] = []
    server.use(http.post(`${BASE}/imports/zjw-batches`, async ({ request }) => {
      payloads.push(await request.json())
      return HttpResponse.json({ batch_id: 'batch', status: 'pending' })
    }))
    const user = userEvent.setup()
    render(<NewImportDialog open />)
    expect(await screen.findByText('来源逐题 · 视觉 LLM')).toBeVisible()
    expect(screen.queryByRole('radio', { name: /新版整卷 MinerU/ })).not.toBeInTheDocument()
    // 逐题入口下不渲染整卷定位流程区块，也不出现退役提示。
    expect(screen.queryByText('导入流程 · 新版整卷 MinerU 双审核')).not.toBeInTheDocument()
    expect(screen.queryByText(/旧定位流程已退役/)).not.toBeInTheDocument()
    expect(screen.getByText(/已配置登录态/)).toBeVisible()
    await user.type(screen.getByLabelText('组卷网链接'), URL)
    await user.click(screen.getByRole('button', { name: '开始导入' }))
    await waitFor(() => expect(payloads).toEqual([{
      urls: [URL], subject: 'math', auto_paginate: true,
      pipeline_version: 'zjw-question-llm-v1', recognition_mode: 'vision_llm',
      review_mode: 'manual', source_edition: 'annotated',
    }]))
  })

  it('未配置Cookie时解析版提示配置，学生版仍可提交', async () => {
    serveOptions(false)
    const user = userEvent.setup()
    render(<NewImportDialog open />)
    await screen.findByText('来源逐题 · 视觉 LLM')
    await user.type(screen.getByLabelText('组卷网链接'), URL)
    expect(screen.getByRole('button', { name: '开始导入' })).toBeDisabled()
    expect(screen.getByText(/请先在服务器配置本账号的 Cookie 文件/)).toBeVisible()
    await user.click(screen.getByRole('radio', { name: /学生版无答案/ }))
    expect(screen.getByRole('button', { name: '开始导入' })).toBeEnabled()
  })

  it('视觉模型不可用时不降级整卷流程', async () => {
    serveOptions(true, false)
    const user = userEvent.setup()
    render(<NewImportDialog open />)
    expect(await screen.findByText('视觉模型未就绪')).toBeVisible()
    await user.type(screen.getByLabelText('组卷网链接'), URL)
    expect(screen.getByRole('button', { name: '开始导入' })).toBeDisabled()
    expect(screen.queryByRole('radio', { name: /旧流程/ })).not.toBeInTheDocument()
  })

  it('只展示新路径实际阶段，待审核不是第二次审核或整卷入库', () => {
    const job: ImportJobDto = {
      id: 'job', batch_id: 'batch', paper_id: 'paper', paper_title: '试卷', source: 'zjw',
      pipeline_version: 'zjw-question-llm-v1', status: 'succeeded', stage: 'routing', progress: 1,
      error_code: null, created_at: '', started_at: null, finished_at: null,
      retry_count: 0, cancel_requested: false,
      stage_states: { question_review: { status: 'pending' } },
    }
    render(<JobTimeline job={job} />)
    expect(screen.getByText('逐题获取与识别')).toBeVisible()
    expect(screen.queryByText('标准 PDF')).not.toBeInTheDocument()
    expect(screen.queryByText('MinerU 解析')).not.toBeInTheDocument()
    expect(screen.queryByText('裁剪校对')).not.toBeInTheDocument()
    expect(importStatusView(job).label).toBe('待内容审核')
  })
})
