/** 配图比对只复用候选已授权、解码成功的 Blob；不根据相似度或页序自动选择保留图。 */
import { useEffect, useRef, useState } from 'react'

export interface ReviewFigure {
  key: string
  index: number
  artifactId: string
  path: string
  role: 'stem' | 'solution' | null
  optionLabel: string | null
  caption: string
  page: number | undefined
  duplicateOf: string | null
  excluded?: boolean
}

function sourceName(figure: ReviewFigure) {
  const role = figure.optionLabel ? `选项 ${figure.optionLabel}` : figure.role === 'stem' ? '题干' : figure.role === 'solution' ? '解析' : '未分类'
  return [figure.caption, role, figure.page && `第 ${figure.page} 页`].filter(Boolean).join(' · ')
}

/** 比对允许查看其他原图，排除时只接受归属明确且不丢失选项身份的保留图。 */
export function duplicateTargetProblem(figure: ReviewFigure, kept: ReviewFigure) {
  if (!figure.role) return '请先确认待核对图的归属。'
  if (!kept.role) return '请先确认保留图的归属。'
  if (figure.optionLabel && (kept.role !== 'stem' || kept.optionLabel !== figure.optionLabel)) {
    return `这张图属于选项 ${figure.optionLabel}，只能保留同一选项的题干图。`
  }
  if (!figure.optionLabel && kept.optionLabel) return '普通配图不能使用选项图作为保留图。'
  if (figure.role === 'stem' && kept.role !== 'stem') return '排除题干图时必须保留同一归属的题干图。'
  return null
}

export function FigureComparison({
  figure, alternatives, urls, disabled, blockReason, mark, referenceId, onClose, onExclude,
}: {
  figure: ReviewFigure
  alternatives: ReviewFigure[]
  urls: Record<string, string>
  disabled: boolean
  blockReason: string | null
  mark: boolean
  referenceId?: string
  onClose: () => void
  onExclude: (keptId: string, reason: string) => void
}) {
  const dialog = useRef<HTMLDialogElement>(null)
  const [target, setTarget] = useState(figure.duplicateOf ?? referenceId ?? '')
  const [zoom, setZoom] = useState(100)
  const [confirmed, setConfirmed] = useState(false)
  const [reason, setReason] = useState('')
  const kept = alternatives.find((entry) => entry.artifactId === target)
  const problem = blockReason || (kept && duplicateTargetProblem(figure, kept))

  useEffect(() => {
    const element = dialog.current
    element?.showModal()
    if (mark) element?.querySelector('select')?.focus()
    return () => element?.close()
  }, [mark])

  return (
    <dialog
      ref={dialog} aria-labelledby="compare-figure-title"
      className="m-auto max-h-[92dvh] w-[min(96vw,66rem)] max-w-none overflow-y-auto rounded-xl p-5 shadow-xl backdrop:bg-slate-950/60"
      onCancel={(event) => { event.preventDefault(); onClose() }}
      onKeyDown={(event) => event.stopPropagation()}
    >
      <header className="flex items-center justify-between gap-2">
        <h2 id="compare-figure-title" className="text-base font-semibold">{mark ? '标记为重复图' : '对比原图'}</h2>
        <button type="button" className="rounded-md border border-slate-300 px-3 py-1.5 text-sm" onClick={onClose}>关闭</button>
      </header>
      {!figure.duplicateOf ? (
        <label className="mt-3 flex flex-wrap items-center gap-2 text-sm">
          选择保留图
          <select value={target} disabled={disabled} className="max-w-full rounded border border-slate-300 p-2"
            onChange={(event) => { setTarget(event.target.value); setConfirmed(false); setReason('') }}>
            <option value="">选择一张同题原图</option>
            {alternatives.map((entry) => <option key={entry.key} value={entry.artifactId}>{sourceName(entry)}</option>)}
          </select>
        </label>
      ) : null}
      {referenceId && !figure.duplicateOf ? (
        <p className="mt-2 text-xs text-amber-800">这是待核对的图对，两图均已保留。请自行确认保留图和新增标注。</p>
      ) : null}
      <div role="group" aria-label="同步缩放" className="mt-3 flex flex-wrap items-center gap-2 text-xs">
        <span className="text-slate-600">同步缩放</span>
        <button type="button" aria-label="缩小两图" disabled={zoom <= 100} onClick={() => setZoom(zoom - 50)}
          className="rounded border border-slate-300 px-2 py-1.5 disabled:opacity-50">缩小</button>
        <span aria-live="polite" className="w-10 text-center tabular-nums">{zoom}%</span>
        <button type="button" aria-label="放大两图" disabled={zoom >= 300} onClick={() => setZoom(zoom + 50)}
          className="rounded border border-slate-300 px-2 py-1.5 disabled:opacity-50">放大</button>
        <button type="button" disabled={zoom === 100} onClick={() => setZoom(100)}
          className="px-1 py-1.5 text-indigo-700 disabled:opacity-50">适合窗口</button>
      </div>
      <div className="my-3 grid gap-3 sm:grid-cols-2">
        {[figure, kept].map((entry, index) => (
          <figure key={index} className="min-w-0 rounded-lg border border-slate-200 p-3">
            <figcaption className="mb-2 text-sm font-medium text-slate-800">
              {index === 0 ? (figure.duplicateOf ? '已排除' : '待核对') : '保留图'}{entry && `：${sourceName(entry)}`}
            </figcaption>
            {entry && urls[entry.artifactId] ? (
              <div key={entry.key} className="max-h-[48dvh] overflow-auto overscroll-contain rounded" tabIndex={zoom > 100 ? 0 : undefined}>
                {/* eslint-disable-next-line @next/next/no-img-element -- 只展示同一候选已解码的认证 Blob。 */}
                <img src={urls[entry.artifactId]} alt={sourceName(entry)} className="max-w-none object-contain"
                  style={{ width: `${zoom}%`, maxHeight: `${48 * zoom / 100}dvh` }} />
              </div>
            ) : <p className="grid min-h-32 place-items-center text-sm text-slate-500">请选择保留图</p>}
          </figure>
        ))}
      </div>
      {!figure.duplicateOf && (problem ? <p role="status" className="rounded-lg bg-amber-50 p-3 text-sm text-amber-900">{problem}</p> : (
        <div className="space-y-3 text-sm">
          <label className="grid gap-1">
            排除理由
            <input value={reason} maxLength={1000} disabled={!kept || disabled} onChange={(event) => setReason(event.target.value)}
              className="rounded-md border border-slate-300 p-2" placeholder="例如：解析开头重复印刷了题干原图" />
          </label>
          <label className="flex items-start gap-2">
            <input type="checkbox" className="mt-1" checked={confirmed} disabled={!kept || disabled} onChange={(event) => setConfirmed(event.target.checked)} />
            已对照两图，确认待核对图没有新增辅助线、文字、坐标或其他信息。
          </label>
          <footer className="flex flex-wrap items-center justify-between gap-3">
            <p className="text-xs text-slate-600">只排除重复展示，保留原始图片。保存修改后生效。</p>
            <button type="button" disabled={disabled || !kept || !confirmed || !reason.trim()}
              onClick={() => { if (kept) onExclude(kept.artifactId, reason.trim()) }}
              className="rounded-lg bg-slate-900 px-4 py-2 font-medium text-white disabled:opacity-50">标记为重复图</button>
          </footer>
        </div>
      ))}
    </dialog>
  )
}
