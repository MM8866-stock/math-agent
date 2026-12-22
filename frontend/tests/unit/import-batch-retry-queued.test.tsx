// 模块职责：验证组卷网批次「排队重试中」在视图模型、步骤条、阶段时间线、展开详情与汇总卡片中的统一展示。

import { render, screen, within } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import { ImportList } from '@/features/imports/ImportList'
import { ImportPipelineStepper } from '@/features/imports/ImportPipelineStepper'
import { ImportSummary } from '@/features/imports/ImportSummary'
import { JobTimeline } from '@/features/imports/JobTimeline'
import type { ImportJobDto } from '@/lib/api/types'
import { retainedRetryProgressLabel, toImportView } from '@/lib/view-models/imports'

function makeZjwJob(overrides: Partial<ImportJobDto> = {}): ImportJobDto {
  return {
    id: 'job-zjw-1',
    batch_id: 'batch-1',
    paper_id: 'paper-1',
    paper_title: '2026年浦东高三模拟卷',
    source: 'zjw',
    status: 'failed',
    stage: 'extracting_questions',
    progress: 0.4,
    error_code: 'ZJW_QUESTION_FAILED',
    created_at: '2026-12-15T10:00:00Z',
    started_at: '2026-12-15T10:00:05Z',
    finished_at: '2026-12-15T10:02:05Z',
    retry_count: 1,
    cancel_requested: false,
    pipeline_version: 'zjw-question-llm-v1',
    recognition_mode: 'vision_llm',
    recognition_strategy: 'primary-with-ai-review-v1',
    review_policy: 'ai-exception-review-v1',
    review_mode: 'automatic',
    retry_action: 'none',
    retry_target: null,
    batch_retry_queued: true,
    stage_states: {
      extracting_questions: {
        status: 'failed',
        finished_count: 13,
        question_count: 15,
        started_at: '2026-12-15T10:00:05Z',
        finished_at: '2026-12-15T10:02:05Z',
        error: { code: 'ZJW_QUESTION_FAILED', message: '第 14 题上游网关超时' },
      },
    },
    ...overrides,
  }
}

describe('retainedRetryProgressLabel 与 toImportView', () => {
  it('提取逐题识别保留进度并同步到列表视图 stageDetail', () => {
    const queued = makeZjwJob()
    expect(retainedRetryProgressLabel(queued)).toBe('已保留 13/15 题进度')
    expect(retainedRetryProgressLabel(queued, 'extracting_questions')).toBe('已保留 13/15 题进度')

    const view = toImportView(queued)
    expect(view.status).toEqual({ label: '排队重试中', tone: 'info' })
    expect(view.stageLabel).toBe('等待批次调度')
    expect(view.progressLabel).toBe('排队中')
    expect(view.stageDetail).toBe('已保留 13/15 题进度')
  })

  it('AI 审核失败且 job.stage 停在 embedding 时提取审核保留进度而不误取前序阶段', () => {
    const aiQueued = makeZjwJob({
      stage: 'embedding',
      stage_states: {
        extracting_questions: { status: 'succeeded', finished_count: 15, question_count: 15 },
        ai_review: { status: 'failed', finished_count: 8, question_count: 15 },
      },
    })
    expect(retainedRetryProgressLabel(aiQueued)).toBe('已保留 8/15 题审核进度')
    expect(retainedRetryProgressLabel(aiQueued, 'ai_review')).toBe('已保留 8/15 题审核进度')
    expect(toImportView(aiQueued).stageDetail).toBe('已保留 8/15 题审核进度')
  })

  it('无有效保留计数时返回 null，列表视图 stageDetail 保持空串，超量计数自动截断', () => {
    const empty = makeZjwJob({
      stage_states: { extracting_questions: { status: 'failed', finished_count: 0, question_count: 15 } },
    })
    expect(retainedRetryProgressLabel(empty)).toBeNull()
    expect(toImportView(empty).stageDetail).toBe('')

    const clamped = makeZjwJob({
      stage_states: { extracting_questions: { status: 'failed', finished_count: 18, question_count: 15 } },
    })
    expect(retainedRetryProgressLabel(clamped)).toBe('已保留 15/15 题进度')
  })
})

