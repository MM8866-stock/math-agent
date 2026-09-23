'use client'

import { useId, useState } from 'react'
import { reprocessImport, type ImportJobDto } from '@/lib/api'
import { toErrorView } from '@/lib/view-models/errors'
import { SplitStrategySelector, useSplitSelection } from './SplitStrategySelector'

export function ReprocessDialog({ jobId, mode, onClose, onSubmitted }: {
  jobId: string; mode: 'reparse' | 'resplit'; onClose: () => void;
  onSubmitted: (job: ImportJobDto) => void | Promise<void>
}) {
  const titleId = useId()
  const selection = useSplitSelection(true)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const label = mode === 'resplit' ? '重新切题' : '重新解析'
  const submit = async () => {
    if (busy || !selection.ready) return
    setBusy(true)
    setError(null)
    try {
      const job = await reprocessImport(jobId, { mode, ...selection.payload })
      await onSubmitted(job)
      onClose()
    } catch (cause) {
      if (toErrorView(cause).conflict && selection.strategy === 'llm') {
        setError('切题模型版本已变化，请核对新配置并重新确认费用。')
        await selection.refresh()
      } else setError(toErrorView(cause).message)
    } finally { setBusy(false) }
  }
  return <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/45 p-4">
    <section role="dialog" aria-modal="true" aria-labelledby={titleId} className="max-h-[92vh] w-full max-w-xl space-y-4 overflow-y-auto rounded-2xl bg-white p-6 shadow-xl">
      <h2 id={titleId} className="text-lg font-semibold">{label}？</h2>
      <p className="text-sm text-slate-600">{mode === 'resplit' ? '复用已有 Markdown，新任务将保留旧结果。' : '重新调用 MinerU，完成后重建后续处理结果。'}</p>
      <SplitStrategySelector selection={selection} disabled={busy} />
      {error ? <p role="alert" className="text-sm text-red-700">{error}</p> : null}
      <div className="flex justify-end gap-3"><button type="button" disabled={busy} onClick={onClose} className="rounded-lg border px-4 py-2 text-sm">返回</button>
        <button type="button" disabled={busy || !selection.ready} onClick={() => void submit()} className="rounded-lg bg-slate-950 px-4 py-2 text-sm text-white disabled:opacity-50">{busy ? '提交中' : `确认${label}`}</button></div>
    </section>
  </div>
}
