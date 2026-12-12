'use client'

import { useCallback, useEffect, useRef, useState } from 'react'
import { listZjwBatches, type ZjwBatchListDto, type ZjwBatchSummaryDto } from '@/lib/api'
import { toErrorView } from '@/lib/view-models/errors'
import { batchStatusLabel, isBatchCancelled } from './BatchManifest'

const dateFormatter = new Intl.DateTimeFormat('zh-CN', { dateStyle: 'short', timeStyle: 'short' })

export function BatchList({
  onSelect,
  onDelete,
  refreshKey = 0,
  disabled = false,
}: {
  onSelect: (id: string) => void
  onDelete?: (batch: ZjwBatchSummaryDto) => void
  refreshKey?: number
  disabled?: boolean
}) {
  const [open, setOpen] = useState(false)
  const [result, setResult] = useState<ZjwBatchListDto | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const requestId = useRef(0)
  const pageRef = useRef(1)
  const containerRef = useRef<HTMLDivElement>(null)

  const load = useCallback(async (page = 1) => {
    const request = ++requestId.current
    setLoading(true)
    setError(null)
    try {
      let data = await listZjwBatches({ page, page_size: 20 })
      if (request !== requestId.current) return
      const loadedPage = data.page ?? page
      if (loadedPage > 1 && (data.items?.length ?? 0) === 0 && (data.total ?? 0) > 0) {
        data = await listZjwBatches({ page: loadedPage - 1, page_size: 20 })
        if (request !== requestId.current) return
      }
      pageRef.current = data.page ?? loadedPage
      setResult(data)
    } catch (cause) {
      if (request === requestId.current) setError(toErrorView(cause).message)
    } finally {
      if (request === requestId.current) setLoading(false)
    }
  }, [])

  useEffect(() => {
    if (!open) return
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setOpen(false)
    }
    const onPointerDown = (event: MouseEvent) => {
      if (containerRef.current && !containerRef.current.contains(event.target as Node)) {
        setOpen(false)
      }
    }
    window.addEventListener('keydown', onKeyDown)
    document.addEventListener('mousedown', onPointerDown)
    return () => {
      window.removeEventListener('keydown', onKeyDown)
      document.removeEventListener('mousedown', onPointerDown)
    }
  }, [open])

  useEffect(() => {
    if (!open || refreshKey === 0) return
    void load(pageRef.current)
  }, [open, refreshKey, load])

  return (
    <div ref={containerRef} className="relative">
      <button
        type="button"
        aria-expanded={open}
        onClick={() => { setOpen(!open); if (!open) void load() }}
        className="rounded-xl border border-slate-300 bg-white px-3.5 py-2 text-sm font-medium text-slate-700 shadow-2xs transition-colors hover:bg-slate-50"
      >
        采集批次
      </button>
      {open ? (
        <section aria-label="采集批次列表" className="absolute right-0 z-20 mt-2 max-h-96 w-80 max-w-[calc(100vw-2rem)] space-y-2.5 overflow-auto rounded-xl border border-slate-200 bg-white p-4 shadow-xl">
          {loading ? <p role="status" className="text-xs text-slate-500">正在加载批次…</p> : null}
          {error ? (
            <div role="alert" className="flex flex-wrap items-center justify-between gap-2 rounded-lg bg-rose-50 p-2.5 text-xs text-rose-700">
              <span>{error}</span>
              <button type="button" onClick={() => void load(result?.page ?? 1)} className="rounded border border-rose-200 bg-white px-2 py-1 font-medium hover:bg-rose-50">重试加载</button>
            </div>
          ) : null}
          {!loading && !error && !result?.items?.length ? <p className="py-3 text-center text-xs text-slate-500">暂无采集批次</p> : null}
          {result?.items?.map((batch) => {
            const canDelete = Boolean(onDelete && isBatchCancelled(batch))
            return (
              <div
                key={batch.batch_id}
                className="flex items-start gap-2 rounded-lg border border-slate-200 p-3 text-sm transition-colors hover:border-indigo-300 hover:bg-slate-50"
              >
                <button
                  type="button"
                  disabled={loading || disabled}
                  onClick={() => { setOpen(false); onSelect(batch.batch_id) }}
                  className="min-w-0 flex-1 text-left disabled:opacity-50"
                >
                  <span className="block break-all font-mono text-xs text-slate-700">{batch.batch_id}</span>
                  <span className="mt-1 block text-xs font-medium text-slate-800">{batchStatusLabel(batch)} · {batch.discovered ?? 0} 张</span>
                  {batch.created_at ? <time className="mt-0.5 block text-xs text-slate-500">{dateFormatter.format(new Date(batch.created_at))}</time> : null}
                </button>
                {canDelete ? (
                  <button
                    type="button"
                    aria-label={`删除批次 ${batch.batch_id}`}
                    disabled={loading || disabled}
                    onClick={() => onDelete?.(batch)}
                    className="shrink-0 rounded-md border border-rose-200 bg-white px-2 py-1 text-xs font-medium text-rose-700 transition-colors hover:bg-rose-50 disabled:opacity-50"
                  >
                    删除
                  </button>
                ) : null}
              </div>
            )
          })}
          <div className="flex justify-between border-t border-slate-100 pt-2">
            <button type="button" disabled={loading || (result?.page ?? 1) <= 1} onClick={() => void load((result?.page ?? 1) - 1)} className="rounded-lg border border-slate-200 px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-40">上一页</button>
            <button type="button" disabled={loading || (result?.page ?? 1) * (result?.page_size ?? 20) >= (result?.total ?? 0)} onClick={() => void load((result?.page ?? 1) + 1)} className="rounded-lg border border-slate-200 px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-40">下一页</button>
          </div>
        </section>
      ) : null}
    </div>
  )
}
