'use client'

import { useEffect, useState } from 'react'
import { getRecognitionReviewAsset, type RecognitionAssetDto, getRecognitionReview, type RecognitionReviewDetailDto, type RecognitionReviewSummaryDto, type RecognitionEvidenceDto } from '@/lib/api'
import { toErrorView } from '@/lib/view-models/errors'
import { probeImageDecodes } from './sourceReview'

const RECHECK_LABELS = {
  not_needed: '未触发视觉复核', claimed: '一次视觉复核处理中', succeeded: '一次视觉复核已返回建议',
  uncertain: '复核不确定，待人工核对', failed: '一次视觉复核失败', outcome_unknown: '一次视觉复核结果未知',
} as const

export function RecognitionStatus({ review }: { review?: RecognitionReviewSummaryDto | null }) {
  if (!review) return null
  const incomplete = review.comparison_status !== 'agreed' && review.comparison_status !== 'conflicted'
  const uncertain = ['uncertain', 'failed', 'outcome_unknown', 'claimed'].includes(review.recheck_status)
  const label = incomplete ? '未完成核验' : review.comparison_status === 'conflicted' ? '两路不一致' : '两路一致'
  return <span className={`inline-flex flex-wrap gap-1 rounded-md px-2 py-1 text-xs ${incomplete || uncertain || review.comparison_status === 'conflicted' ? 'bg-amber-50 text-amber-900' : 'bg-slate-100 text-slate-700'}`}>
    {label}{uncertain ? ` · ${RECHECK_LABELS[review.recheck_status]}` : ''} · 待人工核对
  </span>
}

/** 原始输出仅按纯文本呈现，不执行模型输出 HTML，也不使用模型提供的资产地址。 */
function Original({ value }: { value: unknown }) {
  return <pre className="mt-2 max-h-96 overflow-auto whitespace-pre-wrap break-all rounded-lg bg-slate-50 p-3 text-xs leading-6">{value == null ? '未保存原文' : typeof value === 'string' ? value : JSON.stringify(value, null, 2)}</pre>
}
const summaryClass = 'cursor-pointer rounded px-1 py-2 text-sm font-medium hover:bg-slate-50 active:bg-slate-100 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-slate-700'
function Timing({ value }: { value: RecognitionEvidenceDto | null }) {
  return <p className="mt-2 break-words text-xs text-slate-600">耗时：{typeof value?.seconds === 'number' && Number.isFinite(value.seconds) ? `${value.seconds.toFixed(2)} 秒` : '未记录'}{value?.error ? ` · 错误：${value.error}` : ''}</p>
}

