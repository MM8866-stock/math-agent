/** 逐题人工复核：本地文件只作为建议，图片、权限及落库裁决始终来自同源服务。 */
import { useRef, useState } from 'react'
import { ConfirmDialog } from '@/components/ConfirmDialog'
import { API_BASE_URL, getSourceComparison, submitReprintSheet, type ReviewContextDto, type ReprintReceipt } from '@/lib/api'
import { paperReviewError, PaperReviewProblem } from './paperReviewErrors'
import { readReprintSheet } from './reprintSheet'
import { sourceReviewMode } from './sourceReview'

type Sheet = ReturnType<typeof readReprintSheet>
type Props = { context: ReviewContextDto; disabled: boolean; onChanged: (message: string) => void }

export function ReprintReview({ context, disabled, onChanged }: Props) {
  const file = useRef<HTMLInputElement>(null)
  const paste = useRef<HTMLTextAreaElement>(null)
  const sending = useRef(false)
  const [busy, setBusy] = useState(false)
  const [review, setReview] = useState<Sheet | null>(null)
  const [receipt, setReceipt] = useState<ReprintReceipt | null>(null)
  const [error, setError] = useState('')
  const [states, setStates] = useState<Record<string, 'loaded' | 'failed'>>({})
  const [checked, setChecked] = useState<Record<string, boolean>>({})
  const c = context.candidate
  if (context.formal_question || context.relation_id || !['approved', 'review_required'].includes(c.status)
    || c.split_evidence?.pipeline_version !== 'mineru-region-v1' || c.split_evidence.source_type === 'pdf_manual'
    || c.recognition_review || sourceReviewMode(c) !== 'confirmed' || (c.figures?.length ?? 0) < 2) return null

  const load = async (selected?: File) => {
    if (!selected || busy || disabled) return
    setBusy(true)
    setError('')
    setStates({})
    setChecked({})
    try {
      if (!/\.json$/i.test(selected.name) || selected.size > 1024 * 1024) throw new PaperReviewProblem('请选择不超过 1 MB 的单题 JSON 核对单。')
      const body = await selected.text()
      if (paste.current) {
        paste.current.value = ''
        paste.current.closest('details')?.removeAttribute('open')
      }
      const comparison = await getSourceComparison(c.id)
      setReview(readReprintSheet(body, context, comparison))
    } catch (cause) { setError(paperReviewError(cause)) } finally { setBusy(false) }
  }

  const restore = review && 'restore_event_id' in review.sheet
  const action = restore ? '恢复' : '排除'
  const ready = Boolean(review && review.preview.every(({ source, kept }) =>
    checked[source.key] && states[source.artifactId] === 'loaded' && states[kept.artifactId] === 'loaded'))
  const result = receipt ? `${receipt.replayed ? '已核实之前提交的结果' : `已${action}本题重复图`}，当前已排除 ${receipt.excluded} 张。本题待复审，未自动批准。` : ''
  const close = () => {
    if (sending.current) return
    setReview(null)
    setReceipt(null)
    if (receipt) onChanged(result)
  }
  const downloadRestore = (saved: ReprintReceipt) => {
    const json = JSON.stringify({ ...saved.next_scope, restore_event_id: saved.event_id, confirmed: false }, null, 2)
    const url = URL.createObjectURL(new Blob([json], { type: 'application/json' }))
    const link = document.createElement('a')
    link.href = url
    link.download = `reprint-restore-v${saved.next_scope.version}.json`
    link.click()
    window.setTimeout(() => URL.revokeObjectURL(url), 1000)
  }
  const submit = async () => {
    if (receipt) return close()
    if (!review || disabled || busy || sending.current || !ready) return
    sending.current = true
    setBusy(true)
    try {
      const saved = await submitReprintSheet(c.id, review.sheet)
      setReceipt(saved)
    } catch (cause) {
      setReview(null)
      setError(`操作未确认，不会自动重试。${paperReviewError(cause)} 请刷新后核对。`)
    } finally {
      sending.current = false
      setBusy(false)
    }
  }

  return <div className="min-w-0 text-sm">
    <input type="file" ref={file} aria-label="单题核对单文件" hidden accept=".json,application/json" onChange={(event) => {
      void load(event.currentTarget.files?.[0])
      event.currentTarget.value = ''
    }} />
    <button type="button" className="rounded-lg border border-slate-300 bg-white px-3 py-2 font-medium disabled:opacity-50"
      disabled={disabled || busy} onClick={() => file.current?.click()}>{busy && !review ? '正在核对材料…' : '载入配图核对单'}</button>
    <details className="mt-1 text-xs text-slate-600">
      <summary className="cursor-pointer">无法选择文件？粘贴核对单</summary>
      <textarea ref={paste} aria-label="核对单 JSON" rows={4} maxLength={1048576} autoComplete="off" spellCheck={false}
        disabled={busy || disabled} className="mt-2 block w-full min-w-0 rounded-lg border border-slate-300 p-2" />
      <button type="button" disabled={busy || disabled} className="mt-2 rounded border border-slate-300 bg-white px-3 py-2 font-medium"
        onClick={() => void load(new File([paste.current?.value ?? ''], 'review.json', { type: 'application/json' }))}>预览单题核对单</button>
    </details>
    {error ? <p role="alert" className="mt-2 text-red-800">{error}</p> : null}
    {review ? <ConfirmDialog open title={`第 ${c.question_no ?? '当前'} 题 · ${action}重复图`}
      description={receipt ? result : `《${context.paper.paper_title}》 · 版本 ${c.version}。仅处理本题，原始图片不删除。原审核通过凭证将失效，须重新审核。仅限任务创建人或管理员提交。`}
      confirmLabel={receipt ? '查看结果' : `确认${action}并退回待审`} busy={busy}
      confirmDisabled={!receipt && (disabled || !ready)} onCancel={close} onConfirm={submit}>
      {receipt ? (receipt.action === 'review.reprints_applied' ? <button type="button" className="mt-4 inline-block text-indigo-700 underline"
        onClick={() => downloadRestore(receipt)}>下载本次恢复单（仅在本题版本未变时可用）</button> : null) : review.preview.map(({ source, kept, reason, evidence }) => (
        <fieldset key={source.key} className="mt-4 min-w-0 space-y-2 rounded-lg border border-slate-200 p-3 text-sm">
          <div className="grid gap-3 sm:grid-cols-2">
            {[source, kept].map((f) => {
              const title = `${f === kept ? '保留图' : restore ? '当前已排除' : '拟排除'}：${f.caption} · 第 ${f.page} 页`
              return <figure key={f.key}>
                <figcaption className="mb-2 font-semibold">{title}</figcaption>
                {/* eslint-disable-next-line @next/next/no-img-element -- 路径仅来自本题后端记录，不读取核对单中的地址。 */}
                <img alt={title} className="max-h-80 w-full object-contain" src={`${API_BASE_URL}/question-candidates/${encodeURIComponent(c.id)}/figures/${encodeURIComponent(f.artifactId)}`}
                  onLoad={() => setStates((v) => ({ ...v, [f.artifactId]: 'loaded' }))}
                  onError={() => setStates((v) => ({ ...v, [f.artifactId]: 'failed' }))} />
                {states[f.artifactId] === 'failed' ? <p role="alert" className="text-red-800">原图加载失败，请返回并重新载入核对单。</p> : null}
              </figure>
            })}
          </div>
          <p className="break-words">理由：{reason}</p><p className="break-words text-slate-600">核对依据：{evidence}</p>
          <label className="flex items-start gap-2 font-medium">
            <input type="checkbox" className="mt-1" disabled={busy || states[source.artifactId] !== 'loaded' || states[kept.artifactId] !== 'loaded'}
              checked={Boolean(checked[source.key])} onChange={(e) => setChecked({ ...checked, [source.key]: e.target.checked })} />
            {restore ? '已核对当前图对，确认按本次审计记录恢复。' : '已核对两图，拟排除图没有新增辅助线、文字或其他信息。'}
          </label>
        </fieldset>
      ))}
    </ConfirmDialog> : null}
  </div>
}
