// 模块职责：前端自动化测试（frontend/tests/unit/recognition-eval-entry.test.tsx）。

import { render, screen } from '@testing-library/react'
import { http, HttpResponse } from 'msw'
import { describe, expect, it } from 'vitest'

import { ImportList } from '@/features/imports/ImportList'
import { NewImportDialog } from '@/features/imports/NewImportDialog'
import type { ImportJobDto } from '@/lib/api/types'
import { server } from '../msw/server'


const BASE = 'http://localhost:3000/api/v1'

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


describe('导入列表的识别对比入口', () => {
  it('实验任务显示入口并标明仅评估', () => {
    renderList(job({ recognition_evaluation: true }))
    expect(screen.getByRole('link', { name: '识别对比' })).toHaveAttribute(
      'href',
      '/imports/recognition-comparison?job=job-eval',
    )
    expect(screen.getByRole('link', { name: '打开识别对比' })).toBeInTheDocument()
    expect(screen.getAllByText(/仅评估，不进入题库/).length).toBeGreaterThan(0)
  })

  it('普通任务不显示识别对比入口', () => {
    renderList(job())
    expect(screen.queryByRole('link', { name: '识别对比' })).toBeNull()
    expect(screen.queryByRole('link', { name: '打开识别对比' })).toBeNull()
  })
})


describe('新建导入对话框的评估开关', () => {
  it('开关开启时提示仅评估并隐藏普通识别路径选择', async () => {
    server.use(http.get(`${BASE}/imports/recognition-options`, () => HttpResponse.json({
      pdf_upload_limits: {
        max_file_bytes: 1024,
        max_pages: 40,
        max_render_pixels: 9_000_000,
        crop_dpi: 170,
        page_preview_dpi: 130,
        max_asset_bytes: 1024,
        max_question_image_bytes: 1024,
        max_questions: 80,
        max_layout_blocks: 400,
        max_layout_input_chars: 200_000,
      },
      layout: { available: true, reason: null, model_name: null, shared: false },
      modes: [{ value: 'vision_llm', label: '视觉 LLM', available: true, reason: null, model_name: 'vision', shared: false }],
      default_mode: 'vision_llm',
      recognition_evaluation: {
        enabled: true,
        available: true,
        reason: null,
        a_model_name: 'vision',
        b_model_name: 'text',
      },
    })))
    render(<NewImportDialog open />)

    expect(await screen.findByText(/识别对照评估模式（仅评估，不进入题库）/)).toBeVisible()
    expect(screen.getByText(/A 模型：vision · B 模型：text/)).toBeVisible()
    expect(screen.queryByText('逐题识别路径')).toBeNull()
    expect(screen.queryByText('审核方式')).toBeNull()
  })

  it('开关关闭时不出现评估提示', async () => {
    server.use(http.get(`${BASE}/imports/recognition-options`, () => HttpResponse.json({
      layout: { available: true, reason: null, model_name: null, shared: false },
      modes: [{ value: 'vision_llm', label: '视觉 LLM', available: true, reason: null, model_name: 'vision', shared: false }],
      default_mode: 'vision_llm',
      recognition_evaluation: { enabled: false, available: false, reason: '识别对照实验未开启', a_model_name: null, b_model_name: null },
    })))
    render(<NewImportDialog open />)

    expect(await screen.findByText('逐题识别路径')).toBeVisible()
    expect(screen.queryByText(/识别对照评估模式/)).toBeNull()
  })
})
