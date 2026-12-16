// 模块职责：前端自动化测试（frontend/tests/unit/job-timeline.test.tsx）。

import { act, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { JobTimeline } from '@/features/imports/JobTimeline'
import { aiReviewProgress, formatDuration, importStatusView, questionProgressLabel, questionReviewLabel, questionReviewPending, stageDurationLabel, stageTimeLabel, toImportView } from '@/lib/view-models/imports'
import type { ImportJobDto } from '@/lib/api/types'


function job(overrides: Partial<ImportJobDto> = {}): ImportJobDto {
  return {
    id: 'job',
    batch_id: 'batch',
    paper_id: 'paper',
    paper_title: '测试试卷',
    source: 'local_upload',
    status: 'running',
    stage: 'extracting_questions',
    progress: 0.4,
    error_code: null,
    created_at: '2026-09-27T12:41:00Z',
    started_at: '2026-09-27T12:41:00Z',
    finished_at: null,
    retry_count: 0,
    cancel_requested: false,
    stage_states: {},
    pipeline_version: 'mineru-region-v1',
    ...overrides,
  }
}


describe('questionProgressLabel', () => {
  it('读取逐题识别的阶段计数', () => {
    expect(questionProgressLabel(job({
      stage_states: { extracting_questions: { status: 'running', finished_count: 12, question_count: 56 } },
    }))).toBe('12/56')
  })

  it('没有计数或计数非法时返回空串', () => {
    expect(questionProgressLabel(job())).toBe('')
    expect(questionProgressLabel(job({
      stage_states: { extracting_questions: { status: 'running', finished_count: 3 } },
    }))).toBe('')
    expect(questionProgressLabel(job({
      stage_states: { extracting_questions: { status: 'running', finished_count: -1, question_count: 0 } },
    }))).toBe('')
  })

  it('完成数不会超过总数', () => {
    expect(questionProgressLabel(job({
      stage_states: { extracting_questions: { status: 'running', finished_count: 60, question_count: 56 } },
    }))).toBe('56/56')
  })
})


describe('JobTimeline', () => {
  it('整卷 MinerU 版显示新流程阶段，并在逐题识别时给出计数', () => {
    render(<JobTimeline job={job({
      stage_states: { extracting_questions: { status: 'running', finished_count: 12, question_count: 56 } },
    })} />)
    // 旧实现按 region-v1 判断，会错误地显示「模型切题」并且看不到逐题识别。
    expect(screen.queryByText('模型切题')).toBeNull()
    expect(screen.getByText('MinerU 解析')).toBeInTheDocument()
    expect(screen.getByText('定位题目')).toBeInTheDocument()
    expect(screen.getByText('裁剪校对')).toBeInTheDocument()
    expect(screen.getByText('逐题识别')).toBeInTheDocument()
    // 没有 started_at 时不显示耗时，但要明说「耗时未记录」，并保留真实逐题计数。
    const extracting = screen.getByText('逐题识别').closest('li')
    expect(extracting?.textContent).toContain('处理中')
    expect(extracting?.textContent).toContain('耗时未记录')
    expect(extracting?.textContent).toContain('12/56')
  })

  it('逐题识别未开始时只显示阶段状态', () => {
    render(<JobTimeline job={job({
      stage: 'awaiting_region_review',
      stage_states: { awaiting_region_review: { status: 'awaiting_region_review' }, extracting_questions: { status: 'pending' } },
    })} />)
    // 已处理但没有时间点：明确写「耗时未记录」，不能编造耗时。
    expect(screen.getByText('裁剪校对').closest('li')?.textContent).toBe('裁剪校对待校对裁剪 · 耗时未记录')
    expect(screen.queryByText(/· 12\/56/)).toBeNull()
    // 待处理阶段没有记录，不虚构任何时间。
    expect(screen.getByText('逐题识别').closest('li')?.textContent).toBe('逐题识别等待处理')
  })

  it('旧版流程仍显示原来的阶段列表', () => {
    render(<JobTimeline job={job({ pipeline_version: 'legacy_markdown', stage_states: {} })} />)
    expect(screen.getByText('模型切题')).toBeInTheDocument()
    expect(screen.queryByText('逐题识别')).toBeNull()
    expect(screen.queryByText('裁剪校对')).toBeNull()
  })
})


describe('待第二次审核', () => {
  it('新版任务停在 question_review=pending 时判定为待审核', () => {
    const pending = job({
      status: 'succeeded',
      stage: 'routing',
      stage_states: { question_review: { status: 'pending', summary: '识别完成，待题目审核' } },
    })
    expect(questionReviewPending(pending)).toBe(true)
    expect(questionReviewLabel(pending)).toBe('识别完成，待题目审核')
    expect(importStatusView(pending)).toEqual({ label: '待第二次审核', tone: 'warning' })
  })

  it('裁剪校对门禁通过后不再显示未开始', () => {
    render(<JobTimeline job={job({
      status: 'succeeded',
      stage: 'routing',
      stage_states: {
        extracting_questions: { status: 'succeeded' },
        question_review: { status: 'pending' },
      },
    })} />)
    const gate = screen.getByText('裁剪校对').closest('li')
    expect(gate?.textContent).toContain('已完成')
  })

  it('还没确认裁剪时门禁显示待校对', () => {
    render(<JobTimeline job={job({
      status: 'awaiting_region_review',
      stage: 'awaiting_region_review',
      stage_states: { locating_questions: { status: 'succeeded' } },
    })} />)
    const gate = screen.getByText('裁剪校对').closest('li')
    expect(gate?.textContent).toContain('待校对裁剪')
  })

  it('审核已定稿或旧流程都不算待审核', () => {
    const finalized = job({ stage_states: { question_review: { status: 'finalized' } } })
    expect(questionReviewPending(finalized)).toBe(false)
    expect(questionReviewLabel(finalized)).toBeNull()
    const legacy = job({ pipeline_version: 'legacy_markdown', status: 'succeeded', stage_states: {} })
    expect(questionReviewPending(legacy)).toBe(false)
    expect(importStatusView(legacy)).toEqual({ label: '已完成', tone: 'success' })
  })

  it('后端没写 summary 时用固定文案', () => {
    expect(questionReviewLabel(job({ stage_states: { question_review: { status: 'pending' } } }))).toBe('识别完成，待题目审核')
  })

  it('时间线显示人工题目审核阶段', () => {
    render(<JobTimeline job={job({ stage_states: { question_review: { status: 'pending' } } })} />)
    expect(screen.getByText('题目审核（人工）')).toBeInTheDocument()
    expect(screen.getByText('等待处理')).toBeInTheDocument()
  })
})


describe('阶段耗时', () => {
  it('formatDuration 按秒/分/小时给出中文短文本', () => {
    expect(formatDuration(400)).toBe('不足1秒')
    expect(formatDuration(1600)).toBe('1.6秒')
    expect(formatDuration(45000)).toBe('45秒')
    expect(formatDuration(62000)).toBe('1分2秒')
    expect(formatDuration(120000)).toBe('2分')
    expect(formatDuration(3720000)).toBe('1小时2分')
  })

  it('stageDurationLabel 用开始与结束时间相减', () => {
    expect(stageDurationLabel(
      { status: 'succeeded', started_at: '2026-09-27T12:41:00Z', finished_at: '2026-09-27T12:41:28Z' },
      Date.parse('2026-09-27T12:50:00Z'),
    )).toBe('28秒')
  })

  it('运行中的阶段用当前时间估算', () => {
    expect(stageDurationLabel(
      { status: 'running', started_at: '2026-09-27T12:41:00Z' },
      Date.parse('2026-09-27T12:41:05Z'),
    )).toBe('5.0秒')
  })

  it('缺少开始时间或只有结束时间时不显示耗时', () => {
    expect(stageDurationLabel(undefined, Date.now())).toBe('')
    expect(stageDurationLabel({ status: 'succeeded', finished_at: '2026-09-27T12:41:00Z' }, Date.now())).toBe('')
    expect(stageDurationLabel({ status: 'pending', started_at: '2026-09-27T12:41:00Z' }, Date.parse('2026-09-27T12:41:05Z'))).toBe('')
  })
})


describe('JobTimeline 阶段耗时', () => {
  afterEach(() => {
    vi.useRealTimers()
  })

  it('已完成的阶段在状态旁显示耗时', () => {
    render(<JobTimeline job={job({
      stage: 'locating_questions',
      stage_states: {
        preparing_pdf: { status: 'succeeded', started_at: '2026-09-27T12:41:00Z', finished_at: '2026-09-27T12:41:02Z' },
      },
    })} />)
    expect(screen.getByText('标准 PDF').closest('li')?.textContent).toContain('已完成 · 2.0秒')
  })

  it('运行中的阶段计时随时间推进', () => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date('2026-09-27T12:41:30Z'))
    render(<JobTimeline job={job({
      stage: 'mineru',
      stage_states: { mineru: { status: 'running', started_at: '2026-09-27T12:41:00Z' } },
    })} />)
    expect(screen.getByText('处理中 · 30秒')).toBeInTheDocument()
    act(() => {
      vi.advanceTimersByTime(5000)
    })
    expect(screen.getByText('处理中 · 35秒')).toBeInTheDocument()
  })

  it('只有结束时间的阶段改为展示记录时间并注明耗时未记录', () => {
    render(<JobTimeline job={job({
      stage: 'deduplicating',
      stage_states: { deduplicating: { status: 'succeeded', finished_at: '2026-09-27T12:41:00Z' } },
    })} />)
    const li = screen.getByText('重复判断').closest('li')
    expect(li?.textContent).toBe(`重复判断已完成 · 记录于 ${new Date(Date.parse('2026-09-27T12:41:00Z')).toLocaleString('zh-CN', { hour12: false })}（耗时未记录）`)
    // 不能拿相邻阶段或整卷时间补一个假的耗时。
    expect(li?.textContent).not.toMatch(/秒|分/)
  })
})


