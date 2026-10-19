import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'

import { AiReviewStatus } from '@/features/reviews/AiReviewStatus'
import type { AiReviewDto, AiReviewTranscriptionV4ResultDto } from '@/lib/api'

const evidence = { image_ids: ['part:solution'], observation: '原图写 y，不含下标。' }
const correction = {
  field: 'solution_text' as const, value: '函数 y 的解析', source: 'original' as const,
  certainty: 'confirmed' as const, reason: '将误录的 y_i 按原图修正为 y', evidence,
}
const applied = {
  field: 'solution_text' as const, before: '函数 y_i 的解析', after: correction.value,
  source: 'original' as const, reason: correction.reason, evidence,
  model: { model_name: 'review-model', purpose: 'question_review' },
}

function result(overrides: Partial<AiReviewTranscriptionV4ResultDto> = {}): AiReviewTranscriptionV4ResultDto {
  return {
    schema_version: 'question-ai-review-transcription-v4',
    content_checks: { source_completeness: 'complete', transcription: 'needs_correction', figure_correspondence: 'not_applicable' },
    source_content: { answer: 'present', solution: 'present', notes: 'absent' },
    field_checks: { stem_text: 'ok', options_json: 'not_applicable', answer_text: 'ok', solution_text: 'incorrect', notes_text: 'not_applicable', formulas: 'not_applicable', figures: 'not_applicable' },
    corrections: [correction], applied_corrections: [applied], source_conflicts: [],
    issues: [{ code: 'subscript_misread', field: 'solution_text', certainty: 'confirmed', message: 'y 被误录为 y_i', evidence }],
    ...overrides,
  }
}

function show(value: AiReviewTranscriptionV4ResultDto, status = 'passed', extra: Partial<AiReviewDto> = {}) {
  render(<AiReviewStatus review={{ status, result: value, ...extra }} />)
}

const panel = () => within(screen.getByRole('region', { name: 'AI审核' }))

