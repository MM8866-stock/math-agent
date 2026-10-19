// 模块职责：前端自动化测试（frontend/tests/unit/ai-review-summary.test.tsx）。
// v3 图文审核默认只展示具体问题摘要：模型时间、英文 code、来源图 ID、证据与长声明
// 折进默认关闭的「审核详情」；投影 issue 去重、同字段 correction 不重复但保留未应用提示；
// 不同字段问题与结构/素材门禁仍默认可见；无具体 issue 时按 correction.reason 与字段状态兜底；
// 原图 absent 的留空不误警；模型文本按纯文本渲染；历史 v1/v2 保持旧展示。

import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'

import { AiReviewStatus } from '@/features/reviews/AiReviewStatus'
import type { AiReviewDto, AiReviewResultDto } from '@/lib/api'

const IMAGE = 'part:stem'

/** 合法的 v3 图文一致性结果：默认全部一致，按用例覆盖 issues/corrections 等字段。 */
function transcriptionResult(overrides: Record<string, unknown> = {}): AiReviewResultDto {
  return {
    schema_version: 'question-ai-review-transcription-v3',
    content_checks: {
      source_completeness: 'complete',
      transcription: 'consistent',
      figure_correspondence: 'not_applicable',
    },
    source_content: { answer: 'present', solution: 'present' },
    field_checks: {
      stem_text: 'ok',
      options_json: 'not_applicable',
      answer_text: 'ok',
      solution_text: 'ok',
      figures: 'not_applicable',
    },
    corrections: [],
    source_conflicts: [],
    issues: [],
    ...overrides,
  } as unknown as AiReviewResultDto
}

function review(result: AiReviewResultDto, status = 'needs_review', extra: Partial<AiReviewDto> = {}): AiReviewDto {
  return { status, result, ...extra }
}

function panel() {
  return within(screen.getByRole('region', { name: 'AI审核' }))
}

/** 默认摘要区（审核详情之外）可见的问题文本。 */
function summaryItems(region: ReturnType<typeof panel>): string[] {
  const list = region.queryByRole('list', { name: '需要核对的问题' })
  return list ? Array.from(list.querySelectorAll('li')).map((item) => item.textContent ?? '') : []
}