describe('stageTimeLabel 阶段时间缺失与异常', () => {
  const fmt = (iso: string) => new Date(Date.parse(iso)).toLocaleString('zh-CN', { hour12: false })

  it('开始与结束都有时照常给出真实耗时', () => {
    expect(stageTimeLabel(
      { status: 'succeeded', started_at: '2026-09-27T12:41:00Z', finished_at: '2026-09-27T12:41:28Z' },
      Date.parse('2026-09-27T13:00:00Z'),
    )).toBe('28秒')
  })

  it('运行中按当前时间估算，并随时钟推进', () => {
    const state = { status: 'running', started_at: '2026-09-27T12:41:00Z' }
    expect(stageTimeLabel(state, Date.parse('2026-09-27T12:41:05Z'))).toBe('5.0秒')
    expect(stageTimeLabel(state, Date.parse('2026-09-27T12:41:35Z'))).toBe('35秒')
  })

  it('只有结束时间时展示记录时间，并注明耗时未记录', () => {
    const label = stageTimeLabel({ status: 'succeeded', finished_at: '2026-09-27T12:41:00Z' }, Date.now())
    expect(label).toBe(`记录于 ${fmt('2026-09-27T12:41:00Z')}（耗时未记录）`)
    // 不得用当前时间或相邻阶段差值伪造耗时。
    expect(label).not.toMatch(/秒|分|小时/)
  })

  it('只有开始时间时展示开始时间，并注明耗时未记录', () => {
    const label = stageTimeLabel({ status: 'succeeded', started_at: '2026-09-27T12:41:00Z' }, Date.parse('2026-09-27T13:00:00Z'))
    expect(label).toBe(`开始于 ${fmt('2026-09-27T12:41:00Z')}（耗时未记录）`)
    expect(label).not.toMatch(/秒|分|小时/)
  })

  it('没有任何时间点的已处理状态明确写耗时未记录', () => {
    expect(stageTimeLabel({ status: 'succeeded' }, Date.now())).toBe('耗时未记录')
    expect(stageTimeLabel({ status: 'failed' }, Date.now())).toBe('耗时未记录')
    expect(stageTimeLabel({ status: 'skipped' }, Date.now())).toBe('耗时未记录')
  })

  it('待处理与未开始不虚构任何时间', () => {
    expect(stageTimeLabel({ status: 'pending' }, Date.now())).toBe('')
    expect(stageTimeLabel({ status: 'queued' }, Date.now())).toBe('')
    expect(stageTimeLabel(undefined, Date.now())).toBe('')
    expect(stageTimeLabel({}, Date.now())).toBe('')
  })

  it('结束早于开始时标为异常，不给出负耗时', () => {
    const label = stageTimeLabel(
      { status: 'succeeded', started_at: '2026-09-27T12:41:28Z', finished_at: '2026-09-27T12:41:00Z' },
      Date.now(),
    )
    expect(label).toBe('耗时记录异常')
    expect(label).not.toMatch(/记录于|开始于/)
  })

  it('非法时间戳按缺失处理，不会当成 1970 年', () => {
    expect(stageTimeLabel({ status: 'succeeded', finished_at: 'not-a-date' }, Date.now())).toBe('耗时未记录')
    expect(stageTimeLabel({ status: 'succeeded', started_at: '' }, Date.now())).toBe('耗时未记录')
    expect(stageTimeLabel({ status: 'succeeded', started_at: 12345 }, Date.now())).toBe('耗时未记录')
  })

  it('运行中但缺少开始时间时不估算耗时', () => {
    expect(stageTimeLabel({ status: 'running' }, Date.parse('2026-09-27T13:00:00Z'))).toBe('耗时未记录')
  })
})


