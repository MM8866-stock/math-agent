import { render, screen, within } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { AiReviewStatus } from '@/features/reviews/AiReviewStatus'
import type { AiReviewTranscriptionV6ResultDto } from '@/lib/api'

const evidence = { image_ids: ['part:p1'], observation: '解析正文模糊，无法精确转录' }
function result(): AiReviewTranscriptionV6ResultDto {
  return {
    schema_version: 'question-ai-review-transcription-v6',
    content_checks: { source_completeness: 'complete', transcription: 'uncertain', figure_correspondence: 'not_applicable' },
    source_content: { answer: 'absent', solution: 'uncertain', notes: 'absent' },
    field_checks: { stem_text: 'ok', options_json: 'not_applicable', answer_text: 'not_applicable', solution_text: 'uncertain', notes_text: 'not_applicable', formulas: 'not_applicable', figures: 'not_applicable' },
    corrections: [], applied_corrections: [], issues: [], source_conflicts: [], deferred_issues: [],
    unresolved: [{ field: 'solution_text', code: 'source_unreadable', message: '解析原文无法精确辨认', evidence, affected_fields: ['solution_text'] }],
    repair_outcomes: [{ field: 'solution_text', code: 'source_unreadable', message: '解析原文无法精确辨认', status: 'deferred' }],
    solution_regeneration: { field: 'solution_text', reason: '解析模糊，后续需重生成', evidence },
    solution_regeneration_required: { required: true, field: 'solution_text', reason: '解析模糊，后续需重生成', evidence, review_schema: 'question-ai-review-transcription-v6', candidate_id: 'candidate', bundle_hash: 'a'.repeat(64), input_content_hash: 'b'.repeat(64), solution_content_hash: 'c'.repeat(64), images: [{ image_id: 'part:p1', sha256: 'd'.repeat(64) }], model: { model_name: 'review-model' } },
  }
}

function show(value = result(), status = 'passed') {
  return render(<AiReviewStatus review={{ status, result: value, checks: { transcription: { status: 'deferred', evidence: '仅解析延后' } } }} />)
}

describe('v6 解析独立延期标记', () => {
  it('通过时明确只是标记，不能冒充生成或已修复', () => {
    show()
    expect(screen.getByText('AI审核通过，解析待重生成')).toBeVisible()
    const marker = screen.getByRole('region', { name: '解析待重生成' })
    expect(marker).toHaveTextContent('解析模糊，后续需重生成')
    expect(marker).toHaveTextContent('本次未生成、未修复解析')
    expect(screen.queryByRole('region', { name: '无法自动修复原因' })).not.toBeInTheDocument()
    expect(screen.queryByRole('list', { name: '需要核对的问题' })).not.toBeInTheDocument()
    expect(screen.queryByText('已修复1项，修复内容已保存。')).not.toBeInTheDocument()
  })

  it('混合答案疑问仍显示，不能因为解析标记隐藏', () => {
    const data = result()
    data.field_checks.answer_text = 'uncertain'
    data.unresolved.push({ field: 'answer_text', code: 'ambiguous', message: '答案字符无法确认', evidence, affected_fields: ['answer_text'] })
    data.repair_outcomes.push({ field: 'answer_text', code: 'ambiguous', message: '答案字符无法确认', status: 'unresolved' })
    show(data, 'needs_review')
    expect(screen.getByText('发现识别差异，请核对')).toBeVisible()
    expect(within(screen.getByRole('region', { name: '无法自动修复原因' })).getByText('答案字符无法确认')).toBeVisible()
    expect(screen.getByRole('region', { name: '解析待重生成' })).toBeVisible()
  })

  it('历史标记不能表示当前通过', () => {
    show(result(), 'stale')
    expect(screen.getByText('AI审核结果已过期，不能代表当前内容')).toBeVisible()
    expect(screen.getByRole('region', { name: '历史解析重生成标记' })).toHaveTextContent('不代表当前内容')
    expect(screen.queryByText('AI审核通过，解析待重生成')).not.toBeInTheDocument()
  })

  it('缺服务端标记仍按未修疑问呈现', () => {
    const data = result()
    data.solution_regeneration_required = null
    show(data, 'needs_review')
    expect(screen.queryByRole('region', { name: '解析待重生成' })).not.toBeInTheDocument()
    expect(screen.getByRole('region', { name: '无法自动修复原因' })).toHaveTextContent('解析原文无法精确辨认')
  })
})
