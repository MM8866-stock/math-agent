'use client'

import { useEffect, useId, useRef, useState } from 'react'
import { getProcessPolicy, updateProcessPolicy, type ChatBindingPurpose, type ModelProviderModelDto, type ProcessPolicyDto, type ThinkingLevel } from '@/lib/api'
import { toErrorView } from '@/lib/view-models/errors'
import { isAssignmentConflict } from './assignmentSettings'
import { CropBindingConfirmation } from './CropBindingConfirmation'
import { maxThinkingLevel, normalizeThinkingLevels, THINKING_LEVEL_LABELS, THINKING_LEVELS } from './modelDefaults'
import { SettingsHint } from './SettingsHint'

const THINKING_LEVEL_OPTIONS: ReadonlyArray<{ value: string; label: string }> = [
  { value: 'inherit', label: '跟随模型默认' },
  ...THINKING_LEVELS.map((level) => ({ value: level, label: THINKING_LEVEL_LABELS[level] })),
]

function levelLabel(value: string): string {
  return THINKING_LEVEL_OPTIONS.find((option) => option.value === value)?.label ?? value
}

const VISION_FIELDS = [{ key: 'thinking_level', label: '思考强度' }]
const SECONDARY_REVIEW_FIELDS = [{ key: 'thinking_level', label: '二次审核思考强度' }]
const SOLUTION_GENERATION_FIELDS = [{ key: 'thinking_level', label: '答案与解析生成思考强度' }]
const REVIEW_FIELDS = [
  { key: 'pdf_thinking_level', label: 'PDF 审核思考强度', hint: '用于 PDF 导入的逐题审核。' },
  { key: 'zjw_thinking_level', label: '组卷网审核思考强度', hint: '用于组卷网逐题视觉导入的审核。' },
]

