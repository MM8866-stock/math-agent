'use client'

import { useEffect, useState } from 'react'

import {
  confirmImportRegions,
  getImportPagePreview,
  getImportRegions,
  type RegionDetailDto,
} from '@/lib/api'
import { toErrorView } from '@/lib/view-models/errors'


export function CropReviewJob({ jobId }: { jobId: string }) {
  const [detail, setDetail] = useState<RegionDetailDto | null>(null)
  const [pageUrl, setPageUrl] = useState<string | null>(null)
  const [accepted, setAccepted] = useState<string[]>([])
  const [error, setError] = useState<string | null>(null)
  const [message, setMessage] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    let cancelled = false
    getImportRegions(jobId)
      .then((result) => {
        if (!cancelled) setDetail(result)
      })
      .catch((reason) => {
        if (!cancelled) setError(toErrorView(reason).message)
      })
    return () => {
      cancelled = true
    }
  }, [jobId])

  useEffect(() => {
    let url: string | null = null
    let cancelled = false
    getImportPagePreview(jobId, 1)
      .then((blob) => {
        url = URL.createObjectURL(blob)
        if (!cancelled) setPageUrl(url)
      })
      .catch(() => {
        if (!cancelled) setPageUrl(null)
      })
    return () => {
      cancelled = true
      if (url) URL.revokeObjectURL(url)
    }
  }, [jobId])

  const confirm = async () => {
    if (!detail) return
    setBusy(true)
    setError(null)
    try {
      const result = await confirmImportRegions(detail.job_id, detail.revision, accepted)
      setMessage(result.dispatched ? '已确认，开始逐题识别。' : '该修订已经确认。')
    } catch (reason) {
      setError(toErrorView(reason).message)
    } finally {
      setBusy(false)
    }
  }

  if (error && !detail) return <main className="p-6 text-sm text-red-700">{error}</main>
  if (!detail) return <main className="p-6 text-sm text-slate-600">正在读取裁剪清单…</main>

  return (
    <main className="mx-auto grid max-w-6xl gap-6 p-4 lg:grid-cols-[minmax(0,1fr)_360px]">
      <section className="rounded-2xl border border-slate-200 bg-white p-4">
        <h1 className="text-xl font-semibold text-slate-950">裁剪校对</h1>
        <p className="mt-1 text-sm text-slate-600">修订 {detail.revision} · {detail.recognition_mode === 'mineru_llm' ? 'MinerU + LLM' : '视觉 LLM'}</p>
        {pageUrl ? <img src={pageUrl} alt="第 1 页原页预览" className="mt-4 w-full rounded-xl border border-slate-200" /> : null}
      </section>
      <section className="space-y-3">
        {detail.questions.map((question) => (
          <article key={question.question_key} className="rounded-xl border border-slate-200 bg-white p-3 text-sm">
            <p className="font-medium">第 {question.source_order} 题 · {question.question_key}</p>
            <p className="text-slate-500">{question.parts.map((part) => `第 ${part.page_no} 页`).join('，') || '无有效片段'}</p>
            {question.errors.length ? <p className="text-red-700">需修正：{question.errors.join('、')}</p> : null}
            {question.warnings.includes('low_confidence') ? (
              <label className="mt-2 flex items-center gap-2">
                <input
                  type="checkbox"
                  checked={accepted.includes(`${question.question_key}:low_confidence`)}
                  onChange={(event) => {
                    const token = `${question.question_key}:low_confidence`
                    setAccepted((current) => event.target.checked ? [...current, token] : current.filter((item) => item !== token))
                  }}
                />
                接受低置信区域
              </label>
            ) : null}
          </article>
        ))}
        {error ? <p className="text-sm text-red-700">{error}</p> : null}
        {message ? <p className="text-sm text-emerald-700">{message}</p> : null}
        <button type="button" disabled={busy || detail.errors.length > 0 || detail.status !== 'awaiting_region_review'} onClick={() => void confirm()} className="rounded-lg bg-slate-950 px-4 py-2 text-sm font-medium text-white disabled:opacity-50">
          确认并开始识别
        </button>
      </section>
    </main>
  )
}
