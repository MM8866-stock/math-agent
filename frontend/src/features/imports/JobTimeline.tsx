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
] as const

function stagesFor(job: ImportJobDto) {
  if (job.pipeline_version === 'mineru-region-v1') return mineruRegionStages
  if (job.pipeline_version === 'region-v1') return regionStages
  return stages
}

export function JobTimeline({ job }: { job: ImportJobDto }) {
  const visible = stagesFor(job)
  const questionProgress = questionProgressLabel(job)
  return (
    <ol aria-label="处理阶段" className="space-y-3">
      {visible.map(([key, label]) => {
        const state = job.stage_states[key]
        const rawStatus = typeof state?.status === 'string' ? state.status : null
        const status = rawStatus ? toStatusView(rawStatus) : { label: '未开始', tone: 'neutral' as const }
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
