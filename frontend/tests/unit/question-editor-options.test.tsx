// 模块职责：前端自动化测试（frontend/tests/unit/question-editor-options.test.tsx）。

import { fireEvent, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'

import type { QuestionDto, QuestionPatchDto } from '@/lib/api'
import { QuestionEditor } from '@/features/questions/QuestionEditor'

function question(overrides: Partial<QuestionDto> = {}): QuestionDto {
  return {
    id: 'question-1',
    question_number: 12,
    question_type: 'choice',
    stem_text: '如图所示，四个选项各对应一张图像。',
    quality_status: 'active',
    subject: 'math',
    stage: null,
    grade: null,
    difficulty_score: null,
    difficulty_label: null,
    paper_count: 1,
    version: 3,
    created_at: '2026-10-01T00:00:00Z',
    updated_at: '2026-10-01T00:00:00Z',
    options_json: { options: [{ label: 'A', text: '正数' }, { label: 'B', text: '' }] },
    answer_text: 'A',
    solution_text: null,
    formulas: null,
    figures: [
      { artifact_id: 'a1', path: '/figures/a1', role: 'stem', option_label: 'A' },
      { artifact_id: 'a2', path: '/figures/a2', role: 'stem', option_label: 'B' },
    ],
    content_fingerprint: 'a'.repeat(64),
    knowledge_points: [],
    ...overrides,
  }
}

function editor(payload: { question: QuestionDto; onSave?: (payload: QuestionPatchDto) => void }) {
  const onSave = payload.onSave ?? vi.fn()
  render(<QuestionEditor question={payload.question} saving={false} onCancel={() => {}} onSave={onSave} />)
  return { onSave }
}

describe('正式题编辑的选项配图关联', () => {
  it('按选项标签提供关联选择，保存时保留 option_label', async () => {
    const user = userEvent.setup()
    const { onSave } = editor({ question: question() })

    expect(screen.getByRole('combobox', { name: '题图 1 选项关联' })).toHaveValue('A')
    expect(screen.getByRole('combobox', { name: '题图 2 选项关联' })).toHaveValue('B')

    await user.click(screen.getByRole('button', { name: '保存修改' }))
    expect(onSave).toHaveBeenCalledWith(expect.objectContaining({
      version: 3,
      figures: [
        expect.objectContaining({ artifact_id: 'a1', role: 'stem', option_label: 'A' }),
        expect.objectContaining({ artifact_id: 'a2', role: 'stem', option_label: 'B' }),
      ],
    }))
  })

  it('解除关联时保存 null，不猜其他选项', async () => {
    const user = userEvent.setup()
    const { onSave } = editor({ question: question() })

    await user.selectOptions(screen.getByRole('combobox', { name: '题图 2 选项关联' }), '')
    await user.click(screen.getByRole('button', { name: '保存修改' }))

    expect(onSave).toHaveBeenCalledWith(expect.objectContaining({
      figures: [
        expect.objectContaining({ option_label: 'A' }),
        expect.objectContaining({ option_label: null }),
      ],
    }))
  })

  it('改图角色为解析图时清空选项关联', async () => {
    const user = userEvent.setup()
    const { onSave } = editor({ question: question() })

    await user.selectOptions(screen.getByRole('combobox', { name: '题图 2 归属' }), 'solution')
    await user.click(screen.getByRole('button', { name: '保存修改' }))

    expect(onSave).toHaveBeenCalledWith(expect.objectContaining({
      figures: [
        expect.objectContaining({ artifact_id: 'a1', option_label: 'A' }),
        expect.objectContaining({ artifact_id: 'a2', role: 'solution', option_label: null }),
      ],
    }))
  })

  it('选项 JSON 里的标签是唯一来源：删掉标签后旧关联可见且不静默清除', async () => {
    const user = userEvent.setup()
    const { onSave } = editor({ question: question() })

    const optionsField = screen.getByLabelText('选项 JSON')
    fireEvent.change(optionsField, { target: { value: JSON.stringify({ options: [{ label: 'B', text: '' }] }) } })

    // 标签 A 已不存在：选择框把它显示出来，供人工处理，不静默改关联。
    expect(screen.getByRole('combobox', { name: '题图 1 选项关联' })).toHaveValue('A')
    expect(screen.getByRole('option', { name: '选项 A（已不存在）' })).toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: '保存修改' }))
    expect(onSave).toHaveBeenCalledWith(expect.objectContaining({
      figures: [expect.objectContaining({ option_label: 'A' }), expect.objectContaining({ option_label: 'B' })],
    }))
  })

  it('选项 JSON 非法时不提供标签，也不猜测', async () => {
    const user = userEvent.setup()
    const { onSave } = editor({ question: question() })

    const optionsField = screen.getByLabelText('选项 JSON')
    fireEvent.change(optionsField, { target: { value: '{bad json' } })

    const binding = screen.getByRole('combobox', { name: '题图 1 选项关联' })
    expect(binding).toHaveValue('A')
    // 非法 JSON 时保留原标签集；不新增、不猜测。
    expect(screen.getAllByRole('option', { name: '选项 A' }).length).toBeGreaterThan(0)

    await user.click(screen.getByRole('button', { name: '保存修改' }))
    // 非法 JSON 阻止保存，不猜标签也不伪成功。
    expect(onSave).not.toHaveBeenCalled()
    expect(screen.getByText('选项必须是合法 JSON。')).toBeVisible()
  })
})
