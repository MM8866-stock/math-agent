// 模块职责：前端业务功能模块（frontend/src/features/imports/ReprocessDialog.tsx）。
/**
 * 模块职责：重新解析 / 重新切题的确认弹窗，负责流程选择与提交。
 */

'use client'

import { useEffect, useId, useState } from 'react'
import { getRecognitionOptions, reprocessImport, type ImportJobDto, type RecognitionOptionsDto } from '@/lib/api'
import { toErrorView } from '@/lib/view-models/errors'
import { MINERU_REGION_SELECTION, MineruRegionChoice, mineruRegionAvailable } from './MineruRegionChoice'

/** 渲染重新处理弹窗：选择是否改走新版流程，提交后把新任务回传给调用方。 */
export function ReprocessDialog({ jobId, mode, parentPipeline, onClose, onSubmitted }: {
  jobId: string; mode: 'reparse' | 'resplit'; parentPipeline?: string; onClose: () => void
  onSubmitted: (job: ImportJobDto) => void | Promise<void>
}) {
  const titleId = useId()
  const [options, setOptions] = useState<RecognitionOptionsDto | null>(null)
  const [useMineruRegion, setUseMineruRegion] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const label = mode === 'resplit' ? '重新切题' : '重新解析'
  // 新版任务没有可复用的 Markdown 中间态，因此不支持按 Markdown 重新切题。
  const unsupported = mode === 'resplit' && parentPipeline === 'mineru-region-v1'
  const ready = !unsupported && (!useMineruRegion || mineruRegionAvailable(options?.mineru_region))

  useEffect(() => {
    if (mode !== 'reparse') return
    let cancelled = false
    getRecognitionOptions().then((next) => {
      if (!cancelled) setOptions(next)
    }).catch(() => {
      if (!cancelled) setError('读取配置失败，新版入口保持禁用；仍可按父任务约定重新处理。')
    })
    return () => { cancelled = true }
  }, [mode])

  const submit = async () => {
    if (busy || !ready) return
    setBusy(true)
    setError(null)
    try {
      // 不指定版本时由服务端保留父快照语义；新版只允许显式 reparse。
      const job = await reprocessImport(jobId, { mode, ...(useMineruRegion ? MINERU_REGION_SELECTION : {}) })
      await onSubmitted(job)
      onClose()
    } catch (cause) {
      setError(toErrorView(cause).message)
    } finally { setBusy(false) }
  }
  return <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/45 p-4">
    <section role="dialog" aria-modal="true" aria-labelledby={titleId} className="max-h-[92vh] w-full max-w-xl space-y-4 overflow-y-auto rounded-2xl bg-white p-6 shadow-xl">
      <h2 id={titleId} className="text-lg font-semibold">{label}？</h2>
      <p className="text-sm text-slate-600">{mode === 'resplit' ? '复用已有 Markdown，新任务将保留旧结果。' : '将创建新的处理任务并重新解析，保留旧结果；不会直接正式入库。'}</p>
      {mode === 'reparse' ? <MineruRegionChoice option={options?.mineru_region} selected={useMineruRegion} onChange={setUseMineruRegion} disabled={busy} reprocess /> : null}
      {unsupported ? <p role="alert" className="text-sm text-amber-800">新版导入不能通过 Markdown 重新切题，请显式重新解析。</p> : null}
      {error ? <p role="alert" className="text-sm text-red-700">{error}</p> : null}
      <div className="flex justify-end gap-3"><button type="button" disabled={busy} onClick={onClose} className="rounded-lg border px-4 py-2 text-sm">返回</button>
        <button type="button" disabled={busy || !ready} onClick={() => void submit()} className="rounded-lg bg-slate-950 px-4 py-2 text-sm text-white disabled:opacity-50">{busy ? '提交中' : `确认${label}`}</button></div>
    </section>
  </div>
}
