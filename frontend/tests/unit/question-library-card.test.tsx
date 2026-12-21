// 模块职责：题目行组件单元测试（frontend/tests/unit/question-library-card.test.tsx）。

import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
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
  sources: [
    { paper_id: 'paper-1', paper_title: '2026年徐汇期末', source_provider: 'zjw' },
  ],
}

/** 渲染一行题目，默认非多选、未选中、可交互。 */
function renderRow(overrides: Partial<QuestionDto> = {}, props: Partial<{
  selecting: boolean
  selected: boolean
  disabled: boolean
  onToggle: () => void
  onDelete?: () => void
}> = {}) {
  const onToggle = props.onToggle ?? vi.fn()
  render(
    <QuestionLibraryCard
      question={{ ...mockQuestion, ...overrides }}
      selecting={props.selecting ?? false}
      selected={props.selected ?? false}
      disabled={props.disabled ?? false}
      onToggle={onToggle}
      onDelete={props.onDelete}
    />
  )
  return { onToggle }
}

describe('QuestionLibraryCard', () => {
  it('summarizes English reading by passage and original numbers without appending local questions', () => {
    const passage = 'Field notes from the island.'
    const items = ['Where was the camp?', 'When was the trip?'].map((stem, index) => ({
      number: String(60 + index), stem,
      options: ['East', 'South', 'North', 'West'].map((text, n) => ({ label: 'ABCD'[n], text })),
    }))
    renderRow({
      subject: 'english', english_question_kind: 'reading_comprehension', question_type: 'subjective',
      stem_text: passage + '\n60. Where was the camp?\nA. East B. South C. North D. West\n61. When was the trip?\nA. East B. South C. North D. West',
      english_group: { passage, items }, english_reading_passage: 'B',
    })
    expect(screen.getByText(/Field notes from the island/)).toBeVisible()
    expect(document.body).toHaveTextContent('B篇')
    expect(document.body).toHaveTextContent(/60\s*[–—~-]\s*61/)
    expect(document.body).not.toHaveTextContent(/Where was the camp|When was the trip|South/)
  })

  it('does not infer English reading labels for unsupported or unknown sources', () => {
    renderRow({ subject: 'english', english_question_kind: 'cloze', english_reading_passage: 'A' })
    renderRow({ subject: 'english', english_question_kind: 'reading_comprehension', stem_text: '60. A. East B. West' })
    expect(document.body).not.toHaveTextContent(/[ABC]篇/)
  })

  it('renders the type, citations and Shanghai entry time without exposing the database number', () => {
    renderRow()

    expect(screen.getByText('选择题')).toBeInTheDocument()
    expect(screen.queryByText('题目编号 1')).not.toBeInTheDocument()
    expect(screen.getByText('1 张试卷引用')).toBeInTheDocument()
    // created_at 是 UTC 零点，上海时间应为同日 08:00。
    expect(screen.getByText('2026-03-01 08:00')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '复制题目 1 题干' })).toBeInTheDocument()
  })

  it('shows source paper titles without any provider channel label', () => {
    renderRow({
      paper_count: 2,
      sources: [
        { paper_id: 'paper-1', paper_title: '2026年徐汇期末', source_provider: 'zjw' },
        { paper_id: 'paper-2', paper_title: '常用逻辑用语讲义', source_provider: 'local_upload' },
      ],
    })

    expect(screen.getByText('2026年徐汇期末')).toBeInTheDocument()
    // 多来源仍可展开。
    expect(screen.getByText(/另有 1 个来源/)).toBeInTheDocument()
    // 渠道标签不再显示。
    expect(screen.queryByText('组卷网')).not.toBeInTheDocument()
    expect(screen.queryByText('PDF 上传')).not.toBeInTheDocument()
  })

  it('renders the full source paper title without clamping', () => {
    const longTitle = `2026年上海市徐汇区高三数学期末质量抽查试卷${'（含详细解析版）'.repeat(12)}`
    renderRow({ sources: [{ paper_id: 'paper-1', paper_title: longTitle, source_provider: 'zjw' }] })

    const source = screen.getByText(longTitle)
    expect(source.className).not.toMatch(/line-clamp|truncate/)
    expect(source.closest('p')?.className).toMatch(/break-words|overflow-wrap|anywhere/)
  })

  it('falls back to a readable label when the question has no source paper', () => {
    renderRow({ paper_count: 0, sources: [] })

    expect(screen.getByText('暂无来源')).toBeInTheDocument()
    expect(screen.queryByText('undefined')).not.toBeInTheDocument()
  })

  it('shows a dash instead of a fabricated entry time', () => {
    renderRow({ created_at: 'not-a-date' })

    expect(screen.getByText('—')).toBeInTheDocument()
  })

  it('copies stem to clipboard when copy button is clicked', async () => {
    const writeTextMock = vi.fn().mockResolvedValue(undefined)
    Object.assign(navigator, {
      clipboard: {
        writeText: writeTextMock,
      },
    })

    renderRow()

    fireEvent.click(screen.getByRole('button', { name: '复制题目 1 题干' }))

    expect(writeTextMock).toHaveBeenCalledWith(mockQuestion.stem_text)
    await waitFor(() => {
      expect(screen.getByText('已复制')).toBeInTheDocument()
    })
  })

  it('disables copy and delete actions while the list is busy', () => {
    const onDelete = vi.fn()
    renderRow({}, { disabled: true, onDelete })

    expect(screen.getByRole('button', { name: '复制题目 1 题干' })).toBeDisabled()
    expect(screen.getByRole('button', { name: '删除题目 1' })).toBeDisabled()
  })

  it('renders a labelled checkbox and toggles it in multi-select mode', () => {
    const { onToggle } = renderRow({}, { selecting: true })

    const checkbox = screen.getByRole('checkbox', { name: '选择题目 1' })
    expect(checkbox).not.toBeChecked()
    fireEvent.click(checkbox)
    expect(onToggle).toHaveBeenCalledTimes(1)
  })

  it('keeps the detail link out of multi-select mode so clicking selects instead of navigating', () => {
    const { container, rerender } = render(
      <QuestionLibraryCard
        question={mockQuestion}
        selecting={false}
        selected={false}
        disabled={false}
        onToggle={vi.fn()}
      />
    )
    // 非多选态只有详情链接可点，不会误触发勾选。
    expect(container.querySelector('a')).toHaveAttribute('href', '/questions/q-1')
    expect(screen.queryByRole('checkbox')).not.toBeInTheDocument()

    rerender(
      <QuestionLibraryCard
        question={mockQuestion}
        selecting
        selected={false}
        disabled={false}
        onToggle={vi.fn()}
      />
    )
    expect(container.querySelector('a[href^="/questions/"]')).toBeNull()
    expect(screen.getByRole('checkbox', { name: '选择题目 1' })).toBeVisible()
  })

  it('exposes the delete entry point only when a handler is provided', () => {
    const onDelete = vi.fn()
    const { rerender } = render(
      <QuestionLibraryCard
        question={mockQuestion}
        selecting={false}
        selected={false}
        disabled={false}
        onToggle={vi.fn()}
      />
    )
    expect(screen.queryByRole('button', { name: '删除题目 1' })).not.toBeInTheDocument()

    rerender(
      <QuestionLibraryCard
        question={mockQuestion}
        selecting={false}
        selected={false}
        disabled={false}
        onToggle={vi.fn()}
        onDelete={onDelete}
      />
    )
    fireEvent.click(screen.getByRole('button', { name: '删除题目 1' }))
    expect(onDelete).toHaveBeenCalledTimes(1)
  })

  it('renders the row as a single article with the formula stem as a level-2 heading', () => {
    const { container } = render(
      <QuestionLibraryCard
        question={mockQuestion}
        selecting={false}
        selected={false}
        disabled={false}
        onToggle={vi.fn()}
      />
    )

    expect(container.querySelectorAll('article')).toHaveLength(1)
    expect(within(screen.getByRole('article')).getByRole('heading', { level: 2 })).toBeInTheDocument()
    expect(container.querySelector('.katex')).not.toBeNull()
  })
})

