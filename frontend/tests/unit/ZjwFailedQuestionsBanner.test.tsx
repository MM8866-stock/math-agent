import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import {
  ZjwFailedQuestionsBanner,
  getZjwDraftFailureMessage,
} from '@/app/review/_components/ZjwFailedQuestionsBanner'
import type { ZjwFailedQuestionInfo } from '@/lib/api'

const failedQuestions: ZjwFailedQuestionInfo[] = [
  {
    source_question_id: 'source-question-001',
    source_order: 1,
    question_no: '1',
    error_code: 'ZJW_DRAFT_EMPTY_SLICE',
    error_message: 'empty markdown slice',
    source_url: 'https://zujuan.xkw.com/gzsx/shijuan/123p1.html#q1',
  },
  {
    source_question_id: 'source-question-002',
    source_order: 2,
    question_no: '2',
    error_code: 'ZJW_DRAFT_INVALID_SPAN',
    error_message: 'invalid markdown span',
    source_url: null,
  },
  {
    source_question_id: 'source-question-003',
    source_order: 3,
    question_no: '3',
    error_code: 'ZJW_DRAFT_BUILD_FAILED',
    error_message: 'boom',
    source_url: 'https://zujuan.xkw.com/gzsx/shijuan/123p1.html#q3',
  },
]

describe('ZjwFailedQuestionsBanner', () => {
  it('does not render when failed question list is empty', () => {
    const { container } = render(
      <ZjwFailedQuestionsBanner failedQuestions={[]} questionCount={20} draftCount={20} />,
    )

    expect(container).toBeEmptyDOMElement()
  })

  it('renders multiple failed questions with mapped messages', () => {
    render(
      <ZjwFailedQuestionsBanner failedQuestions={failedQuestions} questionCount={20} draftCount={17} />,
    )

    expect(screen.getByTestId('zjw-failed-questions-banner')).toBeInTheDocument()
    expect(screen.getByText('本卷有 3 道题未能生成草稿')).toBeInTheDocument()
    expect(screen.getByText('共切中 20 道，成功 17 道')).toBeInTheDocument()
    expect(screen.getByText('第 1 题')).toBeInTheDocument()
    expect(screen.getByText('切题内容为空，题目可能定位到了空白或图片区域')).toBeInTheDocument()
    expect(screen.getByText('题目定位信息异常（缺失或坐标越界）')).toBeInTheDocument()
    expect(screen.getByText('生成草稿失败')).toBeInTheDocument()
    expect(screen.getAllByText('原始信息')).toHaveLength(3)
  })

  it('maps historical and unknown error codes to fallback text', () => {
    expect(getZjwDraftFailureMessage('ZJW_DRAFT_FAILED')).toBe('生成草稿失败')
    expect(getZjwDraftFailureMessage('SOMETHING_NEW')).toBe('生成草稿失败')
    expect(getZjwDraftFailureMessage(null)).toBe('生成草稿失败')
  })

  it('disables source action when source_url is missing', () => {
    render(
      <ZjwFailedQuestionsBanner failedQuestions={failedQuestions} questionCount={20} draftCount={17} />,
    )

    expect(screen.getAllByRole('link', { name: /查看来源/ })).toHaveLength(2)
    expect(screen.getByRole('button', { name: '查看来源' })).toBeDisabled()
  })
})