export function ProcessPolicySettings({ purpose, title, stale = false, model, modelName, onDirtyChange, onSavingChange }: {
  purpose: ChatBindingPurpose
  title: string
  stale?: boolean
  model?: ModelProviderModelDto | null
  modelName?: string | null
  onDirtyChange?: (dirty: boolean) => void
  onSavingChange?: (saving: boolean) => void
}) {
  const fieldId = useId()
  const [policy, setPolicy] = useState<ProcessPolicyDto | null>(null)
  const [draft, setDraft] = useState<Record<string, string>>({})
  const [dynamicDraft, setDynamicDraft] = useState<boolean | null>(null)
  const [autoSecondaryDraft, setAutoSecondaryDraft] = useState<boolean | null>(null)
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [conflict, setConflict] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [message, setMessage] = useState<string | null>(null)
  const [reload, setReload] = useState(0)
  const [discardOpen, setDiscardOpen] = useState(false)
  const mounted = useRef(false)
  const savingRef = useRef(false)

  useEffect(() => {
    mounted.current = true
    return () => { mounted.current = false }
  }, [])

  useEffect(() => {
    let cancelled = false
    getProcessPolicy(purpose).then((next) => {
      if (cancelled) return
      setPolicy(next)
      setDraft({})
      setDynamicDraft(null)
      setAutoSecondaryDraft(null)
      setConflict(false)
      setError(null)
    }).catch((cause) => {
      if (!cancelled) setError(`读取流程设置失败：${toErrorView(cause).message}`)
    }).finally(() => { if (!cancelled) setLoading(false) })
    return () => { cancelled = true }
  }, [purpose, reload])

  const fields = purpose === 'question_review' ? REVIEW_FIELDS
    : purpose === 'question_secondary_review' ? SECONDARY_REVIEW_FIELDS
      : purpose === 'question_solution_generation' ? SOLUTION_GENERATION_FIELDS : VISION_FIELDS
  const editable = policy ? fields.filter(({ key }) => policy.editable_fields.includes(key)
    && !(key in policy.fixed_parameters) && key in policy.parameters) : []
  const changed = editable.filter(({ key }) => key in draft && draft[key] !== String(policy?.parameters[key]))
  // 旧策略未声明该字段时不发送任何新参数；开关不影响组卷网和独立二审。
  const dynamicEditable = purpose === 'question_review' && policy?.editable_fields.includes('pdf_dynamic_thinking')
    && !('pdf_dynamic_thinking' in policy.fixed_parameters)
  const savedDynamic = policy?.parameters.pdf_dynamic_thinking === true
  const dynamic = dynamicDraft ?? savedDynamic
  const dynamicChanged = dynamicEditable && dynamic !== savedDynamic
  // 导入自动二审开关仅控制新建导入任务，与模型启停、单题重解析和元数据条件复核解耦。
  const autoSecondaryEditable = purpose === 'question_secondary_review'
    && Boolean(policy?.editable_fields.includes('import_secondary_review_enabled'))
    && !(policy && 'import_secondary_review_enabled' in policy.fixed_parameters)
  const savedAutoSecondary = policy?.parameters.import_secondary_review_enabled !== false
  const autoSecondary = autoSecondaryDraft ?? savedAutoSecondary
  const autoSecondaryChanged = autoSecondaryEditable && autoSecondary !== savedAutoSecondary
  const dirty = changed.length > 0 || Boolean(dynamicChanged) || Boolean(autoSecondaryChanged)
  const reportedDirty = useRef<{ purpose: ChatBindingPurpose; dirty: boolean } | null>(null)
  useEffect(() => {
    if (!onDirtyChange) { reportedDirty.current = null; return }
    if (reportedDirty.current?.purpose === purpose && reportedDirty.current.dirty === dirty) return
    reportedDirty.current = { purpose, dirty }
    onDirtyChange(dirty)
  }, [dirty, onDirtyChange, purpose])

  const supportedLevels = model ? normalizeThinkingLevels(model.thinking_levels, model.supports_reasoning) : null
  const supportedSet = supportedLevels ? new Set<string>(supportedLevels) : null
  const pdfLevel = draft.pdf_thinking_level ?? String(policy?.parameters.pdf_thinking_level ?? 'inherit')
  const dynamicSupported = ['low', 'medium', 'high', 'xhigh', 'max'].includes(pdfLevel) && supportedSet?.has(pdfLevel)
  const invalidDynamic = dynamic && !dynamicSupported && (dynamicChanged || changed.some(({ key }) => key === 'pdf_thinking_level'))
  const ceiling = model ? maxThinkingLevel(model) : null
  const selectableOptions = supportedSet
    ? THINKING_LEVEL_OPTIONS.filter((option) => option.value === 'inherit' || supportedSet.has(option.value))
    : THINKING_LEVEL_OPTIONS

  const reloadPolicy = () => {
    setDiscardOpen(false)
    setPolicy(null)
    setLoading(true)
    setError(null)
    setMessage(null)
    setReload((value) => value + 1)
  }
  const save = async () => {
    if (!policy || !dirty || invalidDynamic || loading || conflict || stale || savingRef.current) return
    const parameters: ProcessPolicyDto['parameters'] = Object.fromEntries(changed.map(({ key }) => [key, draft[key]]))
    if (dynamicChanged) parameters.pdf_dynamic_thinking = dynamic
    if (autoSecondaryChanged) parameters.import_secondary_review_enabled = autoSecondary
    savingRef.current = true
    setSaving(true)
    onSavingChange?.(true)
    setError(null)
    setMessage(null)
    try {
      const saved = await updateProcessPolicy(purpose, { version: policy.version, parameters })
      if (!mounted.current) return
      setPolicy(saved)
      setDraft({})
      setDynamicDraft(null)
      setAutoSecondaryDraft(null)
      setMessage(autoSecondaryChanged
        ? '已保存，仅影响新建导入任务的自动二次审核，不影响单题重解析和元数据条件复核。'
        : dynamicChanged ? '已保存，仅影响新建 PDF 任务的初审，不改变已有任务。' : purpose === 'question_review'
          ? '已保存，仅影响新任务及显式采用当前配置的审核。'
          : '已保存，仅影响新任务。')
    } catch (cause) {
      if (!mounted.current) return
      const view = toErrorView(cause)
      const hasConflict = isAssignmentConflict(cause)
      setConflict(hasConflict)
      setError(hasConflict
        ? '流程设置已被其他管理员更新，当前编辑已保留；不会自动覆盖。请记录修改后重新读取最新版本再编辑。'
        : view.message)
    } finally {
      savingRef.current = false
      if (mounted.current) {
        setSaving(false)
        onSavingChange?.(false)
      }
    }
  }

  return <section aria-label={`${title}流程设置`} className="space-y-3 rounded-xl border border-slate-200 bg-white p-3">
    <p className="text-sm text-slate-600">「跟随模型默认」会采用服务商模型配置的思考级别。</p>
    {model ? (
      <p className="rounded-lg bg-slate-50 px-3 py-2 text-xs text-slate-700">
        当前绑定模型：<span className="font-medium text-slate-900">{model.alias || model.display_name || modelName || model.id}</span>
        {' · '}
        {ceiling === 'off'
          ? '仅支持关闭思考（off）'
          : `最高支持 ${THINKING_LEVEL_LABELS[ceiling as ThinkingLevel]}（向下兼容：${supportedLevels?.join(' / ')}）`}
      </p>
    ) : model === null ? (
      <p className={`rounded-lg px-3 py-2 text-xs ${(purpose === 'question_secondary_review' || purpose === 'question_solution_generation' || purpose === 'english_collocation_grading') && !modelName
        ? 'bg-slate-100 text-slate-700' : 'bg-amber-50 text-amber-900'}`}>
        {modelName ? `当前绑定的模型「${modelName}」未在服务商配置中，` : '当前尚未绑定生效模型，'}暂按全部思考强度展示。
      </p>
    ) : null}
    {loading ? <p role="status">正在读取流程设置…</p> : null}
    {error ? <p role="alert" className="text-sm text-red-700">{error}</p> : null}
    {message ? <p role="status" className="text-sm text-emerald-800">{message}</p> : null}
    {policy && editable.length === 0 && <p className="text-sm text-slate-600">此角色当前没有可调的思考强度。</p>}
    {policy && editable.length > 0 && <div className="grid gap-3 sm:grid-cols-2">
      {editable.map(({ key, label }) => {
        const hint = REVIEW_FIELDS.find((field) => field.key === key)?.hint
        const savedValue = String(policy.parameters[key])
        const currentValue = draft[key] ?? savedValue
        const savedIncompatible = Boolean(supportedSet && savedValue !== 'inherit' && !supportedSet.has(savedValue))
        return <div key={key} className="min-w-0 space-y-1 text-sm text-slate-700">
          <div className="flex items-center gap-1">
            <label htmlFor={`${fieldId}-${key}`}>{label}</label>
            {hint && <SettingsHint label={`${label}说明`}>{hint}</SettingsHint>}
          </div>
          <select
            id={`${fieldId}-${key}`}
            value={currentValue}
            disabled={loading || saving || stale}
            onChange={(event) => { setDraft((current) => ({ ...current, [key]: event.target.value })); setMessage(null) }}
            className="w-full min-w-0 rounded-lg border border-slate-300 bg-white px-2.5 py-1.5"
          >
            {selectableOptions.map((option) => (
              <option key={option.value} value={option.value}>{option.label}</option>
            ))}
            {savedIncompatible ? (
              <option value={savedValue} disabled>{levelLabel(savedValue)}（当前模型不支持）</option>
            ) : null}
          </select>
          {key === 'pdf_thinking_level' && dynamicEditable ? (
            <div className="mt-2 space-y-1 rounded-lg bg-slate-50 p-2.5">
              <label className="flex items-center gap-2 font-medium">
                <input type="checkbox" checked={dynamic} aria-describedby={`${fieldId}-dynamic-hint`}
                  disabled={loading || saving || stale || conflict || (!dynamic && !dynamicSupported)}
                  onChange={(event) => { setDynamicDraft(event.target.checked); setMessage(null) }} />
                PDF 动态初审
              </label>
              <p id={`${fieldId}-dynamic-hint`} className="text-xs leading-5 text-slate-600">
                仅新建 PDF 任务生效。开启后按题调整，最多使用所选档位，不影响组卷网和独立二审。
              </p>
              {!dynamicSupported ? <p className="text-xs leading-5 text-amber-800">
                {!supportedSet?.has(pdfLevel) && !['inherit', 'off', 'minimal'].includes(pdfLevel)
                  ? '当前模型未明确支持所选档位，不能自动调档。'
                  : '请先选择模型支持的低档（low）或更高档位。跟随默认、关闭或最低档时不自动调档。'}
                {invalidDynamic ? '请关闭动态初审或改选受支持的档位后保存。' : null}
              </p> : null}
            </div>
          ) : null}
          {key === 'thinking_level' && autoSecondaryEditable ? (
            <div className="mt-2 space-y-1 rounded-lg bg-slate-50 p-2.5">
              <label className="flex items-center gap-2 font-medium">
                <input
                  type="checkbox"
                  checked={autoSecondary}
                  aria-describedby={`${fieldId}-auto-secondary-hint`}
                  disabled={loading || saving || stale || conflict}
                  onChange={(event) => { setAutoSecondaryDraft(event.target.checked); setMessage(null) }}
                />
                导入自动二次审核
              </label>
              <p id={`${fieldId}-auto-secondary-hint`} className="text-xs leading-5 text-slate-600">
                仅影响新建导入任务。开启时，初审不确定或高风险修改会自动交由二次审核模型终审并直接修复；关闭后跳过自动二审（常规初审修改直接放行，初审不确定直接转人工），不影响人工审核台的「单题重解析」和元数据分析条件复核。
              </p>
            </div>
          ) : null}
          {savedIncompatible && currentValue === savedValue ? (
            <p role="alert" className="text-xs leading-5 text-amber-800">
              当前已保存「{levelLabel(savedValue)}」，但模型仅支持 {supportedLevels?.join(' / ')}。请改选兼容档位并保存，或前往「服务商与模型」调高该模型的思考强度上限。
            </p>
          ) : null}
        </div>
      })}
    </div>}
    <div className="flex flex-wrap items-center gap-2">
      {editable.length > 0 ? <button type="button" disabled={!dirty || invalidDynamic || saving || loading || conflict || stale} onClick={() => void save()} className="rounded-lg bg-slate-950 px-3 py-1.5 text-sm text-white disabled:opacity-50">{saving ? '保存中' : '保存思考强度'}</button> : null}
      <button type="button" disabled={saving || loading} onClick={() => dirty ? setDiscardOpen(true) : reloadPolicy()} className="rounded-lg border border-slate-300 px-3 py-1.5 text-sm disabled:opacity-50">重新读取</button>
      {dirty ? <p role="status" className="text-xs text-amber-800">有未保存修改</p> : null}
    </div>
    {discardOpen && <CropBindingConfirmation insideDrawer title="放弃本地修改？" description="重新读取将以最新已保存的思考强度替换本地草稿。" confirmLabel="放弃修改并重新读取" onCancel={() => setDiscardOpen(false)} onConfirm={reloadPolicy} />}
  </section>
}