describe('ImportPipelineStepper 排队重试中', () => {
  it('batch_retry_queued 为 true 时显示「排队重试中」且不出现「处理失败」', () => {
    render(<ImportPipelineStepper job={makeZjwJob()} />)

    const extractStep = screen.getByText('1. 逐题采集识别').closest('li')
    expect(extractStep?.textContent).toContain('排队重试中')
    expect(extractStep?.className).toContain('bg-blue-50/70')
    expect(screen.queryByText('处理失败')).toBeNull()
    expect(screen.getByText('2. AI 图文核对').closest('li')?.textContent).toContain('未开始')
  })

  it('前置阶段已通过、后续阶段失败待续跑时保留前置「已通过」', () => {
    render(
      <ImportPipelineStepper
        job={makeZjwJob({
          stage: 'ai_review',
          stage_states: {
            extracting_questions: { status: 'succeeded', finished_count: 15, question_count: 15 },
            ai_review: { status: 'failed', finished_count: 8, question_count: 15 },
          },
        })}
      />,
    )

    expect(screen.getByText('1. 逐题采集识别').closest('li')?.textContent).toContain('已通过')
    expect(screen.getByText('2. AI 图文核对').closest('li')?.textContent).toContain('排队重试中')
    expect(screen.getByText('3. 查重与分流').closest('li')?.textContent).toContain('未开始')
    expect(screen.queryByText('处理失败')).toBeNull()
  })

  it('human-review 节点在 batch_retry_queued 为 true 且 question_review 失败时显示「排队重试中」', () => {
    render(
      <ImportPipelineStepper
        job={makeZjwJob({
          stage: 'question_review',
          stage_states: {
            extracting_questions: { status: 'succeeded' },
            ai_review: { status: 'succeeded' },
            routing: { status: 'succeeded' },
            question_review: { status: 'failed' },
          },
        })}
      />,
    )

    expect(screen.getByText('4. 人工审核入库').closest('li')?.textContent).toContain('排队重试中')
    expect(screen.queryByText('处理失败')).toBeNull()
  })

  it('真实失败任务（batch_retry_queued 为 false）仍显示「处理失败」', () => {
    render(<ImportPipelineStepper job={makeZjwJob({ batch_retry_queued: false })} />)

    expect(screen.getByText('1. 逐题采集识别').closest('li')?.textContent).toContain('处理失败')
    expect(screen.queryByText('排队重试中')).toBeNull()
  })
})

describe('JobTimeline 排队重试中', () => {
  it('batch_retry_queued 为 true 时展示蓝态「排队重试中 · 已保留 13/15 题进度」，不展示旧耗时和「失败」', () => {
    render(<JobTimeline job={makeZjwJob()} />)

    const timeline = screen.getByRole('list', { name: '处理阶段' })
    const extracting = within(timeline).getByText('逐题获取与主视觉识别').closest('li')
    expect(extracting?.textContent).toContain('排队重试中 · 已保留 13/15 题进度')
    expect(extracting?.textContent).not.toContain('2分')
    expect(extracting?.querySelector('.bg-blue-500')).not.toBeNull()
    expect(extracting?.querySelector('.bg-rose-500')).toBeNull()
    expect(timeline.textContent).not.toContain('失败')
  })

  it('AI 审核失败待续跑时展示「排队重试中 · 已保留 8/15 题审核进度」且保留已完成前序阶段', () => {
    render(
      <JobTimeline
        job={makeZjwJob({
          stage: 'ai_review',
          stage_states: {
            extracting_questions: {
              status: 'succeeded',
              finished_count: 15,
              question_count: 15,
              started_at: '2026-12-15T10:00:00Z',
              finished_at: '2026-12-15T10:01:00Z',
            },
            ai_review: {
              status: 'failed',
              finished_count: 8,
              question_count: 15,
              started_at: '2026-12-15T10:01:00Z',
              finished_at: '2026-12-15T10:02:00Z',
            },
          },
        })}
      />,
    )

    expect(screen.getByText('逐题获取与主视觉识别').closest('li')?.textContent).toContain('已完成 · 1分')
    const aiReview = screen.getByText('独立 AI 审核').closest('li')
    expect(aiReview?.textContent).toContain('排队重试中 · 已保留 8/15 题审核进度')
    expect(aiReview?.textContent).not.toContain('1分')
    expect(screen.getByRole('list', { name: '处理阶段' }).textContent).not.toContain('失败')
  })

  it('真实失败任务（batch_retry_queued 为 false）保持「处理失败」与耗时文案不变', () => {
    render(<JobTimeline job={makeZjwJob({ batch_retry_queued: false })} />)

    const extracting = screen.getByText('逐题获取与主视觉识别').closest('li')
    expect(extracting?.textContent).toContain('处理失败 · 2分')
    expect(extracting?.querySelector('.bg-rose-500')).not.toBeNull()
    expect(extracting?.textContent).not.toContain('排队重试中')
  })
})

