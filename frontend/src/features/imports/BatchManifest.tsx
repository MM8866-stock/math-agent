'use client'

import { useState } from 'react'
import type { ZjwBatchDto } from '@/lib/api'
import { DiscoveryProgress } from './DiscoveryProgress'
import { BatchConfigRefresh } from './BatchConfigRefresh'

const labels: Record<string, string> = {
  discovered: '待处理', duplicate: '重复', restricted: '受限', queued: '排队中',
  running: '处理中', awaiting_review: '待人工审核', failed: '失败', skipped: '已跳过', cancelled: '已取消',
}

export function batchStatusLabel(batch: { status: string; execution_status?: string }) {
  if (batch.execution_status && batch.execution_status !== 'idle') {
    return ({ running: '处理中', paused: '已暂停', completed: '已完成', cancelled: '已取消' } as Record<string, string>)[batch.execution_status] ?? batch.execution_status
  }
  if (['pending', 'running'].includes(batch.status)) return '扫描中'
  return ({ completed: '清单已就绪', paused: '采集已暂停', cancelled: '采集已取消', failed: '采集失败' } as Record<string, string>)[batch.status] ?? batch.status
}

function errorMessage(detail?: Record<string, unknown> | null) {
  return typeof detail?.message === 'string' ? detail.message : ''
}

export function BatchManifest({ batch, busy = false, cancelling = false, onCancelDiscovery, onAction, onClose, onUpdated }: {
  batch: ZjwBatchDto
  onUpdated?: (batch: ZjwBatchDto) => void
  busy?: boolean
  cancelling?: boolean
  onCancelDiscovery: () => void
  onAction: (action: 'start' | 'resume' | 'cancel' | 'retry', itemId?: string) => void
  onClose: () => void
}) {
  const [refreshOpen, setRefreshOpen] = useState(false)
  const canRefresh = batch.status === 'completed' && ['idle', 'paused'].includes(batch.execution_status ?? '')
  const actionsDisabled = busy || refreshOpen
  const items = batch.items ?? []
  const counts = batch.counts ?? {}
  const failedCurrentItem = batch.execution_status === 'paused' && batch.current_item?.status === 'failed'
    && !items.some((item) => item.id === batch.current_item?.id && item.status === 'failed')
    ? batch.current_item : null
  const buttonClass = 'rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm disabled:opacity-50'
  return (
    <section aria-label="采集批次清单" className="space-y-4 rounded-xl border border-slate-200 bg-white p-4">
      <header className="flex items-center justify-between gap-3">
        <h2 className="font-semibold">{batchStatusLabel(batch)}</h2>
        <button type="button" onClick={onClose} className={buttonClass}>关闭批次</button>
      </header>
      <DiscoveryProgress batch={batch} cancelling={cancelling} disabled={actionsDisabled} onCancel={onCancelDiscovery} />
      <p>总试卷数：{Object.keys(counts).length ? Object.values(counts).reduce((sum, count) => sum + count, 0) : batch.discovered}</p>
      <dl className="flex flex-wrap gap-4">{Object.entries(labels).map(([status, label]) => (
        <div key={status}><dt className="text-sm text-slate-500">{label}</dt><dd>{counts[status] ?? 0}</dd></div>
      ))}</dl>
      {batch.current_item ? <p>当前处理项：{batch.current_item.paper_title || batch.current_item.source_url}</p> : null}
      {failedCurrentItem ? <div className="rounded-lg bg-slate-50 p-3 text-sm">
        <p className="text-red-700">{failedCurrentItem.error_code} {errorMessage(failedCurrentItem.error_detail) || '处理失败，暂无详细原因'}</p>
        <button type="button" className={buttonClass} disabled={actionsDisabled} onClick={() => onAction('retry', failedCurrentItem.id)}>重试</button>
      </div> : null}
      {batch.execution_error ? <p role="alert">{errorMessage(batch.execution_error) || String(batch.execution_error.error_code ?? '批次处理失败')}</p> : null}
      <ol className="max-h-80 space-y-2 overflow-auto">
        {items.map((item) => <li key={item.id} className="rounded-lg bg-slate-50 p-3 text-sm">
          <span>{item.source_order}. {item.paper_title || item.source_url} · {labels[item.status] ?? item.status}</span>
          {item.status === 'failed' ? <p className="text-red-700">{item.error_code} {errorMessage(item.error_detail) || '处理失败，暂无详细原因'}</p> : null}
          {item.status === 'failed' && batch.execution_status === 'paused' ? <button type="button" className={buttonClass} disabled={actionsDisabled} onClick={() => onAction('retry', item.id)}>重试</button> : null}
        </li>)}
      </ol>
      {batch.items_truncated ? <p className="text-sm text-amber-700">仅展示前 200 项；状态计数包含整个批次。</p> : null}
      {refreshOpen && canRefresh ? <BatchConfigRefresh key={batch.batch_id} batchId={batch.batch_id}
        onUpdated={(next) => onUpdated?.(next)} onClose={() => setRefreshOpen(false)} /> : null}
      <div className="flex gap-2">
        {canRefresh ? <button type="button" className={buttonClass} disabled={actionsDisabled} onClick={() => setRefreshOpen(true)}>刷新未开始条目的配置</button> : null}
        {batch.execution_status === 'idle' ? <button type="button" className={buttonClass} disabled={actionsDisabled || batch.status !== 'completed'} onClick={() => onAction('start')}>开始处理</button> : null}
        {batch.execution_status === 'running' || batch.execution_status === 'paused' ? <button type="button" className={buttonClass} disabled={actionsDisabled} onClick={() => onAction('cancel')}>取消处理</button> : null}
        {batch.execution_status === 'paused' ? <button type="button" className={buttonClass} disabled={actionsDisabled} onClick={() => onAction('resume')}>继续处理</button> : null}
      </div>
    </section>
  )
}
