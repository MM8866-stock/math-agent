'use client'

import { useEffect, useId, useRef, useState } from 'react'
import { isAxiosError } from 'axios'
import { ConfirmDialog } from '@/components/ConfirmDialog'
import { getProcessPolicy, updateProcessPolicy, type ChatBindingPurpose, type ProcessPolicyDto } from '@/lib/api'
import { toErrorView } from '@/lib/view-models/errors'
import { SettingsHint } from './SettingsHint'

const THINKING_LEVEL_OPTIONS: ReadonlyArray<{ value: string; label: string }> = [
  { value: 'inherit', label: '跟随模型默认' },
  { value: 'off', label: '关闭思考（off）' },
  { value: 'minimal', label: '极低（minimal）' },
  { value: 'low', label: '低（low）' },
  { value: 'medium', label: '中（medium）' },
  { value: 'high', label: '高（high）' },
  { value: 'xhigh', label: '超高（xhigh）' },
  { value: 'max', label: '最大（max）' },
]

const FIELDS: Record<string, { label: string; min?: number; max?: number; step?: number; options?: ReadonlyArray<{ value: string; label: string }> }> = {
  max_input_chars: { label: '输入字符预算（非 token）', min: 1000, max: 200000, step: 1 },
  timeout_seconds: { label: '单次调用超时（秒）', min: 5, max: 600, step: 1 },
  thinking_level: { label: '思考强度', options: THINKING_LEVEL_OPTIONS },
  pdf_thinking_level: { label: 'PDF 审核思考强度', options: THINKING_LEVEL_OPTIONS },
  zjw_thinking_level: { label: '组卷网审核思考强度', options: THINKING_LEVEL_OPTIONS },
  temperature: { label: '温度', min: 0, max: 2, step: 0.01 },
  top_p: { label: 'Top P', min: 0, max: 1, step: 0.01 },
  max_attempts: { label: '单次传输尝试上限（含首次）', step: 1 },
  retry_delay_seconds: { label: '失败重试间隔（秒）', min: 0, max: 60, step: 1 },
  response_format: { label: '结构化响应格式' },
  prompt_version: { label: '提示词版本' },
}

const FIELD_HINTS: Record<string, string> = {
  max_input_chars: '限制每次发送给模型的文本长度，按字符计数。',
  timeout_seconds: '限制单次模型调用的最长等待时间。',
  thinking_level: '按当前用途独立指定思考强度；选「跟随模型默认」时沿用服务商模型配置的默认思考级别。',
  pdf_thinking_level: '仅用于 PDF 导入（含规则组装）的逐题审核。推荐「极低（minimal）」，兼顾跨字段修复稳定性与速度。',
  zjw_thinking_level: '仅用于组卷网逐题视觉导入的审核。推荐「关闭思考（off）」，缩短审核耗时。',
  temperature: '控制生成结果的随机性；值越低，输出通常越稳定。',
  top_p: '控制候选内容的采样范围。',
  max_attempts: '限制一次请求最多尝试发送的次数，包含首次调用。',
  retry_delay_seconds: '调用失败后、下一次重试前等待的秒数；不是单次调用超时，0 表示不等待。',
  response_format: '规定模型返回内容的结构。',
  prompt_version: '标识当前用途使用的提示词模板。',
}

