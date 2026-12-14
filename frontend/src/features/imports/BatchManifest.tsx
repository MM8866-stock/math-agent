'use client'

import Link from 'next/link'
import { useState } from 'react'
import type { ZjwBatchDto, ZjwBatchItemDto } from '@/lib/api'
import { describeErrorCode } from '@/lib/view-models/errors'
import { DiscoveryProgress } from './DiscoveryProgress'
import { BatchConfigRefresh } from './BatchConfigRefresh'

const labels: Record<string, string> = {
  discovered: '待处理', duplicate: '重复', restricted: '受限', queued: '排队中',
  running: '处理中', awaiting_review: '待人工审核', completed: '已完成', failed: '失败', skipped: '已跳过', cancelled: '已取消',
}

const COUNT_TONES: Record<string, string> = {
  running: 'border-blue-200 bg-blue-50/70 text-blue-800',
  awaiting_review: 'border-amber-200 bg-amber-50/70 text-amber-900',
  completed: 'border-emerald-200 bg-emerald-50/70 text-emerald-800',
  failed: 'border-rose-200 bg-rose-50/80 text-rose-800',
  queued: 'border-indigo-200 bg-indigo-50/60 text-indigo-800',
}

const ACTIVE_DISCOVERY_STATUSES = new Set(['pending', 'running', 'paused'])
const ACTIVE_EXECUTION_STATUSES = new Set(['running', 'paused'])

export function isBatchCancelled(batch: { status: string; execution_status?: string }) {
  if (ACTIVE_DISCOVERY_STATUSES.has(batch.status)) return false
  if (batch.execution_status && ACTIVE_EXECUTION_STATUSES.has(batch.execution_status)) return false
  return batch.status === 'cancelled' || batch.execution_status === 'cancelled'
}

export function batchStatusLabel(batch: { status: string; execution_status?: string }) {
  if (batch.execution_status && batch.execution_status !== 'idle') {
    return ({ running: '处理中', paused: '已暂停', completed: '已完成', cancelled: '已取消' } as Record<string, string>)[batch.execution_status] ?? batch.execution_status
  }
  if (['pending', 'running'].includes(batch.status)) return '扫描中'
  return ({ completed: '清单已就绪', paused: '采集已暂停', cancelled: '采集已取消', failed: '采集失败' } as Record<string, string>)[batch.status] ?? batch.status
}

function errorMessage(detail?: Record<string, unknown> | null, code?: string | null) {
  if (code && detail?.message === code) return describeErrorCode(code, code)
  if (typeof detail?.message === 'string' && detail.message.trim()) return detail.message
  if (code) return describeErrorCode(code, '处理失败，暂无详细原因')
  return ''
}

function needsRebuild(item: ZjwBatchItemDto) {
  return item.paper_id === null && item.job_id === null
}

function failureDetails(item: ZjwBatchItemDto, paused: boolean) {
  return (
    <>
      {item.error_code ? `${item.error_code} · ` : ''}{errorMessage(item.error_detail, item.error_code) || '处理失败，暂无详细原因'}
      {paused && needsRebuild(item) ? (
        <span id={`rebuild-${item.id}`} className="mt-1 block font-medium">
          原任务和试卷记录已丢失。重建将沿用该条目的配置，从组卷网重新采集，可能产生模型调用费用。
        </span>
      ) : null}
    </>
  )
}

export type BatchActionArgs = [action: 'start'] | [action: 'resume'] | [action: 'cancel'] | [action: 'retry' | 'rebuild', itemId: string, acknowledgedFailureAt?: string]

