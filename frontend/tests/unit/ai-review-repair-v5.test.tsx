import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'

import { AiReviewStatus } from '@/features/reviews/AiReviewStatus'
import type { AiReviewDto, AiReviewTranscriptionV5ResultDto } from '@/lib/api'

const evidence = { image_ids: ['part:p1'], observation: '原图是 y，不含下标。' }
const applied = {
  field: 'solution_text' as const, before: '函数 y_i 的解析', after: '函数 y 的解析',
  source: 'original' as const, reason: '纠正误识别下标', evidence, model: { model_name: 'review-model' },
}
function result(overrides: Partial<AiReviewTranscriptionV5ResultDto> = {}): AiReviewTranscriptionV5ResultDto {
  return {
    schema_version: 'question-ai-review-transcription-v5',
    content_checks: { source_completeness: 'complete', transcription: 'consistent', figure_correspondence: 'not_applicable' },
    source_content: { answer: 'absent', solution: 'present', notes: 'absent' },
    field_checks: { stem_text: 'ok', options_json: 'not_applicable', answer_text: 'not_applicable', solution_text: 'ok', notes_text: 'not_applicable', formulas: 'not_applicable', figures: 'not_applicable' },
    corrections: [{ field: 'solution_text', value: applied.after, source: 'original', certainty: 'confirmed', reason: applied.reason, evidence }],
    applied_corrections: [applied], unresolved: [], source_conflicts: [], issues: [],
    repair_outcomes: [{ field: 'solution_text', status: 'applied', code: 'original_transcription_repaired', message: applied.reason }],
    ...overrides,
  }
}
function show(value = result(), status = 'passed', extra: Partial<AiReviewDto> = {}) {
  return render(<AiReviewStatus review={{ status, result: value, ...extra }} />)
}
const panel = () => within(screen.getByRole('region', { name: 'AI审核' }))

