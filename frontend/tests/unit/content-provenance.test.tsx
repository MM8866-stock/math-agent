// 模块职责：前端自动化测试（frontend/tests/unit/content-provenance.test.tsx）。
// 答案解析来源与 AI 审核疑问只读展示：来源无记录时不推断、草稿有未保存修改时不沿用旧标签、
// 审核状态与生成来源分开显示，未确认通过的状态绝不能显示成通过。

import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'

import { ContentProvenance } from '@/components/ContentProvenance'
import { AiReviewStatus } from '@/features/reviews/AiReviewStatus'
import { QuestionSourceField } from '@/features/reviews/QuestionSourceField'
import type { AiReviewCheckDto, AiReviewDto, ContentProvenanceEntryDto } from '@/lib/api'


function entry(overrides: Partial<ContentProvenanceEntryDto> = {}): ContentProvenanceEntryDto {
  return { source: 'original', content_hash: 'a'.repeat(64), ...overrides }
}

describe('ContentProvenance', () => {
  it.each([
    ['original', '原文识别'],
    ['ai_generated', 'AI 自动生成'],
    ['human', '人工编辑'],
  ] as const)('%s 来源显示为「%s」', (source, label) => {
    render(<ContentProvenance provenance={entry({ source })} />)
    expect(screen.getByText(label)).toBeVisible()
  })

  it('AI 生成来源在标题里带出模型与生成时间', () => {
    render(<ContentProvenance provenance={entry({
      source: 'ai_generated', model_name: 'review-model', generated_at: '2026-10-15T00:00:00Z',
    })} />)
    const badge = screen.getByText('AI 自动生成')
    expect(badge).toHaveAttribute('title', expect.stringContaining('模型：review-model'))
    expect(badge).toHaveAttribute('title', expect.stringContaining('生成时间：2026-10-15T00:00:00Z'))
  })

  it.each([
    ['缺少来源记录', null],
    ['来源为空对象', undefined],
    ['未知来源值', entry({ source: 'mystery' as ContentProvenanceEntryDto['source'] })],
    ['缺少内容哈希', entry({ content_hash: '' })],
  ])('%s 时不显示任何来源标签，也不推断为原文', (_case, provenance) => {
    const { container } = render(<ContentProvenance provenance={provenance} />)
    expect(container).toBeEmptyDOMElement()
  })

  it('草稿有未保存修改时显示未保存修改，而不是沿用已存来源', () => {
    render(<ContentProvenance provenance={entry({ source: 'ai_generated', model_name: 'review-model' })} modified />)
    expect(screen.getByText('未保存修改')).toBeVisible()
    expect(screen.queryByText('AI 自动生成')).not.toBeInTheDocument()
  })
})

describe('QuestionSourceField 的来源标签', () => {
  it('未保存的草稿变更不沿用后端来源标签', () => {
    const view = render(<QuestionSourceField label="答案" value="A" onChange={() => {}} provenance={entry({ source: 'ai_generated' })} modified={false} />)
    expect(screen.getByText('AI 自动生成')).toBeVisible()

    view.rerender(<QuestionSourceField label="答案" value="B" onChange={() => {}} provenance={entry({ source: 'ai_generated' })} modified />)
    expect(screen.getByText('未保存修改')).toBeVisible()
    expect(screen.queryByText('AI 自动生成')).not.toBeInTheDocument()
  })
})

