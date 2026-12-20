// 模块职责：编辑条件式组卷草稿，保留空输入与非法数值供严格校验，不自动放宽范围。

'use client'

import { useState, type ReactElement } from 'react'

import { COMPOSER_DIFFICULTY_LABELS } from './difficulty'
import { composerSubjectShortLabel, composerSubjectTitle, isShanghaiComposerSubject, questionKindLabel, questionKindsForSubject } from './subject'
import { ENGLISH_GRADES, type ComposerConditions, type ComposerOptions } from './types'
import { isComposerDifficulty, isEnglishGrade } from './validation'

interface ComposerFormProps {
  draft: ComposerConditions
  options: ComposerOptions
  disabled: boolean
  canGenerate: boolean
  generating: boolean
  onChange(conditions: ComposerConditions): void
  onGenerate(): void
}

export function ComposerForm({ draft, options, disabled, canGenerate, generating, onChange, onGenerate }: ComposerFormProps): ReactElement {
  const [knowledgeKeyword, setKnowledgeKeyword] = useState('')
  const isRollout = isShanghaiComposerSubject(options.subject)
  const kinds = questionKindsForSubject(options.subject)
  const selected = !isRollout ? options.taxonomies.find((tree) => tree.taxonomy.version_id === draft.taxonomy_version_id) : undefined
  const filteredEntries = selected
    ? selected.entries.filter((entry) => !knowledgeKeyword.trim() || entry.name.toLowerCase().includes(knowledgeKeyword.trim().toLowerCase()))
    : []
  const difficultyAvailable = options.difficulty_options.some((difficulty) => difficulty === draft.difficulty)
  const estimatedDifficulties = options.difficulty_options.filter((difficulty) => difficulty !== 'any')
  const inputClass = 'w-full min-w-0 rounded-lg border border-slate-300 bg-white px-3 py-2.5 text-sm text-slate-900 outline-none focus:border-indigo-500 focus:ring-2 focus:ring-indigo-100 disabled:bg-slate-100'

  return (
    <form className="min-w-0 space-y-6 rounded-xl border border-slate-200 bg-white p-4 shadow-sm sm:p-6" noValidate onSubmit={(event) => { event.preventDefault(); onGenerate() }}>
      <div>
        <h2 className="text-lg font-semibold text-slate-900">组卷条件</h2>
        <p className="mt-1 text-sm text-slate-500">
          {isRollout
            ? `从${composerSubjectTitle(options.subject)}题库按所选年级与题型自动选题，不放宽条件补题。`
            : '从现有高中数学题库自动选题，不放宽条件补题。'}
        </p>
      </div>
      {isRollout ? (
        <fieldset disabled={disabled} className="min-w-0 space-y-2">
          <legend className="mb-2 text-sm font-semibold text-slate-700">年级范围</legend>
          <label className="block text-sm font-medium text-slate-700">
            上海高中年级
            <select
              value={draft.grade ?? ''}
              aria-describedby="composer-shanghai-grade-hint"
              className={`${inputClass} mt-2`}
              onChange={(event) => {
                const value = event.target.value
                onChange({
                  subject: options.subject,
                  grade: isEnglishGrade(value) ? value : null,
                  knowledge_mode: 'all',
                  taxonomy_version_id: null,
                  knowledge_ids: [],
                  difficulty: 'any',
                  counts: { ...draft.counts, proof: 0 },
                })
              }}
            >
              <option value="">请选择年级（必填）</option>
              {ENGLISH_GRADES.map((grade) => <option key={grade} value={grade}>{grade}</option>)}
            </select>
          </label>
          <p id="composer-shanghai-grade-hint" className="text-xs leading-relaxed text-slate-500">
            仅从已确认的上海高中所选年级{composerSubjectShortLabel(options.subject)}来源选题，不跨年级自动放宽。
          </p>
        </fieldset>
      ) : (
        <>
          <fieldset disabled={disabled} className="min-w-0 space-y-3">
            <legend className="mb-2 text-sm font-semibold text-slate-700">知识点范围</legend>
            <div className="flex flex-wrap gap-4 text-sm text-slate-700">
              <label className="inline-flex items-center gap-2">
                <input type="radio" name="knowledge-mode" checked={draft.knowledge_mode === 'all'} onChange={() => onChange({ ...draft, knowledge_mode: 'all', taxonomy_version_id: null, knowledge_ids: [] })} className="accent-indigo-600" />
                全部知识点
              </label>
              <label className="inline-flex items-center gap-2">
                <input type="radio" name="knowledge-mode" checked={draft.knowledge_mode === 'selected'} onChange={() => onChange({ ...draft, knowledge_mode: 'selected', taxonomy_version_id: null, knowledge_ids: [] })} className="accent-indigo-600" />
                指定知识点
              </label>
            </div>
            {draft.knowledge_mode === 'selected' ? (
              <div className="min-w-0 space-y-3 rounded-lg bg-slate-50 p-3">
                <label className="block text-sm font-medium text-slate-700">
                  知识目录
                  <select value={draft.taxonomy_version_id ?? ''} onChange={(event) => { setKnowledgeKeyword(''); onChange({ ...draft, taxonomy_version_id: event.target.value || null, knowledge_ids: [] }) }} className={`${inputClass} mt-2`}>
                    <option value="">请选择已发布知识目录</option>
                    {options.taxonomies.map((tree) => <option key={tree.taxonomy.version_id} value={tree.taxonomy.version_id}>{tree.taxonomy.title}</option>)}
                  </select>
                </label>
                {options.taxonomies.length === 0 ? <p className="text-sm text-amber-800">暂无可选知识目录，仍可使用全部知识点组卷。</p> : null}
                {selected ? (
                  <div className="space-y-2">
                    {selected.entries.length > 6 ? (
                      <div className="flex items-center gap-2">
                        <input
                          type="search"
                          aria-label="筛选知识点"
                          value={knowledgeKeyword}
                          onChange={(event) => setKnowledgeKeyword(event.target.value)}
                          placeholder="搜索知识点…"
                          className="min-w-0 flex-1 rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs text-slate-900 outline-none focus:border-indigo-500"
                        />
                        {draft.knowledge_ids.length > 0 ? (
                          <button
                            type="button"
                            onClick={() => onChange({ ...draft, knowledge_ids: [] })}
                            className="shrink-0 rounded-md border border-slate-200 bg-white px-2 py-1 text-xs text-slate-600 hover:bg-slate-100"
                          >
                            清空 ({draft.knowledge_ids.length})
                          </button>
                        ) : null}
                      </div>
                    ) : null}
                    <div className="max-h-64 space-y-2 overflow-y-auto rounded-lg border border-slate-200 bg-white p-3">
                      {selected.entries.length === 0 ? (
                        <p className="text-sm text-slate-500">此目录暂无可选知识点。</p>
                      ) : filteredEntries.length === 0 ? (
                        <p className="text-sm text-slate-500">没有匹配的知识点。</p>
                      ) : filteredEntries.map((entry) => (
                        <label key={entry.stable_id} className="flex items-start gap-2 text-sm text-slate-700">
                          <input type="checkbox" className="mt-0.5 shrink-0 accent-indigo-600" checked={draft.knowledge_ids.includes(entry.stable_id)} onChange={(event) => onChange({ ...draft, knowledge_ids: event.target.checked ? [...draft.knowledge_ids, entry.stable_id] : draft.knowledge_ids.filter((id) => id !== entry.stable_id) })} />
                          <span className="min-w-0 break-words">{entry.name}</span>
                        </label>
                      ))}
                    </div>
                  </div>
                ) : null}
                <p className="text-xs text-slate-500">涉及任一所选知识点；包含该知识点的目录后代。</p>
              </div>
            ) : null}
          </fieldset>
          <fieldset disabled={disabled} className="min-w-0 space-y-2">
            <legend className="mb-2 text-sm font-semibold text-slate-700">难度条件</legend>
            <label className="block text-sm font-medium text-slate-700">
              难度
              <select value={draft.difficulty} aria-describedby="composer-difficulty-hint" className={`${inputClass} mt-2`} onChange={(event) => {
                const difficulty = event.target.value
                if (isComposerDifficulty(difficulty) && options.difficulty_options.some((option) => option === difficulty)) onChange({ ...draft, difficulty })
              }}>
                {!difficultyAvailable ? <option value={draft.difficulty} disabled>{COMPOSER_DIFFICULTY_LABELS[draft.difficulty]}（当前服务不可用）</option> : null}
                {options.difficulty_options.filter((difficulty) => difficulty === 'any').map((difficulty) => <option key={difficulty} value={difficulty}>{COMPOSER_DIFFICULTY_LABELS[difficulty]}</option>)}
                {estimatedDifficulties.length > 0 ? (
                  <optgroup label="估计难度·未校准">
                    {estimatedDifficulties.map((difficulty) => <option key={difficulty} value={difficulty}>{COMPOSER_DIFFICULTY_LABELS[difficulty]}</option>)}
                  </optgroup>
                ) : null}
              </select>
            </label>
            <p id="composer-difficulty-hint" className="text-xs leading-relaxed text-slate-500">组卷沿用历史筛选条件，与题目详情的三维档位分开。筛选不会触发模型分析，题量不足时不放宽条件补题。</p>
            {estimatedDifficulties.length === 0 ? <p className="text-xs text-slate-500">当前服务仅支持难度不限。</p> : null}
            {!difficultyAvailable ? <p role="status" className="text-xs text-amber-800">已保留原难度条件；新生成前请明确选择当前服务提供的难度，不会自动改为难度不限。</p> : null}
          </fieldset>
        </>
      )}
      <fieldset disabled={disabled} className="min-w-0">
        <legend className="mb-3 text-sm font-semibold text-slate-700">题型与题量</legend>
        <div className={isRollout ? 'grid min-w-0 grid-cols-1 gap-3 sm:grid-cols-2' : 'grid min-w-0 grid-cols-2 gap-3'}>
          {kinds.map((kind) => (
            <label
              key={kind}
              className={`min-w-0 text-sm font-medium text-slate-700 ${isRollout && kind === 'subjective' ? 'sm:col-span-2' : ''}`}
            >
              {questionKindLabel(kind, options.subject)}题量
              <input type="number" inputMode="numeric" min={0} max={200} step={1} value={Number.isFinite(draft.counts[kind]) ? draft.counts[kind] : ''} className={`${inputClass} mt-2 tabular-nums`} onChange={(event) => {
                const raw = event.target.value
                const nextValue = raw === '' ? Number.NaN : Number(raw)
                if (isRollout) {
                  onChange({
                    subject: options.subject,
                    grade: draft.grade ?? null,
                    knowledge_mode: 'all',
                    taxonomy_version_id: null,
                    knowledge_ids: [],
                    difficulty: 'any',
                    counts: { ...draft.counts, [kind]: nextValue, proof: 0 },
                  })
                } else {
                  onChange({ ...draft, counts: { ...draft.counts, [kind]: nextValue } })
                }
              }} />
            </label>
          ))}
        </div>
        <p className="mt-3 text-xs text-slate-500">每型 0–200 的整数，总题量 1–200。题量不足按实际数量成卷并列明缺口。</p>
      </fieldset>
      <button type="submit" disabled={!canGenerate} className="w-full rounded-lg bg-indigo-600 px-4 py-3 text-sm font-semibold text-white shadow-sm hover:bg-indigo-700 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-indigo-600 disabled:cursor-not-allowed disabled:bg-slate-300">
        {generating ? '正在生成…' : '自动生成'}
      </button>
    </form>
  )
}