describe('服务端已应用的原文修正', () => {
  it('直接显示已修正，默认不重复报旧错误，前后文本保持折叠', async () => {
    const user = userEvent.setup()
    show(result())
    expect(panel().getByText('AI审核通过')).toBeVisible()
    expect(panel().getByText('已按原图修正：解析。')).toBeVisible()
    expect(panel().queryByRole('list', { name: '需要核对的问题' })).not.toBeInTheDocument()
    expect(panel().queryByText('修正建议尚未应用，请核对后编辑。')).not.toBeInTheDocument()
    expect(panel().queryByText('AI 生成')).not.toBeInTheDocument()
    expect(panel().getByText(applied.before)).not.toBeVisible()
    await user.click(panel().getByText('审核详情'))
    const audit = within(panel().getByRole('region', { name: '已应用的原文修正' }))
    expect(audit.getByText(`解析：${correction.reason}`)).toBeVisible()
    expect(audit.getByText(applied.before)).not.toBeVisible()
    await user.click(audit.getByText('查看修正前后'))
    expect(audit.getByText(applied.before)).toBeVisible()
    expect(audit.getByText(applied.after)).toBeVisible()
    expect(panel().queryByRole('button')).not.toBeInTheDocument()
  })

  it('同次已修正与未确定问题并存，仍保留人工核对状态和建议', async () => {
    const uncertain = { field: 'answer_text' as const, value: 'C', source: 'original' as const, certainty: 'uncertain' as const, reason: '答案字符模糊', evidence }
    show(result({
      corrections: [correction, uncertain],
      field_checks: { ...result().field_checks, answer_text: 'uncertain' },
      issues: [...result().issues, { code: 'answer_uncertain', field: 'answer_text', certainty: 'uncertain', message: '答案可能为 C，请人工核对', evidence }],
    }), 'needs_review')
    expect(panel().getByText('发现识别差异，请核对')).toBeVisible()
    expect(panel().getByText('已按原图修正：解析。')).toBeVisible()
    const pending = within(panel().getByRole('list', { name: '需要核对的问题' }))
    expect(pending.getByText(/答案可能为 C/)).toBeVisible()
    expect(pending.queryByText(/y 被误录/)).not.toBeInTheDocument()
    expect(panel().getByText('修正建议尚未应用，请核对后编辑。')).toBeVisible()
  })

  it('仅有 confirmed 模型建议而无服务端审计，不得显示已修正', () => {
    show(result({ applied_corrections: [] }), 'needs_review')
    expect(panel().queryByText(/^已按原图修正：/)).not.toBeInTheDocument()
    expect(panel().getByText('修正建议尚未应用，请核对后编辑。')).toBeVisible()
    expect(panel().getByRole('list', { name: '需要核对的问题' })).toHaveTextContent('y 被误录为 y_i')
  })

  it('缺少审计 before 或证据时，不把不完整条目冒充已保存', () => {
    const malformed = { ...applied, evidence: { ...evidence, image_ids: [] } }
    show(result({ applied_corrections: [malformed] }), 'needs_review')
    expect(panel().queryByText(/^已按原图修正：/)).not.toBeInTheDocument()
    expect(panel().getByText('修正建议尚未应用，请核对后编辑。')).toBeVisible()
  })

  it('备注分离记录与公式、数组结果都可读，清空显示明确语义', async () => {
    const user = userEvent.setup()
    show(result({
      corrections: [], issues: [],
      field_checks: { ...result().field_checks, solution_text: 'ok', notes_text: 'misplaced' },
      source_content: { ...result().source_content, notes: 'present' },
      applied_corrections: [
        { ...applied, field: 'notes_text', before: null, after: '【备注】原文注释', reason: '独立保存原文备注' },
        { ...applied, field: 'solution_text', before: '误混入备注', after: null, reason: '原图没有解析正文' },
        { ...applied, field: 'formulas', before: [], after: ['y=x'], reason: '修正原文公式' },
      ],
    }))
    expect(panel().getByText('已按原图修正：原文备注、解析、公式。')).toBeVisible()
    await user.click(panel().getByText('审核详情'))
    const audit = within(panel().getByRole('region', { name: '已应用的原文修正' }))
    for (const summary of audit.getAllByText('查看修正前后')) await user.click(summary)
    expect(audit.getByText('【备注】原文注释')).toBeVisible()
    expect(audit.getAllByText('（清空）').length).toBeGreaterThan(0)
    expect(audit.getByText(/"y=x"/)).toBeVisible()
  })

  it('仍保留独立材料门禁，不因同次有修正而隐藏', () => {
    show(result(), 'needs_review', { issues: [{ code: 'ai_review_structural_gate', message: '原始裁剪图不完整' }] })
    expect(panel().getByText('已按原图修正：解析。')).toBeVisible()
    expect(panel().getByRole('list', { name: '需要核对的问题' })).toHaveTextContent('原始裁剪图不完整')
  })

  it('模型文本始终纯文本渲染，不把备注或修正值变为 HTML', async () => {
    const user = userEvent.setup()
    const html = '<img src=x onerror="alert(1)">'
    show(result({ applied_corrections: [{ ...applied, after: html }] }))
    await user.click(panel().getByText('审核详情'))
    await user.click(panel().getByText('查看修正前后'))
    expect(panel().getByText(html)).toBeVisible()
    expect(screen.getByRole('region', { name: 'AI审核' }).querySelector('img')).toBeNull()
  })

  it('历史 v3 即使混入 applied 字段也不能重标为自动修正', () => {
    const historical = { ...result(), schema_version: 'question-ai-review-transcription-v3' }
    render(<AiReviewStatus review={{ status: 'needs_review', result: historical as unknown as AiReviewDto['result'] }} />)
    expect(panel().queryByText(/^已按原图修正：/)).not.toBeInTheDocument()
    expect(panel().getByText('修正建议尚未应用，请核对后编辑。')).toBeVisible()
  })
})
