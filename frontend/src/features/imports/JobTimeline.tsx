// 模块职责：前端业务功能模块（frontend/src/features/imports/JobTimeline.tsx）。
/**
 * 模块职责：导入任务的处理阶段时间线，按流水线版本选择阶段清单。
 */

import type { ImportJobDto } from '@/lib/api'
import { questionProgressLabel } from '@/lib/view-models/imports'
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
  if (job.pipeline_version === 'zjw-question-llm-v1') return zjwQuestionStages
  if (job.pipeline_version === 'mineru-region-v1') return mineruRegionStages
  if (job.pipeline_version === 'region-v1') return regionStages
  return stages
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

/** 渲染处理阶段时间线，含各阶段状态、进度与裁剪人工门禁的补位状态。 */
export function JobTimeline({ job }: { job: ImportJobDto }) {
  const visible = stagesFor(job)
  const questionProgress = questionProgressLabel(job)
  return (
    <ol aria-label="处理阶段" className="space-y-3">
      {visible.map(([key, label]) => {
        const state = job.stage_states[key]
        const rawStatus = typeof state?.status === 'string' ? state.status : null
        const status = reviewGateStatus(job, key, rawStatus) ?? (rawStatus ? toStatusView(rawStatus) : { label: '未开始', tone: 'neutral' as const })
        // 逐题识别期间 job.progress 是固定值，只能靠逐题计数看出还在推进。
        const detail = key === 'extracting_questions' && rawStatus === 'running' ? questionProgress : ''
        return (
          <li key={key} className="flex items-center justify-between rounded-lg border border-slate-200 px-3 py-2">
            <span className="text-sm font-medium text-slate-800">{label}</span>
            <span className="text-xs text-slate-500">
              {status.label}
              {detail ? ` · ${detail}` : ''}
            </span>
          </li>
        )
      })}
    </ol>
  )
}
