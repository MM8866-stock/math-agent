// 模块职责：前端自动化测试（frontend/tests/unit/zjw-question-entry.test.tsx）。
// 组卷网逐题入口只走主视觉识别 + 独立 AI 异常审核；缺策略标记或审核模型时不提交，
// 也不退回整卷 MinerU 路径。历史任务按各自冻结快照展示，不冒充新策略。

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

/** 新策略的逐题选项；patch 用 undefined 表示接口缺该字段。 */
const zjwOption = {
  pipeline_version: 'zjw-question-llm-v1',
  recognition_mode: 'vision_llm',
  recognition_strategy: 'primary-with-ai-review-v1',
  review_policy: 'ai-exception-review-v1',
  review_mode: 'automatic',
  available: true,
  reason: null,
  model_name: '视觉模型',
  review_model_name: '审核模型',
  cookie_available: true,
}

function serveOptions(patch: Record<string, unknown> = {}, cookieAvailable = true) {
  server.use(http.get(`${BASE}/imports/recognition-options`, () => HttpResponse.json({
    pdf_upload_limits: pdfUploadLimits,
    layout: { available: false, reason: '未配置定位模型', model_name: null, shared: false },
    modes: [], default_mode: null,
    zjw_question: { ...zjwOption, ...patch, cookie_available: cookieAvailable },
  })))
}