describe('aiReviewProgress AI 审核真实计数', () => {
  const aiJob = (aiReview: Record<string, unknown>) => job({
    stage: 'embedding',
    progress: 0.55,
    recognition_strategy: 'rule-assembly-ai-review-v1',
    review_policy: 'ai-exception-review-v1',
    review_mode: 'automatic',
    stage_states: { ai_review: aiReview },
  })

  it('读取已落库的逐题计数并给出百分比', () => {
    expect(aiReviewProgress(aiJob({ status: 'running', finished_count: 10, question_count: 47 })))
      .toEqual({ finished: 10, total: 47, percent: 21 })
    expect(aiReviewProgress(aiJob({ status: 'running', finished_count: 0, question_count: 47 })))
      .toEqual({ finished: 0, total: 47, percent: 0 })
    expect(aiReviewProgress(aiJob({ status: 'running', finished_count: 47, question_count: 47 })))
      .toEqual({ finished: 47, total: 47, percent: 100 })
  })

  it('百分比向下取整，不提前显示 100%', () => {
    expect(aiReviewProgress(aiJob({ status: 'running', finished_count: 46, question_count: 47 }))?.percent).toBe(97)
    expect(aiReviewProgress(aiJob({ status: 'running', finished_count: 1, question_count: 3 }))?.percent).toBe(33)
  })

  it('超量完成数 clamp 到总数', () => {
    expect(aiReviewProgress(aiJob({ status: 'running', finished_count: 60, question_count: 47 })))
      .toEqual({ finished: 47, total: 47, percent: 100 })
  })

  it('计数缺失或非法时返回 null，不写伪 0/100', () => {
    expect(aiReviewProgress(aiJob({ status: 'running' }))).toBeNull()
    expect(aiReviewProgress(aiJob({ status: 'running', finished_count: 10 }))).toBeNull()
    expect(aiReviewProgress(aiJob({ status: 'running', question_count: 47 }))).toBeNull()
    expect(aiReviewProgress(aiJob({ status: 'running', finished_count: -1, question_count: 47 }))).toBeNull()
    expect(aiReviewProgress(aiJob({ status: 'running', finished_count: 10, question_count: 0 }))).toBeNull()
    expect(aiReviewProgress(aiJob({ status: 'running', finished_count: 1.5, question_count: 47 }))).toBeNull()
    expect(aiReviewProgress(aiJob({ status: 'running', finished_count: '10', question_count: '47' }))).toBeNull()
    expect(aiReviewProgress(aiJob({ status: 'running', finished_count: Number.NaN, question_count: 47 }))).toBeNull()
    expect(aiReviewProgress(job({ stage_states: {} }))).toBeNull()
  })
})


