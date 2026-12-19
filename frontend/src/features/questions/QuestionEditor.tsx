// 模块职责：前端业务功能模块（frontend/src/features/questions/QuestionEditor.tsx）。
/**
 * 模块职责：题目编辑表单（题型、题干、选项 JSON、答案、解析与原文备注）。
 */

'use client'

import { useMemo, useState } from 'react'

import type { QuestionDto, QuestionFigureDto, QuestionPatchDto } from '@/lib/api'
import { ContentProvenance } from '@/components/ContentProvenance'
import { isOptionLabel, storedOptions } from '@/lib/question-options'
import { questionTypeOptionsForSubject, supportsQuestionMetadata } from '@/lib/subjects'


interface QuestionEditorProps {
  question: QuestionDto
  saving: boolean
  onCancel: () => void
  onSave: (payload: QuestionPatchDto) => void
}

/** 选项 JSON 里的合法标签是配图关联的唯一来源；JSON 非法或未填时保留原题标签，不猜。 */
function optionLabelsFromJson(raw: string, initial: unknown): string[] {
  let parsed: unknown = null
  if (raw.trim()) {
    try {
      parsed = JSON.parse(raw)
    } catch {
      parsed = null
    }
  }
  const labels = storedOptions(parsed ?? initial)
    .map((option) => option.label)
    .filter((label): label is string => label !== null && isOptionLabel(label))
  return [...new Set(labels)]
}

