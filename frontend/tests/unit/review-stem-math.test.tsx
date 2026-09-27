import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import { QuestionContent } from '@/components/QuestionContent'
import { ReviewQueue } from '@/features/reviews/ReviewQueue'
import type { ReviewItemDto } from '@/lib/api/types'

// 取自真实候选题（新版整卷 MinerU 流程，题号 30）：单反斜杠 LaTeX，共 7 段行内公式。
const STEM = '已知 $\\vec{a}=(2,-1,3)$，$\\vec{b}=(-1,4,-2)$，$\\vec{c}=(7,5,\\lambda)$，若 $\\vec{a}$，$\\vec{b}$，$\\vec{c}$ 三向量不能构成空间的一个基底，则实数$\\lambda$的值为（ ）．'
const INLINE_MATH_COUNT = 7

function queueItem(overrides: Partial<ReviewItemDto> = {}): ReviewItemDto {
  return {
    id: 'candidate-1',
    review_route: 'required',
    status: 'review_required',
    question_type: 'choice',
    stem_text: STEM,
    question_no: '30',
    paper_id: 'paper-1',
    paper_title: '空间向量及其运算（易）(学生版)',
    question_id: null,
    quality_status: null,
    version: 1,
    ...overrides,
  } as ReviewItemDto
}

function renderQueue(item: ReviewItemDto) {
  return render(
    <ReviewQueue
      items={[item]}
      selectedId={null}
      selectedIds={new Set()}
      canDelete={false}
      filters={{}}
      loading={false}
      busy={false}
      page={1}
      pageSize={20}
      total={1}
      onFiltersChange={() => {}}
      onPageChange={() => {}}
      onSelect={() => {}}
      onToggle={() => {}}
      onToggleAll={() => {}}
      onBatchAction={() => {}}
    />,
  )
}


describe('真实题干的公式渲染', () => {
  it('QuestionContent 把每段行内公式渲染成 KaTeX，且不回退成源码', () => {
    const { container } = render(<QuestionContent text={STEM} />)
    expect(container.querySelectorAll('.katex').length).toBe(INLINE_MATH_COUNT)
    // renderError 的回退会把原始 $...$ 塞进 <code>，出现 code 就说明没渲染成功。
    expect(container.querySelectorAll('code')).toHaveLength(0)
    expect(container.textContent).not.toContain('$')
  })

  it('审核队列列表同样渲染公式，不再露出 LaTeX 分隔符', () => {
    const { container } = renderQueue(queueItem())
    expect(container.querySelectorAll('.katex').length).toBeGreaterThanOrEqual(INLINE_MATH_COUNT)
    expect(container.querySelectorAll('code')).toHaveLength(0)
    expect(container.textContent).not.toContain('$')
    expect(screen.getAllByText(/空间向量及其运算/).length).toBeGreaterThan(0)
  })

  it('题干为空时显示占位文案', () => {
    renderQueue(queueItem({ stem_text: '' }))
    expect(screen.getByText('暂无题干')).toBeInTheDocument()
  })
})
