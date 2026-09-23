import type { ImportJobDto } from '@/lib/api'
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

export function JobTimeline({ job }: { job: ImportJobDto }) {
  const visible = job.pipeline_version === 'region-v1' ? regionStages : stages
  return (
    <ol aria-label="处理阶段" className="space-y-3">
      {visible.map(([key, label]) => {
        const state = job.stage_states[key]
        const rawStatus = typeof state?.status === 'string' ? state.status : null
        const status = rawStatus ? toStatusView(rawStatus) : { label: '未开始', tone: 'neutral' as const }
        return (
          <li key={key} className="flex items-center justify-between rounded-lg border border-slate-200 px-3 py-2">
            <span className="text-sm font-medium text-slate-800">{label}</span>
            <span className="text-xs text-slate-500">{status.label}</span>
          </li>
        )
      })}
    </ol>
  )
}