/** 渲染题目编辑表单；选项必须是合法 JSON，保存时回传题目补丁。 */
export function QuestionEditor({ question, saving, onCancel, onSave }: QuestionEditorProps) {
  const [questionType, setQuestionType] = useState(question.question_type)
  const [stem, setStem] = useState(question.stem_text)
  const [options, setOptions] = useState(
    question.options_json ? JSON.stringify(question.options_json, null, 2) : '',
  )
  const [answer, setAnswer] = useState(question.answer_text || '')
  const [analysis, setAnalysis] = useState(question.analysis_text || '')
  const [solution, setSolution] = useState(question.solution_text || '')
  const [keyPoint, setKeyPoint] = useState(question.key_point_text || '')
  const [notes, setNotes] = useState(question.notes_text ?? '')
  const [figures, setFigures] = useState<QuestionFigureDto[]>(question.figures || [])
  const [error, setError] = useState<string | null>(null)
  const optionLabels = useMemo(
    () => optionLabelsFromJson(options, question.options_json),
    [options, question.options_json],
  )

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
    // 只提交题目内容字段：knowledge_points／difficulty_* 旧字段一律不发送，
    // 避免用旧值覆盖已经人工确认的元数据（后端会以 METADATA_LEGACY_WRITE_REJECTED 拒绝）。
    onSave({
      version: question.version,
      question_type: questionType,
      stem_text: stem,
      options_json: parsedOptions,
      answer_text: answer || null,
      analysis_text: analysis || null,
      solution_text: solution || null,
      key_point_text: keyPoint || null,
      notes_text: notes || null,
      figures,
    })
  }

  return (

    <section aria-label="编辑题目" className="space-y-4 rounded-xl border border-slate-200 bg-white p-5">
      {supportsQuestionMetadata(question.subject) ? (
        <p className="text-sm text-amber-800">修改题干、答案、解析或配图后，已人工确认的知识点与难度会标记为过期并需要重新分析确认；本表单不会改写元数据字段。</p>
      ) : null}
      <label className="grid gap-1.5 text-sm font-medium text-slate-700">
        题型
        <select value={questionType} disabled={saving} onChange={(event) => setQuestionType(event.target.value)} className="rounded-lg border border-slate-300 px-3 py-2 font-normal">
          {questionTypeOptionsForSubject(question.subject).map((option) => (
            <option key={option.value} value={option.value}>{option.label}</option>
          ))}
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
        <span className="flex flex-wrap items-center gap-2">答案<ContentProvenance provenance={question.content_provenance?.answer} modified={answer !== (question.answer_text ?? '')} /></span>
        <textarea aria-label="答案" value={answer} disabled={saving} onChange={(event) => setAnswer(event.target.value)} rows={2} className="rounded-lg border border-slate-300 px-3 py-2 font-normal" />
      </label>
      <label className="grid gap-1.5 text-sm font-medium text-slate-700">
        <span className="flex flex-wrap items-center gap-2">分析<ContentProvenance provenance={question.content_provenance?.analysis} modified={analysis !== (question.analysis_text ?? '')} /></span>
        <textarea aria-label="分析" value={analysis} disabled={saving} onChange={(event) => setAnalysis(event.target.value)} rows={3} className="rounded-lg border border-slate-300 px-3 py-2 font-normal" />
      </label>
      <label className="grid gap-1.5 text-sm font-medium text-slate-700">
        <span className="flex flex-wrap items-center gap-2">解析<ContentProvenance provenance={question.content_provenance?.solution} modified={solution !== (question.solution_text ?? '')} /></span>
        <textarea aria-label="解析" value={solution} disabled={saving} onChange={(event) => setSolution(event.target.value)} rows={5} className="rounded-lg border border-slate-300 px-3 py-2 font-normal" />
      </label>
      <label className="grid gap-1.5 text-sm font-medium text-slate-700">
        <span className="flex flex-wrap items-center gap-2">点睛<ContentProvenance provenance={question.content_provenance?.key_point} modified={keyPoint !== (question.key_point_text ?? '')} /></span>
        <textarea aria-label="点睛" value={keyPoint} disabled={saving} onChange={(event) => setKeyPoint(event.target.value)} rows={3} className="rounded-lg border border-slate-300 px-3 py-2 font-normal" />
      </label>
      <label className="grid gap-1.5 text-sm font-medium text-slate-700">
        备注
        <textarea aria-label="备注" value={notes} disabled={saving} onChange={(event) => setNotes(event.target.value)} rows={3} placeholder="仅录入原文【备注】或【标注】，不填写审核理由" className="rounded-lg border border-slate-300 px-3 py-2 font-normal" />
        <span className="text-xs font-normal text-slate-500">与解析独立保存；清空后保存即可移除备注。</span>
      </label>
      {figures.length ? <fieldset className="space-y-2 rounded-lg border border-slate-200 p-3">
        <legend className="text-sm font-medium">配图归属</legend>
        {figures.map((figure, index) => (
          <div key={`${figure.artifact_id}-${index}`} className="flex flex-wrap items-center gap-3 text-sm">
            <span className="min-w-0 flex-1 truncate" title={figure.path}>题图 {index + 1}</span>
            <select aria-label={`题图 ${index + 1} 归属`} disabled={saving} value={figure.role ?? ''} onChange={(event) => setFigures((current) => current.map((item, position) => position === index
              ? (event.target.value === 'stem'
                ? { ...item, role: 'stem' }
                // 选项关联只允许题干图：改角色离开题干时清空关联，不留下无效标签。
                : { ...item, role: event.target.value === 'solution' ? 'solution' : null, option_label: null })
              : item))} className="rounded border border-slate-300 p-2">
              <option value="">未分类</option><option value="stem">题干图</option><option value="solution">解析图（含答案图）</option>
            </select>
            {/* 选项关联只列选项 JSON 里实际存在的标签；旧关联标签消失时显示出来，不静默清除。 */}
            {figure.role === 'stem' && optionLabels.length ? (
              <select aria-label={`题图 ${index + 1} 选项关联`} disabled={saving} value={figure.option_label ?? ''} onChange={(event) => setFigures((current) => current.map((item, position) => position === index ? { ...item, option_label: event.target.value || null } : item))} className="rounded border border-slate-300 p-2">
                <option value="">未关联选项</option>
                {optionLabels.map((label) => <option key={label} value={label}>{`选项 ${label}`}</option>)}
                {figure.option_label && !optionLabels.includes(figure.option_label) ? <option value={figure.option_label}>{`选项 ${figure.option_label}（已不存在）`}</option> : null}
              </select>
            ) : null}
          </div>
        ))}
      </fieldset> : null}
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