describe('AiReviewStatus', () => {
  it('没有审核记录时不渲染任何内容', () => {
    const { container } = render(<AiReviewStatus review={null} />)
    expect(container).toBeEmptyDOMElement()
    const second = render(<AiReviewStatus review={undefined} />)
    expect(second.container).toBeEmptyDOMElement()
  })

  it.each([
    ['passed', 'AI审核通过'],
    ['needs_review', 'AI审核发现疑问，需人工二次审核'],
    ['failed', 'AI审核失败，未确认通过'],
    ['stale', 'AI审核结果已过期，不能代表当前内容'],
  ] as const)('状态 %s 显示为「%s」', (status, label) => {
    render(<AiReviewStatus review={{ status } as AiReviewDto} />)
    expect(within(screen.getByRole('region', { name: 'AI审核' })).getByText(label)).toBeVisible()
  })

  it.each(['unknown_future_state', '', undefined])('未知状态（%s）不显示为通过', (status) => {
    render(<AiReviewStatus review={{ status } as AiReviewDto} />)
    const panel = within(screen.getByRole('region', { name: 'AI审核' }))
    expect(panel.getByText('AI审核状态未知，未确认通过')).toBeVisible()
    expect(panel.queryByText('AI审核通过')).not.toBeInTheDocument()
  })

  it('列出疑问代码与说明，并带出模型与审核时间', () => {
    render(<AiReviewStatus review={{
      status: 'needs_review',
      issues: [{ code: 'answer_mismatch', message: 'AI 补全解析与已有答案不一致' }, { code: 'figure_missing' }],
      model: { model_name: 'review-model' },
      reviewed_at: '2026-10-15T02:00:00Z',
    }} />)
    const panel = within(screen.getByRole('region', { name: 'AI审核' }))
    const issues = within(panel.getByRole('list', { name: 'AI审核疑问' }))
    expect(issues.getByText(/AI 补全解析与已有答案不一致/)).toBeVisible()
    expect(issues.getByText(/answer_mismatch/)).toBeVisible()
    // 只给代码的疑问也要有可读兜底，不能显示成空白。
    expect(issues.getByText(/此项存在疑问，请对照来源材料核对。/)).toBeVisible()
    expect(panel.getByText(/模型：review-model/)).toBeVisible()
    expect(panel.getByText(/审核时间：2026-10-15T02:00:00Z/)).toBeVisible()
  })

  it('通过以外的检查项进入折叠区，通过项不列，未知状态不当作通过', async () => {
    const user = userEvent.setup()
    render(<AiReviewStatus review={{
      status: 'needs_review',
      checks: {
        answer_correctness: { status: 'failed', evidence: '与来源答案不一致' },
        solvable: { status: 'uncertain', evidence: '题干信息不足' },
        transcription: { status: 'passed' },
        // 后端未来可能写入未知状态；展示端不能把它当成通过。
        figure_correspondence: { status: 'weird' } as unknown as AiReviewCheckDto,
      },
    }} />)
    const panel = within(screen.getByRole('region', { name: 'AI审核' }))
    // 证据默认折叠：先展开再核对，避免把不可见当成不存在。
    await user.click(panel.getByText(/检查疑问与证据（3项）/))
    expect(panel.getByText(/答案正确性：未通过/)).toBeVisible()
    expect(panel.getByText(/与来源答案不一致/)).toBeVisible()
    expect(panel.getByText(/题目可解性：不确定/)).toBeVisible()
    expect(panel.getByText(/配图对应关系：状态待确认/)).toBeVisible()
    // 通过的检查项不列出，也不显示它的代码。
    expect(panel.queryByText(/原文转写/)).not.toBeInTheDocument()
  })

  it('检查项缺少证据时给出可读兜底', async () => {
    const user = userEvent.setup()
    render(<AiReviewStatus review={{ status: 'needs_review', checks: { solvable: { status: 'failed' } } }} />)
    const panel = within(screen.getByRole('region', { name: 'AI审核' }))
    await user.click(panel.getByText(/检查疑问与证据（1项）/))
    expect(panel.getByText('未提供可读证据，请对照来源材料核对。')).toBeVisible()
  })

  it('未通过但没有疑问与检查项时给出兜底说明', () => {
    render(<AiReviewStatus review={{ status: 'failed' }} />)
    expect(screen.getByText('未提供具体疑问，请对照来源材料核对。')).toBeVisible()
  })

  it('通过的审核不显示疑问兜底说明', () => {
    render(<AiReviewStatus review={{ status: 'passed' }} />)
    expect(screen.queryByText('未提供具体疑问，请对照来源材料核对。')).not.toBeInTheDocument()
  })

  it('非对象或不含可读字段的审核记录不渲染', () => {
    const { container } = render(<AiReviewStatus review={'passed' as unknown as AiReviewDto} />)
    expect(container).toBeEmptyDOMElement()
  })
})