describe('列表视图 AI 审核阶段替换整卷进度', () => {
  const aiJob = (overrides: Partial<ImportJobDto> = {}) => job({
    stage: 'embedding',
    progress: 0.55,
    recognition_strategy: 'rule-assembly-ai-review-v1',
    review_policy: 'ai-exception-review-v1',
    review_mode: 'automatic',
    ...overrides,
  })

  it('running 时把 embedding 整体进度换成 AI 审核真实计数', () => {
    const view = toImportView(aiJob({ stage_states: { ai_review: { status: 'running', finished_count: 10, question_count: 47 } } }))
    expect(view.stageLabel).toBe('AI 图文一致性审核')
    expect(view.progressLabel).toBe('21%')
    expect(view.stageDetail).toBe('已审核 10/47')
  })

  it('计数缺失时给不定进度提示，不写伪 0/100', () => {
    const view = toImportView(aiJob({ stage_states: { ai_review: { status: 'running' } } }))
    expect(view.stageLabel).toBe('AI 图文一致性审核')
    expect(view.progressLabel).toBe('审核中')
    expect(view.stageDetail).toBe('正在获取审核进度')
    expect(view.progressLabel).not.toBe('55%')
  })

  it('审核结束后不再显示 AI 审核计数，回到常规阶段', () => {
    const view = toImportView(aiJob({
      stage: 'deduplicating',
      progress: 0.8,
      stage_states: { ai_review: { status: 'succeeded', finished_count: 47, question_count: 47 } },
    }))
    expect(view.stageLabel).toBe('重复判断')
    expect(view.progressLabel).toBe('80%')
    expect(view.stageDetail).toBe('')
  })

  it('不是 AI 异常审核策略时不读 ai_review', () => {
    const view = toImportView(job({
      stage: 'embedding',
      progress: 0.55,
      stage_states: { ai_review: { status: 'running', finished_count: 10, question_count: 47 } },
    }))
    expect(view.stageLabel).toBe('向量化')
    expect(view.progressLabel).toBe('55%')
    expect(view.stageDetail).toBe('')
  })
})