export function RecognitionReview({ candidateId, version, review }: { candidateId: string; version: number; review: RecognitionReviewSummaryDto }) {
  const [open, setOpen] = useState(false)
  const [attempt, setAttempt] = useState(0)
  const [loaded, setLoaded] = useState<{ key: string; data?: RecognitionReviewDetailDto; error?: string } | null>(null)
  const key = `${candidateId}:${version}:${attempt}`
  useEffect(() => {
    if (!open) return
    const controller = new AbortController()
    void getRecognitionReview(candidateId, controller.signal).then((data) => {
      if (controller.signal.aborted) return
      if (data.candidate_version !== version) {
        setLoaded({ key, error: '候选版本已变化，证据与当前编辑版本不一致。请先保留编辑内容，再重新打开此题。' })
        return
      }
      setLoaded({ key, data })
    }).catch((error) => {
      if (!controller.signal.aborted) setLoaded({ key, error: toErrorView(error).message })
    })
    return () => controller.abort()
  }, [candidateId, version, open, key])
  const current = loaded?.key === key ? loaded : null
  const detail = current?.data
  return <section aria-label="双路识别核验" className="mt-4 min-w-0 space-y-2 rounded-lg border border-slate-200 p-3">
    <RecognitionStatus review={review} />
    <p className="text-sm text-slate-800">{RECHECK_LABELS[review.recheck_status] ?? '复核状态未知'}；未解决 {review.unresolved_count} 项。</p>
    <p className="text-xs leading-6 text-slate-600">下方内容为可编辑建议{review.suggestion_source ? `（来源：${{ a: 'A 独立视觉识别', b: 'B 文本整理', recheck: '一次视觉复核' }[review.suggestion_source]}）` : '，当前没有可用的识别建议，请对照原图补齐'}。一致或复核成功都不代表正确，仍需人工确认。复核最多发起一次，不自动重试；原图见「确认材料对照」。</p>
    <details onToggle={(event) => setOpen(event.currentTarget.open)}>
      <summary className={summaryClass}>识别证据：A/B 原文、MinerU、冲突与耗时</summary>
      {open && !current ? <p role="status" className="py-3 text-sm text-slate-500">正在加载识别证据…</p> : null}
      {current?.error ? <div role="alert" className="py-3 text-sm text-red-700">{current.error}<button type="button" onClick={() => setAttempt((value) => value + 1)} className={`${summaryClass} ml-2 underline`}>重新读取证据</button></div> : null}
      {detail ? <div className="min-w-0 space-y-3">
        <p className="text-xs text-slate-500">只读证据不会覆盖当前编辑；重新读取不会再次调用识别或复核模型。</p>
        {(['a', 'b'] as const).map((side) => <details key={side}>
          <summary className={summaryClass}>{side === 'a' ? 'A · 独立视觉识别原文' : 'B · 文本整理原文'}</summary>
          <Timing value={detail[side]} />
          <Original value={detail[side].original?.raw ?? detail[side].result} />
        </details>)}
        <details><summary className={summaryClass}>MinerU 原文</summary><Original value={detail.b.original?.markdown} /></details>
        {detail.b.assets?.length ? <RecognitionAssets candidateId={candidateId} assets={detail.b.assets} /> : null}
        <details><summary className={summaryClass}>冲突清单与比较依据</summary>
          <Timing value={detail.comparison} />
          {detail.comparison?.conflicts?.length ? detail.comparison.conflicts.map((conflict) => <article key={conflict.id} className="mt-2 min-w-0 rounded-lg border border-amber-200 p-3">
            <h4 className="break-all text-sm font-medium">{conflict.field} · {conflict.id}</h4>
            {(['a', 'b'] as const).map((side) => <div key={side} className="min-w-0"><p className="mt-2 text-xs text-slate-600">{side.toUpperCase()} 原文位置 [{conflict[side].start}, {conflict[side].end})</p><Original value={conflict[side].text} /></div>)}
          </article>) : <p className="text-sm text-slate-600">未记录冲突项；这不代表已完成核验，请以上方核验状态为准。</p>}
          <details><summary className={summaryClass}>比较原始响应</summary><Original value={detail.comparison?.original} /></details>
        </details>
        <details><summary className={summaryClass}>一次视觉复核说明</summary>
          <Timing value={detail.recheck} />
          <p className="mt-2 text-xs text-slate-600">已发起次数：{detail.recheck?.call_count ?? 0}；返回建议不是批准。</p>
          {Object.entries(detail.recheck?.explanations ?? {}).map(([id, text]) => <p key={id} className="mt-2 break-words text-sm"><span className="break-all font-medium">{id}</span>：{text}{detail.recheck?.unresolved?.includes(id) ? '（未解决）' : ''}</p>)}
          <Original value={detail.recheck?.original} />
        </details>
      </div> : null}
    </details>
  </section>
}

/** MinerU 证据图单独读取；不猜测其与题干的对应关系，不把它们自动加入候选。 */
function RecognitionAssets({ candidateId, assets }: { candidateId: string; assets: RecognitionAssetDto[] }) {
  const [open, setOpen] = useState(false)
  const [attempt, setAttempt] = useState(0)
  const [loaded, setLoaded] = useState<{ key: string; images: { id: string; url?: string; error?: string }[] } | null>(null)
  const ids = JSON.stringify(assets.map((asset) => asset.artifact_id))
  const key = `${candidateId}:${ids}:${attempt}`
  useEffect(() => {
    if (!open) return
    const controller = new AbortController()
    const urls: string[] = []
    void Promise.all((JSON.parse(ids) as string[]).map(async (id) => {
      try {
        const blob = await getRecognitionReviewAsset(candidateId, id, controller.signal)
        if (controller.signal.aborted) return { id }
        if (!blob.size) return { id, error: '资产为空' }
        const url = URL.createObjectURL(blob)
        urls.push(url)
        if (await probeImageDecodes(url) === 'failed') return { id, error: '资产没有解码为图像' }
        return { id, url }
      } catch { return { id, error: '证据图加载失败' } }
    })).then((images) => {
      if (!controller.signal.aborted) setLoaded({ key, images })
    })
    return () => { controller.abort(); urls.forEach((url) => URL.revokeObjectURL(url)) }
  }, [candidateId, ids, key, open])
  const images = loaded?.key === key ? loaded.images : null
  return <details onToggle={(event) => {
    setOpen(event.currentTarget.open)
    if (!event.currentTarget.open) setLoaded(null)
  }}>
    <summary className={summaryClass}>MinerU 证据配图（{assets.length}）</summary>
    {open && !images ? <p role="status">正在加载证据图…</p> : null}
    {images?.map((image, index) => <figure key={`${image.id}:${index}`} className="my-3 min-w-0">
      {image.url ? (
        // eslint-disable-next-line @next/next/no-img-element -- authenticated, decoded blob only.
        <img src={image.url} alt={`MinerU 证据图 ${index + 1}`} className="max-h-96 w-full object-contain" />
      ) : <p role="alert" className="text-sm text-red-700">{image.error}</p>}
      <figcaption className="break-all text-xs text-slate-600">证据图 {index + 1} · {image.id}</figcaption>
    </figure>)}
    {images?.some((image) => image.error) ? <button type="button" className={summaryClass} onClick={() => setAttempt((value) => value + 1)}>重新读取证据图</button> : null}
  </details>
}
