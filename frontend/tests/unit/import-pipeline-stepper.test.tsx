// 模块职责：验证导入任务业务级流水线总览组件在不同来源与状态下的展示与契约约束。

import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import { ImportPipelineStepper } from '@/features/imports/ImportPipelineStepper'
import type { ImportJobDto } from '@/lib/api/types'

function makeJob(overrides: Partial<ImportJobDto> = {}): ImportJobDto {
  return {
    id: 'job-1',
    batch_id: 'batch-1',
    paper_id: 'paper-1',
    paper_title: '2026年高三数学期中',
    source: 'local_upload',
    status: 'running',
    stage: 'mineru',
    progress: 0.2,
    error_code: null,
    created_at: '2026-10-01T00:00:00Z',
    started_at: '2026-10-01T00:00:05Z',
    finished_at: null,
    retry_count: 0,
    cancel_requested: false,
    stage_states: {},
    pipeline_version: 'mineru-region-v1',
    ...overrides,
  }
}

describe('ImportPipelineStepper', () => {
  it('PDF 待裁剪校对时高亮定位与裁剪为待人工处理', () => {
    render(
      <ImportPipelineStepper
        job={makeJob({
          status: 'awaiting_region_review',
          stage: 'awaiting_region_review',
          stage_states: {
            preparing_pdf: { status: 'succeeded' },
            mineru: { status: 'succeeded' },
            locating_questions: { status: 'succeeded' },
            cropping_questions: { status: 'succeeded' },
          },
        })}
      />,
    )

    expect(screen.getByRole('navigation', { name: '流程总览' })).toBeInTheDocument()
    expect(screen.getByText('1. 文档解析')).toBeInTheDocument()
    expect(screen.getByText('2. 定位与裁剪')).toBeInTheDocument()
    expect(screen.getByText('待人工处理')).toBeInTheDocument()
  })

  it('待人工审核时不出现「已完成」字样并标记人工审核步骤待处理', () => {
    render(
      <ImportPipelineStepper
        job={makeJob({
          status: 'succeeded',
          stage: 'routing',
          stage_states: {
            preparing_pdf: { status: 'succeeded' },
            mineru: { status: 'succeeded' },
            extracting_questions: { status: 'succeeded' },
            routing: { status: 'succeeded' },
            question_review: { status: 'pending' },
          },
        })}
      />,
    )

    expect(screen.queryByText(/已完成/)).toBeNull()
    expect(screen.getByText('5. 人工审核入库')).toBeInTheDocument()
    expect(screen.getByText('待人工处理')).toBeInTheDocument()
  })

  it('组卷网逐题识别流程按四步展示并标记失败阶段', () => {
    render(
      <ImportPipelineStepper
        job={makeJob({
          source: 'zjw',
          pipeline_version: 'zjw-question-llm-v1',
          recognition_strategy: 'primary-with-ai-review-v1',
          review_policy: 'ai-exception-review-v1',
          review_mode: 'automatic',
          status: 'failed',
          stage: 'extracting_questions',
          stage_states: {
            extracting_questions: { status: 'failed' },
          },
        })}
      />,
    )

    expect(screen.getByText('1. 逐题采集识别')).toBeInTheDocument()
    expect(screen.getByText('2. AI 图文核对')).toBeInTheDocument()
    expect(screen.getByText('3. 查重与分流')).toBeInTheDocument()
    expect(screen.getByText('4. 人工审核入库')).toBeInTheDocument()
    expect(screen.getByText('处理失败')).toBeInTheDocument()
  })
})