describe('组卷网逐题最小入口', () => {
  it('无需定位或MinerU，固定主识别＋AI异常审核并提交自动审核', async () => {
    serveOptions()
    const payloads: unknown[] = []
    server.use(http.post(`${BASE}/imports/zjw-batches`, async ({ request }) => {
      payloads.push(await request.json())
      return HttpResponse.json({ batch_id: 'batch', status: 'pending' })
    }))
    const user = userEvent.setup()
    render(<NewImportDialog open />)
    expect(await screen.findByRole('region', { name: '组卷网逐题识别' })).toBeVisible()
    expect(screen.getByText('流程与责任说明').closest('details')).not.toHaveAttribute('open')
    await user.click(screen.getByText('流程与责任说明'))
    expect(screen.getByText('主识别模型：视觉模型')).toBeVisible()
    expect(screen.getByText('审核模型：审核模型')).toBeVisible()
    expect(screen.queryByRole('radio', { name: /新版整卷 MinerU/ })).not.toBeInTheDocument()
    // 逐题入口下不渲染整卷定位流程区块，也不出现退役提示。
    expect(screen.queryByText('导入流程 · 主识别＋AI 异常审核')).not.toBeInTheDocument()
    expect(screen.queryByText(/旧定位流程已退役/)).not.toBeInTheDocument()
    expect(screen.getByText(/已配置登录态/)).toBeVisible()
    await user.type(screen.getByLabelText('组卷网链接'), URL)
    await user.click(screen.getByRole('button', { name: '开始导入' }))
    await waitFor(() => expect(payloads).toEqual([{
      urls: [URL], subject: 'math', auto_paginate: true, metadata_course_scope: null,
      pipeline_version: 'zjw-question-llm-v1', recognition_mode: 'vision_llm',
      review_mode: 'automatic', source_edition: 'annotated',
    }]))
  })

  it.each([
    { case: '后端判定不可用', patch: { available: false, reason: '视觉模型未就绪' } },
    { case: '缺策略标记', patch: { recognition_strategy: undefined } },
    { case: '策略标记为旧值', patch: { recognition_strategy: 'single-vision-v1' } },
    { case: '审核策略为旧双人工门禁', patch: { review_policy: 'two-human-gates-v1' } },
    { case: '审核方式不是自动', patch: { review_mode: 'manual' } },
    { case: '缺主识别模型名', patch: { model_name: null } },
    { case: '缺独立审核模型名', patch: { review_model_name: undefined } },
    { case: '审核模型名为空白', patch: { review_model_name: '   ' } },
  ])('逐题新流程不可用（$case）时不提交，也不退回整卷流程', async ({ patch }) => {
    serveOptions(patch)
    const payloads: unknown[] = []
    server.use(http.post(`${BASE}/imports/zjw-batches`, async ({ request }) => {
      payloads.push(await request.json())
      return HttpResponse.json({ batch_id: 'batch', status: 'pending' })
    }))
    const user = userEvent.setup()
    render(<NewImportDialog open />)

    expect(await screen.findByRole('region', { name: '组卷网逐题识别' })).toBeVisible()
    expect(screen.getByRole('alert')).toHaveTextContent(/暂不能提交；整卷流程已弃用，不会自动回退或改用其他审核模型/)
    await user.type(screen.getByLabelText('组卷网链接'), URL)
    expect(screen.getByRole('button', { name: '开始导入' })).toBeDisabled()
    expect(screen.queryByRole('radio', { name: /旧流程/ })).not.toBeInTheDocument()
    expect(screen.queryByText('导入流程 · 主识别＋AI 异常审核')).not.toBeInTheDocument()
    expect(payloads).toHaveLength(0)
  })

  it('未配置Cookie时解析版提示配置，学生版仍可提交', async () => {
    serveOptions({}, false)
    const user = userEvent.setup()
    render(<NewImportDialog open />)
    await screen.findByRole('region', { name: '组卷网逐题识别' })
    await user.type(screen.getByLabelText('组卷网链接'), URL)
    expect(screen.getByRole('button', { name: '开始导入' })).toBeDisabled()
    expect(screen.getByText(/请先在服务器配置本账号的 Cookie 文件/)).toBeVisible()
    await user.click(screen.getByRole('radio', { name: /学生版无答案/ }))
    expect(screen.getByRole('button', { name: '开始导入' })).toBeEnabled()
  })

  it('学生版保留无答案语义，不承诺生成答案或 AI 补全', async () => {
    serveOptions()
    const user = userEvent.setup()
    render(<NewImportDialog open />)
    await screen.findByRole('region', { name: '组卷网逐题识别' })
    await user.click(screen.getByRole('radio', { name: /学生版无答案/ }))
    expect(screen.getAllByText(/不自动生成|不生成答案或解析/).length).toBeGreaterThan(0)
    expect(screen.queryByText(/审核模型可生成/)).not.toBeInTheDocument()
    expect(screen.queryByText(/AI 补全/)).not.toBeInTheDocument()
  })

  it('新策略任务只展示实际阶段，AI 审核作为独立子阶段且不虚构完成', () => {
    const job: ImportJobDto = {
      id: 'job', batch_id: 'batch', paper_id: 'paper', paper_title: '试卷', source: 'zjw',
      pipeline_version: 'zjw-question-llm-v1', status: 'succeeded', stage: 'embedding', progress: 1,
      error_code: null, created_at: '', started_at: null, finished_at: null,
      retry_count: 0, cancel_requested: false,
      recognition_strategy: 'primary-with-ai-review-v1',
      review_policy: 'ai-exception-review-v1',
      review_mode: 'automatic',
      stage_states: { extracting_questions: { status: 'succeeded' }, question_review: { status: 'pending' } },
    }
    render(<JobTimeline job={job} />)
    expect(screen.getByText('逐题获取与主视觉识别')).toBeVisible()
    expect(screen.getByText('独立 AI 审核')).toBeVisible()
    expect(screen.getByText('疑问处理／审核定稿')).toBeVisible()
    // extracting_questions 已成功但 ai_review 没有真实状态：只能说明「待 AI 审核」，不能标成完成。
    expect(screen.getByText('独立 AI 审核').closest('li')?.textContent).toContain('待 AI 审核')
    expect(screen.queryByText('标准 PDF')).not.toBeInTheDocument()
    expect(screen.queryByText('MinerU 解析')).not.toBeInTheDocument()
    expect(screen.queryByText('裁剪校对')).not.toBeInTheDocument()
    expect(importStatusView(job).label).toBe('待疑问审核')
  })

  it('历史逐题任务（无新策略快照）保持旧文案，不冒充 AI 审核', () => {
    const job: ImportJobDto = {
      id: 'job', batch_id: 'batch', paper_id: 'paper', paper_title: '试卷', source: 'zjw',
      pipeline_version: 'zjw-question-llm-v1', status: 'succeeded', stage: 'routing', progress: 1,
      error_code: null, created_at: '', started_at: null, finished_at: null,
      retry_count: 0, cancel_requested: false,
      stage_states: { question_review: { status: 'pending' } },
    }
    render(<JobTimeline job={job} />)
    expect(screen.getByText('逐题获取与识别')).toBeVisible()
    expect(screen.queryByText('独立 AI 审核')).not.toBeInTheDocument()
    expect(screen.getByText('内容审核（人工）')).toBeVisible()
    expect(importStatusView(job).label).toBe('待内容审核')
  })

  it('新策略任务的 AI 审核状态只按后端真实状态展示，失效与运行中都不显示为通过', () => {
    const base: ImportJobDto = {
      id: 'job', batch_id: 'batch', paper_id: 'paper', paper_title: '试卷', source: 'zjw',
      pipeline_version: 'zjw-question-llm-v1', status: 'running', stage: 'embedding', progress: 1,
      error_code: null, created_at: '', started_at: null, finished_at: null,
      retry_count: 0, cancel_requested: false,
      recognition_strategy: 'primary-with-ai-review-v1',
      review_policy: 'ai-exception-review-v1',
      review_mode: 'automatic',
      stage_states: {},
    }
    const view = render(<JobTimeline job={base} />)
    const stage = () => screen.getByText('独立 AI 审核').closest('li')
    expect(stage()?.textContent).toContain('未开始')

    view.rerender(<JobTimeline job={{ ...base, stage_states: { ai_review: { status: 'running' } } }} />)
    expect(stage()?.textContent).toContain('处理中')
    expect(stage()?.textContent).not.toContain('已完成')

    view.rerender(<JobTimeline job={{ ...base, stage_states: { ai_review: { status: 'superseded' } } }} />)
    expect(stage()?.textContent).toContain('已失效，等待重做')
  })
})
