import type { ModelCallAttemptDto } from '@/lib/api'
import { attemptStatusLabel, fallbackLabel, isMetricTaskId, logicalStatusLabels, metricKindLabels, metricNumber, metricPurposeLabels } from '@/lib/view-models/model-metrics'

export function ModelCallTable({ calls, onOpenTask }: { calls: ModelCallAttemptDto[]; onOpenTask: (id: string) => void }) {
  if (!calls.length) return <p className="py-5 text-sm text-slate-500">该窗口暂无调用明细。</p>
  return <div className="max-h-[32rem] overflow-auto rounded-lg border border-slate-200" tabIndex={0} aria-label="可滚动调用列表">
    <table aria-label="模型调用流水" className="w-full min-w-[56rem] text-left text-sm">
      <thead className="sticky top-0 bg-slate-50 text-slate-600"><tr>{['时间 / 用途', '实际目标', '尝试与逻辑结果', '尝试耗时 / 用量', '调用追踪'].map((name) => <th key={name} scope="col" className="p-3 font-medium">{name}</th>)}</tr></thead>
      <tbody>{calls.map((call) => <tr key={call.attempt_id} className="border-t border-slate-100 align-top">
        <td className="p-3"><time dateTime={call.created_at} className="whitespace-nowrap text-xs text-slate-500">{new Date(call.created_at).toLocaleString('zh-CN')}</time><p className="mt-1">{metricPurposeLabels[call.purpose]}</p><p className="text-xs text-slate-500">{metricKindLabels[call.call_kind]}</p></td>
        <td className="max-w-64 break-words p-3"><p className="font-medium text-slate-900">{call.model}</p><p className="mt-1 text-xs text-slate-500">revision {call.revision_id?.slice(0, 8) ?? '未知'}</p>{call.fallback_reason ? <p className="mt-1 text-xs text-amber-800">{fallbackLabel(call.fallback_reason)}</p> : null}</td>
        <td className="p-3"><p>{attemptStatusLabel(call.status)}</p><p className="mt-1 text-xs text-slate-500">{logicalStatusLabels[call.logical_status]}</p></td>
        <td className="p-3 tabular-nums"><p>{metricNumber(call.duration_ms)} ms</p><p className="mt-1 text-xs text-slate-500">{call.token_usage === null ? '用量未知' : `${metricNumber(call.token_usage)} Token${call.usage_estimated ? '（估算）' : ''}`}</p></td>
        <td className="max-w-64 p-3">
          <details className="text-xs"><summary className="cursor-pointer text-slate-600">调用 ID 与版本</summary><dl className="mt-2 space-y-1 break-all text-slate-500"><dt>逻辑调用</dt><dd>{call.logical_call_id}</dd><dt>尝试</dt><dd>{call.attempt_id}</dd><dt>绑定</dt><dd>{call.binding_id ?? '未知'}</dd><dt>revision</dt><dd>{call.revision_id ?? '未知'}</dd></dl></details>
          {isMetricTaskId(call.task_id) ? <button type="button" aria-label={`查看关联任务 ${call.task_id}`} onClick={() => onOpenTask(call.task_id!)} className="mt-2 text-xs font-medium text-blue-700 underline underline-offset-2">查看关联任务</button> : null}
        </td>
      </tr>)}</tbody>
    </table>
  </div>
}
