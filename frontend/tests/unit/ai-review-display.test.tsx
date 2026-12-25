import userEvent from '@testing-library/user-event'
import { render, screen, within } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

import { AiReviewStatus } from '@/features/reviews/AiReviewStatus'
import {
  DISPLAY_ACTION_LABELS,
  DISPLAY_FAILURE_REASON_LABELS,
  DISPLAY_FIELD_LABELS,
  DISPLAY_ISSUE_LABELS,
  DISPLAY_OUTCOME_LABELS,
  DISPLAY_STALE_REASONS,
  formatDisplayItemHeading,
  resolveFailureReasonLabel,
} from '@/features/reviews/aiReviewDisplayModel'
import { isAiReviewDisplay, type AiReviewDisplay, type AiReviewDisplayItem } from '@/lib/api/ai-review-display'
import { actions, failureReasons, fields, issues, outcomes, statuses } from '@/lib/api/ai-review-display.generated'
import type { AiReviewDto } from '@/lib/api'

const DEFAULT_EVIDENCE = {
  image_ids: ['part:p1'],
  observation: '原图第 12 题位置与题干一致',
}

function makeReview(display: unknown, extra: Partial<AiReviewDto> = {}): AiReviewDto {
  return {
    status: typeof (display as { status?: unknown })?.status === 'string'
      ? (display as { status: string }).status
      : 'needs_review',
    display: display as AiReviewDisplay,
    ...extra,
  }
}

function renderDisplay(display: unknown, options: {
  extra?: Partial<AiReviewDto>
  solutionFiguresPending?: boolean
  onLocateSource?: (request: { imageIds: string[]; field?: string }) => { ok: boolean; message: string } | void
} = {}) {
  return render(
    <AiReviewStatus
      review={makeReview(display, options.extra)}
      solutionFiguresPending={options.solutionFiguresPending}
      onLocateSource={options.onLocateSource}
    />,
  )
}

const panel = () => within(screen.getByRole('region', { name: 'AI审核' }))
const katexSources = (node: Element) => [...node.querySelectorAll('.katex-mathml annotation')].map((item) => item.textContent)

