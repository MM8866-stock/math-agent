'use client'

// 人工复核表单：知识点与难度分别 confirm/replace/skip。
// 边界：不编辑总分或难度档位（由后端规则重算）；replace 必须填理由；stale 或已取消的运行禁止应用；
// 提交前重新读取最新 question.version，409 只提示刷新，不自动覆盖。
import { isAxiosError } from 'axios'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  getCurrentMetadataTaxonomy, getQuestionMetadata, listMetadataTaxonomyEntries,
  postQuestionMetadataDecisions,
  type MetadataAssessmentDto, type MetadataDecisionItemInput,
  type MetadataKnowledgeEntryInput, type MetadataTaxonomyDto, type MetadataTaxonomyEntryDto,
  type QuestionMetadataDto,
} from '@/lib/api/question-metadata'
import {
  isMatrixV2Dimensions, isMatrixV2Scheme, metadataDifficultyTierLabel,
  metadataErrorMessage, metadataEvidenceLabel, metadataRoleLabel, metadataSourceLabel,
} from '@/lib/view-models/question-metadata'

type Dimension = 'knowledge' | 'difficulty'
type Action = 'confirm' | 'replace' | 'skip'
const LEVELS = ['L0', 'L1', 'L2', 'L3', 'L4'] as const
const ROLES = ['core', 'tool', 'auxiliary'] as const
const inputClass = 'rounded-lg border border-slate-300 px-2 py-1 text-sm'
const buttonClass = 'rounded-lg border border-slate-300 px-3 py-2 text-sm font-medium disabled:cursor-not-allowed disabled:opacity-50'

interface DifficultyDraft {
  level: string
  uncertain: boolean
  evidence_type: string
  evidence_ref: string
  note: string
}

interface Props {
  questionId: string
  view: QuestionMetadataDto
  /** 当前运行的分析结果；用于补足 view 未包含的条目明细。 */
  assessment: MetadataAssessmentDto | null
  /** 最新运行状态；cancelled 的运行结果不得应用。 */
  runStatus?: string | null
  onApplied: () => Promise<void>
}

/** 历史评估也会随详情返回。已处理的维度只有出现新的模型建议时才再次待复核。 */
export function reviewDimensions(view: QuestionMetadataDto) {
  return (['knowledge', 'difficulty'] as const).filter((dimension) => {
    const state = view.dimensions[dimension]
    const suggestion = state.latest_suggestion
    if (!suggestion || suggestion.legacy) return false
    if (state.review_status !== 'confirmed' && state.review_status !== 'skipped') return true
    return suggestion.source === 'model' && suggestion.id !== state.current_assessment?.id &&
      suggestion.id !== state.latest_decision?.assessment_id
  })
}

