// 模块职责：前端业务功能模块（frontend/src/features/imports/JobTimeline.tsx）。
/**
 * 模块职责：导入任务的处理阶段时间线，按流水线版本选择阶段清单。
 */

'use client'

import { useEffect, useState } from 'react'

import type { ImportJobDto } from '@/lib/api'
import { aiReviewProgress, isAiExceptionReview, RULE_ASSEMBLY_STRATEGY, questionProgressLabel, stageTimeLabel } from '@/lib/view-models/imports'
import { toStatusView } from '@/lib/view-models/status'


const stages = [
  ['preparing_pdf', '标准 PDF'],
  ['mineru', 'MinerU 解析'],
  ['splitting', '模型切题'],
  ['embedding', '向量化'],
  ['deduplicating', '重复判断'],
  ['routing', '审核分流'],
] as const

const regionStages = [
  ['preparing_pdf', '标准 PDF'],
  ['locating_questions', '定位题目'],
  ['cropping_questions', '裁剪题目'],
  ['awaiting_region_review', '裁剪校对'],
  ['extracting_questions', '逐题识别'],
  ['embedding', '向量化'],
  ['deduplicating', '重复判断'],
  ['routing', '审核分流'],
] as const

// 整卷 MinerU 版比 region-v1 多一段整卷解析，定位阶段之前的阶段名也不同。
const mineruRegionStages = [
  ['preparing_pdf', '标准 PDF'],
  ['mineru', 'MinerU 解析'],
  ['locating_questions', '定位题目'],
  ['cropping_questions', '裁剪题目'],
  ['awaiting_region_review', '裁剪校对'],
  ['extracting_questions', '逐题识别'],
  ['embedding', '向量化'],
  ['deduplicating', '重复判断'],
  ['routing', '审核分流'],
  ['question_review', '题目审核（人工）'],
] as const

const zjwQuestionStages = [
  ['extracting_questions', '逐题获取与识别'],
  ['embedding', '向量化'],
  ['deduplicating', '重复判断'],
  ['routing', '审核分流'],
  ['question_review', '内容审核（人工）'],
] as const

// 流水线决定阶段，明确的新策略快照才改变审核文案并展示独立 AI 审核子阶段。
function stagesFor(job: ImportJobDto): ReadonlyArray<readonly [string, string]> {
  const pipelineStages = job.pipeline_version === 'zjw-question-llm-v1' ? zjwQuestionStages
    : job.pipeline_version === 'mineru-region-v1' ? mineruRegionStages
    : job.pipeline_version === 'region-v1' ? regionStages
    : stages
  if (job.workflow?.phase === 'manual_content_required') {
    return pipelineStages.map(([key, label]) => [key, key === 'question_review' ? '人工内容补录与审核' : label] as const)
  }
  if (job.recognition_evaluation) {
    return pipelineStages.filter(([key]) => !['embedding', 'deduplicating', 'routing', 'question_review'].includes(key))
  }
  if (!isAiExceptionReview(job)) return pipelineStages
  const ruleAssembly = job.recognition_strategy === RULE_ASSEMBLY_STRATEGY
  return pipelineStages.flatMap(([key, label]): Array<readonly [string, string]> => {
    if (key === 'extracting_questions') return [
      [key, ruleAssembly ? '规则字段组装' : job.pipeline_version === 'zjw-question-llm-v1' ? '逐题获取与主视觉识别' : '主视觉模型逐题识别'],
      ['ai_review', ruleAssembly ? 'AI 图文一致性审核' : '独立 AI 审核'],
    ]
    if (key === 'awaiting_region_review') return [[key, '裁剪检查（正常默认通过）']]
    if (key === 'question_review') return [[key, '疑问处理／审核定稿']]
    return [[key, label]]
  })
}

const laterStages = ['extracting_questions', 'embedding', 'deduplicating', 'routing']

/**
 * 裁剪校对是人工门禁，后端不写它的阶段状态：确认裁剪后它会直接消失。
 * 后面的阶段已经出现就说明这道门已经过了，不能一直显示「未开始」。
 */
function reviewGateStatus(job: ImportJobDto, key: string, rawStatus: string | null) {
  if (job.workflow?.phase === 'manual_content_required' || job.workflow?.phase === 'question_review') {
    if (key === 'awaiting_region_review') return { label: '裁片已确认', tone: 'success' as const }
    if (key === 'question_review') return { label: job.workflow.phase === 'manual_content_required' ? '待人工补录' : '待人工审核', tone: 'warning' as const }
  }
  if (rawStatus || key !== 'awaiting_region_review') return null
  if (job.status === 'awaiting_region_review') return { label: isAiExceptionReview(job) ? '异常或重开，待校对裁剪' : '待校对裁剪', tone: 'warning' as const }
  if (laterStages.some((stage) => job.stage_states[stage])) return { label: '已完成', tone: 'success' as const }
  return null
}

