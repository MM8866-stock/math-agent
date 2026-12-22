// 模块职责：导入任务详情顶部的业务级阶段总览（Stepper），帮助用户一眼看清当前卡点与下一步。

'use client'

import { AlertCircle, CheckCircle2, Circle, Clock, Loader2 } from 'lucide-react'

import type { ImportJobDto } from '@/lib/api'
import { isAiExceptionReview, isBatchRetryQueued, questionReviewPending } from '@/lib/view-models/imports'

type StepState = 'done' | 'running' | 'queued' | 'action' | 'failed' | 'pending'

interface PipelineStep {
  id: string
  label: string
  state: StepState
}

function stageStatus(job: ImportJobDto, key: string): string | null {
  const value = job.stage_states[key]?.status
  return typeof value === 'string' ? value : null
}

function summarizeGroup(
  job: ImportJobDto,
  keys: ReadonlyArray<string>,
  options: { actionWhen?: boolean; doneWhen?: boolean } = {},
): StepState {
  if (options.actionWhen) return 'action'
  if (options.doneWhen) return 'done'
  const retryQueued = isBatchRetryQueued(job)
  const statuses = keys.map((key) => stageStatus(job, key))
  if (statuses.some((status) => status === 'failed')) return retryQueued ? 'queued' : 'failed'
  if (statuses.some((status) => status === 'running')) return retryQueued ? 'queued' : 'running'
  if (statuses.some((status) => status === 'superseded')) return 'action'
  if (statuses.some((status) => status === 'succeeded')) {
    const allFinished = statuses.every((status) => status === 'succeeded' || status === 'skipped' || status === null)
    const laterRunning = job.stage && !keys.includes(job.stage)
    if (allFinished && (job.status === 'succeeded' || laterRunning || statuses.every((status) => status === 'succeeded' || status === 'skipped'))) {
      return 'done'
    }
    return retryQueued && job.stage && keys.includes(job.stage) ? 'queued' : 'running'
  }
  const aiBlockingEmbedding = job.stage === 'embedding'
    && !keys.includes('ai_review')
    && isAiExceptionReview(job)
    && stageStatus(job, 'embedding') === null
    && stageStatus(job, 'ai_review') !== 'succeeded'
    && stageStatus(job, 'ai_review') !== 'skipped'
  if (job.status === 'failed' && job.stage && keys.includes(job.stage) && !aiBlockingEmbedding) {
    return retryQueued ? 'queued' : 'failed'
  }
  if ((job.status === 'running' || job.status === 'queued') && job.stage && keys.includes(job.stage) && !aiBlockingEmbedding) {
    return 'running'
  }
  return 'pending'
}

function humanReviewState(job: ImportJobDto, finalized: boolean, reviewPending: boolean): StepState {
  if (finalized) return 'done'
  if (reviewPending) return 'action'
  if (stageStatus(job, 'question_review') === 'failed' || (job.status === 'failed' && job.stage === 'question_review')) {
    return isBatchRetryQueued(job) ? 'queued' : 'failed'
  }
  return 'pending'
}

