'use client'

import { useState } from 'react'

import type { ReviewContextDto } from '@/lib/api'


interface DuplicateDialogProps {
  open: boolean
  context: ReviewContextDto
  busy: boolean
  onCancel: () => void
  onConfirm: (questionId: string) => void
}

export function DuplicateDialog({ open, context, busy, onCancel, onConfirm }: DuplicateDialogProps) {
  const [questionId, setQuestionId] = useState(context.formal_question?.id || '')
  if (!open) return null

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/50 p-4">
      <section role="dialog" aria-modal="true" aria-labelledby="duplicate-title" className="w-full max-w-4xl rounded-2xl bg-white p-6 shadow-2xl">
        <h2 id="duplicate-title" className="text-xl font-semibold text-slate-950">确认关联相似题</h2>
        <p className="mt-2 text-sm text-slate-600">候选题会完整保留，并关联到指定正式题。</p>
        <div className="mt-5 grid gap-4 md:grid-cols-2">
          <article className="rounded-xl border border-slate-200 p-4">
            <h3 className="text-sm font-semibold text-slate-700">当前候选题</h3>
            <p className="mt-3 whitespace-pre-wrap text-sm leading-7">{context.candidate.stem_text}</p>
          </article>
          <article className="rounded-xl border border-slate-200 p-4">
            <h3 className="text-sm font-semibold text-slate-700">目标正式题</h3>
            <p className="mt-3 whitespace-pre-wrap text-sm leading-7 text-slate-700">{context.formal_question?.stem_text || '输入目标题目 UUID 后确认关联。'}</p>
          </article>
        </div>
        <label className="mt-5 grid gap-1.5 text-sm font-medium text-slate-700">
          目标题目 UUID
          <input value={questionId} disabled={busy} onChange={(event) => setQuestionId(event.target.value)} className="rounded-lg border border-slate-300 px-3 py-2 font-mono font-normal" />
        </label>
        <div className="mt-6 flex justify-end gap-3">
          <button type="button" disabled={busy} onClick={onCancel} className="rounded-lg border border-slate-300 px-4 py-2 text-sm font-medium disabled:opacity-50">取消</button>
          <button type="button" disabled={busy || !questionId.trim()} onClick={() => onConfirm(questionId.trim())} className="rounded-lg bg-slate-950 px-4 py-2 text-sm font-medium text-white disabled:opacity-50">{busy ? '关联中' : '确认关联重复题'}</button>
        </div>
      </section>
    </div>
  )
}
