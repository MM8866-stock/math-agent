// 模块职责：前端自动化测试（frontend/tests/unit/transcription-review.test.tsx）。
// 图文一致性 v3 只展示图文核对：不展示数学结论与生成字段；原图 absent 留空不算缺失；
// 修正建议只读、来源冲突仅元数据提示；历史 compact v2 与 v1 兼容展示保持原样。
// PDF 规则字段组装入口要求真实 mineru＋规则策略＋自动审核＋独立审核模型，不依赖主视觉模型；
// 组卷网逐题入口仍要求 vision 主识别模型。

import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'

import { MineruRegionChoice, mineruRegionAvailable } from '@/features/imports/MineruRegionChoice'
import { AiReviewStatus } from '@/features/reviews/AiReviewStatus'
import { RULE_ASSEMBLY_STRATEGY } from '@/lib/view-models/imports'
import type { AiReviewDto, AiReviewResultDto, MineruRegionOptionDto, RecognitionOptionsDto } from '@/lib/api'

const IMAGE = 'part:stem'

/** 合法的 v3 图文一致性结果：只有 3 个内容检查，没有数学正确性与生成内容。 */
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

function review(result: AiReviewResultDto, status = 'passed'): AiReviewDto {
  return { status, result }
}

function panel() {
  return within(screen.getByRole('region', { name: 'AI审核' }))
}

