'use client'

import { useEffect, useState } from 'react'
import { getImportExecutionConfig, type ExecutionConfigSummary } from '@/lib/api'
import { toErrorView } from '@/lib/view-models/errors'

export function ExecutionConfigStatus({ summary }: { summary: ExecutionConfigSummary }) {
  return <div className="space-y-1 text-xs text-slate-600">
    <p>{summary.source === 'legacy' ? '历史记录' : '已记录快照'} · {summary.complete ? '配置记录完整' : '配置记录不完整：缺失项未知，不用当前值补齐'}</p>
    {summary.warnings.map((warning, index) => <p key={`${index}:${warning}`} className="text-amber-800">{warning}</p>)}
  </div>
}

/** 只消费服务端白名单摘要，不序列化 ImportJob 或其原始 metadata。 */
export function ExecutionConfigTable({ summary }: { summary: ExecutionConfigSummary }) {
  return <div className="space-y-3">
    <ExecutionConfigStatus summary={summary} />
    <div className="overflow-x-auto"><table className="w-full text-left text-xs">
      <thead><tr><th className="p-2">配置项</th><th className="p-2">实际值</th><th className="p-2">来源</th></tr></thead>
      <tbody>{summary.values.map((item) => <tr key={item.key} className="border-t border-slate-100"><th className="p-2 font-medium">{item.label}</th><td className="break-words p-2">{item.value}</td><td className="break-words p-2">{item.source}</td></tr>)}</tbody>
    </table></div>
    {!summary.values.length ? <p className="text-xs text-slate-500">没有可用的已记录配置项。</p> : null}
  </div>
}

export function ExecutionConfigComparison({ original, current }: { original: ExecutionConfigSummary; current: ExecutionConfigSummary | null }) {
  const keys = [...new Set([...original.values.map((item) => item.key), ...(current?.values.map((item) => item.key) || [])])]
  return <section aria-label="配置差异对照" className="space-y-3">
    <h3 className="text-sm font-medium">配置差异对照</h3>
    <div><h4 className="text-xs font-medium">原任务配置</h4><ExecutionConfigStatus summary={original} /></div>
    {current ? <div><h4 className="text-xs font-medium">当前配置预览</h4><ExecutionConfigStatus summary={current} /></div> : null}
    <div className="overflow-x-auto"><table className="w-full text-left text-xs">
      <thead><tr><th className="p-2">配置项</th><th className="p-2">原任务</th><th className="p-2">当前</th><th className="p-2">差异</th></tr></thead>
      <tbody>{keys.map((key) => {
        const oldValue = original.values.find((item) => item.key === key)
        const newValue = current?.values.find((item) => item.key === key)
        const changed = oldValue?.value !== newValue?.value || oldValue?.source !== newValue?.source
        return <tr key={key} className="border-t border-slate-100"><th className="p-2 font-medium">{oldValue?.label || newValue?.label}</th>
          <td className="p-2">{oldValue?.value ?? '未记录'}{oldValue ? <small className="block text-slate-500">来源：{oldValue.source}</small> : null}</td>
          <td className="p-2">{newValue?.value ?? '不可用 / 未记录'}{newValue ? <small className="block text-slate-500">来源：{newValue.source}</small> : null}</td>
          <td className="p-2">{!oldValue || !newValue ? '无法完整比较' : changed ? '不同' : '相同'}</td></tr>
      })}</tbody>
    </table></div>
  </section>
}

/** 延迟到展开后读取，关闭/切任务会使旧请求失效。 */
export function ImportExecutionConfig({ jobId }: { jobId: string }) {
  const [open, setOpen] = useState(false)
  return <section className="rounded-lg border border-slate-200 p-3">
    <button type="button" aria-expanded={open} onClick={() => setOpen((value) => !value)} className="text-sm font-medium text-slate-800">实际执行配置</button>
    {open ? <ExecutionConfigLoader key={jobId} jobId={jobId} /> : null}
  </section>
}

function ExecutionConfigLoader({ jobId }: { jobId: string }) {
  const [summary, setSummary] = useState<ExecutionConfigSummary | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [reload, setReload] = useState(0)
  useEffect(() => {
    let cancelled = false
    getImportExecutionConfig(jobId).then((next) => { if (!cancelled) setSummary(next) })
      .catch((cause) => { if (!cancelled) setError(`读取实际执行配置失败：${toErrorView(cause).message}`) })
    return () => { cancelled = true }
  }, [jobId, reload])
  return <div className="mt-3">
    {error ? <><p role="alert" className="text-sm text-red-700">{error}</p><button type="button" className="mt-2 rounded border px-3 py-1 text-sm" onClick={() => { setError(null); setReload((value) => value + 1) }}>重新读取</button></>
      : summary ? <ExecutionConfigTable summary={summary} /> : <p role="status" className="text-sm text-slate-500">正在读取实际执行配置…</p>}
  </div>
}
