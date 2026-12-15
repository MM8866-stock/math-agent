// 模块职责：前端业务功能模块（frontend/src/features/settings/AiConcurrencySettings.tsx）。
/**
 * 模块职责：模型服务设置页的 AI 主识别与导入 AI 审核并发配置，独立读取与提交。
 */

'use client'

import { useEffect, useId, useRef, useState } from 'react'

import {
  getAiConcurrency,
  updateAiConcurrency,
  type AiConcurrencyDto,
  type AiConcurrencyUpdateDto,
} from '@/lib/api'
import { useCurrentUser } from '@/lib/auth/useCurrentUser'
import { toErrorView } from '@/lib/view-models/errors'

const MIN_CONCURRENCY = 1
const DEFAULT_CONCURRENCY = 10

/** 仅管理员可见；非管理员不渲染该卡片。 */
export function AiConcurrencySettings() {
  const user = useCurrentUser()
  if (user.role !== 'admin') return null
  return <AiConcurrencyCard key={user.id} />
}

function parseConcurrency(raw: string, max: number): number | null {
  const text = raw.trim()
  if (!/^\d+$/.test(text)) return null
  const value = Number(text)
  return value >= MIN_CONCURRENCY && value <= max ? value : null
}

function AiConcurrencyCard() {
  const headingId = useId()
  const recognitionId = useId()
  const recognitionHintId = useId()
  const reviewId = useId()
  const reviewHintId = useId()

  const [status, setStatus] = useState<AiConcurrencyDto | null>(null)
  const [recognitionInput, setRecognitionInput] = useState('')
  const [reviewInput, setReviewInput] = useState('')
  const [saving, setSaving] = useState(false)
  const [refreshing, setRefreshing] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const inFlight = useRef(false)

  const syncStatus = (next: AiConcurrencyDto) => {
    setStatus(next)
    setRecognitionInput(String(next.recognition_concurrency))
    setReviewInput(String(next.review_concurrency))
  }

  useEffect(() => {
    const controller = new AbortController()
    void getAiConcurrency(controller.signal)
      .then((result) => {
        if (controller.signal.aborted) return
        syncStatus(result)
        setError(null)
      })
      .catch((cause) => {
        if (controller.signal.aborted) return
        setError(`读取 AI 并发配置失败。${toErrorView(cause).message}`)
      })
    return () => controller.abort()
  }, [])

  const busy = saving || refreshing
  const initialLoading = status === null && error === null

  const reload = async () => {
    if (inFlight.current || busy) return
    inFlight.current = true
    setRefreshing(true)
    setError(null)
    setNotice(null)
    try {
      syncStatus(await getAiConcurrency())
    } catch (cause) {
      setError(`重新读取 AI 并发配置失败。${toErrorView(cause).message}`)
    } finally {
      setRefreshing(false)
      inFlight.current = false
    }
  }

  const recognitionValue = status ? parseConcurrency(recognitionInput, status.recognition_max) : null
  const reviewValue = status ? parseConcurrency(reviewInput, status.review_max) : null
  const recognitionInvalid = status !== null && recognitionValue === null
  const reviewInvalid = status !== null && reviewValue === null
  const changes: AiConcurrencyUpdateDto = {}
  if (status && recognitionValue !== null && recognitionValue !== status.recognition_concurrency) {
    changes.recognition_concurrency = recognitionValue
  }
  if (status && reviewValue !== null && reviewValue !== status.review_concurrency) {
    changes.review_concurrency = reviewValue
  }
  const hasChanges = Object.keys(changes).length > 0
  const hasInvalid = recognitionInvalid || reviewInvalid

  const save = async () => {
    if (!status || inFlight.current || busy || hasInvalid || !hasChanges) return
    inFlight.current = true
    setSaving(true)
    setError(null)
    setNotice(null)
    try {
      const next = await updateAiConcurrency(changes)
      syncStatus(next)
      setNotice('已保存。新的并发数对之后启动的 AI 主识别与审核阶段生效，正在运行的阶段不受影响。')
    } catch (cause) {
      setError(`更新 AI 并发配置失败。${toErrorView(cause).message}`)
    } finally {
      setSaving(false)
      inFlight.current = false
    }
  }

  return (
    <section aria-labelledby={headingId} className="rounded-xl border border-slate-200 bg-white p-5">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <h2 id={headingId} className="text-xl font-semibold text-slate-950">AI 主识别与审核并发</h2>
          <p className="mt-1 text-sm text-slate-600">
            分别控制单卷内组卷网主识别与导入 AI 审核的并发数，默认均为 {DEFAULT_CONCURRENCY}。
            保存后对之后启动的相应阶段生效，不影响正在运行的阶段、并行试卷数、模型绑定与源站限速。
          </p>
        </div>
        <button
          type="button"
          disabled={busy || initialLoading}
          onClick={() => void reload()}
          className="rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm font-medium text-slate-800 hover:bg-slate-50 disabled:opacity-50"
        >
          {refreshing ? '重新读取中…' : '重新读取'}
        </button>
      </div>

      {notice ? <p role="status" className="mt-4 rounded-lg bg-emerald-50 p-3 text-sm text-emerald-800">{notice}</p> : null}
      {error ? <p role="alert" className="mt-4 rounded-lg bg-red-50 p-3 text-sm text-red-700">{error}</p> : null}

      {status ? (
        <div className="mt-4 space-y-4">
          <p className="text-sm text-slate-600">
            当前生效：组卷网主识别 {status.recognition_concurrency} 并发，导入 AI 审核 {status.review_concurrency} 并发。
          </p>
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
            <div className="grid gap-1.5">
              <label htmlFor={recognitionId} className="text-sm font-medium text-slate-700">
                组卷网主识别并发
              </label>
              <input
                id={recognitionId}
                type="number"
                inputMode="numeric"
                min={MIN_CONCURRENCY}
                max={status.recognition_max}
                step={1}
                value={recognitionInput}
                disabled={busy}
                aria-invalid={recognitionInvalid || undefined}
                aria-describedby={recognitionHintId}
                onChange={(event) => { setRecognitionInput(event.target.value); setNotice(null) }}
                className="rounded-lg border border-slate-300 px-3 py-2 font-normal disabled:opacity-50"
              />
              <span id={recognitionHintId} className={`text-xs font-normal ${recognitionInvalid ? 'text-red-700' : 'text-slate-500'}`}>
                {recognitionInvalid
                  ? `请输入 ${MIN_CONCURRENCY}–${status.recognition_max} 的整数。`
                  : `范围 ${MIN_CONCURRENCY}–${status.recognition_max}，默认 ${DEFAULT_CONCURRENCY}。`}
              </span>
            </div>
            <div className="grid gap-1.5">
              <label htmlFor={reviewId} className="text-sm font-medium text-slate-700">
                导入 AI 审核并发
              </label>
              <input
                id={reviewId}
                type="number"
                inputMode="numeric"
                min={MIN_CONCURRENCY}
                max={status.review_max}
                step={1}
                value={reviewInput}
                disabled={busy}
                aria-invalid={reviewInvalid || undefined}
                aria-describedby={reviewHintId}
                onChange={(event) => { setReviewInput(event.target.value); setNotice(null) }}
                className="rounded-lg border border-slate-300 px-3 py-2 font-normal disabled:opacity-50"
              />
              <span id={reviewHintId} className={`text-xs font-normal ${reviewInvalid ? 'text-red-700' : 'text-slate-500'}`}>
                {reviewInvalid
                  ? `请输入 ${MIN_CONCURRENCY}–${status.review_max} 的整数。`
                  : `范围 ${MIN_CONCURRENCY}–${status.review_max}，默认 ${DEFAULT_CONCURRENCY}。`}
              </span>
            </div>
          </div>
          <div className="flex flex-wrap items-center gap-3">
            <button
              type="button"
              disabled={busy || hasInvalid || !hasChanges}
              onClick={() => void save()}
              className="rounded-lg bg-slate-950 px-4 py-2 text-sm font-medium text-white hover:bg-slate-800 disabled:opacity-50"
            >
              {saving ? '保存中…' : '保存并发设置'}
            </button>
            <span className="text-xs text-slate-500">仅提交发生变化的并发项。</span>
          </div>
        </div>
      ) : initialLoading ? (
        <p role="status" className="mt-4 text-sm text-slate-600">正在读取 AI 并发配置…</p>
      ) : null}
    </section>
  )
}