describe('ImportList 展开详情排队重试提示', () => {
  function renderExpandedList(job: ImportJobDto) {
    return render(
      <ImportList
        jobs={[job]}
        expandedId={job.id}
        selectedIds={new Set()}
        detail={job}
        detailLoading={false}
        detailError={null}
        admin
        busyAction={null}
        onToggleExpanded={() => {}}
        onToggleSelected={() => {}}
        onToggleAll={() => {}}
        onAction={() => {}}
      />,
    )
  }

  it('batch_retry_queued 为 true 且 error_code 为 null 时仍渲染蓝色提示与保留进度，不渲染红色失败框', () => {
    const queued = makeZjwJob({ error_code: null })
    renderExpandedList(queued)

    const detail = screen.getByRole('region', { name: '任务详情' })
    const banner = within(detail).getByText(
      '已重新加入批次重试队列，正等待批次依次启动，将在启动后从原失败阶段继续处理。（已保留 13/15 题进度，轮到名额后仅补做剩余题目）',
    )
    expect(banner.className).toContain('bg-blue-50')
    expect(detail.querySelector('.bg-red-50')).toBeNull()
    expect(within(detail).queryByText('处理失败')).toBeNull()
    expect(screen.getByText('等待批次调度 · 已保留 13/15 题进度')).toBeVisible()
  })

  it('真实失败任务（batch_retry_queued 为 false）仍渲染红色失败说明框与失败状态', () => {
    const failed = makeZjwJob({ batch_retry_queued: false, retry_action: 'job' })
    renderExpandedList(failed)

    const detail = screen.getByRole('region', { name: '任务详情' })
    const errorBox = within(detail).getByText('第 14 题上游网关超时')
    expect(errorBox.className).toContain('bg-red-50')
    expect(within(detail).queryByText(/已重新加入批次重试队列/)).toBeNull()
    expect(within(detail).getAllByText(/处理失败/).length).toBeGreaterThan(0)
  })

  it('独立二审报错阻断在 embedding 阶段时，展示独立二审阶段标签、保留进度、红色报错原因与单一重试按钮，且查重与向量化保持未开始', () => {
    const secondaryFailed = makeZjwJob({
      batch_retry_queued: false,
      stage: 'embedding',
      error_code: 'AI_REVIEW_FAILED',
      ai_review_retryable_count: 1,
      retry_action: 'batch_item',
      retry_target: {
        batch_id: 'batch-1',
        item_id: 'item-1',
        failure_at: '2026-12-15T10:02:05Z',
        requires_confirmation: false,
        resumes_batch: true,
      },
      stage_states: {
        extracting_questions: {
          status: 'succeeded',
          finished_count: 15,
          question_count: 15,
          started_at: '2026-12-15T10:00:05Z',
          finished_at: '2026-12-15T10:01:05Z',
        },
        ai_review: {
          status: 'failed',
          finished_count: 8,
          question_count: 15,
          started_at: '2026-12-15T10:01:05Z',
          finished_at: '2026-12-15T10:02:05Z',
          error: {
            code: 'AI_REVIEW_FAILED',
            reason_code: 'ai_review_call_failed',
            phase: 'secondary_review',
            message: '独立二审报错（第 9 题）：独立审核上游返回 HTTP 503（不会自动切换其他模型）。流程已暂停并保留已完成审核进度，请排查或待服务恢复后重试失败阶段。',
            retryable: true,
          },
        },
      },
    })
    const view = toImportView(secondaryFailed)
    expect(view.stageLabel).toBe('独立二审')
    expect(view.stageDetail).toBe('已保留 8/15 题审核进度')

    renderExpandedList(secondaryFailed)
    const detail = screen.getByRole('region', { name: '任务详情' })
    expect(within(detail).getByText('2. AI 图文核对').closest('li')?.textContent).toContain('处理失败')
    expect(within(detail).getByText('3. 查重与分流').closest('li')?.textContent).toContain('未开始')
    expect(within(detail).getByText('独立 AI 审核').closest('li')?.textContent).toContain('处理失败')
    expect(within(detail).getByText('独立 AI 审核').closest('li')?.textContent).toContain('已保留 8/15 题审核进度')
    expect(within(detail).getByText('向量化').closest('li')?.textContent).toContain('未开始')
    expect(within(detail).getByText(/独立二审报错（第 9 题）：独立审核上游返回 HTTP 503/)).toBeVisible()
    expect(within(detail).getByRole('button', { name: '重试失败阶段' })).toBeEnabled()
    expect(within(detail).queryByRole('button', { name: '重新审核失败题' })).toBeNull()
  })
})

describe('ImportSummary 兼容兜底口径', () => {
  it('无后端 summary 时将 batch_retry_queued 任务计入当前页处理中而非当前页失败', () => {
    const queuedRetry = makeZjwJob({ id: 'job-queued-retry', batch_retry_queued: true })
    const { rerender } = render(<ImportSummary jobs={[queuedRetry]} summary={null} />)

    const summary = screen.getByRole('region', { name: '导入汇总' })
    const activeCard = within(summary).getByText('当前页处理中').closest('div')
    const failedCard = within(summary).getByText('当前页失败').closest('div')
    expect(activeCard?.textContent).toContain('1')
    expect(failedCard?.textContent).toContain('0')

    const realFailed = makeZjwJob({ id: 'job-real-failed', batch_retry_queued: false })
    const running = makeZjwJob({ id: 'job-running', status: 'running', batch_retry_queued: false })
    rerender(<ImportSummary jobs={[queuedRetry, realFailed, running]} summary={null} />)

    expect(within(summary).getByText('当前页处理中').closest('div')?.textContent).toContain('2')
    expect(within(summary).getByText('当前页失败').closest('div')?.textContent).toContain('1')
  })
})