describe('JobTimeline AI 审核进度', () => {
  const aiJob = (stageStates: Record<string, Record<string, unknown>>) => job({
    stage: 'embedding',
    progress: 0.55,
    pipeline_version: 'mineru-region-v1',
    recognition_strategy: 'rule-assembly-ai-review-v1',
    review_policy: 'ai-exception-review-v1',
    review_mode: 'automatic',
    stage_states: stageStates,
  })

  it('运行中展示真实计数与进度条', () => {
    render(<JobTimeline job={aiJob({ ai_review: { status: 'running', finished_count: 10, question_count: 47 } })} />)
    const item = screen.getByText('AI 图文一致性审核').closest('li')
    expect(item?.textContent).toContain('已审核 10/47（21%）')
    const bar = screen.getByRole('progressbar', { name: 'AI 图文一致性审核进度' })
    expect(bar).toHaveAttribute('value', '21')
    expect(bar).toHaveAttribute('max', '100')
  })

  it('零计数也展示 0% 与空进度条，而不是当作缺失', () => {
    render(<JobTimeline job={aiJob({ ai_review: { status: 'running', finished_count: 0, question_count: 47 } })} />)
    expect(screen.getByText('AI 图文一致性审核').closest('li')?.textContent).toContain('已审核 0/47（0%）')
    expect(screen.getByRole('progressbar', { name: 'AI 图文一致性审核进度' })).toHaveAttribute('value', '0')
  })

  it('计数缺失时不写伪 0/100，用不定进度提示', () => {
    render(<JobTimeline job={aiJob({ ai_review: { status: 'running' } })} />)
    expect(screen.getByText('AI 图文一致性审核').closest('li')?.textContent).toContain('正在获取审核进度')
    const bar = screen.getByRole('progressbar', { name: 'AI 图文一致性审核进度' })
    // 没有 value 属性 = 浏览器渲染不定进度，不冒充 0%。
    expect(bar).not.toHaveAttribute('value')
    expect(screen.queryByText(/0\/47/)).toBeNull()
  })

  it('超量计数不产生超过 100% 的进度', () => {
    render(<JobTimeline job={aiJob({ ai_review: { status: 'running', finished_count: 60, question_count: 47 } })} />)
    expect(screen.getByText('AI 图文一致性审核').closest('li')?.textContent).toContain('已审核 47/47（100%）')
    expect(screen.getByRole('progressbar', { name: 'AI 图文一致性审核进度' })).toHaveAttribute('value', '100')
  })

  it('审核结束后不再保留运行进度条', () => {
    render(<JobTimeline job={aiJob({
      ai_review: { status: 'succeeded', finished_count: 47, question_count: 47, started_at: '2026-09-27T12:41:00Z', finished_at: '2026-09-27T12:42:00Z' },
      deduplicating: { status: 'running', started_at: '2026-09-27T12:42:00Z' },
    })} />)
    expect(screen.queryByRole('progressbar', { name: 'AI 图文一致性审核进度' })).toBeNull()
    expect(screen.getByText('AI 图文一致性审核').closest('li')?.textContent).toContain('已完成 · 1分')
  })
})