describe('QuestionLibraryCard body-presence flags', () => {
  it('distinguishes explicit true and false body-only flags for answer and solution', () => {
    renderRow({ has_answer_text: true, has_solution_text: false })

    expect(screen.getByText('答案：有正文')).toBeVisible()
    expect(screen.getByText('解析：无正文')).toBeVisible()
  })

  it('keeps answer and solution presence independent', () => {
    renderRow({ has_answer_text: true })

    expect(screen.getByText('答案：有正文')).toBeVisible()
    expect(screen.queryByText(/解析：/)).not.toBeInTheDocument()
  })

  it('does not guess body presence when legacy responses omit the flags', () => {
    renderRow({ answer_text: 'A', solution_text: '解析正文' })

    expect(screen.queryByText(/答案：/)).not.toBeInTheDocument()
    expect(screen.queryByText(/解析：/)).not.toBeInTheDocument()
  })

  it('uses explicit false flags instead of inferring from text, figures or quality status', () => {
    renderRow({
      has_answer_text: false,
      has_solution_text: false,
      answer_text: 'A',
      solution_text: '解析正文',
      quality_status: 'active',
      figures: [{ artifact_id: 'artifact-1', path: 'images/p1.png' }],
    })

    expect(screen.getByText('答案：无正文')).toBeVisible()
    expect(screen.getByText('解析：无正文')).toBeVisible()
    expect(screen.queryByText('答案：有正文')).not.toBeInTheDocument()
    expect(screen.queryByText('解析：有正文')).not.toBeInTheDocument()
  })
})
