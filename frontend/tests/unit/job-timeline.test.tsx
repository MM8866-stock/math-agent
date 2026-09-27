import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import { JobTimeline } from '@/features/imports/JobTimeline'
import { questionProgressLabel } from '@/lib/view-models/imports'
import type { ImportJobDto } from '@/lib/api/types'


function job(overrides: Partial<ImportJobDto> = {}): ImportJobDto {
  return {
    id: 'job',
    batch_id: 'batch',
    paper_id: 'paper',
    paper_title: '测试试卷',
    source: 'local_upload',
    status: 'running',
    stage: 'extracting_questions',
    progress: 0.4,
    error_code: null,
    created_at: '2026-09-27T12:41:00Z',
    started_at: '2026-09-27T12:41:00Z',
    finished_at: null,
    retry_count: 0,
    cancel_requested: false,
    stage_states: {},
    pipeline_version: 'mineru-region-v1',
    ...overrides,
  }
}


describe('questionProgressLabel', () => {
  it('读取逐题识别的阶段计数', () => {
    expect(questionProgressLabel(job({
      stage_states: { extracting_questions: { status: 'running', finished_count: 12, question_count: 56 } },
    }))).toBe('12/56')
  })

  it('没有计数或计数非法时返回空串', () => {
    expect(questionProgressLabel(job())).toBe('')
    expect(questionProgressLabel(job({
      stage_states: { extracting_questions: { status: 'running', finished_count: 3 } },
    }))).toBe('')
    expect(questionProgressLabel(job({
      stage_states: { extracting_questions: { status: 'running', finished_count: -1, question_count: 0 } },
    }))).toBe('')
  })

  it('完成数不会超过总数', () => {
    expect(questionProgressLabel(job({
      stage_states: { extracting_questions: { status: 'running', finished_count: 60, question_count: 56 } },
    }))).toBe('56/56')
  })
})


describe('JobTimeline', () => {
  it('整卷 MinerU 版显示新流程阶段，并在逐题识别时给出计数', () => {
    render(<JobTimeline job={job({
      stage_states: { extracting_questions: { status: 'running', finished_count: 12, question_count: 56 } },
    })} />)
    // 旧实现按 region-v1 判断，会错误地显示「模型切题」并且看不到逐题识别。
    expect(screen.queryByText('模型切题')).toBeNull()
    expect(screen.getByText('MinerU 解析')).toBeInTheDocument()
    expect(screen.getByText('定位题目')).toBeInTheDocument()
    expect(screen.getByText('裁剪校对')).toBeInTheDocument()
    expect(screen.getByText('逐题识别')).toBeInTheDocument()
    expect(screen.getByText('处理中 · 12/56')).toBeInTheDocument()
  })

  it('逐题识别未开始时只显示阶段状态', () => {
    render(<JobTimeline job={job({
      stage: 'awaiting_region_review',
      stage_states: { awaiting_region_review: { status: 'awaiting_region_review' }, extracting_questions: { status: 'pending' } },
    })} />)
    expect(screen.getByText('待校对裁剪')).toBeInTheDocument()
    expect(screen.queryByText(/· 12\/56/)).toBeNull()
  })

  it('旧版流程仍显示原来的阶段列表', () => {
    render(<JobTimeline job={job({ pipeline_version: 'legacy_markdown', stage_states: {} })} />)
    expect(screen.getByText('模型切题')).toBeInTheDocument()
    expect(screen.queryByText('逐题识别')).toBeNull()
    expect(screen.queryByText('裁剪校对')).toBeNull()
  })
})