export function BatchManifest({ batch, busy = false, cancelling = false, onCancelDiscovery, onAction, onClose, onUpdated, onDelete }: {
  batch: ZjwBatchDto
  onUpdated?: (batch: ZjwBatchDto) => void
  busy?: boolean
  cancelling?: boolean
  onCancelDiscovery: () => void
  onAction: (...args: BatchActionArgs) => void
  onClose: () => void
  onDelete?: () => void
}) {
  const [refreshOpen, setRefreshOpen] = useState(false)
  const canRefresh = batch.status === 'completed' && ['idle', 'paused'].includes(batch.execution_status ?? '')
  const actionsDisabled = busy || refreshOpen
  const items = batch.items ?? []
  const counts = batch.counts ?? {}
  const failedCurrentItem = batch.execution_status === 'paused' && batch.current_item?.status === 'failed'
    && !items.some((item) => item.id === batch.current_item?.id && item.status === 'failed')
    ? batch.current_item : null
  const primaryButtonClass = 'rounded-lg bg-slate-900 px-3.5 py-2 text-sm font-medium text-white shadow-2xs transition-colors hover:bg-slate-800 disabled:opacity-50'
  const secondaryButtonClass = 'rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm font-medium text-slate-700 transition-colors hover:bg-slate-50 disabled:opacity-50'
  const dangerButtonClass = 'rounded-lg border border-rose-200 bg-white px-3 py-2 text-sm font-medium text-rose-700 transition-colors hover:bg-rose-50 disabled:opacity-50'
  const totalCount = Object.keys(counts).length ? Object.values(counts).reduce((sum, count) => sum + count, 0) : batch.discovered
  function retryButton(item: ZjwBatchItemDto) {
    const rebuild = needsRebuild(item)
    const needsConfirmation = !rebuild && (item.error_detail?.retryable === false ||
      ['ZJW_SOURCE_RESTRICTED', 'ZJW_RATE_LIMITED', 'ZJW_VISION_RESULT_UNKNOWN', 'ZJW_COOKIE_UNAVAILABLE'].includes(item.error_code ?? ''))
    function retry() {
      if (!needsConfirmation) return onAction(rebuild ? 'rebuild' : 'retry', item.id)
      if (!item.updated_at) return
      if (window.confirm('已核对来源访问权限、失败原因和上次模型回执？重新处理可能产生额外费用。')) {
        onAction('retry', item.id, item.updated_at)
      }
    }
    return (
      <button type="button" className={secondaryButtonClass} disabled={actionsDisabled || (needsConfirmation && !item.updated_at)}
        aria-describedby={rebuild ? `rebuild-${item.id}` : undefined} onClick={retry}>
        {rebuild ? '重建并重试' : needsConfirmation ? '核对后重试' : '重试'}
      </button>
    )
  }

  return (
    <section aria-label="采集批次清单" className="card-elevated space-y-4 rounded-xl border border-slate-200 bg-white p-5">
      <header className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-100 pb-3">
        <div className="flex flex-wrap items-center gap-2.5">
          <h2 className="text-base font-semibold text-slate-950">{batchStatusLabel(batch)}</h2>
          <span className="rounded-full bg-slate-100 px-2.5 py-0.5 text-xs font-medium text-slate-700">总试卷数：{totalCount}</span>
        </div>
        <button type="button" onClick={onClose} className={secondaryButtonClass}>关闭批次</button>
      </header>
      <DiscoveryProgress batch={batch} cancelling={cancelling} disabled={actionsDisabled} onCancel={onCancelDiscovery} />
      <dl className="grid grid-cols-3 gap-2 sm:grid-cols-5 lg:grid-cols-10">
        {Object.entries(labels).map(([status, label]) => {
          const count = counts[status] ?? 0
          const tone = count > 0 ? (COUNT_TONES[status] ?? 'border-slate-300 bg-white text-slate-900') : 'border-slate-100 bg-slate-50/70 text-slate-400'
          return (
            <div key={status} className={`rounded-lg border px-2.5 py-2 ${tone}`}>
              <dt className="text-[11px] font-medium">{label}</dt>
              <dd className="mt-0.5 text-base font-semibold tabular-nums">{count}</dd>
            </div>
          )
        })}
      </dl>
      {batch.current_item ? (
        <p className="rounded-lg bg-slate-50 px-3 py-2 text-sm text-slate-700">
          当前处理项：{batch.current_item.paper_title || batch.current_item.source_url}
        </p>
      ) : null}
      {failedCurrentItem ? (
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-rose-200 bg-rose-50/70 p-3 text-sm">
          <p className="text-rose-800">{failureDetails(failedCurrentItem, true)}</p>
          {retryButton(failedCurrentItem)}
        </div>
      ) : null}
      {batch.execution_error ? (
        <p role="alert" className="rounded-lg border border-rose-200 bg-rose-50/80 px-3.5 py-2.5 text-sm text-rose-800">
          {errorMessage(batch.execution_error, typeof batch.execution_error.error_code === 'string' ? batch.execution_error.error_code : null) || String(batch.execution_error.error_code ?? '批次处理失败')}
        </p>
      ) : null}
      {items.length > 0 ? (
        <ol className="max-h-80 space-y-2 overflow-auto">
          {items.map((item) => (
            <li
              key={item.id}
              className={`rounded-lg border p-3 text-sm ${
                item.status === 'failed'
                  ? 'border-rose-200 bg-rose-50/50'
                  : 'border-slate-200/70 bg-slate-50/60'
              }`}
            >
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="min-w-0 flex-1 break-words font-medium text-slate-800">
                  {item.source_order}. {item.paper_title || item.source_url} · {labels[item.status] ?? item.status}
                </span>
                <div className="flex shrink-0 items-center gap-2">
                  {item.job_id ? (
                    <Link
                      href={`/imports?job=${encodeURIComponent(item.job_id)}`}
                      className="rounded-md border border-indigo-200 bg-white px-2.5 py-1 text-xs font-medium text-indigo-700 hover:bg-indigo-50"
                    >
                      查看任务
                    </Link>
                  ) : null}
                  {item.status === 'failed' && batch.execution_status === 'paused' ? retryButton(item) : null}
                </div>
              </div>
              {item.status === 'failed' ? (
                <p className="mt-1.5 text-xs text-rose-700">
                  {failureDetails(item, batch.execution_status === 'paused')}
                </p>
              ) : null}
            </li>
          ))}
        </ol>
      ) : null}
      {batch.items_truncated ? <p className="text-xs text-amber-800">仅展示前 200 项；状态计数包含整个批次。</p> : null}
      {refreshOpen && canRefresh ? <BatchConfigRefresh key={batch.batch_id} batchId={batch.batch_id}
        onUpdated={(next) => onUpdated?.(next)} onClose={() => setRefreshOpen(false)} /> : null}
      <div className="flex flex-wrap items-center gap-2 border-t border-slate-100 pt-3">
        {batch.execution_status === 'idle' && batch.status !== 'cancelled' ? <button type="button" className={primaryButtonClass} disabled={actionsDisabled || batch.status !== 'completed'} onClick={() => onAction('start')}>开始处理</button> : null}
        {batch.execution_status === 'paused' ? <button type="button" className={primaryButtonClass} disabled={actionsDisabled} onClick={() => onAction('resume')}>继续处理</button> : null}
        {canRefresh ? <button type="button" className={secondaryButtonClass} disabled={actionsDisabled} onClick={() => setRefreshOpen(true)}>刷新未开始条目的配置</button> : null}
        {batch.execution_status === 'running' || batch.execution_status === 'paused' ? <button type="button" className={dangerButtonClass} disabled={actionsDisabled} onClick={() => onAction('cancel')}>取消处理</button> : null}
        {isBatchCancelled(batch) && onDelete ? <button type="button" className={dangerButtonClass} disabled={actionsDisabled} onClick={onDelete}>删除批次</button> : null}
      </div>
    </section>
  )
}
