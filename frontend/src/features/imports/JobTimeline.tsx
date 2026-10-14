// 模块职责：前端业务功能模块（frontend/src/features/imports/JobTimeline.tsx）。
/**
 * 模块职责：导入任务的处理阶段时间线，按流水线版本选择阶段清单。
 */

'use client'

import { useEffect, useState } from 'react'

import type { ImportJobDto } from '@/lib/api'
import { questionProgressLabel, stageDurationLabel } from '@/lib/view-models/imports'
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

// 不同流水线的阶段清单不同，按任务上的 pipeline_version 选择。
function stagesFor(job: ImportJobDto) {
  const pipelineStages = job.pipeline_version === 'zjw-question-llm-v1' ? zjwQuestionStages
    : job.pipeline_version === 'mineru-region-v1' ? mineruRegionStages
    : job.pipeline_version === 'region-v1' ? regionStages
    : stages
  return job.recognition_evaluation
    ? pipelineStages.filter(([key]) => !['embedding', 'deduplicating', 'routing', 'question_review'].includes(key))
    : pipelineStages
}

const laterStages = ['extracting_questions', 'embedding', 'deduplicating', 'routing']

/**
 * 裁剪校对是人工门禁，后端不写它的阶段状态：确认裁剪后它会直接消失。
 * 后面的阶段已经出现就说明这道门已经过了，不能一直显示「未开始」。
 */
function reviewGateStatus(job: ImportJobDto, key: string, rawStatus: string | null) {
  if (rawStatus || key !== 'awaiting_region_review') return null
  if (job.status === 'awaiting_region_review') return { label: '待校对裁剪', tone: 'warning' as const }
  if (laterStages.some((stage) => job.stage_states[stage])) return { label: '已完成', tone: 'success' as const }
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

/** 渲染处理阶段时间线，含各阶段状态、耗时、进度与裁剪人工门禁的补位状态。 */
export function JobTimeline({ job }: { job: ImportJobDto }) {
  const visible = stagesFor(job)
  const questionProgress = questionProgressLabel(job)
  // 只在有阶段真正在跑时计时，否则每秒重渲染没有意义。
  const ticking = visible.some(([key]) => job.stage_states[key]?.status === 'running')
  const now = useStageClock(ticking)
  return (
    <ol aria-label="处理阶段" className="space-y-3">
      {visible.map(([key, label]) => {
        const state = job.stage_states[key]
        const rawStatus = typeof state?.status === 'string' ? state.status : null
        const status = reviewGateStatus(job, key, rawStatus) ?? (rawStatus ? toStatusView(rawStatus) : { label: '未开始', tone: 'neutral' as const })
        // 逐题识别期间 job.progress 是固定值，只能靠逐题计数看出还在推进。
        const detail = key === 'extracting_questions' && rawStatus === 'running' ? questionProgress : ''
        const duration = stageDurationLabel(state, now)
        return (
          <li key={key} className="flex items-center justify-between rounded-lg border border-slate-200 px-3 py-2">
            <span className="text-sm font-medium text-slate-800">
              {job.recognition_evaluation && key === 'extracting_questions' ? '双路识别评估' : label}
            </span>
            <span className="text-xs text-slate-500 tabular-nums">
              {status.label}
              {duration ? ` · ${duration}` : ''}
              {detail ? ` · ${detail}` : ''}
            </span>
          </li>
        )
      })}
    </ol>
  )
}