describe('v5 真实修复差异', () => {
  it('不展开详情即可见前后，增删高亮且不再把已应用提案当待应用', () => {
    show()
    const audit = panel().getByRole('region', { name: '已应用的原文修正' })
    expect(audit).toBeVisible()
    expect(within(audit).getByText('修改前')).toBeVisible()
    expect(within(audit).getByText('修改后')).toBeVisible()
    expect(audit.querySelector('del')).toHaveTextContent('_i')
    expect(panel().getByText('已修复1项，修复内容已保存。')).toBeVisible()
    expect(panel().queryByText(/修正建议尚未应用/)).not.toBeInTheDocument()
    expect(panel().queryByText('查看修正前后')).not.toBeInTheDocument()
  })

  it('符号替换直接显示删除和新增', () => {
    show(result({ applied_corrections: [{ ...applied, before: '：x>0', after: '∴x>0' }] }))
    const audit = panel().getByRole('region', { name: '已应用的原文修正' })
    expect(audit.querySelector('del')).toHaveTextContent('：')
    expect(audit.querySelector('ins')).toHaveTextContent('∴')
  })

  it('配图按显式归属显示，身份原始字段不可见', () => {
    show(result({ applied_corrections: [{ ...applied, field: 'figures',
      before: [{ figure_id: 'private-f1', role: 'stem', option_label: null }, { figure_id: 'private-f2', role: null, option_label: null }],
      after: [{ figure_id: 'private-f1', role: 'solution', option_label: null }, { figure_id: 'private-f2', role: 'stem', option_label: 'B' }],
    }] }))
    const changes = panel().getByRole('list', { name: '配图归属变化' })
    expect(changes).toHaveTextContent('配图1：题干 → 解析')
    expect(changes).toHaveTextContent('配图2：未关联 → 选项B')
    expect(panel().queryByText(/private-f/)).not.toBeInTheDocument()
    expect(screen.getByRole('region', { name: 'AI审核' })).not.toHaveTextContent('artifact_id')
  })

  it('选项/公式按可读条目显示而不是原始 JSON', () => {
    show(result({ applied_corrections: [
      { ...applied, field: 'options_json', before: { options: [{ label: 'A', text: '0' }] }, after: { options: [{ label: 'A', text: '1' }] } },
      { ...applied, field: 'formulas', before: ['x_1'], after: { items: ['x'] } },
    ] }))
    const audit = panel().getByRole('region', { name: '已应用的原文修正' })
    expect(audit).toHaveTextContent('A：0')
    expect(audit).toHaveTextContent('A：1')
    expect(audit).toHaveTextContent('公式1：')
    expect(audit.querySelectorAll('.katex')).toHaveLength(2)
    expect(audit).not.toHaveTextContent('"options"')
  })

  it('mixed 使用服务端 outcomes 并去重具体不可修原因', () => {
    const obstacle = { field: 'answer_text' as const, code: 'ambiguous' as const, message: '答案字符被污渍覆盖，无法确认', evidence }
    show(result({ unresolved: [obstacle],
      field_checks: { ...result().field_checks, answer_text: 'uncertain' },
      repair_outcomes: [...result().repair_outcomes, { ...obstacle, status: 'unresolved' }],
    }), 'needs_review', { issues: [{ code: 'ai_review_repair_unresolved', message: obstacle.message }] })
    expect(panel().getByText('已修复1项，剩1项无法自动修复，修复内容已保存。')).toBeVisible()
    const reasons = panel().getByRole('region', { name: '无法自动修复原因' })
    expect(reasons).toHaveTextContent(obstacle.message)
    expect(panel().queryByRole('list', { name: '需要核对的问题' })).not.toBeInTheDocument()
    expect(panel().getByRole('region', { name: '已应用的原文修正' })).toBeVisible()
  })

  it('stale 只能表示当时修复，不能宣称当前内容已保存', () => {
    show(result(), 'stale')
    expect(panel().getByText('AI审核结果已过期，不能代表当前内容')).toBeVisible()
    expect(panel().getByText('历史记录：当时已修复1项；不代表当前内容。')).toBeVisible()
    expect(panel().getByRole('region', { name: '历史已应用的原文修正' })).toHaveTextContent('当时修改前')
    expect(panel().queryByText('已修复1项，修复内容已保存。')).not.toBeInTheDocument()
  })

  it.each(['failed', 'unknown'])('状态 %s 即使混入审计也不能说已保存', (status) => {
    show(result(), status)
    expect(panel().queryByRole('region', { name: '已应用的原文修正' })).not.toBeInTheDocument()
    expect(panel().queryByText(/修复内容已保存/)).not.toBeInTheDocument()
  })

  it('长文只展示差异上下文，一层展开可看完整前后', async () => {
    const user = userEvent.setup()
    show(result({ applied_corrections: [{ ...applied, before: '前'.repeat(400) + '旧' + '后'.repeat(400), after: '前'.repeat(400) + '新' + '后'.repeat(400) }] }))
    const audit = panel().getByRole('region', { name: '已应用的原文修正' })
    expect(audit.querySelector('del')).toHaveTextContent('旧')
    const toggle = within(audit).getByText('展开完整修改前后内容')
    expect(toggle).toBeVisible()
    await user.click(toggle)
    expect(within(audit).getByText('修改前（完整）')).toBeVisible()
    expect(within(audit).getByText('前'.repeat(400) + '旧' + '后'.repeat(400))).toBeVisible()
  })

  it('清空有明确文字且恶意 HTML 仅纯文本', () => {
    const html = '<img src=x onerror="alert(1)">'
    show(result({ applied_corrections: [{ ...applied, before: null, after: html }] }))
    expect(panel().getByRole('region', { name: '已应用的原文修正' })).toHaveTextContent('（清空）')
    expect(screen.getByRole('region', { name: 'AI审核' }).querySelector('img')).toBeNull()
    expect(screen.getByRole('region', { name: 'AI审核' })).toHaveTextContent(html)
  })

  it('没有 server applied 只有提案不能冒称已修复', () => {
    show(result({ applied_corrections: [], repair_outcomes: [] }), 'needs_review')
    expect(panel().queryByRole('region', { name: '已应用的原文修正' })).not.toBeInTheDocument()
    expect(panel().queryByText(/修复内容已保存/)).not.toBeInTheDocument()
  })
})