describe('AiReviewStatus 图文一致性 v3', () => {
  it('正常通过时只说明图文核对，不展示数学结论与生成字段', async () => {
    const user = userEvent.setup()
    render(<AiReviewStatus review={review(transcriptionResult())} />)

    const region = panel()
    expect(region.getByText('AI审核通过')).toBeVisible()
    // v3 默认只显示摘要，核对范围与记录细节折进默认关闭的审核详情。
    expect(region.queryByText(/仅对照原图核对已保存内容/)).not.toBeVisible()
    await user.click(region.getByText('审核详情'))
    expect(region.getByText('未发现需要核对的图文差异。')).toBeVisible()
    expect(region.queryByText('未提供具体原图依据，请对照来源图片核对。')).not.toBeInTheDocument()
    await user.click(region.getByText('审核记录信息'))
    expect(region.getByText(/仅对照原图核对已保存内容，不含未保存修改；不验算、不生成答案或解析/)).toBeVisible()
    // v3 没有数学检查与生成内容，旧展示中的这些文案不能出现。
    expect(region.queryByText(/答案正确性/)).not.toBeInTheDocument()
    expect(region.queryByText(/解析一致性/)).not.toBeInTheDocument()
    expect(region.queryByText(/AI 生成内容/)).not.toBeInTheDocument()
    expect(region.queryByRole('region', { name: '字段检查异常' })).not.toBeInTheDocument()
    expect(region.queryByRole('region', { name: '内容检查异常' })).not.toBeInTheDocument()
  })

  it('原图无答案、解析时留空不当作缺失，仍可按图文一致通过', async () => {
    const user = userEvent.setup()
    render(<AiReviewStatus review={review(transcriptionResult({
      source_content: { answer: 'absent', solution: 'absent' },
      field_checks: {
        stem_text: 'ok', options_json: 'not_applicable', answer_text: 'missing',
        solution_text: 'missing', figures: 'not_applicable',
      },
    }))} />)

    const region = panel()
    expect(region.getByText('AI审核通过')).toBeVisible()
    await user.click(region.getByText('审核详情'))
    expect(region.getByText('原图没有答案、解析，对应内容留空正常。')).toBeVisible()
    expect(region.getByText('未发现需要核对的图文差异。')).toBeVisible()
    expect(region.queryByRole('region', { name: '字段检查异常' })).not.toBeInTheDocument()
    expect(region.queryByText(/答案字段：缺失/)).not.toBeInTheDocument()
    expect(region.queryByText(/解析字段：缺失/)).not.toBeInTheDocument()
  })

  it('原图有内容而字段漏录或内容有误时摘要列出字段差异并进入人工审核', async () => {
    const user = userEvent.setup()
    render(<AiReviewStatus review={review(transcriptionResult({
      source_content: { answer: 'present', solution: 'present' },
      field_checks: {
        stem_text: 'ok', options_json: 'not_applicable', answer_text: 'missing',
        solution_text: 'incorrect', figures: 'not_applicable',
      },
    }), 'needs_review')} />)

    const region = panel()
    // v3 摘要用更直白的标题，旧状态文案只在历史记录中使用。
    expect(region.getByText('发现识别差异，请核对')).toBeVisible()
    expect(region.getByRole('list', { name: '需要核对的问题' }).textContent).toContain('答案：缺失')
    expect(region.getByRole('list', { name: '需要核对的问题' }).textContent).toContain('解析：内容有误')
    await user.click(region.getByText('审核详情'))
    // 详情不再复述字段检查表，只提示未给具体依据、以原图为准。
    expect(region.queryByRole('region', { name: '字段检查异常' })).not.toBeInTheDocument()
    expect(region.queryByText(/答案字段：缺失/)).not.toBeInTheDocument()
    expect(region.getByText('未提供具体原图依据，请对照来源图片核对。')).toBeVisible()
    expect(region.getByText('请对照原图核对上述差异，确认后再编辑；系统未自动修改内容。')).toBeVisible()
    expect(region.queryByText(/原图没有答案/)).not.toBeInTheDocument()
  })

  it('原文修正建议只读展示，明确不会自动应用', async () => {
    const user = userEvent.setup()
    render(<AiReviewStatus review={review(transcriptionResult({
      corrections: [{
        field: 'answer_text', value: 'C', source: 'original',
        reason: '原图答案未录入，应归位',
        evidence: { image_ids: [IMAGE], observation: '图中印有【答案】C' },
      }],
    }), 'needs_review')} />)

    const region = panel()
    // 有具体问题时摘要只列该问题，同时提示修正建议尚未应用。
    expect(region.getByText('修正建议尚未应用，请核对后编辑。')).toBeVisible()
    await user.click(region.getByText('审核详情'))
    // 建议作为「尚未应用」的折叠正文展示，依据单独列在原图依据里。
    expect(region.getByText(/图中印有【答案】C/)).toBeVisible()
    await user.click(region.getByText(/查看建议文本（尚未应用）/))
    const corrections = within(region.getByRole('region', { name: '修正建议' }))
    expect(corrections.getByText('答案：原图答案未录入，应归位')).toBeVisible()
    expect(corrections.getByText('C')).toBeVisible()
    expect(region.queryByRole('button')).not.toBeInTheDocument()
  })

  it('来源状态冲突只作元数据提示，不暗示已修改或单独阻断', async () => {
    const user = userEvent.setup()
    render(<AiReviewStatus review={review(transcriptionResult({
      source_conflicts: [{
        field: 'bundle.answer_state', declared: 'source_absent', observed: 'present',
        evidence: { image_ids: [IMAGE], observation: '解析裁图内含答案 C' },
      }],
    }))} />)

    const region = panel()
    // v3 冲突提示仍在审核详情内默认折叠，避免把元数据提示铺成阻断项。
    expect(region.queryByText(/解析裁图内含答案 C/)).not.toBeVisible()
    await user.click(region.getByText('审核详情'))
    const conflicts = within(region.getByRole('region', { name: '来源记录提示' }))
    expect(conflicts.getByText('来源记录提示')).toBeVisible()
    expect(conflicts.getByText('仅提示来源记录与图片不同，不代表题目内容有错，也未自动修改。')).toBeVisible()
    expect(conflicts.getByText(/解析裁图内含答案 C/)).toBeVisible()
    expect(conflicts.getByText(/答案：记录为“标记原文无此内容”，原图为“原图有此内容”/)).toBeVisible()
    expect(region.queryByText(/不会单独阻断图文一致的题目/)).not.toBeInTheDocument()
    expect(region.queryByText(/来源状态冲突/)).not.toBeInTheDocument()
    expect(region.queryByRole('button')).not.toBeInTheDocument()
  })

  it('转写需修正或配图不符只进入图文一致性疑问，不出现数学检查文案', async () => {
    const user = userEvent.setup()
    render(<AiReviewStatus review={review(transcriptionResult({
      content_checks: {
        source_completeness: 'complete',
        transcription: 'needs_correction',
        figure_correspondence: 'mismatched',
        // 即使记录里混入数学检查，v3 展示也必须忽略。
        answer_correctness: 'not_checked',
        solution_consistency: 'not_checked',
      },
    }), 'needs_review')} />)

    const region = panel()
    // 摘要已给出可读结论，细节仍在审核详情内。
    expect(region.getByRole('list', { name: '需要核对的问题' }).textContent).toContain('配图：与题目不对应。')
    await user.click(region.getByText('审核详情'))
    // 内容检查表属于旧展示，v3 详情不再重复成第二遍通用疑问。
    expect(region.queryByRole('region', { name: '内容检查异常' })).not.toBeInTheDocument()
    expect(region.queryByText('图文一致性检查疑问')).not.toBeInTheDocument()
    expect(region.queryByText('原文转写需修正')).not.toBeInTheDocument()
    expect(region.queryByText('题图不对应')).not.toBeInTheDocument()
    expect(region.queryByText(/答案正确性未检查/)).not.toBeInTheDocument()
    expect(region.queryByText(/解析一致性未检查/)).not.toBeInTheDocument()
  })

  it('v3 记录被注入生成内容时也不展示生成摘要', () => {
    render(<AiReviewStatus review={review(transcriptionResult({
      generated_content: {
        answer_text: { text: 'AI 生成的答案正文 42', source: 'ai_generated', reason: '原图无答案' },
        solution_text: null,
      },
    }))} />)

    const region = panel()
    expect(region.queryByText(/AI 生成内容/)).not.toBeInTheDocument()
    expect(region.queryByText(/AI 生成的答案正文 42/)).not.toBeInTheDocument()
    expect(region.getByText('AI审核通过')).toBeVisible()
  })

  it('历史 compact v2 仍按历史审核展示，并保留数学检查与生成摘要', () => {
    render(<AiReviewStatus review={{
      status: 'needs_review',
      result: {
        content_checks: {
          source_completeness: 'complete',
          transcription: 'consistent',
          figure_correspondence: 'not_applicable',
          answer_correctness: 'not_checked',
          solution_consistency: 'consistent',
        },
        source_content: { answer: 'present', solution: 'present' },
        field_checks: {
          stem_text: 'ok', options_json: 'not_applicable', answer_text: 'ok',
          solution_text: 'ok', figures: 'not_applicable',
        },
        corrections: [],
        source_conflicts: [],
        issues: [],
        generated_content: {
          answer_text: { text: '旧版生成的答案', source: 'ai_generated', reason: '原图无答案' },
          solution_text: null,
        },
      },
    }} />)

    const region = panel()
    expect(region.getByText(/历史审核记录（compact v2）/)).toBeVisible()
    expect(region.getByText(/不代表新版图文一致性审核/)).toBeVisible()
    expect(within(region.getByRole('region', { name: '内容检查异常' })).getByText('答案正确性未检查')).toBeVisible()
    expect(region.getByText(/本次审核记录含 AI 生成内容：答案字段/)).toBeVisible()
    expect(region.queryByText('旧版生成的答案')).not.toBeInTheDocument()
  })

  it('没有 result 的 v1 记录继续走旧 checks/issues 折叠展示', async () => {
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
    expect(region.getByText(/历史或兼容审核摘要/)).toBeVisible()
    expect(within(region.getByRole('list', { name: 'AI审核疑问' })).getByText(/旧版疑问/)).toBeVisible()
    await user.click(region.getByText(/检查疑问与证据（1项）/))
    expect(region.getByText(/答案正确性：未通过/)).toBeVisible()
    expect(region.getByText(/与来源答案不一致/)).toBeVisible()
    expect(region.queryByText(/图文一致性审核记录/)).not.toBeInTheDocument()
  })
})

