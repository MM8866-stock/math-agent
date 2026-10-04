'use client'

import { useRef, useState } from 'react'
import { listZjwBatches, type ZjwBatchListDto } from '@/lib/api'
import { toErrorView } from '@/lib/view-models/errors'
import { batchStatusLabel } from './BatchManifest'

export function BatchList({ onSelect }: { onSelect: (id: string) => void }) {
  const [open, setOpen] = useState(false)
  const [result, setResult] = useState<ZjwBatchListDto | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const requestId = useRef(0)
  const load = async (page = 1) => {
    const request = ++requestId.current
    setLoading(true)
    setError(null)
    try {
      const data = await listZjwBatches({ page, page_size: 20 })
      if (request === requestId.current) setResult(data)
    } catch (cause) {
      if (request === requestId.current) setError(toErrorView(cause).message)
    } finally {
      if (request === requestId.current) setLoading(false)
    }
  }
  return <div className="relative">
    <button type="button" aria-expanded={open} onClick={() => { setOpen(!open); if (!open) void load() }} className="rounded-lg border border-slate-300 bg-white px-4 py-2 text-sm">采集批次</button>
    {open ? <section aria-label="采集批次列表" className="absolute right-0 z-20 mt-2 max-h-96 w-80 space-y-3 overflow-auto rounded-xl border bg-white p-4 shadow-lg">
      {loading ? <p role="status">正在加载批次…</p> : null}
      {error ? <div role="alert">{error}<button type="button" onClick={() => void load(result?.page ?? 1)}>重试加载</button></div> : null}
      {!loading && !error && !result?.items?.length ? <p>暂无采集批次</p> : null}
      {result?.items?.map((batch) => <button type="button" key={batch.batch_id} disabled={loading} onClick={() => { setOpen(false); onSelect(batch.batch_id) }} className="block w-full rounded-lg border p-3 text-left text-sm">
        <span className="block break-all">{batch.batch_id}</span>
        <span>{batchStatusLabel(batch)} · {batch.discovered ?? 0} 张</span>
        {batch.created_at ? <time className="block">{new Date(batch.created_at).toLocaleString()}</time> : null}
      </button>)}
      <div className="flex justify-between">
        <button type="button" disabled={loading || (result?.page ?? 1) <= 1} onClick={() => void load((result?.page ?? 1) - 1)}>上一页</button>
        <button type="button" disabled={loading || (result?.page ?? 1) * (result?.page_size ?? 20) >= (result?.total ?? 0)} onClick={() => void load((result?.page ?? 1) + 1)}>下一页</button>
      </div>
    </section> : null}
  </div>
}