describe('JobTimeline 重复判断计数', () => {
  const dedupJob = (
    phase: 'finalized' | 'question_review',
    duplicateCount?: number,
  ) => job({
    status: 'succeeded',
    stage: 'routing',
    workflow: { phase, manual_content_required: false },
    stage_states: {
      deduplicating: { status: 'succeeded' },
      routing: duplicateCount === undefined ? { status: 'succeeded' } : { status: 'succeeded', duplicate_count: duplicateCount },
      question_review: { status: phase === 'finalized' ? 'succeeded' : 'pending' },
    },
  })

  it('已成功定稿时在重复判断同一项内显示重复 2 道与重复 0 道', () => {
    const { rerender } = render(<JobTimeline job={dedupJob('finalized', 2)} />)
    expect(screen.getByText('重复判断').closest('li')?.textContent).toContain('重复 2 道')

    rerender(<JobTimeline job={dedupJob('finalized', 0)} />)
    expect(screen.getByText('重复判断').closest('li')?.textContent).toContain('重复 0 道')
  })

  it('未定稿的临时 0 或缺失计数时不显示重复道数', () => {
    const { rerender } = render(<JobTimeline job={dedupJob('question_review', 0)} />)
    expect(screen.getByText('重复判断').closest('li')?.textContent).not.toMatch(/重复\s*\d+\s*道/)

    rerender(<JobTimeline job={dedupJob('finalized', undefined)} />)
    expect(screen.getByText('重复判断').closest('li')?.textContent).not.toMatch(/重复\s*\d+\s*道/)
  })
})