export function buildPipelineSteps(job: ImportJobDto): PipelineStep[] {
  const manualContent = job.workflow?.phase === 'manual_content_required'
  const reviewPending = questionReviewPending(job)
  const finalized = stageStatus(job, 'question_review') === 'finalized'
    || (job.status === 'succeeded' && !reviewPending && !job.recognition_evaluation)

  if (job.pipeline_version === 'zjw-question-llm-v1') {
    const steps: PipelineStep[] = [
      {
        id: 'extract',
        label: '逐题采集识别',
        state: summarizeGroup(job, ['extracting_questions']),
      },
    ]
    if (isAiExceptionReview(job) && !job.recognition_evaluation) {
      steps.push({
        id: 'ai-review',
        label: 'AI 图文核对',
        state: summarizeGroup(job, ['ai_review'], {
          doneWhen: stageStatus(job, 'ai_review') === 'succeeded' || finalized,
        }),
      })
    }
    if (!job.recognition_evaluation) {
      steps.push(
        {
          id: 'route',
          label: '查重与分流',
          state: summarizeGroup(job, ['embedding', 'deduplicating', 'routing'], {
            doneWhen: finalized || stageStatus(job, 'routing') === 'succeeded',
          }),
        },
        {
          id: 'human-review',
          label: manualContent ? '人工补录与审核' : '人工审核入库',
          state: humanReviewState(job, finalized, reviewPending),
        },
      )
    }
    return steps
  }

  const passedCropGate = ['extracting_questions', 'embedding', 'deduplicating', 'routing'].some((key) => Boolean(job.stage_states[key]))
    || job.workflow?.phase === 'manual_content_required'
    || job.workflow?.phase === 'question_review'
    || finalized
  const isLegacy = job.pipeline_version !== 'mineru-region-v1' && job.pipeline_version !== 'region-v1'

  const steps: PipelineStep[] = [
    {
      id: 'parse',
      label: '文档解析',
      state: summarizeGroup(job, isLegacy ? ['preparing_pdf', 'mineru'] : ['preparing_pdf', 'mineru'], {
        doneWhen: passedCropGate || stageStatus(job, 'mineru') === 'succeeded' || stageStatus(job, 'locating_questions') !== null,
      }),
    },
    {
      id: 'crop',
      label: isLegacy ? '模型切题' : '定位与裁剪',
      state: isLegacy
        ? summarizeGroup(job, ['splitting'])
        : summarizeGroup(job, ['locating_questions', 'cropping_questions', 'awaiting_region_review'], {
            actionWhen: job.status === 'awaiting_region_review',
            doneWhen: passedCropGate,
          }),
    },
  ]

  if (!isLegacy) {
    steps.push({
      id: 'extract',
      label: job.recognition_evaluation ? '双路识别评估' : '逐题内容提取',
      state: summarizeGroup(job, ['extracting_questions'], {
        doneWhen: !manualContent && (stageStatus(job, 'extracting_questions') === 'succeeded' || finalized),
      }),
    })
  }

  if (!job.recognition_evaluation) {
    steps.push({
      id: 'ai-and-route',
      label: isAiExceptionReview(job) ? 'AI 核对与分流' : '查重与分流',
      state: summarizeGroup(job, ['ai_review', 'embedding', 'deduplicating', 'routing'], {
        doneWhen: finalized || stageStatus(job, 'routing') === 'succeeded',
      }),
    })
    if (job.pipeline_version === 'mineru-region-v1' || manualContent || reviewPending) {
      steps.push({
        id: 'human-review',
        label: manualContent ? '人工补录与审核' : '人工审核入库',
        state: humanReviewState(job, finalized, reviewPending),
      })
    }
  }

  return steps
}

const STATE_STYLES: Record<StepState, { box: string; text: string; badge: string }> = {
  done: {
    box: 'border-emerald-200 bg-emerald-50/70 text-emerald-900',
    text: 'text-emerald-700',
    badge: '已通过',
  },
  running: {
    box: 'border-blue-200 bg-blue-50/80 text-blue-950',
    text: 'text-blue-700',
    badge: '进行中',
  },
  queued: {
    box: 'border-blue-200 bg-blue-50/70 text-blue-950',
    text: 'text-blue-700',
    badge: '排队重试中',
  },
  action: {
    box: 'border-amber-300 bg-amber-50 text-amber-950 ring-1 ring-amber-200',
    text: 'text-amber-800',
    badge: '待人工处理',
  },
  failed: {
    box: 'border-rose-200 bg-rose-50 text-rose-950',
    text: 'text-rose-700',
    badge: '处理失败',
  },
  pending: {
    box: 'border-slate-200 bg-slate-50/60 text-slate-500',
    text: 'text-slate-400',
    badge: '未开始',
  },
}

function StepIcon({ state }: { state: StepState }) {
  if (state === 'done') return <CheckCircle2 aria-hidden="true" className="size-4 shrink-0 text-emerald-600" />
  if (state === 'running') return <Loader2 aria-hidden="true" className="size-4 shrink-0 animate-spin text-blue-600" />
  if (state === 'queued') return <Clock aria-hidden="true" className="size-4 shrink-0 text-blue-600" />
  if (state === 'action') return <Clock aria-hidden="true" className="size-4 shrink-0 text-amber-600" />
  if (state === 'failed') return <AlertCircle aria-hidden="true" className="size-4 shrink-0 text-rose-600" />
  return <Circle aria-hidden="true" className="size-4 shrink-0 text-slate-300" />
}

/** 渲染横向业务流水线进度条，直觉化展示任务推进到哪一环以及是否等待人工处理。 */
export function ImportPipelineStepper({ job }: { job: ImportJobDto }) {
  const steps = buildPipelineSteps(job)
  return (
    <nav aria-label="流程总览" className="rounded-xl border border-slate-200/80 bg-slate-50/50 p-3">
      <ol className="grid gap-2 sm:grid-cols-2 lg:grid-cols-5">
        {steps.map((step, index) => {
          const style = STATE_STYLES[step.state]
          return (
            <li
              key={step.id}
              className={`flex items-center gap-2.5 rounded-lg border px-3 py-2 text-xs transition-colors ${style.box}`}
            >
              <StepIcon state={step.state} />
              <div className="min-w-0 flex-1">
                <p className="truncate font-semibold">
                  {index + 1}. {step.label}
                </p>
                <p className={`mt-0.5 text-[11px] font-medium ${style.text}`}>{style.badge}</p>
              </div>
            </li>
          )
        })}
      </ol>
    </nav>
  )
}
