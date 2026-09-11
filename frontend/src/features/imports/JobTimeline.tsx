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
  const llm = job.split_strategy === 'llm'
  const usage = job.split_usage
  return (
    <div className="space-y-3">
    <p className="text-sm text-slate-600">切题策略：{llm ? `LLM · ${job.split_model || '冻结模型'} · v${job.split_config_version ?? '未知'}` : '规则切题'}</p>
    {llm && usage ? <div className="space-y-1 rounded-lg bg-blue-50 p-3 text-sm text-blue-950">
      <p>已验证窗口 {usage.validated_windows} / {usage.total_windows}</p>
      <p>累计计量 {usage.consumed_units.toLocaleString('en-US')} / {usage.limit_units.toLocaleString('en-US')} Token 单位</p>
      <p>累计执行 {(usage.runtime_ms / 1000).toFixed(1)} / {usage.runtime_limit_ms / 1000} 秒</p>
      <p>{usage.fallback_used ? '已使用授权备用' : '尚未使用备用'}</p>
    </div> : null}
    {llm && job.error_code ? <p className="rounded-lg bg-red-50 p-3 text-sm text-red-800">{splitFailure(job.error_code)} 未提交部分候选；不会自动改用规则切题。</p> : null}
    <ol aria-label="处理阶段" className="space-y-3">
      {stages.map(([key, label]) => {
        const state = job.stage_states[key]
        const rawStatus = typeof state?.status === 'string' ? state.status : null
        const status = rawStatus ? toStatusView(rawStatus) : { label: '未开始', tone: 'neutral' as const }
        return (
          <li key={key} className="flex items-center justify-between rounded-lg border border-slate-200 px-3 py-2">
            <span className="text-sm font-medium text-slate-800">{key === 'splitting' && llm ? '大模型切题' : label}</span>
            <span className="text-xs text-slate-500">{status.label}</span>
          </li>
        )
      })}
    </ol>
    </div>
  )
}

function splitFailure(code: string) {
  if (['SPLIT_BUDGET_EXHAUSTED', 'SPLIT_RUNTIME_EXHAUSTED', 'SPLIT_ATTEMPTS_EXHAUSTED'].includes(code)) return '累计预算或尝试次数已用尽，需明确授权新任务。'
  if (code === 'SPLIT_CHECKPOINT_INVALID') return '来源检查点校验失败，无法直接恢复。'
  if (code === 'OUTPUT_TRUNCATED') return '模型输出截断，未形成完整结果。'
  return '大模型切题失败，请核对来源与任务状态。'
}
