import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'

import { AiReviewStatus } from '@/features/reviews/AiReviewStatus'

const panel = () => within(screen.getByRole('region', { name: 'AI审核' }))

describe('AiReviewStatus 可读性与二审说明', () => {
  it('新版 v7 失败或待二审不再误标为历史或兼容审核摘要，且隐藏内部英文代码', () => {
    render(<AiReviewStatus review={{
      status: 'needs_review',
      response_schema: 'question-ai-review-transcription-v7',
      post_repair_verification: {
        triggered: true,
        verified: false,
        reasons: ['transcription_modified', 'solution_figure_found'],
        failure_code: 'ai_review_timeout',
        failure_kind: 'technical',
        issues: [],
        model_name: 'gpt-6.2-sol',
      },
      primary_proposed_fields: ['stem_text', 'solution_text'],
      pending_verification_summary: '初审已完成并建议修正题干、解析，因独立二审调用超时暂未应用修正；可通过重试失败审核恢复二审，或人工核对后处理。',
      issues: [
        { code: 'ai_review_post_repair_verify_failed', message: '二次审核未通过，已转人工核对：AI 审核调用超时' },
        { code: 'ai_review_structural_gate', message: '题目仍有结构或素材问题：solution_figure_review_required' },
      ],
    }} />)

    const region = panel()
    expect(region.getByText(/以下是已保存内容的图文一致性审核记录/)).toBeVisible()
    expect(region.queryByText(/历史或兼容审核摘要/)).not.toBeInTheDocument()
    const verify = region.getByRole('region', { name: '独立二审结果' })
    expect(verify).toHaveTextContent('独立二审暂未完成（技术异常）')
    expect(verify).toHaveTextContent('gpt-6.2-sol')
    expect(verify).toHaveTextContent('初审建议修正字段：题干、解析')
    expect(verify).toHaveTextContent('复核原因：修改了原文转写、识别到解析配图，需确认是否完整')
    expect(region.getByText(/解析配图需复核，请对照原解析确认有无漏图或错图/)).toBeVisible()
    expect(region.queryByText(/ai_review_post_repair_verify_failed/)).not.toBeInTheDocument()
    expect(region.queryByText(/solution_figure_review_required/)).not.toBeInTheDocument()
  })

  it('重复图未通过独立二审时，说明复核原因和保留原图的结果，不展示内部代号', () => {
    render(<AiReviewStatus review={{
      status: 'needs_review', response_schema: 'question-ai-review-transcription-v7',
      post_repair_verification: {
        triggered: true, verified: false, reasons: ['figure_exclusions'], failure_kind: 'rejected',
        issues: [{ field: 'figures', message: 'ai_review_figure_exclusion_unconfirmed' }],
      },
    }} />)
    const verify = panel().getByRole('region', { name: '独立二审结果' })
    expect(verify).toHaveTextContent('复核原因：核对拟排除的重复图')
    expect(verify).toHaveTextContent('重复图排除依据不足，已保留原图，请人工核对。')
    expect(verify).not.toHaveTextContent(/figure_exclusions|ai_review_/)
  })

  it('二审否决时清晰展示具体复核意见并保留初审待确认问题', () => {
    render(<AiReviewStatus review={{
      status: 'needs_review',
      response_schema: 'question-ai-review-transcription-v7',
      post_repair_verification: {
        triggered: true,
        verified: false,
        reasons: ['large_rewrite:solution_text'],
        failure_kind: 'rejected',
        issues: [{ field: 'solution_text', message: '原图还有第二步推导未保留' }],
        model_name: 'gpt-6.2-sol',
      },
      primary_proposed_fields: ['solution_text'],
      issues: [{ code: 'ai_review_post_repair_verify_failed', message: '二次审核未通过，已转人工核对：原图还有第二步推导未保留' }],
    }} />)

    const verify = panel().getByRole('region', { name: '独立二审结果' })
    expect(verify).toHaveTextContent('独立二审未通过，修正未自动保存')
    expect(verify).toHaveTextContent('复核原因：大幅调整解析')
    expect(verify).toHaveTextContent('解析：原图还有第二步推导未保留')
  })

  it('历史数据库中的枚举投影说明自动转为中文解释', async () => {
    const user = userEvent.setup()
    render(<AiReviewStatus review={{
      status: 'needs_review',
      response_schema: 'question-ai-review-transcription-v7',
      checks: {
        transcription: {
          status: 'uncertain',
          evidence: '服务端 transcription-v7 修后图文枚举投影（不含数学审核）：consistent, ok, not_applicable, ok, uncertain, ok, not_applicable, ok',
        },
      },
    }} />)

    await user.click(panel().getByText(/检查疑问与证据（1项）/))
    const region = panel()
    expect(region.getByText(/原文转写：不确定/)).toBeVisible()
    expect(region.queryByText(/transcription-v7 修后图文枚举投影/)).not.toBeInTheDocument()
    expect(region.getByText(/原文转写一致.*解析待确认/)).toBeVisible()
  })
})
