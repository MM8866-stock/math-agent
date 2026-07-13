import type { ImportJobDto } from '@/lib/api'
import { toStatusView } from '@/lib/view-models/status'


const stages = [
  ['preparing_pdf', '标准 PDF'],
  ['mineru', 'MinerU 解析'],
  ['splitting', '规则切题'],
  ['embedding', '向量化'],
  ['deduplicating', '重复判断'],
  ['routing', '审核分流'],
] as const

export function JobTimeline({ job }: { job: ImportJobDto }) {
  return (
    <ol aria-label="处理阶段" className="space-y-3">
      {stages.map(([key, label]) => {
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