/** AI 审核是 embedding 调度中的真实子阶段，仅实际状态可说明审核已发生。 */
function aiReviewStatus(job: ImportJobDto, key: string, rawStatus: string | null) {
  if (key !== 'ai_review') return null
  if (rawStatus === 'superseded') return { label: '已失效，等待重做', tone: 'warning' as const }
  if (rawStatus === 'pending' || (!rawStatus && job.stage_states.extracting_questions?.status === 'succeeded')) {
    return { label: '待 AI 审核', tone: 'neutral' as const }
  }
  return null
}

/** 运行中的阶段用秒级时钟估算耗时；没有运行阶段时不启动定时器。 */
function useStageClock(active: boolean): number {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    if (!active) return
    // 激活时异步补一次当前时间，避免用挂载时的旧时间估算耗时。
    const refresh = window.setTimeout(() => setNow(Date.now()), 0)
    const timer = window.setInterval(() => setNow(Date.now()), 1000)
    return () => {
      window.clearTimeout(refresh)
      window.clearInterval(timer)
    }
  }, [active])
  return now
}

const TONE_DOT: Record<string, string> = {
  success: 'bg-emerald-500',
  info: 'bg-blue-500',
  warning: 'bg-amber-500',
  danger: 'bg-rose-500',
  neutral: 'bg-slate-300',
}

const TONE_BADGE: Record<string, string> = {
  success: 'bg-emerald-50 text-emerald-700',
  info: 'bg-blue-50 text-blue-700',
  warning: 'bg-amber-50 text-amber-800',
  danger: 'bg-rose-50 text-rose-700',
  neutral: 'bg-slate-100 text-slate-600',
}

/** 渲染处理阶段时间线，含各阶段状态、耗时、进度与裁剪人工门禁的补位状态。 */
export function JobTimeline({ job }: { job: ImportJobDto }) {
  const visible = stagesFor(job)
  const questionProgress = questionProgressLabel(job)
  const reviewProgress = aiReviewProgress(job)
  // 只在有阶段真正在跑时计时，否则每秒重渲染没有意义。
  const ticking = visible.some(([key]) => job.stage_states[key]?.status === 'running')
  const now = useStageClock(ticking)
  return (
    <ol aria-label="处理阶段" className="space-y-2.5">
      {visible.map(([key, label]) => {
        const state = job.stage_states[key]
        const rawStatus = typeof state?.status === 'string' ? state.status : null
        const status = aiReviewStatus(job, key, rawStatus) ?? reviewGateStatus(job, key, rawStatus)
          ?? (rawStatus ? toStatusView(rawStatus) : { label: '未开始', tone: 'neutral' as const })
        // 审核在 embedding 调度内执行，但有独立真实计数，不能继续显示整卷固定百分比。
        const reviewing = key === 'ai_review' && rawStatus === 'running'
        const detail = reviewing
          ? reviewProgress ? `已审核 ${reviewProgress.finished}/${reviewProgress.total}（${reviewProgress.percent}%）` : '正在获取审核进度'
          : key === 'extracting_questions' && rawStatus === 'running' ? questionProgress : ''
        const time = stageTimeLabel(state, now) || (status.label === '已完成' ? '耗时未记录' : '')
        const dotClass = TONE_DOT[status.tone] ?? TONE_DOT.neutral
        const badgeClass = TONE_BADGE[status.tone] ?? TONE_BADGE.neutral
        return (
          <li key={key} className="rounded-lg border border-slate-200 px-3 py-2">
            <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1">
              <span className="inline-flex items-center gap-2 text-sm font-medium text-slate-800">
                <span aria-hidden="true" className={`size-2 shrink-0 rounded-full ${dotClass}`} />
                {job.recognition_evaluation && key === 'extracting_questions' ? '双路识别评估' : label}
              </span>
              <span className="inline-flex flex-wrap items-center gap-1.5 text-xs text-slate-500 tabular-nums">
                <span className={`rounded-full px-2 py-0.5 font-medium ${badgeClass}`}>{status.label}</span>
                {time ? <span>· {time}</span> : null}
                {detail ? <span>· {detail}</span> : null}
              </span>
            </div>
            {reviewing ? <progress aria-label="AI 图文一致性审核进度" value={reviewProgress?.percent} max={100} className="mt-2 h-2 w-full accent-indigo-600" /> : null}
          </li>
        )
      })}
    </ol>
  )
}
