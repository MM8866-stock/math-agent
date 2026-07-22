'use client'

import { useState } from 'react'

import type { ReviewContextDto } from '@/lib/api'
import { QuestionContent, QuestionFigures } from '@/components/QuestionContent'


export interface CandidateDraft {
  questionType: string
  stem: string
  options: string
  answer: string
  solution: string
}

interface CandidateEditorProps {
  context: ReviewContextDto
  draft: CandidateDraft
  busy: boolean
  submissionDisabled: boolean
  error: string | null
  onDraftChange: (draft: CandidateDraft) => void
  onSave: () => void
  onApprove: () => void
  onDuplicate: () => void
  onReject: (reason: string) => void
  onNext: () => void
}

export function CandidateEditor({
  context,
  draft,
  busy,
  submissionDisabled,
  error,
  onDraftChange,
  onSave,
  onApprove,
  onDuplicate,
  onReject,
  onNext,
}: CandidateEditorProps) {
  const [expanded, setExpanded] = useState(false)
  const [rejecting, setRejecting] = useState(false)
  const [reason, setReason] = useState('')
  const disabled = busy || submissionDisabled
  const reasons = hardGateReasons(context.candidate.split_evidence)

  const change = (values: Partial<CandidateDraft>) => onDraftChange({ ...draft, ...values })

  return (
    <section aria-label="候选题编辑" className="min-h-0 rounded-xl border border-slate-200 bg-white p-4 lg:overflow-y-auto">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 className="font-semibold text-slate-950">候选题编辑</h2>
          <p className="mt-1 text-xs text-slate-500">{context.candidate.question_no ? `原卷题号 ${context.candidate.question_no}` : '原卷题号未知'}</p>
        </div>
        <span className="rounded-full bg-red-50 px-2 py-1 text-xs text-red-700">{context.candidate.hard_gate_failed ? '必须审核' : '建议复核'}</span>
      </div>

      {reasons.length ? (
        <div className="mt-4 rounded-lg bg-amber-50 p-3 text-sm text-amber-900">
          <p className="font-medium">质量提示</p>
          <ul className="mt-1 list-disc pl-5">{reasons.map((item) => <li key={item}>{item}</li>)}</ul>
        </div>
      ) : null}
      {error ? <p role="alert" className="mt-4 rounded-lg bg-red-50 p-3 text-sm text-red-700">{error}</p> : null}

      <div className="mt-4 space-y-4">
        <label className="grid gap-1.5 text-sm font-medium text-slate-700">
          题型
          <select value={draft.questionType} disabled={disabled} onChange={(event) => change({ questionType: event.target.value })} className="rounded-lg border border-slate-300 px-3 py-2 font-normal">
            <option value="choice">选择题</option>
            <option value="fill_blank">填空题</option>
            <option value="subjective">解答题</option>
            <option value="proof">证明题</option>
            <option value="unknown">题型待确认</option>
          </select>
        </label>
        <div aria-label="题干预览" className="rounded-lg bg-slate-50 p-3 text-sm leading-7 text-slate-800">
          <QuestionContent text={draft.stem || '暂无题干'} />
          <QuestionFigures value={context.candidate.figures} />
        </div>
        <label className="grid gap-1.5 text-sm font-medium text-slate-700">
          题干
          <textarea value={draft.stem} disabled={disabled} onChange={(event) => change({ stem: event.target.value })} rows={7} className="rounded-lg border border-slate-300 px-3 py-2 font-normal" />
        </label>
        <label className="grid gap-1.5 text-sm font-medium text-slate-700">
          选项 JSON
          <textarea value={draft.options} disabled={disabled} onChange={(event) => change({ options: event.target.value })} rows={5} className="rounded-lg border border-slate-300 px-3 py-2 font-mono text-sm font-normal" />
        </label>
        <button type="button" onClick={() => setExpanded((value) => !value)} className="rounded-lg border border-slate-300 px-3 py-2 text-sm font-medium">{expanded ? '收起答案与解析' : '展开答案与解析'}</button>
        {expanded ? (
          <div className="space-y-4">
            <label className="grid gap-1.5 text-sm font-medium text-slate-700">答案<textarea value={draft.answer} disabled={disabled} onChange={(event) => change({ answer: event.target.value })} rows={2} className="rounded-lg border border-slate-300 px-3 py-2 font-normal" /></label>
            <label className="grid gap-1.5 text-sm font-medium text-slate-700">解析<textarea value={draft.solution} disabled={disabled} onChange={(event) => change({ solution: event.target.value })} rows={5} className="rounded-lg border border-slate-300 px-3 py-2 font-normal" /></label>
          </div>
        ) : null}
      </div>

      {rejecting ? (
        <div className="mt-5 rounded-lg border border-red-200 bg-red-50 p-3">
          <label className="grid gap-1.5 text-sm font-medium text-red-900">拒绝原因<textarea value={reason} disabled={disabled} onChange={(event) => setReason(event.target.value)} rows={3} className="rounded-lg border border-red-200 bg-white px-3 py-2 font-normal text-slate-900" /></label>
          <div className="mt-3 flex gap-2">
            <button type="button" disabled={disabled || !reason.trim()} onClick={() => onReject(reason.trim())} className="rounded-lg bg-red-600 px-3 py-2 text-sm font-medium text-white disabled:opacity-50">确认拒绝</button>
            <button type="button" disabled={disabled} onClick={() => setRejecting(false)} className="rounded-lg border border-red-200 bg-white px-3 py-2 text-sm">取消</button>
          </div>
        </div>
      ) : null}

      <div className="mt-6 grid gap-2 sm:grid-cols-2">
        <button type="button" disabled={disabled || !draft.stem.trim()} onClick={onSave} className="rounded-lg border border-slate-300 px-3 py-2 text-sm font-medium disabled:opacity-50">{busy ? '处理中' : '保存修改'}</button>
        <button type="button" disabled={disabled || !draft.stem.trim()} onClick={onApprove} className="rounded-lg bg-slate-950 px-3 py-2 text-sm font-medium text-white disabled:opacity-50">通过并保存</button>
        <button type="button" disabled={disabled} onClick={onDuplicate} className="rounded-lg border border-slate-300 px-3 py-2 text-sm font-medium disabled:opacity-50">关联相似题</button>
        <button type="button" disabled={disabled} onClick={() => setRejecting(true)} className="rounded-lg border border-red-200 px-3 py-2 text-sm font-medium text-red-700 disabled:opacity-50">拒绝候选</button>
        <button type="button" disabled={busy} onClick={onNext} className="rounded-lg border border-slate-300 px-3 py-2 text-sm font-medium sm:col-span-2">下一题</button>
      </div>
    </section>
  )
}

function hardGateReasons(value: unknown) {
  if (!value || typeof value !== 'object') return []
  const reasons = (value as Record<string, unknown>).hard_gate_reasons
  if (!Array.isArray(reasons)) return []
  const labels: Record<string, string> = {
    missing_figure_reference: '题目中的图片引用缺失',
    missing_options: '选择题选项不完整',
    overlap: '切题区间存在重叠',
    gap: '切题区间可能存在遗漏',
    truncated_stem: '题干可能被截断',
  }
  return reasons.filter((item): item is string => typeof item === 'string').map((item) => labels[item] || '存在需要人工确认的质量问题')
}
