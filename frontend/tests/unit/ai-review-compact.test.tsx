// 模块职责：前端自动化测试（frontend/tests/unit/ai-review-compact.test.tsx）。
// compact v2 分组结果与旧 v1 记录 fallback：内容正确性、字段齐全、原文修正建议、
// 来源冲突、已确认/待确认问题分别展示；建议只读、不渲染 HTML、正常项不铺证据。

import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'

import { AiReviewStatus } from '@/features/reviews/AiReviewStatus'
import type { AiReviewCompactResultDto, AiReviewDto, AiReviewResultDto } from '@/lib/api'

const IMAGE = 'part:stem'

// 只构造 compact v2 历史记录；v3 图文结果见 transcription-review.test.tsx。
function compactResult(overrides: Partial<AiReviewCompactResultDto> = {}): AiReviewCompactResultDto {
  return {
    content_checks: {
      source_completeness: 'complete',
      transcription: 'consistent',
      figure_correspondence: 'not_applicable',
      answer_correctness: 'correct',
      solution_consistency: 'consistent',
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
    generated_content: { answer_text: null, solution_text: null },
    ...overrides,
  }
}

function review(overrides: Partial<AiReviewDto> = {}): AiReviewDto {
  return { status: 'passed', result: compactResult(), ...overrides }
}

function panel() {
  return within(screen.getByRole('region', { name: 'AI审核' }))
}

describe('AiReviewStatus compact v2 正常路径', () => {
  it('正常结果只给摘要：不铺字段/内容异常，也不展开证据', () => {
    render(<AiReviewStatus review={review()} />)

    const region = panel()
    expect(region.getByText('AI审核通过')).toBeVisible()
    // compact v2 只作为历史审核记录展示，不得伪装成新版图文一致性审核。
    expect(region.getByText(/历史审核记录（compact v2）/)).toBeVisible()
    expect(region.getByText(/不代表新版图文一致性审核/)).toBeVisible()
    expect(region.queryByText(/图文一致性审核记录/)).not.toBeInTheDocument()
    expect(region.queryByRole('region', { name: '字段检查异常' })).not.toBeInTheDocument()
    expect(region.queryByRole('region', { name: '内容检查异常' })).not.toBeInTheDocument()
    expect(region.queryByRole('region', { name: '原文修正建议' })).not.toBeInTheDocument()
    expect(region.queryByRole('group', { name: '来源状态冲突' })).not.toBeInTheDocument()
    expect(region.queryByText(/检查疑问与证据/)).not.toBeInTheDocument()
    // 正常项不列出字段名，避免把「无异常」误读成逐项证据。
    expect(region.queryByText(/答案字段/)).not.toBeInTheDocument()
  })

  it('内容正确与字段缺失同时表达，不把 correct 显示成字段齐全', () => {
    render(<AiReviewStatus review={review({
      status: 'needs_review',
      result: compactResult({
        field_checks: {
          stem_text: 'ok', options_json: 'not_applicable', answer_text: 'missing',
          solution_text: 'ok', figures: 'not_applicable',
        },
        content_checks: {
          source_completeness: 'complete', transcription: 'consistent',
          figure_correspondence: 'not_applicable', answer_correctness: 'correct',
          solution_consistency: 'consistent',
        },
      }),
    })} />)

    const fields = within(panel().getByRole('region', { name: '字段检查异常' }))
    expect(fields.getByText('答案字段：缺失')).toBeVisible()
    // correct 不能被展示成答案不正确；缺失是字段层面的事实。
    expect(panel().queryByText(/答案不正确/)).not.toBeInTheDocument()
    // not_applicable 不当作异常铺开。
    expect(panel().queryByText(/选项：不适用/)).not.toBeInTheDocument()
    expect(panel().queryByText(/配图：不适用/)).not.toBeInTheDocument()
  })

  it('原文修正建议明确标注未自动应用，并展示建议值与原图证据', async () => {
    const user = userEvent.setup()
    render(<AiReviewStatus review={review({
      status: 'needs_review',
      result: compactResult({
        field_checks: {
          stem_text: 'ok', options_json: 'not_applicable', answer_text: 'missing',
          solution_text: 'ok', figures: 'not_applicable',
        },
        corrections: [{
          field: 'answer_text', value: 'C', source: 'original',
          reason: '答案已存在于解析裁图中，应归位',
          evidence: { image_ids: [IMAGE], observation: '图中印有【答案】C' },
        }],
      }),
    })} />)

    const corrections = within(panel().getByRole('region', { name: '原文修正建议' }))
    expect(corrections.getByText('原文修正建议（建议，未自动应用）')).toBeVisible()
    expect(corrections.getByText(/不会自动修改已保存内容/)).toBeVisible()
    expect(corrections.getByText(/答案字段：答案已存在于解析裁图中，应归位/)).toBeVisible()
    await user.click(corrections.getByText(/建议内容与原图证据（未自动应用）/))
    expect(corrections.getByText('C')).toBeVisible()
    expect(corrections.getByText(/图中印有【答案】C/)).toBeVisible()
    // 建议不是已修复，也没有自动应用按钮。
    expect(panel().queryByRole('button')).not.toBeInTheDocument()
  })

  it('来源状态冲突可见，且不暗示来源已被修改', () => {
    render(<AiReviewStatus review={review({
      status: 'needs_review',
      result: compactResult({
        source_conflicts: [{
          field: 'bundle.answer_state',
          declared: 'source_absent',
          observed: 'present',
          evidence: { image_ids: [IMAGE], observation: '解析裁图内含答案 C' },
        }],
      }),
    })} />)

    const conflicts = within(panel().getByRole('group', { name: '来源状态冲突' }))
    expect(conflicts.getByText('来源状态冲突（未自动修改）')).toBeVisible()
    expect(conflicts.getByText(/答案来源：声明为“标记原文无此内容”，原图观察为“原图有此内容”/)).toBeVisible()
    expect(conflicts.getByText(/解析裁图内含答案 C/)).toBeVisible()
  })

  it('已确认问题与待人工确认分组展示，且不重复顶层同码问题', () => {
    render(<AiReviewStatus review={review({
      status: 'needs_review',
      result: compactResult({
        issues: [
          {
            code: 'answer_mismatch', field: 'answer_text', certainty: 'confirmed',
            message: '答案与解析结论不一致', evidence: { image_ids: [IMAGE], observation: '图中答案为 C' },
          },
          {
            code: 'blurry_crop', field: 'stem_text', certainty: 'uncertain',
            message: '题干裁剪边界不清', evidence: { image_ids: [IMAGE], observation: '页边被截断' },
          },
        ],
      }),
      // 旧投影里也会带同样的问题；v2 已分组展示时不应在顶层重复。
      issues: [{ code: 'answer_mismatch', message: '答案与解析结论不一致' }],
    })} />)

    expect(within(panel().getByRole('region', { name: '已确认问题' })).getByText(/答案与解析结论不一致/)).toBeVisible()
    expect(within(panel().getByRole('region', { name: '待人工确认' })).getByText(/题干裁剪边界不清/)).toBeVisible()
    expect(panel().queryByRole('list', { name: '其他审核疑问' })).not.toBeInTheDocument()
  })

  it('未被 v2 同码覆盖的顶层门禁问题仍展示为其他疑问', () => {
    render(<AiReviewStatus review={review({
      status: 'needs_review',
      issues: [{ code: 'ai_review_structural_gate', message: '题目仍有结构或素材问题：missing_stem' }],
    })} />)

    const others = within(panel().getByRole('list', { name: '其他审核疑问' }))
    expect(others.getByText(/题目仍有结构或素材问题/)).toBeVisible()
    expect(others.getByText(/ai_review_structural_gate/)).toBeVisible()
  })

  it('AI 生成内容只给摘要，不复述生成正文', () => {
    render(<AiReviewStatus review={review({
      result: compactResult({
        generated_content: {
          answer_text: { text: 'AI 生成的答案正文 42', source: 'ai_generated', reason: '原图无答案' },
          solution_text: null,
        },
      }),
    })} />)

    const region = panel()
    expect(region.getByText(/本次审核记录含 AI 生成内容：答案字段/)).toBeVisible()
    expect(region.getByText(/以答案、解析旁的来源标记为准/)).toBeVisible()
    expect(region.queryByText(/AI 生成的答案正文 42/)).not.toBeInTheDocument()
  })
})

describe('AiReviewStatus compact v2 安全与兼容', () => {
  it('模型文本按纯文本渲染，HTML/脚本不能生效', () => {
    const { container } = render(<AiReviewStatus review={review({
      status: 'needs_review',
      result: compactResult({
        issues: [{
          code: 'xss_probe', field: 'stem_text', certainty: 'confirmed',
          message: '<img src=x onerror="window.__pwned=1">可疑题干',
          evidence: { image_ids: [IMAGE], observation: '<script>window.__pwned=1</script>证据' },
        }],
      }),
    })} />)

    expect(container.querySelector('script')).toBeNull()
    expect(container.querySelector('img')).toBeNull()
    expect((window as unknown as { __pwned?: number }).__pwned).toBeUndefined()
    expect(panel().getByText(/<img src=x onerror="window.__pwned=1">可疑题干/)).toBeVisible()
    expect(panel().getByText(/<script>window.__pwned=1<\/script>证据/)).toBeVisible()
  })

  it('没有 result 的旧 v1 记录继续走原 checks/issues 折叠展示', async () => {
    const user = userEvent.setup()
    render(<AiReviewStatus review={{
      status: 'needs_review',
      checks: {
        answer_correctness: { status: 'failed', evidence: '与来源答案不一致' },
        transcription: { status: 'passed' },
      },
      issues: [{ code: 'answer_mismatch', message: '旧版疑问' }],
    }} />)

    const region = panel()
    expect(region.getByRole('list', { name: 'AI审核疑问' })).toBeVisible()
    await user.click(region.getByText(/检查疑问与证据（1项）/))
    expect(region.getByText(/答案正确性：未通过/)).toBeVisible()
    expect(region.getByText(/与来源答案不一致/)).toBeVisible()
    expect(region.queryByText(/原文转写/)).not.toBeInTheDocument()
  })

  it('result 为 null 或外形不完整时回退旧展示，不崩溃也不误报通过', async () => {
    const user = userEvent.setup()
    const { container } = render(<AiReviewStatus review={{
      status: 'passed',
      result: null,
      checks: { solvable: { status: 'uncertain', evidence: '题干信息不足' } },
    }} />)
    // 旧展示把检查疑问放在折叠区，展开后才可见。
    await user.click(within(container).getByText(/检查疑问与证据（1项）/))
    expect(within(container).getByText(/题目可解性：不确定/)).toBeVisible()

    const malformed = render(<AiReviewStatus review={{
      status: 'needs_review',
      result: { content_checks: {}, source_content: {}, field_checks: {} } as unknown as AiReviewResultDto,
    }} />)
    expect(within(malformed.container).getByText('未提供具体疑问，请对照来源材料核对。')).toBeVisible()
  })

  it('未知字段状态不会被当作正常，结构校验拒绝后保守回退兼容展示', () => {
    render(<AiReviewStatus review={review({
      status: 'needs_review',
      result: compactResult({
        field_checks: {
          stem_text: 'ok', options_json: 'not_applicable', answer_text: 'weird_future_state' as never,
          solution_text: 'ok', figures: 'not_applicable',
        },
      }),
    })} />)

    const region = panel()
    // 未知枚举使整条结构化结果不再可信：不展示字段分组，更不能显示为正常或通过。
    expect(region.queryByRole('region', { name: '字段检查异常' })).not.toBeInTheDocument()
    expect(region.queryByText(/答案字段：正常/)).not.toBeInTheDocument()
    expect(region.queryByText('AI审核通过')).not.toBeInTheDocument()
    expect(region.getByText(/历史或兼容审核摘要/)).toBeVisible()
    expect(region.getByText('未提供具体疑问，请对照来源材料核对。')).toBeVisible()
  })
})