/** 生命周期仅属于用途：模型列表刷新、启用或恢复继承均不重置此处草稿。 */
export function ProcessPolicySettings({ purpose, title, onDirtyChange }: { purpose: ChatBindingPurpose; title: string; onDirtyChange?: (dirty: boolean) => void }) {
  const fieldId = useId()
  const [policy, setPolicy] = useState<ProcessPolicyDto | null>(null)
  const [draft, setDraft] = useState<Record<string, string>>({})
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
      setConflict(false)
      setError(null)
    }).catch((cause) => {
      if (!cancelled) setError(`读取流程设置失败：${toErrorView(cause).message}`)
    }).finally(() => { if (!cancelled) setLoading(false) })
    return () => { cancelled = true }
  }, [purpose, reload])

  const fieldConfig = (key: string) => key === 'max_attempts' && purpose === 'question_review'
    ? { ...FIELDS.max_attempts, label: '审核尝试上限（含首次）', min: 1, max: 5 }
    : FIELDS[key]

  // 服务端声明可调字段是权威，固定字段即使误出现在 editable_fields 也不提交。
  const editable = policy?.editable_fields.filter((key) => key !== 'max_output_tokens' && !(key in policy.fixed_parameters) && key in policy.parameters) || []
  const changed = editable.filter((key) => key in draft && draft[key] !== String(policy?.parameters[key]))
  const dirty = changed.length > 0
  const reportedDirty = useRef<{ purpose: ChatBindingPurpose; dirty: boolean } | null>(null)
  useEffect(() => {
    if (!onDirtyChange) { reportedDirty.current = null; return }
    if (reportedDirty.current?.purpose === purpose && reportedDirty.current.dirty === dirty) return
    reportedDirty.current = { purpose, dirty }
    onDirtyChange(dirty)
  }, [dirty, onDirtyChange, purpose])

  const reloadPolicy = () => {
    setDiscardOpen(false)
    setPolicy(null)
    setLoading(true)
    setError(null)
    setMessage(null)
    setReload((value) => value + 1)
  }
  const save = async () => {
    if (!policy || !dirty || loading || conflict || savingRef.current) return
    const parameters: Record<string, number | string> = {}
    for (const key of changed) {
      const raw = draft[key]
      const numeric = typeof policy.parameters[key] === 'number'
      const value = numeric ? Number(raw) : raw
      const bounds = fieldConfig(key)
      if (numeric && (!raw.trim() || !Number.isFinite(value) || (bounds?.min !== undefined && Number(value) < bounds.min) || (bounds?.max !== undefined && Number(value) > bounds.max) || (bounds?.step === 1 && !Number.isInteger(value)))) {
        setError(`${bounds?.label || key}的值无效，请检查范围。`)
        return
      }
      parameters[key] = value
    }
    savingRef.current = true
    setSaving(true)
    setError(null)
    setMessage(null)
    try {
      const saved = await updateProcessPolicy(purpose, { version: policy.version, parameters })
      if (!mounted.current) return
      setPolicy(saved)
      setDraft({})
      setMessage(purpose === 'question_review'
        ? '已保存，仅影响新任务及显式采用当前配置的审核。'
        : '已保存，仅影响新任务。')
    } catch (cause) {
      if (!mounted.current) return
      const view = toErrorView(cause)
      const hasConflict = view.conflict || (isAxiosError(cause) && cause.response?.status === 409)
      setConflict(hasConflict)
      setError(hasConflict
        ? '流程设置已被其他管理员更新，当前编辑已保留；不会自动覆盖。请记录修改后重新读取最新版本再编辑。'
        : view.message)
    } finally {
      savingRef.current = false
      if (mounted.current) setSaving(false)
    }
  }

  return <section aria-label={`${title}流程设置`} className="space-y-3 rounded-xl border border-slate-200 bg-white p-3">
    <div className="flex items-center gap-1">
      <h3 className="text-sm font-semibold text-slate-950">{title}</h3>
      <SettingsHint label={`${title}流程设置说明`}>控制当前用途的输入长度、生成方式和调用时限。</SettingsHint>
    </div>
    {loading ? <p role="status">正在读取流程设置…</p> : null}
    {error ? <p role="alert" className="text-sm text-red-700">{error}</p> : null}
    {message ? <p role="status" className="text-sm text-emerald-800">{message}</p> : null}
    {policy ? <div className="grid gap-3 sm:grid-cols-3">
      {editable.map((key) => {
        const field = fieldConfig(key)
        const label = field?.label || key
        return <div key={key} className="min-w-0 space-y-1 text-sm text-slate-700">
          <div className="flex items-center gap-1">
            <label htmlFor={`${fieldId}-${key}`}>{label}</label>
            {FIELD_HINTS[key] ? <SettingsHint label={`${label}说明`}>{FIELD_HINTS[key]}</SettingsHint> : null}
          </div>
          {field?.options ? (
            <select
              id={`${fieldId}-${key}`}
              aria-label={label}
              value={draft[key] ?? String(policy.parameters[key])}
              disabled={loading || saving}
              onChange={(event) => { setDraft((current) => ({ ...current, [key]: event.target.value })); setMessage(null) }}
              className="w-full min-w-0 rounded-lg border border-slate-300 bg-white px-2.5 py-1.5"
            >
              {field.options.map((option) => (
                <option key={option.value} value={option.value}>{option.label}</option>
              ))}
            </select>
          ) : (
            <input id={`${fieldId}-${key}`} aria-label={label} type={typeof policy.parameters[key] === 'number' ? 'number' : 'text'} min={field?.min} max={field?.max} step={field?.step || 'any'}
              value={draft[key] ?? String(policy.parameters[key])} disabled={loading || saving}
              onChange={(event) => { setDraft((current) => ({ ...current, [key]: event.target.value })); setMessage(null) }}
              className="w-full min-w-0 rounded-lg border border-slate-300 px-2.5 py-1.5" />
          )}
        </div>
      })}
    </div> : null}
    <div className="flex flex-wrap items-center gap-2">
      {policy ? <button type="button" disabled={!dirty || saving || loading || conflict} onClick={() => void save()} className="rounded-lg bg-slate-950 px-3 py-1.5 text-sm text-white disabled:opacity-50">{saving ? '保存中' : '保存流程设置'}</button> : null}
      <button type="button" disabled={saving || loading} onClick={() => dirty ? setDiscardOpen(true) : reloadPolicy()} className="rounded-lg border border-slate-300 px-3 py-1.5 text-sm disabled:opacity-50">重新读取</button>
      {dirty ? <p role="status" className="text-xs text-amber-800">有未保存修改</p> : null}
    </div>
    {policy ? <details className="border-t border-slate-100 pt-2 text-xs text-slate-600">
      <summary className="w-fit cursor-pointer rounded font-medium focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-slate-500">技术详情</summary>
      <div className="mt-2 space-y-2 rounded-lg bg-slate-50 p-3">
        <p className="break-words">流程版本 {policy.version} · 初始化来源：{policy.initialization_source} · 版本创建时间：{policy.created_at}</p>
        <p>输入按字符计数，上下文窗口和最大输出 tokens 统一使用服务商模型配置。{purpose === 'question_review'
          ? 'PDF 和组卷网的审核思考强度独立设置。选择「跟随模型默认」时沿用服务商模型配置。'
          : '思考强度可在此按用途独立覆盖（默认跟随服务商模型配置）。'}</p>
        <h4 className="font-medium">执行约束（只读）</h4>
        <dl>{Object.entries({ ...Object.fromEntries(Object.entries(policy.parameters).filter(([key]) => key !== 'max_output_tokens' && !editable.includes(key))), ...policy.fixed_parameters }).filter(([key]) => key !== 'max_output_tokens').map(([key, value]) =>
          <div key={key} className="mt-1 flex flex-wrap gap-2 break-words"><dt>{fieldConfig(key)?.label || key}（{key}）</dt><dd className="min-w-0">{String(value)}</dd></div>,
        )}</dl>
        <p>{purpose === 'question_review'
          ? '审核尝试上限包含首次调用，每题最多 5 次。失败重试间隔只控制调用失败后的等待，不改变单次调用超时。新任务及显式采用当前配置的审核使用新设置，旧任务沿用已冻结的配置。'
          : 'JSON 与提示词约束用于可靠解析；传输尝试上限只约束单次传输，不代表整任务仅调用一次。阶段操作预算另行记录在任务实际执行配置中。'}</p>
      </div>
    </details> : null}
    <ConfirmDialog open={discardOpen} title="放弃本地流程设置修改？" description="重新读取会用最新已保存版本替换本地草稿，不会保存当前编辑。" confirmLabel="放弃修改并重新读取" onCancel={() => setDiscardOpen(false)} onConfirm={reloadPolicy} />
  </section>
}
