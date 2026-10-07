// 模块职责：题目卡片组件单元测试（frontend/tests/unit/question-library-card.test.tsx）。

import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

import { QuestionLibraryCard } from '@/features/questions/QuestionLibraryCard'
import type { QuestionDto } from '@/lib/api'

const mockQuestion: QuestionDto = {
  id: 'q-1',
  question_number: 1,
  question_type: 'choice',
  stem_text: '若复数 $z = 1 + i$，则 $|z| = \\sqrt{2}$。',
  quality_status: 'reviewed',
  subject: 'math',
  stage: 'high',
  grade: '10',
  difficulty_score: 0.3,
  difficulty_label: '基础',
  paper_count: 1,
  version: 1,
  created_at: '2026-03-01T00:00:00Z',
  updated_at: '2026-03-01T00:00:00Z',
}

describe('QuestionLibraryCard', () => {
  it('renders question details properly', () => {
    render(
      <QuestionLibraryCard
        question={mockQuestion}
        selecting={false}
        selected={false}
        disabled={false}
        onToggle={vi.fn()}
      />
    )
    expect(screen.getByText('选择题')).toBeInTheDocument()
    expect(screen.getByText('题目编号 1')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '复制题目 1 题干' })).toBeInTheDocument()
  })

  it('copies stem to clipboard when copy button is clicked', async () => {
    const writeTextMock = vi.fn().mockResolvedValue(undefined)
    Object.assign(navigator, {
      clipboard: {
        writeText: writeTextMock,
      },
    })

    render(
      <QuestionLibraryCard
        question={mockQuestion}
        selecting={false}
        selected={false}
        disabled={false}
        onToggle={vi.fn()}
      />
    )

    const copyBtn = screen.getByRole('button', { name: '复制题目 1 题干' })
    fireEvent.click(copyBtn)

    expect(writeTextMock).toHaveBeenCalledWith(mockQuestion.stem_text)
    await waitFor(() => {
      expect(screen.getByText('已复制')).toBeInTheDocument()
    })
  })
})
