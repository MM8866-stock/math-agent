'use client'

import { useEffect, useId, useRef, useState } from 'react'

import { getReparsePreview, type ReparsePreviewDto } from '@/lib/api/paper-reviews'
import { toErrorView } from '@/lib/view-models/errors'

interface Props {
  candidateId: string
  isZjw?: boolean
  busy: boolean
  onCancel: () => void
  onConfirm: (configurationHash: string) => Promise<void>
}

/** 由工作台按候选、版本和两份材料摘要挂载；关闭或切题时丢弃迟到响应。 */
export function SingleQuestionReparseDialog({ candidateId, isZjw = false, busy, onCancel, onConfirm }: Props) {
  const titleId = useId()
  const [preview, setPreview] = useState<ReparsePreviewDto | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [revision, setRevision] = useState(0)
  const [submitting, setSubmitting] = useState(false)
  const submittingRef = useRef(false)
  const alive = useRef(false)
  const dialogRef = useRef<HTMLElement>(null)
  const blocked = busy || submitting

  useEffect(() => {
    alive.current = true
    const previousFocus = document.activeElement instanceof HTMLElement ? document.activeElement : null
    dialogRef.current?.focus()
    return () => { alive.current = false; previousFocus?.focus() }
  }, [])

  useEffect(() => {
    const controller = new AbortController()
    void getReparsePreview(candidateId, controller.signal).then(result => {
      if (controller.signal.aborted) return
      setPreview(result)
      setLoading(false)
    }).catch(cause => {
      if (controller.signal.aborted) return
      setError(toErrorView(cause).message)
      setLoading(false)
    })
    return () => controller.abort()
  }, [candidateId, revision])

  useEffect(() => {
    const handleKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape' && !blocked) onCancel()
      if (event.key === 'Tab') {
        const buttons = Array.from(dialogRef.current?.querySelectorAll<HTMLButtonElement>('button:not(:disabled)') ?? [])
        const first = buttons[0]
        const last = buttons[buttons.length - 1]
        if (!first) { event.preventDefault(); return }
        if (event.shiftKey && (document.activeElement === first || !buttons.includes(document.activeElement as HTMLButtonElement))) {
          event.preventDefault(); last.focus()
        } else if (!event.shiftKey && (document.activeElement === last || !buttons.includes(document.activeElement as HTMLButtonElement))) {
          event.preventDefault(); first.focus()
        }
      }
    }
    window.addEventListener('keydown', handleKey)
    return () => window.removeEventListener('keydown', handleKey)
  }, [blocked, onCancel])

  const parameters = preview?.parameters
  const valid = preview?.available && preview.purpose === 'question_secondary_review'
    && /^[0-9a-f]{64}$/.test(preview.configuration_hash ?? '') && !!preview.model_name
    && Number.isInteger(preview.process_policy_version) && Number(preview.process_policy_version) > 0
    && parameters && [parameters.max_input_chars, parameters.max_output_tokens, parameters.timeout_seconds].every(value => Number.isFinite(value) && value > 0)
    && parameters.max_attempts === 1

  const confirm = async () => {
    if (blocked || submittingRef.current || loading || !valid || !preview?.configuration_hash) return
    submittingRef.current = true
    setSubmitting(true)
    setError(null)
    try {
      await onConfirm(preview.configuration_hash)
    } catch (cause) {
      if (!alive.current) return
      const failure = toErrorView(cause)
      if (failure.conflict) {
        setPreview(null)
        setError('配置或题目版本已变化，请重新读取配置并确认；若题目已更新，请返回刷新当前题目。')
      } else {
        setError(`${failure.message} 再次提交会沿用同一操作 ID，不会另开一次模型调用。`)
      }
    } finally {
      submittingRef.current = false
      if (alive.current) setSubmitting(false)
    }
  }

  return <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/40 p-4">
    <section ref={dialogRef} tabIndex={-1} role="dialog" aria-modal="true" aria-labelledby={titleId} className="max-h-[90vh] w-full max-w-lg overflow-auto rounded-2xl bg-white p-6 shadow-2xl">
      <h2 id={titleId} className="text-lg font-semibold text-slate-950">仅重解析本题</h2>
      <p className="mt-3 text-sm leading-6 text-slate-600">
        {isZjw
          ? '使用已启用的二次审核模型，直接读取本题已采集的原图材料。最多一次视觉 LLM 调用，可能产生费用；不重新抓取网页、不失败回退或自动重试。整卷不变，完成后仍需人工审核。'
          : '使用已启用的二次审核模型，直接读取本题全部已确认裁片。最多一次视觉 LLM 调用，可能产生费用；不调用 MinerU、不追加文本结构化、不失败回退或自动重试。整卷不变，完成后仍需人工审核。'}
      </p>
      <p className="mt-2 text-sm text-slate-600">
        {isZjw
          ? '以下配置会在提交时核对并冻结，确认期间变更须重新确认。'
          : '裁框漏内容应先退回裁剪。以下配置会在提交时核对并冻结，确认期间变更须重新确认。'}
      </p>
      {loading ? <p role="status" className="mt-4 text-sm">正在读取本次视觉配置…</p> : valid && parameters ? <dl aria-label="本次视觉配置" className="mt-4 grid grid-cols-[auto_1fr] gap-x-4 gap-y-2 rounded-lg bg-slate-50 p-3 text-sm">
        <dt>实际模型</dt><dd className="break-all">{preview.model_name}</dd>
        <dt>流程策略</dt><dd>二次审核模型（question_secondary_review）· v{preview.process_policy_version}</dd>
        <dt>输入预算</dt><dd>{parameters.max_input_chars} 字符（不含图片编码）</dd>
        <dt>输出上限</dt><dd>{parameters.max_output_tokens} tokens</dd>
        <dt>超时</dt><dd>{parameters.timeout_seconds} 秒</dd>
        <dt>调用上限</dt><dd>1 次；失败不自动重试</dd>
      </dl> : !error ? <p role="alert" className="mt-4 text-sm text-red-700">{preview?.reason || '二次审核模型配置不完整或不可用，不能提交。'}</p> : null}
      {error ? <p role="alert" className="mt-4 text-sm text-red-700">{error}</p> : null}
      <div className="mt-6 flex flex-wrap justify-end gap-2">
        <button type="button" disabled={blocked} onClick={onCancel} className="rounded-lg border border-slate-300 px-3 py-2 text-sm disabled:opacity-50">返回</button>
        <button type="button" disabled={blocked || loading} onClick={() => { setPreview(null); setError(null); setLoading(true); setRevision(value => value + 1) }} className="rounded-lg border border-slate-300 px-3 py-2 text-sm disabled:opacity-50">重新读取配置</button>
        <button type="button" disabled={blocked || loading || !valid} onClick={() => void confirm()} className="rounded-lg bg-slate-950 px-3 py-2 text-sm font-medium text-white disabled:opacity-50">{blocked ? '提交中' : '确认仅重解析本题'}</button>
      </div>
    </section>
  </div>
}
