'use client'

import type { ZjwBatchDto } from '@/lib/api'


export function DiscoveryProgress({ batch, cancelling, onCancel }: { batch: ZjwBatchDto; cancelling: boolean; onCancel: () => void }) {
  const active = ['pending', 'running'].includes(batch.status)
  return (
    <section aria-label="组卷网自动采集进度" className="rounded-xl border border-blue-200 bg-blue-50 p-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div><h2 className="font-semibold text-blue-950">{statusLabel(batch.status)}</h2><p className="mt-1 text-sm text-blue-800">在最多 2 个列表页、3 张新试卷的预算内沿“下一页”采集，重复试卷直接跳过。</p></div>
        {active ? <button type="button" disabled={cancelling} onClick={onCancel} className="rounded-lg border border-blue-300 bg-white px-3 py-2 text-sm font-medium text-blue-900 disabled:opacity-50">{cancelling ? '取消中' : '取消自动采集'}</button> : null}
      </div>
      <div className="mt-4 grid grid-cols-2 gap-3 sm:grid-cols-5">
        <Counter label="已扫描" value={`${batch.scanned_pages} 页`} />
        <Counter label="发现" value={`${batch.discovered} 张`} />
        <Counter label="新增" value={`${batch.new} 张`} />
        <Counter label="跳过" value={`${batch.skipped} 张`} />
        <Counter label="访问受限" value={`${batch.restricted} 张`} />
      </div>
      {batch.reason ? <p role="alert" className="mt-3 text-sm text-red-700">{batch.reason}</p> : null}
    </section>
  )
}

function Counter({ label, value }: { label: string; value: string }) {
  return <div className="rounded-lg bg-white/80 p-3"><p className="text-xs text-slate-500">{label}</p><p className="mt-1 font-semibold text-slate-950">{label} {value}</p></div>
}

function statusLabel(status: string) {
  if (status === 'completed') return '自动采集已完成'
  if (status === 'cancelled') return '自动采集已取消'
  if (status === 'paused') return '自动采集已暂停'
  if (status === 'failed') return '自动采集失败'
  return '正在自动翻页采集'
}
