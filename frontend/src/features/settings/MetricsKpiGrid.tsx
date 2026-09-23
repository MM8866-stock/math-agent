import type { ModelMetricGroupDto } from '@/lib/api'
import { metricKindLabels, metricNumber, metricPurposeLabels } from '@/lib/view-models/model-metrics'

export function MetricsKpiGrid({ groups }: { groups: ModelMetricGroupDto[] }) {
  const total = groups.reduce((sum, group) => ({
    calls: sum.calls + group.logical_calls, attempts: sum.attempts + group.attempts,
    completed: sum.completed + group.completed_calls, succeeded: sum.succeeded + group.succeeded_calls,
    rejected: sum.rejected + group.rejected_calls, unknown: sum.unknown + group.unknown_outcome_calls,
    tokens: sum.tokens + (group.total_tokens ?? 0), knownUsage: sum.knownUsage + group.known_usage_count,
    unknownUsage: sum.unknownUsage + group.unknown_usage_count, estimatedUsage: sum.estimatedUsage + group.estimated_usage_count,
  }), { calls: 0, attempts: 0, completed: 0, succeeded: 0, rejected: 0, unknown: 0, tokens: 0, knownUsage: 0, unknownUsage: 0, estimatedUsage: 0 })
  const cards = [
    ['逻辑调用', metricNumber(total.calls)], ['实际尝试', metricNumber(total.attempts)],
    ['逻辑成功率', total.completed ? `${(total.succeeded / total.completed * 100).toFixed(1)}%` : '暂无已知终态'],
    ['已知 Token 总量', total.knownUsage ? metricNumber(total.tokens) : '未知'],
  ]
  return <section aria-label="模型调用指标" className="space-y-4">
    {!groups.length ? <p className="rounded-lg bg-slate-50 p-4 text-sm text-slate-600">暂无调用记录</p> : null}
    <dl className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
      {cards.map(([label, value]) => <div key={label} className="rounded-xl border border-slate-200 bg-slate-50 p-4">
        <dt className="text-sm text-slate-600">{label}</dt><dd className="mt-2 text-2xl font-semibold tabular-nums text-slate-950">{value}</dd>
      </div>)}
    </dl>
    <div className="space-y-1 text-sm text-slate-600">
      <p>{metricNumber(total.completed)} 次已知终态 · {metricNumber(total.unknown)} 次结果未知，未计入成功率 · {metricNumber(total.rejected)} 次准入拒绝</p>
      <p>{metricNumber(total.knownUsage)} 次有用量 · {metricNumber(total.unknownUsage)} 次用量未知 · {metricNumber(total.estimatedUsage)} 次用量为估算；已知总量不代表完整消耗。</p>
      <p>输入 / 输出分项未采集，不推算费用。调用完成不等于导入成功或审核通过。</p>
    </div>
    {groups.length ? <div className="overflow-x-auto rounded-lg border border-slate-200">
      <table aria-label="分组调用指标" className="w-full min-w-[40rem] text-left text-sm">
        <thead className="bg-slate-50 text-slate-600"><tr>{['用途 / 类型', '逻辑调用', '实际尝试', '逻辑成功率', '平均尝试耗时', 'P95 尝试耗时'].map((name) => <th key={name} scope="col" className="p-3 font-medium">{name}</th>)}</tr></thead>
        <tbody>{groups.map((group) => <tr key={`${group.purpose}:${group.call_kind}`} className="border-t border-slate-100">
          <th scope="row" className="p-3 font-medium">{metricPurposeLabels[group.purpose]}<span className="mt-1 block text-xs font-normal text-slate-500">{metricKindLabels[group.call_kind]}</span></th>
          <td className="p-3 tabular-nums">{metricNumber(group.logical_calls)}</td><td className="p-3 tabular-nums">{metricNumber(group.attempts)}</td>
          <td className="p-3 tabular-nums">{group.success_rate === null ? '暂无已知终态' : `${(group.success_rate * 100).toFixed(1)}%`}</td>
          <td className="p-3 tabular-nums">{group.avg_duration_ms === null ? '无样本' : `${group.avg_duration_ms.toFixed(1)} ms`}</td>
          <td className="p-3 tabular-nums">{group.p95_duration_ms === null ? '无样本' : `${group.p95_duration_ms.toFixed(1)} ms`}</td>
        </tr>)}</tbody>
      </table>
    </div> : null}
    <p className="text-xs text-slate-500">分位数分别来自各组窗口内的原始尝试，不对分组或每日 P95 求平均。</p>
  </section>
}