describe('AiReviewStatus v3 摘要重点', () => {
  it('截图结构下只保留具体识别问题，投影与 pending 重复项不铺到摘要', async () => {
    const user = userEvent.setup()
    render(<AiReviewStatus review={review(transcriptionResult({
      issues: [{
        code: 'y_subscript_misread', field: 'solution_text', certainty: 'confirmed',
        message: '解析中的 y 被识别为 y_i，请核对原图。',
        evidence: { image_ids: [IMAGE], observation: '原图解析中为 y' },
      }],
    }), 'needs_review', {
      // 后端投影的通用结论：有具体问题时不能再作为独立重点重复展示。
      issues: [
        { code: 'y_subscript_misread', message: '解析中的 y 被识别为 y_i，请核对原图。' },
        { code: 'ai_review_transcription', message: '原文转写检查未通过' },
        { code: 'ai_review_options_and_formulas', message: '选项与公式检查未通过' },
        { code: 'ai_review_solution_presence', message: '解析字段检查未通过' },
        { code: 'ai_review_correction_pending', message: '原文修正建议待处理' },
      ],
    })} />)

    const region = panel()
    expect(region.getByText('发现识别差异，请核对')).toBeVisible()
    const items = summaryItems(region)
    expect(items).toHaveLength(1)
    expect(items[0]).toContain('解析：')
    expect(items[0]).toContain('y 被识别为 y_i')
    expect(items[0]).not.toContain('ai_review')
    for (const generic of ['原文转写检查未通过', '选项与公式检查未通过', '解析字段检查未通过', '原文修正建议待处理']) {
      expect(items.join(' ')).not.toContain(generic)
    }
    // 详情默认关闭，通用投影只可能留在折叠区；默认可读摘要只有具体问题一条。
    const details = region.getByText('审核详情').closest('details')
    expect(details).not.toHaveAttribute('open')

    // 展开后投影信息仍可追溯，不是被丢弃。
    await user.click(region.getByText('审核详情'))
    const others = within(region.getByRole('list', { name: '其他审核疑问' })).getByText(/原文转写检查未通过/)
    expect(others).toBeVisible()
    expect(within(region.getByRole('region', { name: '已确认问题' })).getByText(/y 被识别为 y_i/)).toBeVisible()
  })

  it('模型名、审核时间、英文 code、来源图 ID 与证据默认折叠，展开后才可见', async () => {
    const user = userEvent.setup()
    render(<AiReviewStatus review={review(transcriptionResult({
      issues: [{
        code: 'y_subscript_misread', field: 'solution_text', certainty: 'confirmed',
        message: '解析中的 y 被识别为 y_i，请核对原图。',
        evidence: { image_ids: [IMAGE], observation: '原图解析中写的是 y' },
      }],
    }), 'needs_review', {
      model: { model_name: 'review-model' },
      reviewed_at: '2026-10-15T02:00:00Z',
    })} />)

    const region = panel()
    // 长声明、元数据与技术细节都在关闭的「审核详情」里。
    expect(region.queryByText(/仅核对题干、选项、配图、答案和解析与原图是否一致/)).not.toBeVisible()
    expect(region.queryByText(/模型：review-model/)).not.toBeVisible()
    expect(region.queryByText(/审核时间：2026-10-15T02:00:00Z/)).not.toBeVisible()
    expect(region.queryByText(/y_subscript_misread/)).not.toBeVisible()
    expect(region.queryByText(/来源图：part:stem/)).not.toBeVisible()
    expect(region.queryByText(/原图解析中写的是 y/)).not.toBeVisible()
    expect(summaryItems(region).join(' ')).not.toContain('y_subscript_misread')
    expect(summaryItems(region).join(' ')).not.toContain('part:stem')

    await user.click(region.getByText('审核详情'))
    expect(region.getByText(/仅核对题干、选项、配图、答案和解析与原图是否一致/)).toBeVisible()
    expect(region.getByText(/模型：review-model/)).toBeVisible()
    expect(region.getByText(/审核时间：2026-10-15T02:00:00Z/)).toBeVisible()
    expect(region.getByText(/y_subscript_misread/)).toBeVisible()
    expect(region.getByText(/原图解析中写的是 y/)).toBeVisible()
    expect(region.getByText(/来源图：part:stem/)).toBeVisible()
  })

  it('同一字段已有具体问题时 correction 不重复，但保留建议未应用提醒', async () => {
    const user = userEvent.setup()
    render(<AiReviewStatus review={review(transcriptionResult({
      issues: [{
        code: 'answer_missing', field: 'answer_text', certainty: 'confirmed',
        message: '答案字段未录入原图答案。',
        evidence: { image_ids: [IMAGE], observation: '图中印有【答案】C' },
      }],
      corrections: [{
        field: 'answer_text', value: 'C', source: 'original',
        reason: '原图答案未录入，应归位',
        evidence: { image_ids: [IMAGE], observation: '图中印有【答案】C' },
      }],
    }))} />)

    const region = panel()
    const items = summaryItems(region)
    expect(items).toHaveLength(1)
    expect(items[0]).toContain('答案：答案字段未录入原图答案。')
    expect(items[0]).not.toContain('原图答案未录入，应归位')
    expect(region.getByText('修正建议尚未应用，请核对后编辑。')).toBeVisible()

    await user.click(region.getByText('审核详情'))
    // 建议与证据仍可展开核对，只是不在摘要重复成第二条问题。
    expect(region.getByText('原文修正建议（建议，未自动应用）')).toBeVisible()
    expect(region.getByText(/原图答案未录入，应归位/)).toBeVisible()
    await user.click(region.getByText(/建议内容与原图证据（未自动应用）/))
    expect(region.getByText('C')).toBeVisible()
  })

  it('不同字段问题、配图问题与结构/素材门禁仍默认可见，不被具体问题隐藏', () => {
    render(<AiReviewStatus review={review(transcriptionResult({
      issues: [{
        code: 'stem_misread', field: 'stem_text', certainty: 'confirmed',
        message: '题干中的 θ 被识别为 0。',
        evidence: { image_ids: [IMAGE], observation: '原图题干为 θ' },
      }, {
        code: 'option_misread', field: 'options_json', certainty: 'uncertain',
        message: '选项 B 的下标疑似识别错误。',
        evidence: { image_ids: [IMAGE], observation: '原图选项 B 为 b_1' },
      }],
      corrections: [{
        field: 'answer_text', value: 'C', source: 'original',
        reason: '原图答案 C 未录入。',
        evidence: { image_ids: [IMAGE], observation: '图中印有【答案】C' },
      }],
      content_checks: {
        source_completeness: 'complete',
        transcription: 'consistent',
        figure_correspondence: 'mismatched',
      },
    }), 'needs_review', {
      issues: [{ code: 'ai_review_structural_gate', message: '题目仍有结构或素材问题：missing_stem' }],
    })} />)

    const items = summaryItems(panel()).join('\n')
    expect(items).toContain('题干：题干中的 θ 被识别为 0。')
    expect(items).toContain('选项：待确认 · 选项 B 的下标疑似识别错误。')
    expect(items).toContain('答案：原图答案 C 未录入。')
    expect(items).toContain('配图：与题目不对应。')
    expect(items).toContain('题目仍有结构或素材问题：missing_stem')
    expect(panel().getByText('发现识别差异，请核对')).toBeVisible()
  })

  it('没有具体 issue 时按 correction.reason 与字段状态兜底，并保留未应用提醒', () => {
    const first = render(<AiReviewStatus review={review(transcriptionResult({
      corrections: [{
        field: 'answer_text', value: 'C', source: 'original', reason: '原图答案 C 未录入。',
        evidence: { image_ids: [IMAGE], observation: '图中印有【答案】C' },
      }, {
        field: 'solution_text', value: 'x=1', source: 'original', reason: '',
        evidence: { image_ids: [IMAGE], observation: '图中解析为 x=1' },
      }],
    }))} />)
    const firstPanel = within(screen.getByRole('region', { name: 'AI审核' }))
    // 没有具体 issue 时用 correction.reason 兜底，reason 为空再给可读默认建议。
    expect(summaryItems(firstPanel)).toEqual([
      '答案：原图答案 C 未录入。',
      '解析：请对照原图核对修正建议。',
    ])
    expect(firstPanel.getByText('修正建议尚未应用，请核对后编辑。')).toBeVisible()
    first.unmount()

    render(<AiReviewStatus review={review(transcriptionResult({
      field_checks: {
        stem_text: 'ok', options_json: 'not_applicable', answer_text: 'ok',
        solution_text: 'incorrect', figures: 'not_applicable',
      },
    }))} />)
    const second = panel()
    expect(summaryItems(second)).toEqual(['解析：内容有误'])
    expect(second.queryByText('修正建议尚未应用，请核对后编辑。')).not.toBeInTheDocument()
  })

  it('原图无答案、解析时留空不误报，也不显示具体疑问兜底', () => {
    render(<AiReviewStatus review={review(transcriptionResult({
      source_content: { answer: 'absent', solution: 'absent' },
      field_checks: {
        stem_text: 'ok', options_json: 'not_applicable', answer_text: 'missing',
        solution_text: 'missing', figures: 'not_applicable',
      },
    }), 'passed')} />)

    const region = panel()
    expect(region.getByText('AI审核通过')).toBeVisible()
    expect(region.queryByRole('list', { name: '需要核对的问题' })).not.toBeInTheDocument()
    expect(region.queryByText('未提供具体疑问，请对照原图核对。')).not.toBeInTheDocument()
    expect(region.queryByRole('region', { name: '字段检查异常' })).not.toBeInTheDocument()
    expect(region.queryByText(/答案字段：缺失/)).not.toBeInTheDocument()
    // 不适用说明本身折在详情里，不默认占据摘要。
    expect(region.queryByText(/原图无答案、解析/)).not.toBeVisible()
  })

  it('问题与证据中的 HTML 只按纯文本渲染，脚本不执行', async () => {
    const user = userEvent.setup()
    const { container } = render(<AiReviewStatus review={review(transcriptionResult({
      issues: [{
        code: 'xss_probe', field: 'stem_text', certainty: 'confirmed',
        message: '<img src=x onerror="window.__pwned=1">可疑题干',
        evidence: { image_ids: [IMAGE], observation: '<script>window.__pwned=1</script>证据' },
      }],
    }))} />)

    expect(container.querySelector('script')).toBeNull()
    expect(container.querySelector('img')).toBeNull()
    expect((window as unknown as { __pwned?: number }).__pwned).toBeUndefined()
    expect(summaryItems(panel()).join(' ')).toContain('<img src=x onerror="window.__pwned=1">可疑题干')

    await user.click(panel().getByText('审核详情'))
    expect(panel().getByText(/<script>window.__pwned=1<\/script>证据/)).toBeVisible()
    expect(container.querySelector('script')).toBeNull()
  })

  it('历史 compact v2 与无 result 的 v1 记录保持旧展示，不套用默认折叠摘要', async () => {
    const user = userEvent.setup()
    const v2 = render(<AiReviewStatus review={{
      status: 'needs_review',
      result: {
        schema_version: 'question-ai-review-compact-v2',
        content_checks: {
          source_completeness: 'complete', transcription: 'consistent',
          figure_correspondence: 'not_applicable', answer_correctness: 'correct',
          solution_consistency: 'consistent',
        },
        source_content: { answer: 'present', solution: 'present' },
        field_checks: {
          stem_text: 'ok', options_json: 'not_applicable', answer_text: 'missing',
          solution_text: 'ok', figures: 'not_applicable',
        },
        corrections: [],
        source_conflicts: [],
        issues: [],
        generated_content: { answer_text: null, solution_text: null },
      },
      model: { model_name: 'review-model' },
      reviewed_at: '2026-10-15T02:00:00Z',
    }} />)

    const v2Panel = within(v2.container)
    expect(v2Panel.getByText('AI审核发现疑问，需人工二次审核')).toBeVisible()
    expect(v2Panel.getByText(/历史审核记录（compact v2）/)).toBeVisible()
    expect(v2Panel.queryByText('审核详情')).not.toBeInTheDocument()
    expect(v2Panel.getByText(/模型：review-model/)).toBeVisible()
    expect(v2Panel.getByText(/审核时间：2026-10-15T02:00:00Z/)).toBeVisible()
    // 旧展示的字段异常直接可见，不要求先展开详情。
    expect(within(v2Panel.getByRole('region', { name: '字段检查异常' })).getByText('答案字段：缺失')).toBeVisible()
    v2.unmount()

    render(<AiReviewStatus review={{
      status: 'needs_review',
      checks: {
        answer_correctness: { status: 'failed', evidence: '与来源答案不一致' },
        transcription: { status: 'passed' },
      },
      issues: [{ code: 'answer_mismatch', message: '旧版疑问' }],
    }} />)

    const v1Panel = panel()
    expect(v1Panel.getByText(/历史或兼容审核摘要/)).toBeVisible()
    expect(v1Panel.queryByText('审核详情')).not.toBeInTheDocument()
    expect(within(v1Panel.getByRole('list', { name: 'AI审核疑问' })).getByText(/旧版疑问/)).toBeVisible()
    await user.click(v1Panel.getByText(/检查疑问与证据（1项）/))
    expect(v1Panel.getByText(/答案正确性：未通过/)).toBeVisible()
    expect(v1Panel.getByText(/与来源答案不一致/)).toBeVisible()
  })
})