describe('AI 审核固定模板展示', () => {
  describe('枚举中文映射与契约守卫', () => {
    it('所有枚举均固定映射为中文且不含英文枚举键', () => {
      for (const field of fields) {
        const label = DISPLAY_FIELD_LABELS[field]
        expect(label).toBeTruthy()
        expect(label).not.toMatch(/[a-z_]/i)
      }
      for (const issue of issues) {
        const label = DISPLAY_ISSUE_LABELS[issue]
        expect(label).toBeTruthy()
        expect(label).not.toMatch(/[a-z_]/i)
      }
      for (const action of actions) {
        const label = DISPLAY_ACTION_LABELS[action]
        expect(label).toBeTruthy()
        expect(label).not.toMatch(/[a-z_]/i)
      }
      for (const outcome of outcomes) {
        const label = DISPLAY_OUTCOME_LABELS[outcome]
        expect(label).toBeTruthy()
        expect(label).not.toMatch(/[a-z_]/i)
      }
      for (const reason of failureReasons) {
        const label = DISPLAY_FAILURE_REASON_LABELS[reason]
        expect(label).toBeTruthy()
        expect(label).not.toMatch(/[a-z_]/i)
      }
      expect(DISPLAY_STALE_REASONS.content_changed).toBeTruthy()
      expect(DISPLAY_STALE_REASONS.content_changed).not.toMatch(/[a-z_]/i)
      expect(statuses).toEqual(['passed', 'corrected', 'needs_review', 'failed', 'stale'])
    })

    it('合法的 failed failure_reason 通过契约守卫', () => {
      for (const reason of failureReasons) {
        expect(isAiReviewDisplay({ status: 'failed', failure_reason: reason, items: [] })).toBe(true)
      }
    })

    it.each<[string, unknown]>([
      ['未知 status', { status: 'mystery_ok', items: [] }],
      ['未知 field', { status: 'needs_review', items: [{ field: 'unknown_field', action: 'none', outcome: 'pending' }] }],
      ['未知 issue_type', { status: 'needs_review', items: [{ field: 'stem_text', issue_type: 'unknown_issue', action: 'none', outcome: 'pending' }] }],
      ['未知 action', { status: 'needs_review', items: [{ field: 'stem_text', action: 'magic_fix', outcome: 'pending' }] }],
      ['未知 outcome', { status: 'needs_review', items: [{ field: 'stem_text', action: 'none', outcome: 'auto_passed' }] }],
      ['passed 夹带 pending', { status: 'passed', items: [{ field: 'stem_text', action: 'none', outcome: 'pending' }] }],
      ['corrected 缺少 applied', { status: 'corrected', items: [{ field: 'stem_text', action: 'none', outcome: 'verified' }] }],
      ['corrected 夹带 rejected', {
        status: 'corrected',
        items: [
          { field: 'stem_text', issue_type: 'text_incorrect', action: 'replace', outcome: 'applied', before: '旧', after: '新', evidence: DEFAULT_EVIDENCE },
          { field: 'answer_text', action: 'none', outcome: 'rejected' },
        ],
      }],
      ['非 stale 携带 stale_reason', { status: 'passed', stale_reason: 'content_changed', items: [] }],
      ['未知 failure_reason', { status: 'failed', failure_reason: 'unknown_failure', items: [] }],
      ['非 failed 携带 failure_reason', { status: 'passed', failure_reason: 'timeout', items: [] }],
      ['needs_review 携带 failure_reason', { status: 'needs_review', failure_reason: 'latex_invalid', items: [] }],
      ['applied 缺少 evidence', { status: 'corrected', items: [{ field: 'stem_text', issue_type: 'text_incorrect', action: 'replace', outcome: 'applied', before: '旧', after: '新' }] }],
      ['applied 空 image_ids', {
        status: 'corrected',
        items: [{ field: 'stem_text', issue_type: 'text_incorrect', action: 'replace', outcome: 'applied', before: '旧', after: '新', evidence: { image_ids: [], observation: '原图有差异' } }],
      }],
      ['applied 空白 observation', {
        status: 'corrected',
        items: [{ field: 'stem_text', issue_type: 'text_incorrect', action: 'replace', outcome: 'applied', before: '旧', after: '新', evidence: { image_ids: ['part:p1'], observation: '   ' } }],
      }],
      ['applied before 与 after 相等', {
        status: 'corrected',
        items: [{ field: 'stem_text', issue_type: 'text_incorrect', action: 'replace', outcome: 'applied', before: '相同', after: '相同', evidence: DEFAULT_EVIDENCE }],
      }],
      ['非 applied 夹带 before/after', {
        status: 'needs_review',
        items: [{ field: 'stem_text', issue_type: 'text_incorrect', action: 'replace', outcome: 'pending', before: '旧', after: '新' }],
      }],
      ['违反 repairRules 组合', {
        status: 'corrected',
        items: [{ field: 'options_json', issue_type: 'figure_assignment', action: 'replace', outcome: 'applied', before: '旧', after: '新', evidence: DEFAULT_EVIDENCE }],
      }],
      ['exclude_figure applied 缺双图引用', {
        status: 'corrected',
        items: [{
          field: 'figures',
          issue_type: 'figure_duplicate',
          action: 'exclude_figure',
          outcome: 'applied',
          figure_id: 'x',
          kept_figure_id: 'y',
          before: 2,
          after: 1,
          evidence: { image_ids: ['figure:x'], observation: '缺保留图引用' },
        }],
      }],
      ['exclude_figure applied 缺前后数量', {
        status: 'corrected',
        items: [{
          field: 'figures',
          issue_type: 'figure_duplicate',
          action: 'exclude_figure',
          outcome: 'applied',
          figure_id: 'x',
          kept_figure_id: 'y',
          before: '2',
          after: '1',
          evidence: { image_ids: ['figure:x', 'figure:y'], observation: '非数字前后值' },
        }],
      }],
      ['exclude_figure figure_id 与 kept_figure_id 相同', {
        status: 'needs_review',
        items: [{
          field: 'figures',
          issue_type: 'figure_duplicate',
          action: 'exclude_figure',
          outcome: 'pending',
          figure_id: 'x',
          kept_figure_id: 'x',
        }],
      }],
    ])('拒绝非法或残缺 display 契约：%s', (_label, payload) => {
      expect(isAiReviewDisplay(payload)).toBe(false)
      renderDisplay(payload)
      expect(panel().getByText('AI 审核结果无法识别')).toBeVisible()
      expect(panel().getByText('未确认通过')).toBeVisible()
      expect(panel().queryByText(/AI 审核通过/)).not.toBeInTheDocument()
      expect(panel().queryByText('图文一致')).not.toBeInTheDocument()
    })
  })

  describe('五种状态、折叠规则与主界面信息边界', () => {
    it('passed 状态显示图文一致且核对详情默认折叠', () => {
      renderDisplay({ status: 'passed', items: [] })
      expect(panel().getByText('AI 审核通过')).toBeVisible()
      expect(panel().getByText('图文一致')).toBeVisible()
      const details = panel().getByText('核对详情').closest('details')
      expect(details).not.toBeNull()
      expect(details).not.toHaveAttribute('open')
    })

    it('corrected 状态默认折叠已修正、核对详情与技术诊断', () => {
      const display: AiReviewDisplay = {
        status: 'corrected',
        items: [{
          field: 'stem_text',
          issue_type: 'text_incorrect',
          action: 'replace',
          outcome: 'applied',
          before: '原误录内容',
          after: '修正后内容',
          evidence: DEFAULT_EVIDENCE,
          code: 'TECH_CODE_HIDDEN',
        }],
      }
      renderDisplay(display, { extra: { model: { model_name: 'gemini-review' }, result_version: 5 } })
      expect(panel().getByText('AI 审核已自动修正')).toBeVisible()
      expect(panel().getByText('已自动修正')).toBeVisible()
      expect(panel().getByText('已修正（1 项）').closest('details')).not.toHaveAttribute('open')
      expect(panel().getByText('核对详情').closest('details')).not.toHaveAttribute('open')
      expect(panel().getByText('技术诊断').closest('details')).not.toHaveAttribute('open')
      expect(panel().queryByRole('list', { name: '已修正事项' })).not.toBeInTheDocument()
    })

    it('needs_review 状态默认展开待确认，同次已修正默认折叠，且区分初审建议与二审拒绝', () => {
      const display: AiReviewDisplay = {
        status: 'needs_review',
        items: [
          {
            field: 'answer_text',
            issue_type: 'ambiguous',
            action: 'none',
            outcome: 'pending',
            evidence: { image_ids: ['part:p1'], observation: 'FREE_OBS_PENDING' },
            code: 'CODE_PENDING_1',
          },
          {
            field: 'solution_text',
            issue_type: 'text_incorrect',
            action: 'replace',
            outcome: 'rejected',
            evidence: { image_ids: ['part:p2'], observation: 'FREE_OBS_REJECTED' },
            code: 'CODE_REJECTED_2',
          },
          {
            field: 'stem_text',
            issue_type: 'text_missing',
            action: 'add',
            outcome: 'applied',
            before: '旧题干',
            after: '新题干',
            evidence: DEFAULT_EVIDENCE,
            code: 'CODE_APPLIED_3',
          },
        ],
      }
      renderDisplay(display, {
        extra: {
          result: {
            issues: [{ code: 'LEGACY_CODE', message: 'FREE_MODEL_ISSUE_MSG' }],
            corrections: [{ field: 'answer_text', reason: 'FREE_MODEL_CORRECTION_REASON' }],
            solution_regeneration_required: {
              required: true,
              field: 'solution_text',
              reason: 'FREE_REGEN_REASON',
            },
          } as AiReviewDto['result'],
        },
      })

      expect(panel().getByText('AI 审核待人工确认')).toBeVisible()
      expect(panel().getByText('待人工确认')).toBeVisible()

      const pendingSummary = panel().getByText('待确认（2 项）')
      expect(pendingSummary.closest('details')).toHaveAttribute('open')
      const pendingList = panel().getByRole('list', { name: '待确认事项' })
      expect(pendingList).toBeVisible()

      // 初审建议与二审拒绝区分
      expect(within(pendingList).getByText('初审建议')).toBeVisible()
      expect(within(pendingList).getByText(/初审提出核对建议，未自动修改，请对照原图确认/)).toBeVisible()
      expect(within(pendingList).getByText('独立二审未采纳')).toBeVisible()
      expect(within(pendingList).getByText(/初审建议修正内容，独立二审未采纳，内容未保存，请人工核对/)).toBeVisible()

      // 已修正默认折叠
      expect(panel().getByText('已修正（1 项）').closest('details')).not.toHaveAttribute('open')
      expect(panel().queryByRole('list', { name: '已修正事项' })).not.toBeInTheDocument()

      // 不允许自由模型解释或技术码出现在默认展开的主界面
      expect(panel().getByText('FREE_OBS_PENDING')).not.toBeVisible()
      expect(panel().getByText('FREE_OBS_REJECTED')).not.toBeVisible()
      expect(panel().getByText('FREE_REGEN_REASON')).not.toBeVisible()
      const textContent = panel().getByText('AI 审核待人工确认').closest('section')!.textContent ?? ''
      expect(textContent).not.toContain('CODE_PENDING_1')
      expect(textContent).not.toContain('CODE_REJECTED_2')
      expect(textContent).not.toContain('CODE_APPLIED_3')
      expect(textContent).not.toContain('LEGACY_CODE')
      expect(textContent).not.toContain('FREE_MODEL_ISSUE_MSG')
      expect(textContent).not.toContain('FREE_MODEL_CORRECTION_REASON')
    })

    it('二审已通过但结构检查未通过时，逐项列出具体原因并单独标明二审结论', () => {
      renderDisplay(
        {
          status: 'needs_review',
          items: [
            { action: 'none', outcome: 'verified' },
            {
              action: 'none',
              outcome: 'unresolved',
              issue_type: 'structure_inconsistent',
              code: 'ai_review_structural_gate',
              detail: '跨来源片段归属无法唯一证明，请人工核对',
            },
            {
              action: 'none',
              outcome: 'unresolved',
              issue_type: 'structure_inconsistent',
              code: 'ai_review_structural_gate',
              detail: '题目缺少所依赖的共享背景或语篇词库材料，请人工核对',
            },
          ],
        },
        {
          extra: {
            post_repair_verification: {
              triggered: true,
              verified: true,
              reasons: ['primary_review_uncertain'],
              issues: [],
              model_name: 'global:deepseek-v4.1-flash',
            },
          },
        },
      )

      const region = panel()
      expect(region.getByText('图文转录已通过独立二审复核；仍有 2 项需人工确认，请逐项对照原图处理。')).toBeVisible()
      const verification = within(region.getByLabelText('独立二审结果'))
      expect(verification.getByText('已通过')).toBeVisible()
      expect(verification.getByText('触发原因：初审仍有疑问')).toBeVisible()

      const pendingList = within(region.getByRole('list', { name: '待确认事项' }))
      expect(pendingList.getAllByText('整题 · 结构检查未通过')).toHaveLength(2)
      expect(pendingList.getByText('跨来源片段归属无法唯一证明，请人工核对')).toBeVisible()
      expect(pendingList.getByText('题目缺少所依赖的共享背景或语篇词库材料，请人工核对')).toBeVisible()

      // 二审占位条目不再渲染成“整题 · 独立二审复核”卡片
      expect(region.queryByText('整题 · 独立二审复核')).not.toBeInTheDocument()
      expect(region.queryByText('独立二审已确认')).not.toBeInTheDocument()
      const fullText = screen.getByRole('region', { name: 'AI审核' }).textContent ?? ''
      expect(fullText).not.toContain('ai_review_structural_gate')
    })

    it('failed 状态（第 4 题同类场景）直出中文失败原因与原图入口，不生成假待确认项也不泄露内部码', async () => {
      const onLocateSource = vi.fn(() => ({ ok: true, message: '已定位到原图对照区。' }))
      const user = userEvent.setup()
      renderDisplay(
        { status: 'failed', failure_reason: 'latex_invalid', items: [] },
        {
          extra: {
            model: { model_name: 'gemini-review' },
            issues: [{ code: 'ai_review_invalid_response', message: 'RAW_LATEX_ERR_INTERNAL' }],
          },
          onLocateSource,
        },
      )

      const region = panel()
      expect(region.getByText('AI 审核未完成')).toBeVisible()
      expect(region.getByText('审核失败')).toBeVisible()
      expect(region.getByText('审核流程中断，不代表题目内容一定有错；请对照原图人工核对，或回导入中心重试失败审核。')).toBeVisible()
      expect(region.getByText('失败原因：模型生成的修正内容未通过公式语法校验')).toBeVisible()
      expect(region.queryByText(/待确认（/)).not.toBeInTheDocument()
      expect(region.queryByText('整题 · 待人工核对')).not.toBeInTheDocument()
      expect(region.queryByText(/无法自动修复/)).not.toBeInTheDocument()

      await user.click(region.getByRole('button', { name: '对照原图' }))
      expect(onLocateSource).toHaveBeenCalledWith({ imageIds: [], field: undefined })

      const diagSummary = region.getByText('技术诊断')
      expect(diagSummary.closest('details')).not.toHaveAttribute('open')
      await user.click(diagSummary)
      const diagDetails = diagSummary.closest('details')!
      expect(within(diagDetails).getByText('失败原因：')).toBeVisible()
      expect(within(diagDetails).getByText('模型生成的修正内容未通过公式语法校验')).toBeVisible()

      const fullText = screen.getByRole('region', { name: 'AI审核' }).textContent ?? ''
      expect(fullText).not.toContain('latex_invalid')
      expect(fullText).not.toContain('ai_review_invalid_response')
      expect(fullText).not.toContain('RAW_LATEX_ERR_INTERNAL')
    })

    it('failed 兼容历史空兜底条目与缺失 failure_reason，过滤假待确认且按闭合白名单翻译原因', () => {
      const first = renderDisplay(
        {
          status: 'failed',
          items: [{ action: 'none', outcome: 'unresolved', code: 'ai_review_invalid_response' }],
        },
        {
          extra: {
            issues: [{ code: 'ai_review_timeout', message: 'RAW_UPSTREAM_TIMEOUT_BODY' }],
          },
        },
      )
      expect(panel().getByText('失败原因：模型调用超时')).toBeVisible()
      expect(panel().queryByText(/待确认（/)).not.toBeInTheDocument()
      expect(panel().queryByText('整题 · 待人工核对')).not.toBeInTheDocument()
      expect(panel().queryByText(/无法自动修复/)).not.toBeInTheDocument()
      const firstText = screen.getByRole('region', { name: 'AI审核' }).textContent ?? ''
      expect(firstText).not.toContain('ai_review_timeout')
      expect(firstText).not.toContain('ai_review_invalid_response')
      expect(firstText).not.toContain('RAW_UPSTREAM_TIMEOUT_BODY')
      first.unmount()

      // 未知错误码与缺失 failure_reason 一律落纯中文兜底，不暴露裸码或自由文案
      expect(resolveFailureReasonLabel(
        { status: 'failed', items: [{ action: 'none', outcome: 'unresolved', code: 'mystery_error_999' }] },
        { status: 'failed', issues: [{ code: 'mystery_error_999', message: 'secret trace' }] },
      )).toBe('审核流程中断，未返回有效结论')

      // unresolved 无具体字段与问题类型时不误用“无法自动修复”
      expect(formatDisplayItemHeading({ action: 'none', outcome: 'unresolved' }).subtitle)
        .toBe('未能完成自动核对，请对照原图人工核对')
      expect(formatDisplayItemHeading({ field: 'stem_text', action: 'none', outcome: 'unresolved' }).subtitle)
        .toBe('无法自动修复，请对照原图人工核对')
    })

    it('二审技术异常带初审具体字段建议时，明确区分二审标识并以「初审未保存建议」展开真实建议', () => {
      renderDisplay(
        {
          status: 'failed',
          failure_reason: 'timeout',
          items: [{
            field: 'stem_text',
            issue_type: 'text_incorrect',
            action: 'replace',
            outcome: 'pending',
            evidence: DEFAULT_EVIDENCE,
          }],
        },
        {
          extra: {
            post_repair_verification: {
              triggered: true,
              verified: false,
              failure_kind: 'technical',
              reasons: ['transcription_modified'],
              issues: [],
            },
          },
        },
      )
      const region = panel()
      expect(region.getByText('AI 审核未完成')).toBeVisible()
      expect(region.getByText('二审技术异常')).toBeVisible()
      expect(region.getByText('初审已完成，但独立二审因技术异常中断，修正未自动保存；请对照原图人工核对，或回导入中心重试失败审核。')).toBeVisible()
      expect(region.getByText('失败原因：模型调用超时')).toBeVisible()

      const proposalSummary = region.getByText('初审未保存建议（1 项）')
      expect(proposalSummary.closest('details')).toHaveAttribute('open')
      expect(region.queryByText(/待确认（/)).not.toBeInTheDocument()
      const proposalList = region.getByRole('list', { name: '初审未保存建议' })
      expect(within(proposalList).getByText('题干 · 文字误录')).toBeVisible()
    })

    it('stale 状态展示已过期、无重复标签且历史修正记录默认折叠', async () => {
      const display: AiReviewDisplay = {
        status: 'stale',
        stale_reason: 'content_changed',
        items: [{
          field: 'stem_text',
          issue_type: 'text_incorrect',
          action: 'replace',
          outcome: 'applied',
          before: '旧题干 A',
          after: '旧题干 B',
          evidence: DEFAULT_EVIDENCE,
        }],
      }
      renderDisplay(display)
      expect(panel().getByRole('heading', { name: 'AI 审核已过期' })).toBeVisible()
      expect(panel().getAllByText(/已过期/)).toHaveLength(1)
      expect(panel().queryByText('已过期')).not.toBeInTheDocument()
      expect(panel().getByText('题目内容已发生变化')).toBeVisible()

      const historySummary = panel().getByText('历史修正记录（1 项）')
      expect(historySummary.closest('details')).not.toHaveAttribute('open')
      expect(panel().queryByRole('list', { name: '历史修正记录' })).not.toBeInTheDocument()

      await userEvent.setup().click(historySummary)
      const histList = panel().getByRole('list', { name: '历史修正记录' })
      expect(histList).toBeVisible()
      expect(within(histList).getByText('历史已应用')).toBeVisible()
    })

    it('stale 无原因时说明仅显示旧版本审核结果提示且不重复已过期标签', () => {
      renderDisplay({
        status: 'stale',
        items: [{
          field: 'stem_text',
          issue_type: 'text_incorrect',
          action: 'replace',
          outcome: 'applied',
          before: '旧题干 A',
          after: '旧题干 B',
          evidence: DEFAULT_EVIDENCE,
        }],
      })
      expect(panel().getByRole('heading', { name: 'AI 审核已过期' })).toBeVisible()
      expect(panel().getAllByText(/已过期/)).toHaveLength(1)
      expect(panel().queryByText('已过期')).not.toBeInTheDocument()
      expect(panel().getByText('旧版本审核结果，不能代表当前内容')).toBeVisible()
      expect(panel().getByText('历史修正记录（1 项）').closest('details')).not.toHaveAttribute('open')
    })

    it('source_conflicts 非阻断冲突仅在核对详情显示来源记录与原图不一致且不默认展开证据', async () => {
      renderDisplay(
        { status: 'passed', items: [] },
        {
          extra: {
            result: {
              source_conflicts: [{
                field: 'bundle.answer_state',
                declared: 'source_absent',
                observed: 'present',
                evidence: {
                  image_ids: ['part:p1'],
                  observation: 'CONFLICT_EVIDENCE_OBS',
                },
              }],
            } as AiReviewDto['result'],
          },
        },
      )

      expect(panel().getByText('AI 审核通过')).toBeVisible()
      const detailsSummary = panel().getByText('核对详情')
      expect(detailsSummary.closest('details')).not.toHaveAttribute('open')
      expect(panel().queryByText('来源记录与原图不一致')).not.toBeInTheDocument()
      expect(panel().queryByText('CONFLICT_EVIDENCE_OBS')).not.toBeInTheDocument()

      await userEvent.setup().click(detailsSummary)
      const detailsNode = detailsSummary.closest('details')!
      expect(detailsNode).toHaveAttribute('open')
      expect(within(detailsNode).getByText(/来源记录与原图不一致/)).toBeVisible()
      const conflictObs = within(detailsNode).queryByText('CONFLICT_EVIDENCE_OBS')
      if (conflictObs) {
        expect(conflictObs).not.toBeVisible()
      }
    })
  })

  describe('配图去重、公式差异、假去重与旧无编码重复第12题', () => {
    it('exclude_figure 已应用时展示前后有效配图数量与双图对照', async () => {
      const display: AiReviewDisplay = {
        status: 'corrected',
        items: [{
          field: 'figures',
          issue_type: 'figure_duplicate',
          action: 'exclude_figure',
          outcome: 'applied',
          figure_id: 'x',
          kept_figure_id: 'y',
          before: 3,
          after: 2,
          evidence: {
            image_ids: ['figure:x', 'figure:y'],
            observation: '图 x 与图 y 重复',
          },
        }],
      }
      renderDisplay(display)
      await userEvent.setup().click(panel().getByText('已修正（1 项）'))

      const appliedList = panel().getByRole('list', { name: '已修正事项' })
      expect(within(appliedList).getByText((_, node) => node?.textContent === '有效配图数量：3 张→2 张')).toBeVisible()
      expect(within(appliedList).getByText('已排除图')).toBeVisible()
      expect(within(appliedList).getAllByText('保留图').length).toBeGreaterThanOrEqual(1)
    })

    it('公式数值与运算符变化精确高亮，结构变化采用上下显示', async () => {
      const display: AiReviewDisplay = {
        status: 'corrected',
        items: [
          {
            field: 'formulas',
            issue_type: 'formula_number',
            action: 'replace',
            outcome: 'applied',
            before: ['x + 2 = 5'],
            after: ['x + 3 = 5'],
            evidence: DEFAULT_EVIDENCE,
          },
          {
            field: 'stem_text',
            issue_type: 'formula_number',
            action: 'replace',
            outcome: 'applied',
            before: '若 $x < 1$，则成立。',
            after: '若 $x > 1$，则成立。',
            evidence: DEFAULT_EVIDENCE,
          },
          {
            field: 'stem_text',
            issue_type: 'formula_structure',
            action: 'replace',
            outcome: 'applied',
            before: String.raw`原式 $\frac{1}{2}$。`,
            after: String.raw`原式 $\frac{1}{3}$。`,
            evidence: DEFAULT_EVIDENCE,
          },
          {
            field: 'stem_text',
            issue_type: 'formula_number',
            action: 'replace',
            outcome: 'applied',
            before: '已知 $AD=2c$，求面积。',
            after: '已知 $AD=3c$，求面积。',
            evidence: DEFAULT_EVIDENCE,
          },
        ],
      }
      renderDisplay(display)
      await userEvent.setup().click(panel().getByText('已修正（4 项）'))

      const items = panel().getByRole('list', { name: '已修正事项' }).querySelectorAll('li')
      expect(items).toHaveLength(4)

      // 1. 数值精确高亮
      const numInline = items[0].querySelector('[data-diff-view="inline"]')!
      expect(numInline).not.toBeNull()
      expect(katexSources(numInline.querySelector('del')!)).toEqual(['2'])
      expect(katexSources(numInline.querySelector('ins')!)).toEqual(['3'])

      // 2. 运算符精确高亮
      const opInline = items[1].querySelector('[data-diff-view="inline"]')!
      expect(opInline).not.toBeNull()
      expect(katexSources(opInline.querySelector('del')!)).toEqual(['<'])
      expect(katexSources(opInline.querySelector('ins')!)).toEqual(['>'])

      // 3. 结构变化上下显示
      const stacked = items[2].querySelector('[data-diff-view="stacked"]')!
      expect(stacked).not.toBeNull()
      expect(within(stacked as HTMLElement).getByText('修改前')).toBeVisible()
      expect(within(stacked as HTMLElement).getByText('修改后')).toBeVisible()

      // 4. 美元公式内数值替换 AD=2c -> AD=3c 仅高亮 2 与 3，且删增之间有可见箭头
      const adInline = items[3].querySelector('[data-diff-view="inline"]')!
      expect(adInline).not.toBeNull()
      expect(katexSources(adInline.querySelector('del')!)).toEqual(['2'])
      expect(katexSources(adInline.querySelector('ins')!)).toEqual(['3'])
      expect(within(adInline as HTMLElement).getByText('→')).toBeVisible()
    })

    it('模型声称去重但实际仅换数字时，绝不断言保留一份', async () => {
      const display: AiReviewDisplay = {
        status: 'corrected',
        items: [{
          field: 'stem_text',
          issue_type: 'duplicate_transcription',
          action: 'deduplicate',
          outcome: 'applied',
          before: '已知 $x = 2$，求 $x + 1$。',
          after: '已知 $x = 3$，求 $x + 1$。',
          evidence: DEFAULT_EVIDENCE,
        }],
      }
      renderDisplay(display)
      await userEvent.setup().click(panel().getByText('已修正（1 项）'))

      const appliedList = panel().getByRole('list', { name: '已修正事项' })
      expect(appliedList).not.toHaveTextContent('保留一份')
      expect(appliedList).not.toHaveTextContent('删除重复题干')
      expect(appliedList.querySelector('[data-diff-view="inline"]')).not.toBeNull()
    })

    it('旧无编码真实重复第12题可识别去重并折叠删除段', async () => {
      const stem12 = '已知函数 $f(x)=x^2+1$，求 $f(2)$ 的值。'
      const legacyItem: AiReviewDisplayItem = {
        field: 'stem_text',
        action: 'replace',
        outcome: 'applied',
        before: `${stem12}\n12. ${stem12}`,
        after: stem12,
        evidence: DEFAULT_EVIDENCE,
      }
      renderDisplay({ status: 'corrected', items: [legacyItem] })
      const user = userEvent.setup()
      await user.click(panel().getByText('已修正（1 项）'))

      const appliedList = panel().getByRole('list', { name: '已修正事项' })
      expect(within(appliedList).getByText('题干 · 重复转录')).toBeVisible()
      expect(within(appliedList).getByText('删除重复题干 1 段，保留一份')).toBeVisible()

      const deletedSummary = within(appliedList).getByText('查看删除内容')
      expect(deletedSummary.closest('details')).not.toHaveAttribute('open')
      await user.click(deletedSummary)
      expect(deletedSummary.closest('details')).toHaveAttribute('open')
      expect(deletedSummary.closest('details')).toHaveTextContent('12. 已知函数')
    })
  })

  describe('键盘展开与解析门禁状态', () => {
    it('支持聚焦展开折叠分区、原图依据与键盘触发原图定位', async () => {
      const onLocateSource = vi.fn(() => ({ ok: true, message: '已定位原图' }))
      const display: AiReviewDisplay = {
        status: 'corrected',
        items: [{
          field: 'stem_text',
          issue_type: 'text_incorrect',
          action: 'replace',
          outcome: 'applied',
          before: '旧文本',
          after: '新文本',
          evidence: DEFAULT_EVIDENCE,
        }],
      }
      renderDisplay(display, { onLocateSource })
      const user = userEvent.setup()
      const appliedSummary = panel().getByText('已修正（1 项）')
      appliedSummary.focus()
      expect(appliedSummary).toHaveFocus()
      await user.click(appliedSummary)
      expect(appliedSummary.closest('details')).toHaveAttribute('open')

      const locateButton = panel().getByRole('button', { name: '对照原图' })
      locateButton.focus()
      expect(locateButton).toHaveFocus()
      await user.keyboard('{Enter}')
      expect(onLocateSource).toHaveBeenCalledWith({ imageIds: ['part:p1'], field: 'stem_text' })

      const evidenceSummary = panel().getByText('查看原图依据')
      evidenceSummary.focus()
      expect(evidenceSummary).toHaveFocus()
      await user.click(evidenceSummary)
      expect(evidenceSummary.closest('details')).toHaveAttribute('open')
      expect(panel().getByText(DEFAULT_EVIDENCE.observation)).toBeVisible()
    })

    it('解析配图待核与解析待重生成独立显式呈现并支持原图定位', async () => {
      const onLocateSource = vi.fn(() => ({ ok: true, message: '已定位到原图' }))
      renderDisplay(
        { status: 'passed', items: [] },
        { solutionFiguresPending: true, onLocateSource },
      )
      expect(panel().getByText('AI 审核通过，解析配图待核实')).toBeVisible()
      expect(panel().getByText('配图待核实')).toBeVisible()
      await userEvent.setup().click(panel().getByRole('button', { name: '前往原图区核实' }))
      expect(onLocateSource).toHaveBeenCalledWith({ imageIds: [], field: 'figures' })

      renderDisplay(
        { status: 'passed', items: [] },
        {
          extra: {
            result: {
              solution_regeneration_required: {
                required: true,
                field: 'solution_text',
                reason: '原图无解析正文',
              },
            } as AiReviewDto['result'],
          },
        },
      )
      expect(screen.getByText('AI 审核通过，解析待重生成')).toBeVisible()
      const regenBanner = screen.getByLabelText('解析待重生成')
      expect(regenBanner).toBeVisible()
      expect(within(regenBanner).getByText('查看重生成依据').closest('details')).not.toHaveAttribute('open')
    })

    it('单题未触碰技术故障支持在审核卡片直接触发“重新 AI 审核本题”', async () => {
      const user = userEvent.setup()
      const onRetryAiReview = vi.fn()

      const { rerender } = render(
        <AiReviewStatus
          review={makeReview({ status: 'failed', failure_reason: 'timeout', items: [] })}
          candidate={{ can_retry_ai_review: true } as Parameters<typeof AiReviewStatus>[0]['candidate']}
          onRetryAiReview={onRetryAiReview}
        />,
      )
      const retryButton = panel().getByRole('button', { name: '重新 AI 审核本题' })
      expect(retryButton).toBeEnabled()
      await user.click(retryButton)
      expect(onRetryAiReview).toHaveBeenCalledTimes(1)

      rerender(
        <AiReviewStatus
          review={makeReview({ status: 'needs_review', items: [] })}
          candidate={{ can_retry_ai_review: true } as Parameters<typeof AiReviewStatus>[0]['candidate']}
          onRetryAiReview={onRetryAiReview}
          retryingAiReview
        />,
      )
      expect(panel().getByRole('button', { name: '重新 AI 审核中…' })).toBeDisabled()

      rerender(
        <AiReviewStatus
          review={makeReview({ status: 'failed', failure_reason: 'timeout', items: [] })}
          candidate={{ can_retry_ai_review: false } as Parameters<typeof AiReviewStatus>[0]['candidate']}
          onRetryAiReview={onRetryAiReview}
        />,
      )
      expect(panel().queryByRole('button', { name: /重新 AI 审核/ })).toBeNull()
    })

    it('增强二审平反放行与直接修正展示对应徽标和说明', () => {
      const { rerender } = renderDisplay(
        { status: 'passed', items: [{ action: 'none', outcome: 'verified' }] },
        {
          extra: {
            post_repair_verification: {
              triggered: true,
              verified: true,
              reasons: ['primary_review_uncertain'],
              issues: [],
              mode: 'adjudicate-v1',
              overturned_primary_needs_review: true,
              secondary_modified_fields: [],
            },
          },
        },
      )
      expect(panel().getByText('二审终审放行')).toBeVisible()
      expect(panel().getByText('初审存在疑点，独立二审对照原图确认内容无误并自动放行。')).toBeVisible()

      rerender(
        <AiReviewStatus
          review={makeReview(
            {
              status: 'corrected',
              items: [
                {
                  field: 'stem_text',
                  issue_type: 'text_incorrect',
                  action: 'replace',
                  outcome: 'applied',
                  before: '旧题干',
                  after: '新题干',
                  evidence: DEFAULT_EVIDENCE,
                },
                { action: 'none', outcome: 'verified' },
              ],
            },
            {
              post_repair_verification: {
                triggered: true,
                verified: true,
                reasons: ['primary_review_uncertain'],
                issues: [],
                mode: 'adjudicate-v1',
                overturned_primary_needs_review: true,
                secondary_modified_fields: ['stem_text'],
              },
            },
          )}
        />,
      )
      expect(panel().getByText('二审已直接修正')).toBeVisible()
      expect(panel().getByText('独立二审已对照原图完成终审并直接修正差异。')).toBeVisible()
    })
  })
})
