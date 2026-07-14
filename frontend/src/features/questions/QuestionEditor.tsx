'use client'

import { useState } from 'react'

import type { QuestionDto, QuestionPatchDto } from '@/lib/api'


interface QuestionEditorProps {
  question: QuestionDto
  saving: boolean
  onCancel: () => void
  onSave: (payload: QuestionPatchDto) => void
}

export function QuestionEditor({ question, saving, onCancel, onSave }: QuestionEditorProps) {
  const [questionType, setQuestionType] = useState(question.question_type)
  const [stem, setStem] = useState(question.stem_text)
  const [options, setOptions] = useState(
    question.options_json ? JSON.stringify(question.options_json, null, 2) : '',
  )
  const [answer, setAnswer] = useState(question.answer_text || '')
  const [solution, setSolution] = useState(question.solution_text || '')
  const [error, setError] = useState<string | null>(null)

  const save = () => {
    let parsedOptions: unknown = null
    if (options.trim()) {
      try {
        parsedOptions = JSON.parse(options)
      } catch {
        setError('选项必须是合法 JSON。')
        return
      }
    }
    onSave({
      version: question.version,
      question_type: questionType,
      stem_text: stem,
      options_json: parsedOptions,
      answer_text: answer || null,
      solution_text: solution || null,
    })
  }

  return (
    <section aria-label="编辑题目" className="space-y-4 rounded-xl border border-slate-200 bg-white p-5">
      <label className="grid gap-1.5 text-sm font-medium text-slate-700">
        题型
        <select value={questionType} disabled={saving} onChange={(event) => setQuestionType(event.target.value)} className="rounded-lg border border-slate-300 px-3 py-2 font-normal">
          <option value="choice">选择题</option>
          <option value="fill_blank">填空题</option>
          <option value="subjective">解答题</option>
          <option value="proof">证明题</option>
          <option value="unknown">题型待确认</option>
        </select>
      </label>
      <label className="grid gap-1.5 text-sm font-medium text-slate-700">
        题干
        <textarea value={stem} disabled={saving} onChange={(event) => setStem(event.target.value)} rows={6} className="rounded-lg border border-slate-300 px-3 py-2 font-normal" />
      </label>
      <label className="grid gap-1.5 text-sm font-medium text-slate-700">
        选项 JSON
        <textarea value={options} disabled={saving} onChange={(event) => setOptions(event.target.value)} rows={5} className="rounded-lg border border-slate-300 px-3 py-2 font-mono text-sm font-normal" />
      </label>
      <label className="grid gap-1.5 text-sm font-medium text-slate-700">
        答案
        <textarea value={answer} disabled={saving} onChange={(event) => setAnswer(event.target.value)} rows={2} className="rounded-lg border border-slate-300 px-3 py-2 font-normal" />
      </label>
      <label className="grid gap-1.5 text-sm font-medium text-slate-700">
        解析
        <textarea value={solution} disabled={saving} onChange={(event) => setSolution(event.target.value)} rows={5} className="rounded-lg border border-slate-300 px-3 py-2 font-normal" />
      </label>
      {error ? <p role="alert" className="text-sm text-red-700">{error}</p> : null}
      <div className="flex gap-2">
        <button type="button" disabled={saving || !stem.trim()} onClick={save} className="rounded-lg bg-slate-950 px-4 py-2 text-sm font-medium text-white disabled:opacity-50">
          {saving ? '保存中' : '保存修改'}
        </button>
        <button type="button" disabled={saving} onClick={onCancel} className="rounded-lg border border-slate-300 px-4 py-2 text-sm font-medium text-slate-700 disabled:opacity-50">
          取消编辑
        </button>
      </div>
    </section>
  )
}
