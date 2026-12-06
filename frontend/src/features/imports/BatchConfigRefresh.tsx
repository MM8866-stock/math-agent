'use client'

import { useEffect, useRef, useState } from 'react'
import {
  previewZjwBatchConfigRefresh, refreshZjwBatchConfig,
  type BatchConfigRefreshPreview, type ZjwBatchDto,
} from '@/lib/api'
import { toErrorView } from '@/lib/view-models/errors'
import { ExecutionConfigComparison } from './ExecutionConfig'

/** 读取预览和保存分离；任何失败后必须重新预览，不能自动重放写请求。 */
export function BatchConfigRefresh({ batchId, onUpdated, onClose }: {
  batchId: string
  onUpdated: (batch: ZjwBatchDto) => void
  onClose: () => void
}) {
  const [preview, setPreview] = useState<BatchConfigRefreshPreview | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [reload, setReload] = useState(0)
  const [includeFailed, setIncludeFailed] = useState(false)
  const busy = useRef(false)
  const live = useRef(true)
  useEffect(() => {
    live.current = true
    return () => { live.current = false }
  }, [])
  useEffect(() => {
    let cancelled = false
    previewZjwBatchConfigRefresh(batchId, includeFailed).then((next) => {
      if (!cancelled) setPreview(next)
    }).catch((cause) => {
      if (!cancelled) setError(`读取配置预览失败：${toErrorView(cause).message}`)
    }).finally(() => { if (!cancelled) setLoading(false) })
    return () => { cancelled = true }
  }, [batchId, reload, includeFailed])
  const confirm = async () => {
    if (busy.current || !preview?.current || !preview.confirmation_token || !preview.eligible_count) return
    busy.current = true
    setSaving(true)
    setError(null)
    try {
      const batch = await refreshZjwBatchConfig(batchId, preview)
      if (live.current) { onUpdated(batch); onClose() }
    } catch (cause) {
      if (live.current) {
        setPreview(null)
        setError(`保存未确认：${toErrorView(cause).message} 请重新读取预览核对，不会自动重试保存。`)
      }
    } finally {
      busy.current = false
      if (live.current) setSaving(false)
    }
  }
  const button = 'rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm disabled:opacity-50'
  return <section role="dialog" aria-label="刷新批次执行配置" className="space-y-3 rounded-xl border border-blue-200 bg-blue-50/40 p-4">
    <h3 className="font-semibold">刷新尚未开始条目的执行配置</h3>
    <p className="text-sm">默认仅影响从未开始的排队条目；已开始和已完成的任务保持原配置。勾选后可一并刷新失败条目，使重试使用当前配置；刷新本身不会重试或开始批次。</p>
    <p className="text-sm">本操作只保存配置快照并记入审计，不调用模型，不会自动开始或继续批次。来源版本、审核方式及采集等待策略不变。</p>
    {loading ? <p role="status">正在读取配置预览…</p> : null}
    {error ? <p role="alert" className="text-sm text-red-700">{error}</p> : null}
    {preview ? <>
      {preview.failed_count > 0 ? <label className="flex items-center gap-2 text-sm">
        <input type="checkbox" checked={includeFailed} disabled={saving} onChange={(event) => {
          setPreview(null); setError(null); setLoading(true); setIncludeFailed(event.target.checked)
        }} />
        同时刷新 {preview.failed_count} 个失败条目（重试时使用当前配置）
      </label> : null}
      <p className="text-sm font-medium">{preview.include_failed
        ? `将更新 ${preview.eligible_count} 个条目（含失败条目）`
        : `将更新 ${preview.eligible_count} 个尚未开始的条目`}</p>
      {preview.current_error ? <p role="alert" className="text-sm text-amber-800">当前配置不可用：{preview.current_error}</p> : null}
      <ExecutionConfigComparison original={preview.original} current={preview.current} />
    </> : null}
    <div className="flex flex-wrap gap-2">
      <button type="button" className={button} disabled={saving} onClick={onClose}>取消刷新</button>
      <button type="button" className={button} disabled={loading || saving} onClick={() => {
        setPreview(null); setError(null); setLoading(true); setReload((value) => value + 1)
      }}>重新读取预览</button>
      <button type="button" className={button} disabled={loading || saving || !preview?.current || !preview.confirmation_token || !preview.eligible_count} onClick={() => void confirm()}>
        {saving ? '正在保存…' : '确认刷新配置（不继续处理）'}
      </button>
    </div>
  </section>
}
