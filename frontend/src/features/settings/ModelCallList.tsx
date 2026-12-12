'use client'

import { useEffect, useState } from 'react'
import { getModelCalls, type ModelCallPageDto, type ModelUsageWindow } from '@/lib/api'
import { toErrorView } from '@/lib/view-models/errors'
import { formatCallCost, formatFullTokens, toUsageStatusView } from '@/lib/view-models/usage'

export function ModelCallList({ window, includeTests, onTask }: {
  window: ModelUsageWindow
  includeTests: boolean
  onTask: (id: string, trigger: HTMLElement) => void
}) {
  const [page, setPage] = useState(1)
  const [reload, setReload] = useState(0)
  const [data, setData] = useState<ModelCallPageDto | null>(null)
  const [error, setError] = useState('')

  useEffect(() => {
    let current = true
    void getModelCalls(window, page, includeTests).then(
      result => { if (current) { setData(result); setError('') } },
      cause => { if (current) setError(toErrorView(cause).message) },
    )
    return () => { current = false }
  }, [window, page, includeTests, reload])

  const displayed = data?.page === page ? data : null
  const pages = Math.max(1, Math.ceil((displayed?.total ?? 0) / (displayed?.page_size ?? 20)))
  const button = 'rounded-lg border border-slate-300 px-3 py-1 text-sm disabled:opacity-40'
  return (
    <section aria-label="逐次调用" className="rounded-xl border border-slate-200 bg-white p-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h3 className="font-semibold">逐次调用{displayed ? `（${formatFullTokens(displayed.total)}）` : ''}</h3>
        <button type="button" className={button} onClick={() => { setError(''); setReload(value => value + 1) }}>刷新明细</button>
      </div>
      {error ? <p role="alert" className="mt-3 text-sm text-red-700">{error}</p> : !displayed ? (
        <p role="status" className="mt-3 text-sm text-slate-500">正在读取调用记录…</p>
      ) : !displayed.items.length ? <p className="mt-3 text-sm text-slate-500">此范围内没有调用记录。</p> : (
        <div className="mt-3 overflow-x-auto">
          <table className="w-full min-w-[740px] text-left text-sm">
            <thead className="text-xs text-slate-500"><tr>
              {['时间（北京）', '模型 / 业务用途', '状态', '耗时', '输入 / 输出 Token', '总 Token', '费用估算', '任务'].map(
                label => <th key={label} scope="col" className="px-2 py-2">{label}</th>,
              )}
            </tr></thead>
            <tbody>{displayed.items.map(call => (
              <tr key={call.attempt_id} className="border-t border-slate-100">
                <td className="whitespace-nowrap px-2 py-2">{new Date(call.created_at).toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai' })}</td>
                <td className="px-2 py-2"><details>
                  <summary className="cursor-pointer">{call.model} · {call.label}</summary>
                  <dl className="mt-1 text-xs text-slate-600">
                    {call.cost_micros != null && <><dt>费用依据</dt><dd>{call.cost_catalog_date ? `系统 API 价目 · ${call.cost_catalog_date}` : '历史已记录金额'}</dd></>}
                    <dt>调用 ID</dt><dd className="font-mono">{call.attempt_id}</dd>
                    <dt>逻辑调用 ID</dt><dd className="font-mono">{call.logical_call_id}</dd>
                    {call.trace_id && <><dt>追踪 ID</dt><dd className="font-mono">{call.trace_id}</dd></>}
                  </dl>
                </details></td>
                <td className="px-2 py-2">{toUsageStatusView(call.status).label}{call.fallback_reason ? ' · 备用' : ''}{call.attempt > 1 ? ` · 第 ${call.attempt} 次` : ''}</td>
                <td className="px-2 py-2 tabular-nums">{(call.duration_ms / 1000).toFixed(2)}s</td>
                <td className="px-2 py-2 tabular-nums">{formatFullTokens(call.input_tokens)} / {formatFullTokens(call.output_tokens)}</td>
                <td className="px-2 py-2 tabular-nums">{formatFullTokens(call.total_tokens)}</td>
                <td className="px-2 py-2 tabular-nums">{formatCallCost(call)}</td>
                <td className="px-2 py-2">{call.task_id ? (
                  <button className="text-blue-700 underline" type="button" value={call.task_id}
                    onClick={event => onTask(event.currentTarget.value, event.currentTarget)}>任务明细</button>
                ) : '—'}</td>
              </tr>
            ))}</tbody>
          </table>
        </div>
      )}
      {(page > 1 || pages > 1) && <nav aria-label="调用明细分页" className="mt-3 flex items-center justify-end gap-3">
        <button className={button} type="button" disabled={page <= 1} onClick={() => { setError(''); setPage(value => value - 1) }}>上一页</button>
        <span className="text-sm">第 {page} 页{displayed && ` / 共 ${pages} 页`}</span>
        <button className={button} type="button" disabled={!displayed || page >= pages} onClick={() => { setError(''); setPage(value => value + 1) }}>下一页</button>
      </nav>}
    </section>
  )
}