describe('MineruRegionChoice 流程可用性', () => {
  function pdfOption(overrides: Partial<MineruRegionOptionDto> = {}): MineruRegionOptionDto {
    return {
      pipeline_version: 'mineru-region-v1',
      recognition_mode: 'mineru',
      recognition_strategy: RULE_ASSEMBLY_STRATEGY,
      review_policy: 'ai-exception-review-v1',
      review_mode: 'automatic',
      review_model_name: 'review',
      enabled: true,
      configured: true,
      available: true,
      reason: null,
      ...overrides,
    }
  }

  function zjwOption(overrides: Partial<NonNullable<RecognitionOptionsDto['zjw_question']>> = {}) {
    return {
      pipeline_version: 'zjw-question-llm-v1' as const,
      recognition_mode: 'vision_llm' as const,
      recognition_strategy: 'primary-with-ai-review-v1' as const,
      review_policy: 'ai-exception-review-v1' as const,
      review_mode: 'automatic' as const,
      available: true,
      reason: null,
      model_name: 'vision',
      review_model_name: 'review',
      cookie_available: true,
      ...overrides,
    }
  }

  it('PDF 规则字段组装不依赖主视觉模型，有独立审核模型即可选', async () => {
    const user = userEvent.setup()
    const onChange = vi.fn()
    const option = pdfOption({ model_name: null })
    expect(mineruRegionAvailable(option)).toBe(true)

    render(<MineruRegionChoice option={option} source="local_upload" selected={false} onChange={onChange} />)
    const radio = screen.getByRole('radio', { name: /规则字段组装＋AI 图文审核/ })
    expect(radio).toBeEnabled()
    expect(screen.getByText('审核模型：review')).toBeVisible()
    await user.click(radio)
    expect(onChange).toHaveBeenCalledWith(true)
  })

  it('PDF 缺独立审核模型、非自动审核或仍是旧策略时不允许选择', () => {
    const { rerender } = render(<MineruRegionChoice
      option={pdfOption({ review_model_name: null })}
      source="local_upload" selected={false} onChange={vi.fn()}
    />)
    expect(screen.getByRole('radio', { name: /规则字段组装＋AI 图文审核/ })).toBeDisabled()
    expect(screen.getByText(/当前规则组装流程或独立审核模型尚未就绪/)).toBeVisible()

    rerender(<MineruRegionChoice
      option={pdfOption({ review_mode: 'manual' })}
      source="local_upload" selected={false} onChange={vi.fn()}
    />)
    expect(mineruRegionAvailable(pdfOption({ review_mode: 'manual' }))).toBe(false)
    expect(screen.getByRole('radio', { name: /规则字段组装＋AI 图文审核/ })).toBeDisabled()

    rerender(<MineruRegionChoice
      option={pdfOption({ recognition_strategy: 'primary-with-ai-review-v1' })}
      source="local_upload" selected={false} onChange={vi.fn()}
    />)
    expect(screen.getByRole('radio', { name: /规则字段组装＋AI 图文审核/ })).toBeDisabled()
    expect(screen.queryByText(/主识别＋AI 异常审核/)).not.toBeInTheDocument()
  })

  it('组卷网逐题流程仍要求 vision 主识别模型与审核模型', () => {
    const { rerender } = render(<MineruRegionChoice
      zjwOption={zjwOption()} source="zjw" selected={false} onChange={vi.fn()}
    />)
    expect(screen.getByRole('radio', { name: /逐题视觉识别＋AI 图文审核/ })).toBeEnabled()
    expect(screen.getByText('主识别模型：vision')).toBeVisible()

    // 没有主视觉模型时不能只靠审核模型开启组卷网流程。
    rerender(<MineruRegionChoice
      zjwOption={zjwOption({ model_name: null })} source="zjw" selected={false} onChange={vi.fn()}
    />)
    expect(screen.getByRole('radio', { name: /逐题视觉识别＋AI 图文审核/ })).toBeDisabled()
    expect(screen.getByText(/逐题视觉流程、主识别模型或独立审核模型尚未就绪/)).toBeVisible()

    rerender(<MineruRegionChoice
      zjwOption={zjwOption({ review_model_name: null })} source="zjw" selected={false} onChange={vi.fn()}
    />)
    expect(screen.getByRole('radio', { name: /逐题视觉识别＋AI 图文审核/ })).toBeDisabled()
  })
})