export function MetadataReviewForm({ questionId, view, assessment, runStatus, onApplied }: Props) {
  const dimensions = reviewDimensions(view)
  const [actions, setActions] = useState<Record<Dimension, Action>>({ knowledge: 'confirm', difficulty: 'confirm' })
  const [reasons, setReasons] = useState<Record<Dimension, string>>({ knowledge: '', difficulty: '' })
  const [entries, setEntries] = useState<MetadataKnowledgeEntryInput[]>([])
  const [levels, setLevels] = useState<Record<string, DifficultyDraft>>({})
  const [catalog, setCatalog] = useState<MetadataTaxonomyDto | null>(null)
  const [catalogError, setCatalogError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [conflict, setConflict] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const initializedEntries = useRef(false)
  const initializedDimensionKeys = useRef<string | null>(null)

  const knowledgeSuggestion = view.dimensions.knowledge.latest_suggestion
  const difficultySuggestion = view.dimensions.difficulty.latest_suggestion
  const difficultyView = view.dimensions.difficulty
  const suggestionAssessment = assessment?.assessment_id === difficultySuggestion?.id ? assessment : null
  const suggestionScheme = difficultySuggestion?.difficulty_scheme ?? suggestionAssessment?.difficulty_scheme ?? null
  const difficultyProjected = Boolean(
    difficultyView?.difficulty && (
      !difficultyView.current_assessment || difficultyView.current_assessment.id === difficultySuggestion?.id
    ),
  )
  const baseEntries = useMemo(() => {
    const { current_assessment, entries } = view.dimensions.knowledge
    if (entries && (!current_assessment || current_assessment.id === knowledgeSuggestion?.id)) return entries
    return assessment?.assessment_id === knowledgeSuggestion?.id ? assessment?.knowledge_entries ?? [] : []
  }, [view, assessment, knowledgeSuggestion])
  const baseDimensions = useMemo(() => {
    const { difficulty } = view.dimensions.difficulty
    const projectedRows = difficultyProjected ? difficulty?.dimensions : null
    const schemeCompatible = !projectedRows?.length || !suggestionScheme || (
      difficulty?.scheme
        ? difficulty.scheme === suggestionScheme
        : isMatrixV2Scheme(suggestionScheme) === isMatrixV2Dimensions(projectedRows)
    )
    if (projectedRows?.length && schemeCompatible) return projectedRows
    return suggestionAssessment?.difficulty_dimensions ?? []
  }, [view, difficultyProjected, suggestionAssessment, suggestionScheme])
  const matrixV2 = isMatrixV2Scheme(
    suggestionScheme ?? (difficultyProjected ? difficultyView?.difficulty?.scheme : null),
    baseDimensions,
  )
  const readOnlyLabel = difficultySuggestion?.difficulty_label
    ?? suggestionAssessment?.difficulty_label
    ?? (difficultyProjected ? difficultyView?.difficulty?.label : null)
    ?? null
  const readOnlyTotal = difficultySuggestion?.difficulty_total_score
    ?? suggestionAssessment?.difficulty_total_score
    ?? (difficultyProjected ? difficultyView?.difficulty?.total_score : null)
    ?? null
  const dimensionKeySignature = useMemo(() => baseDimensions.map((item) => item.key).join(','), [baseDimensions])

  useEffect(() => {
    if (initializedEntries.current) return
    initializedEntries.current = true
    setEntries(baseEntries.map((entry) => ({
      stable_id: entry.stable_id,
      role: (ROLES as readonly string[]).includes(entry.role) ? entry.role as MetadataKnowledgeEntryInput['role'] : 'core',
      sub_question: entry.sub_question ?? null,
      evidence: (entry.evidence ?? []).map((item) => ({ type: item.type, ref: item.ref })),
    })))
  }, [baseEntries])

  useEffect(() => {
    if (initializedDimensionKeys.current === dimensionKeySignature) return
    initializedDimensionKeys.current = dimensionKeySignature
    setLevels(Object.fromEntries(baseDimensions.map((dimension) => [dimension.key, {
      level: dimension.level ?? '',
      uncertain: dimension.uncertain || !dimension.level,
      evidence_type: dimension.evidence_type ?? 'source',
      evidence_ref: dimension.evidence_ref ?? '',
      note: dimension.note ?? '',
    }])))
  }, [baseDimensions, dimensionKeySignature])

  const loadCatalog = useCallback(async (params: { keyword?: string; parent?: string } = {}) => {
    setCatalogError(null)
    try {
      const version = catalog ?? await getCurrentMetadataTaxonomy()
      setCatalog(version)
      return await listMetadataTaxonomyEntries(version.version_id, { ...params, page_size: 20 })
    } catch (cause) {
      setCatalogError(metadataErrorMessage(cause))
      return null
    }
  }, [catalog])

  /** stale 或运行已取消：禁止确认/修正，只允许跳过。 */
  const blocked = (dimension: Dimension) =>
    (view.dimensions[dimension].stale && !view.dimensions[dimension].fresh_suggestion) || runStatus === 'cancelled'

  const buildDecisions = (): MetadataDecisionItemInput[] => {
    const decisions: MetadataDecisionItemInput[] = []
    for (const dimension of dimensions) {
      const action = actions[dimension]
      if (blocked(dimension) && action !== 'skip') continue
      const suggestion = dimension === 'knowledge' ? knowledgeSuggestion : difficultySuggestion
      const item: MetadataDecisionItemInput = {
        dimension, action,
        assessment_id: suggestion?.id ?? view.dimensions[dimension].current_assessment?.id ?? null,
        reason: reasons[dimension].trim() || null,
      }
      if (action === 'replace') {
        if (dimension === 'knowledge') item.knowledge_entries = entries
        else item.difficulty_levels = Object.fromEntries(baseDimensions.map(({ key }) => {
          const draft = levels[key]
          if (!matrixV2) return [key, draft]
          return [key, {
            ...draft, level: draft.uncertain ? undefined : draft.level,
            evidence_ref: draft.evidence_ref.trim() || null, note: draft.note.trim() || null,
          }]
        }))
      }
      decisions.push(item)
    }
    return decisions
  }

  const validate = (): string | null => {
    for (const dimension of dimensions) {
      const action = actions[dimension]
      if (blocked(dimension) && action !== 'skip') {
        return dimension === 'knowledge' ? '知识点结果已失效，不能应用。' : '难度结果已失效，不能应用。'
      }
      if (action === 'replace' && !reasons[dimension].trim()) {
        return dimension === 'knowledge' ? '修正知识点必须填写理由。' : '修正难度必须填写理由。'
      }
    }
    if (dimensions.includes('knowledge') && actions.knowledge === 'replace') {
      if (!entries.length) return '修正知识点至少需要一个条目。'
      if (!entries.some((entry) => entry.role === 'core')) return '修正知识点至少需要一个 core 角色条目。'
      if (entries.some((entry) => !entry.stable_id.trim())) return '知识点标准 ID 不能为空。'
    }
    if (dimensions.includes('difficulty') && actions.difficulty === 'replace') {
      if (!baseDimensions.length) return matrixV2 ? '缺少三维难度明细，无法修正难度，请先发起分析。' : '缺少八维明细，无法修正难度，请先发起分析。'
      for (const dimension of baseDimensions) {
        const draft = levels[dimension.key]
        if (!draft || (!draft.uncertain && !draft.level)) return `维度「${dimension.name || dimension.key}」需要选择等级或标记不确定。`
      }
    }
    return null
  }

  const submit = async () => {
    if (busy) return
    const problem = validate()
    if (problem) { setError(problem); return }
    setBusy(true)
    setError(null)
    setConflict(null)
    setNotice(null)
    try {
      // 提交最新版本：先确认知识点会递增 question.version，同一评估仍可继续确认难度。
      const latest = await getQuestionMetadata(questionId)
      await postQuestionMetadataDecisions(questionId, {
        question_version: latest.version,
        decisions: buildDecisions(),
      })
      setNotice('人工复核已应用；题目与元数据已刷新。')
      await onApplied()
    } catch (cause) {
      if (isConflict(cause)) {
        setConflict('题目或评估已变化（409），当前内容未自动覆盖。请刷新后基于最新版本重新确认。')
      } else {
        setError(metadataErrorMessage(cause))
      }
    } finally {
      setBusy(false)
    }
  }

  const refresh = async () => {
    setBusy(true)
    setConflict(null)
    try {
      await onApplied()
      setNotice('已刷新到最新题目与元数据。')
    } catch (cause) {
      setError(metadataErrorMessage(cause))
    } finally {
      setBusy(false)
    }
  }

  if (!dimensions.length) return null
  return (
    <section aria-label="人工复核" className="space-y-4 border-t border-slate-200 pt-4">
      <h3 className="font-medium">人工复核（确认、修正或跳过）</h3>
      {error ? <p role="alert" className="rounded-lg bg-red-50 p-3 text-sm text-red-700">{error}</p> : null}
      {conflict ? <div role="alert" className="space-y-2 rounded-lg bg-amber-50 p-3 text-sm text-amber-900">
        <p>{conflict}</p>
        <button type="button" className={buttonClass} disabled={busy} onClick={() => void refresh()}>刷新最新版本</button>
      </div> : null}
      {notice ? <p role="status" className="text-sm text-slate-600">{notice}</p> : null}

      {dimensions.includes('knowledge') && <>
        <ActionPicker
          label="知识点"
          action={actions.knowledge}
          disabled={busy}
          blocked={blocked('knowledge')}
          blockedText="知识点结果已失效（题目内容变化或运行已取消），禁止应用（可跳过）。"
          suggestion={knowledgeSuggestion}
          onAction={(action) => setActions((current) => ({ ...current, knowledge: action }))}
        />
        {actions.knowledge === 'replace' ? <KnowledgeEditor
          entries={entries} busy={busy} catalogError={catalogError}
          onChange={setEntries} onLoadCatalog={loadCatalog}
        /> : null}
      </>}

      {dimensions.includes('difficulty') && <>
        <ActionPicker
          label="难度"
          action={actions.difficulty}
          disabled={busy}
          blocked={blocked('difficulty')}
          blockedText="难度结果已失效（题目内容变化或运行已取消），禁止应用（可跳过）。"
          suggestion={difficultySuggestion}
          onAction={(action) => setActions((current) => ({ ...current, difficulty: action }))}
        />
        {matrixV2 || difficultyView?.calibration_status !== 'calibrated' || difficultySuggestion?.calibration_status !== 'calibrated' ? (
          <p className="rounded-lg bg-amber-50 p-3 text-sm text-amber-900">
            {matrixV2
              ? '当前档位按三维规则评定，尚未用学生作答数据校准。'
              : '难度规则尚未校准：当前分数是未校准估计分，人工确认不会使其变为已校准，该提示不可消除。'}
          </p>
        ) : null}
        {actions.difficulty === 'replace' ? <DifficultyEditor
          dimensions={baseDimensions} levels={levels} busy={busy}
          matrixV2={matrixV2} readOnlyLabel={readOnlyLabel} readOnlyTotal={readOnlyTotal}
          onChange={setLevels}
        /> : null}
      </>}

      <label className="grid gap-1 text-sm">理由（修正知识点或难度时必填）
        <textarea
          aria-label="复核理由"
          className={`${inputClass} font-normal`} rows={2} disabled={busy}
          value={reasons.knowledge || reasons.difficulty}
          onChange={(event) => {
            const value = event.target.value
            setReasons({ knowledge: value, difficulty: value })
          }}
        />
      </label>
      <button type="button" className={buttonClass} disabled={busy} onClick={() => void submit()}>
        {busy ? '提交中' : '应用人工复核'}
      </button>
      <p className="text-xs text-slate-500">
        {matrixV2
          ? '调整维度并提交后，系统会重新查表确定难度档位。'
          : '仅提交当前勾选的处理方式；总分由后端按规则重算，前端不提供总分编辑。'}
      </p>
    </section>
  )
}

function ActionPicker({ label, action, disabled, blocked, blockedText, suggestion, onAction }: {
  label: string; action: Action; disabled: boolean; blocked: boolean; blockedText: string
  suggestion: { id: string; source: string } | null
  onAction: (action: Action) => void
}) {
  return (
    <fieldset className="space-y-2 rounded-lg border border-slate-200 p-3 text-sm">
      <legend className="px-1 font-medium">{label}</legend>
      <p className="text-slate-600">
        {suggestion ? `可确认的评估：${suggestion.id} · ${metadataSourceLabel(suggestion.source)}` : '暂无待确认的评估建议。'}
      </p>
      {blocked ? <p className="text-amber-800">{blockedText}</p> : null}
      {(['confirm', 'replace', 'skip'] as const).map((option) => (
        <label key={option} className="mr-4 inline-flex items-center gap-1">
          <input
            type="radio" name={`metadata-${label}-action`} value={option}
            checked={action === option} disabled={disabled || (blocked && option !== 'skip')}
            onChange={() => onAction(option)}
          />
          {option === 'confirm' ? '确认建议' : option === 'replace' ? '修正后应用' : '跳过'}
        </label>
      ))}
    </fieldset>
  )
}

function KnowledgeEditor({ entries, busy, catalogError, onChange, onLoadCatalog }: {
  entries: MetadataKnowledgeEntryInput[]; busy: boolean; catalogError: string | null
  onChange: (entries: MetadataKnowledgeEntryInput[]) => void
  onLoadCatalog: (params?: { keyword?: string; parent?: string }) => Promise<{ items: MetadataTaxonomyEntryDto[]; total: number } | null>
}) {
  const [keyword, setKeyword] = useState('')
  const [parent, setParent] = useState<string | null>(null)
  const [results, setResults] = useState<MetadataTaxonomyEntryDto[] | null>(null)
  const [total, setTotal] = useState(0)

  const search = async (nextParent: string | null) => {
    const data = await onLoadCatalog({ keyword: keyword.trim() || undefined, parent: nextParent ?? undefined })
    setParent(nextParent)
    setResults(data?.items ?? [])
    setTotal(data?.total ?? 0)
  }

  const patch = (index: number, change: Partial<MetadataKnowledgeEntryInput>) =>
    onChange(entries.map((entry, position) => position === index ? { ...entry, ...change } : entry))

  return (
    <section aria-label="修正知识点" className="space-y-3 rounded-lg bg-slate-50 p-3 text-sm">
      {entries.map((entry, index) => (
        <div key={`${entry.stable_id}:${index}`} className="space-y-2 rounded border border-slate-200 bg-white p-2">
          <div className="flex flex-wrap items-center gap-2">
            <input aria-label={`知识点 ${index + 1} 标准 ID`} className={inputClass} value={entry.stable_id} disabled={busy}
              onChange={(event) => patch(index, { stable_id: event.target.value })} />
            <select aria-label={`知识点 ${index + 1} 角色`} className={inputClass} value={entry.role} disabled={busy}
              onChange={(event) => patch(index, { role: event.target.value as MetadataKnowledgeEntryInput['role'] })}>
              {ROLES.map((role) => <option key={role} value={role}>{metadataRoleLabel(role)}</option>)}
            </select>
            <input aria-label={`知识点 ${index + 1} 小问`} className={inputClass} placeholder="小问（可选）"
              value={entry.sub_question ?? ''} disabled={busy}
              onChange={(event) => patch(index, { sub_question: event.target.value || null })} />
            <button type="button" className={buttonClass} disabled={busy} onClick={() => onChange(entries.filter((_, position) => position !== index))}>移除</button>
          </div>
          {entry.evidence.map((item, position) => (
            <div key={`${entry.stable_id}:evidence:${position}`} className="flex flex-wrap items-center gap-2">
              <select aria-label={`知识点 ${index + 1} 证据 ${position + 1} 类型`} className={inputClass} value={item.type} disabled={busy}
                onChange={(event) => patch(index, { evidence: entry.evidence.map((current, spot) => spot === position ? { ...current, type: event.target.value } : current) })}>
                <option value="source">来源证据</option>
                <option value="derived">模型推导</option>
              </select>
              <input aria-label={`知识点 ${index + 1} 证据 ${position + 1} 引用`} className={inputClass} value={item.ref} disabled={busy}
                onChange={(event) => patch(index, { evidence: entry.evidence.map((current, spot) => spot === position ? { ...current, ref: event.target.value } : current) })} />
              <button type="button" className={buttonClass} disabled={busy}
                onClick={() => patch(index, { evidence: entry.evidence.filter((_, spot) => spot !== position) })}>删除证据</button>
            </div>
          ))}
          <button type="button" className={buttonClass} disabled={busy}
            onClick={() => patch(index, { evidence: [...entry.evidence, { type: 'source', ref: '' }] })}>添加证据</button>
        </div>
      ))}
      <button type="button" className={buttonClass} disabled={busy} onClick={() => onChange([...entries, { stable_id: '', role: 'core', sub_question: null, evidence: [] }])}>添加知识点条目</button>
      <div className="space-y-2 border-t border-slate-200 pt-2">
        <p className="font-medium">从已发布目录选择标准 ID</p>
        <div className="flex flex-wrap gap-2">
          <input aria-label="目录关键词" className={inputClass} placeholder="关键词或别名" value={keyword} disabled={busy}
            onChange={(event) => setKeyword(event.target.value)} />
          <button type="button" className={buttonClass} disabled={busy} onClick={() => void search(null)}>搜索目录</button>
          {parent ? <button type="button" className={buttonClass} disabled={busy} onClick={() => void search(null)}>返回上级（当前：{parent}）</button> : null}
        </div>
        {catalogError ? <p role="alert" className="text-red-700">{catalogError}</p> : null}
        {results ? <ul className="space-y-1">
          {results.map((item) => <li key={item.stable_id} className="flex flex-wrap items-center gap-2">
            <span>{item.stable_id} · {item.name} · {item.category}{item.parent_stable_id ? ` · 上级 ${item.parent_stable_id}` : ''}</span>
            <button type="button" className={buttonClass} disabled={busy} onClick={() => onChange([...entries, {
              stable_id: item.stable_id, role: 'core', sub_question: null, evidence: [],
            }])}>选择</button>
            <button type="button" className={buttonClass} disabled={busy} onClick={() => void search(item.stable_id)}>浏览下级</button>
          </li>)}
          {!results.length ? <li>没有匹配的目录条目。</li> : null}
          {total > results.length ? <li>共 {total} 条，仅显示前 {results.length} 条。</li> : null}
        </ul> : null}
      </div>
    </section>
  )
}

function DifficultyEditor({ dimensions, levels, busy, matrixV2, readOnlyLabel, readOnlyTotal, onChange }: {
  dimensions: MetadataAssessmentDto['difficulty_dimensions']; levels: Record<string, DifficultyDraft>
  busy: boolean; matrixV2: boolean; readOnlyLabel: string | null; readOnlyTotal: string | number | null
  onChange: (levels: Record<string, DifficultyDraft>) => void
}) {
  const patch = (key: string, change: Partial<DifficultyDraft>) =>
    onChange({ ...levels, [key]: { ...levels[key], ...change } })
  return (
    <section aria-label="修正难度" className="space-y-2 rounded-lg bg-slate-50 p-3 text-sm">
      <p className="text-slate-600">{matrixV2 ? '三维等级可改为 L0–L4 或标记不确定；证据类型与引用用于说明依据。' : '八维等级可改为 L0–L4 或标记不确定；证据类型与引用用于说明依据。'}</p>
      <p className="text-amber-900">
        {matrixV2
          ? `当前档位为${metadataDifficultyTierLabel(readOnlyLabel)}。修改各维等级后，系统将在提交时重新定级。`
          : `总分由后端规则重算，不可编辑（当前：${readOnlyTotal ?? '未知'}）。`}
      </p>
      {dimensions?.map((dimension) => {
        const draft = levels[dimension.key]
        if (!draft) return null
        const label = dimension.name || dimension.key
        return <div key={dimension.key} className="space-y-2 rounded border border-slate-200 bg-white p-2">
          <p className="font-medium">
            {label}{!matrixV2 && `（${dimension.key}）`}{!matrixV2 && dimension.max_score != null ? `· 满分 ${dimension.max_score}` : ''}
          </p>
          <div className="flex flex-wrap items-center gap-2">
            <select aria-label={`${label} 等级`} className={inputClass} disabled={busy || draft.uncertain}
              value={draft.uncertain ? '' : draft.level}
              onChange={(event) => patch(dimension.key, { level: event.target.value })}>
              <option value="">请选择等级</option>
              {LEVELS.map((level) => <option key={level} value={level}>{level}</option>)}
            </select>
            <label className="inline-flex items-center gap-1">
              <input type="checkbox" aria-label={`${label} 不确定`} checked={draft.uncertain} disabled={busy}
                onChange={(event) => patch(dimension.key, { uncertain: event.target.checked, level: event.target.checked ? '' : draft.level })} />
              不确定
            </label>
            <select aria-label={`${label} 证据类型`} className={inputClass} value={draft.evidence_type} disabled={busy}
              onChange={(event) => patch(dimension.key, { evidence_type: event.target.value })}>
              <option value="source">{metadataEvidenceLabel('source')}</option>
              <option value="derived">{metadataEvidenceLabel('derived')}</option>
            </select>
            <input aria-label={`${label} 证据引用`} className={inputClass} value={draft.evidence_ref} disabled={busy}
              onChange={(event) => patch(dimension.key, { evidence_ref: event.target.value })} />
            <input aria-label={`${label} 备注`} className={inputClass} value={draft.note} disabled={busy}
              onChange={(event) => patch(dimension.key, { note: event.target.value })} />
          </div>
        </div>
      })}
      {!dimensions?.length ? <p className="text-amber-800">{matrixV2 ? '缺少三维难度明细，无法修正难度，请先发起分析。' : '缺少八维明细，无法修正难度，请先发起分析。'}</p> : null}
    </section>
  )
}

function isConflict(error: unknown): boolean {
  if (!isAxiosError(error)) return false
  const code = error.response?.data?.error?.code ?? error.response?.data?.detail?.code
  return error.response?.status === 409 || code === 'VERSION_CONFLICT' || code === 'METADATA_RESULT_STALE'
}
