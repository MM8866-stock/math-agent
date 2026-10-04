// 模块职责：前端业务功能模块（frontend/src/features/reviews/DuplicateDialog.tsx）。
/**
 * 模块职责：判定重复题弹窗，按题目 ID 查回目标题目后确认关联。
 */

'use client'

import { useRef, useState } from 'react'

import { getQuestion, type QuestionDto, type ReviewContextDto } from '@/lib/api'
import { QuestionContent } from '@/components/QuestionContent'
import { toErrorView } from '@/lib/view-models/errors'


interface DuplicateDialogProps {
  open: boolean
  context: ReviewContextDto
  stem?: string
  busy: boolean
  onCancel: () => void
  onConfirm: (questionId: string) => void
}

/** 渲染判重弹窗：先按 ID 预览目标题目，确认后把候选题关联过去。 */
export function DuplicateDialog({ open, context, stem, busy, onCancel, onConfirm }: DuplicateDialogProps) {
  const [questionId, setQuestionId] = useState('')
  const [target, setTarget] = useState<QuestionDto | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const requestRef = useRef(0)

  if (!open) return null

  const lookup = async () => {
    const nextId = questionId.trim()
    if (!nextId) return
    if (nextId === context.formal_question?.id) {
      setTarget(null)
      setError('不能把候选题关联到它当前对应的正式题。')
      return
    }
    const request = ++requestRef.current
    setLoading(true)
    setError(null)
    setTarget(null)
    try {
      const result = await getQuestion(nextId)
      if (request === requestRef.current) setTarget(result)
    } catch (lookupError) {
      if (request === requestRef.current) setError(toErrorView(lookupError).message)
    } finally {
      if (request === requestRef.current) setLoading(false)
    }
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/50 p-4">
      <section role="dialog" aria-modal="true" aria-labelledby="duplicate-title" className="w-full max-w-4xl rounded-2xl bg-white p-6 shadow-2xl">
        <h2 id="duplicate-title" className="text-xl font-semibold text-slate-950">确认关联相似题</h2>
        <p className="mt-2 text-sm text-slate-600">候选题会完整保留，并关联到指定正式题。</p>
        <div className="mt-5 grid gap-4 md:grid-cols-2">
          <article className="rounded-xl border border-slate-200 p-4">
            <h3 className="text-sm font-semibold text-slate-700">当前候选题</h3>
            <QuestionContent text={stem || context.candidate.stem_text} className="mt-3 text-sm leading-7" />
          </article>
          <article className="rounded-xl border border-slate-200 p-4">
            <h3 className="text-sm font-semibold text-slate-700">目标正式题</h3>
            <QuestionContent text={target ? target.stem_text : '输入目标题目 UUID 并查询后确认关联。'} className="mt-3 text-sm leading-7 text-slate-700" />
            {target ? <p className="mt-3 text-xs text-slate-500">题目编号 {target.question_number}</p> : null}
          </article>
        </div>
        <label className="mt-5 grid gap-1.5 text-sm font-medium text-slate-700">
          目标题目 UUID
          <span className="flex gap-2">
            <input
              value={questionId}
              disabled={busy || loading}
              onChange={(event) => {
                requestRef.current += 1
                setQuestionId(event.target.value)
                setTarget(null)
                setError(null)
              }}
              className="min-w-0 flex-1 rounded-lg border border-slate-300 px-3 py-2 font-mono font-normal"
            />
            <button type="button" disabled={busy || loading || !questionId.trim()} onClick={() => void lookup()} className="rounded-lg border border-slate-300 px-3 py-2 text-sm font-medium disabled:opacity-50">
              {loading ? '查询中' : '查询题目'}
            </button>
          </span>
        </label>
        {error ? <p role="alert" className="mt-3 rounded-lg bg-red-50 px-3 py-2 text-sm text-red-700">{error}</p> : null}
        <div className="mt-6 flex justify-end gap-3">
          <button type="button" disabled={busy} onClick={onCancel} className="rounded-lg border border-slate-300 px-4 py-2 text-sm font-medium disabled:opacity-50">取消</button>
          <button type="button" disabled={busy || loading || !target || target.id !== questionId.trim()} onClick={() => target && onConfirm(target.id)} className="rounded-lg bg-slate-950 px-4 py-2 text-sm font-medium text-white disabled:opacity-50">{busy ? '关联中' : '确认关联重复题'}</button>
        </div>
      </section>
    </div>
  )
}
