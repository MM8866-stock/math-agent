// 模块职责：前端自动化测试（frontend/tests/unit/recognition-eval-entry.test.tsx）。

import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { describe, expect, it } from 'vitest'

import { ImportList } from '@/features/imports/ImportList'
import { NewImportDialog } from '@/features/imports/NewImportDialog'
import type { ImportJobDto } from '@/lib/api/types'
import { server } from '../msw/server'
import { mineruRegionOption, pdfUploadLimits, zjwMineruRegionOption, zjwQuestionOption } from '../msw/handlers'


const BASE = 'http://localhost:3000/api/v1'
const ZJW_DETAIL = 'https://zujuan.xkw.com/gzsx/shijuan/123p1.html'

function job(overrides: Partial<ImportJobDto> = {}): ImportJobDto {
  return {
    id: 'job-eval',
    batch_id: 'batch',
    paper_id: 'paper',
    paper_title: '识别对照样卷',
    source: 'local_upload',
    status: 'succeeded',
    stage: 'extracting_questions',
    progress: 1,
    error_code: null,
    created_at: '2026-09-27T12:41:00Z',
    started_at: '2026-09-27T12:41:00Z',
    finished_at: '2026-09-27T13:00:00Z',
    retry_count: 0,
    cancel_requested: false,
    stage_states: {},
    pipeline_version: 'region-v1',
    ...overrides,
  }
}

function renderList(target: ImportJobDto) {
  render(
    <ImportList
      jobs={[target]}
      expandedId={target.id}
      selectedIds={new Set()}
      detail={target}
      detailLoading={false}
      detailError={null}
      admin
      busyAction={null}
      onToggleExpanded={() => {}}
      onToggleSelected={() => {}}
      onToggleAll={() => {}}
      onAction={() => {}}
    />,
  )
}

function serveOptions(recognitionEvaluation: Record<string, unknown>) {
  server.use(http.get(`${BASE}/imports/recognition-options`, () => HttpResponse.json({
    pdf_upload_limits: pdfUploadLimits,
    layout: { available: true, reason: null, model_name: null, shared: false },
    modes: [{ value: 'vision_llm', label: '视觉 LLM', available: false, reason: '旧区域流程已退役', model_name: 'vision', shared: false }],
    default_mode: null,
    mineru_region: mineruRegionOption,
    zjw_mineru_region: zjwMineruRegionOption,
    zjw_question: zjwQuestionOption,
    recognition_evaluation: recognitionEvaluation,
  })))
}


describe('导入列表的识别对比入口', () => {
  it('历史实验不再提供入口或实验提示，深链接另行保留', () => {
    renderList(job({ recognition_evaluation: true }))
    expect(screen.queryByRole('link', { name: '识别对比' })).toBeNull()
    expect(screen.queryByRole('link', { name: '打开识别对比' })).toBeNull()
    expect(screen.queryByText(/仅评估，不进入题库/)).toBeNull()
  })

  it('普通任务不显示识别对比入口', () => {
    renderList(job())
    expect(screen.queryByRole('link', { name: '识别对比' })).toBeNull()
    expect(screen.queryByRole('link', { name: '打开识别对比' })).toBeNull()
  })
})


describe('新建导入对话框的评估开关', () => {
  it('旧开关开启也不显示实验入口，也不改变新建导入的默认路径', async () => {
    serveOptions({
      enabled: true, available: true, reason: null, a_model_name: 'vision', b_model_name: 'text',
    })
    const payloads: unknown[] = []
    server.use(http.post(`${BASE}/imports/zjw-batches`, async ({ request }) => {
      payloads.push(await request.json())
      return HttpResponse.json({ batch_id: 'batch', status: 'pending' })
    }))
    const user = userEvent.setup()
    render(<NewImportDialog open />)

    expect(await screen.findByRole('region', { name: '组卷网逐题识别' })).toBeVisible()
    expect(screen.queryByText(/识别对照评估模式/)).toBeNull()
    expect(screen.queryByText(/A 模型：/)).toBeNull()
    expect(screen.queryByText('逐题识别路径')).toBeNull()

    await user.type(screen.getByLabelText('组卷网链接'), ZJW_DETAIL)
    await user.click(screen.getByRole('button', { name: '开始导入' }))
    await waitFor(() => expect(payloads).toEqual([{
      urls: [ZJW_DETAIL], subject: 'math', auto_paginate: true, metadata_course_scope: null,
      recognition_mode: 'vision_llm', pipeline_version: 'zjw-question-llm-v1',
      review_mode: 'automatic', source_edition: 'annotated',
    }]))
  })

  it('开关关闭时不出现评估提示', async () => {
    serveOptions({ enabled: false, available: false, reason: '识别对照实验未开启', a_model_name: null, b_model_name: null })
    render(<NewImportDialog open />)

    expect(await screen.findByRole('region', { name: '组卷网逐题识别' })).toBeVisible()
    expect(screen.queryByText(/识别对照评估模式/)).toBeNull()
    expect(screen.queryByText('逐题识别路径')).toBeNull()
  })
})
