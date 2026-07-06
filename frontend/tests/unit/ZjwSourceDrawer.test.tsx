import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'

import { ZjwSourceDrawer } from '@/app/review/_components/ZjwSourceDrawer'
import type { ZjwSourceQuestionDetail } from '@/lib/api'

const source: ZjwSourceQuestionDetail = {
  source_question_id: 'source-question-001',
  paper: {
    paper_id: 'paper-001',
    title: '高一数学集合单元测试',
    url: 'https://zujuan.xkw.com/gzsx/shijuan/123p1.html',
    file_id: 'file-001',
    split_run_id: 'split-run-001',
    render_id: 'render-001',
  },
  metadata: {
    source_version: 2,
    is_current: false,
    question_no: '1',
    question_type_source: '单选题',
    question_type_norm: 'choice',
    difficulty_coefficient: 0.85,
    difficulty_hint: '基础',
    knowledge_points: ['集合的交集'],
    quality_flags: ['duplicate_dom'],
    status: 'draft_created',
    error_code: null,
    error_message: null,
  },
  preview: {
    preview_png_url: '/api/v1/zjw/assets/questions/source-question-001/preview.png',
    preview_html_available: true,
  },
  task: {
    file_id: 'file-001',
    processing_task_id: 'task-001',
    task_status: 'completed',
    current_stage: 'classify',
    target_step: null,
    paper_status: 'draft_created',
    error_code: null,
    error_message: null,
  },
  split: {
    split_run_id: 'split-run-001',
    status: 'succeeded',
    document_type: 'pure_paper',
    split_strategy: 'rule',
    rule_version: 'zjw-paper-rules-v1',
    low_confidence_count: 1,
    question_count_expected: 20,
    question_count_matched: 19,
    error_code: null,
    error_message: null,
  },
  split_evidence: {
    strategy: 'rule',
    rule_version: 'zjw-paper-rules-v1',
    markdown_span: { start: 120, end: 460 },
    page_range: [1],
    block_ids: ['block-001'],
    confidence: 0.74,
    warnings: ['题号附近 OCR 块较弱'],
  },
  links: {
    draft_id: 'draft-001',
    question_id: null,
  },
}

describe('ZjwSourceDrawer', () => {
  it('keeps metadata and retry controls behind tabs', async () => {
    const user = userEvent.setup()
    const onRetryQuestion = vi.fn()
    const onRetryPaper = vi.fn()

    render(
      <ZjwSourceDrawer
        source={source}
        loading={false}
        error={null}
        retryingKey={null}
        retryError={null}
        onRetryQuestion={onRetryQuestion}
        onRetryPaper={onRetryPaper}
        onClose={vi.fn()}
      />,
    )

    expect(screen.getByTestId('zjw-source-drawer')).toBeInTheDocument()
    expect(screen.getByText('单题预览')).toBeInTheDocument()
    expect(screen.queryByText('难度系数')).not.toBeInTheDocument()
    expect(screen.queryByText('题目级重试')).not.toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: '元数据' }))
    expect(screen.getByText('难度系数')).toBeInTheDocument()
    expect(screen.getByText('0.85')).toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: '任务/重试' }))
    await user.click(screen.getByRole('button', { name: '重新分类' }))
    expect(onRetryQuestion).toHaveBeenCalledWith('classify')

    await user.click(screen.getByRole('button', { name: '重试切题' }))
    expect(onRetryPaper).toHaveBeenCalledWith('split')
  })
})
