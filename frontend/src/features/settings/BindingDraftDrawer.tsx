'use client'

import { useRef, useState, type FormEvent } from 'react'
import {
  createLlmDraft, getModelProviderModels,
  type LlmDraftTargetDto, type LlmPurpose, type ModelDiscoveryDto, type ModelProviderDto,
} from '@/lib/api'
import { toErrorView } from '@/lib/view-models/errors'
import { toModelDiscoveryView } from '@/lib/view-models/settings'

function newTarget(providerId: string): LlmDraftTargetDto {
  return { provider_id: providerId, model_name: '', parameters: {
    schema_version: 1, temperature: 0.1, max_tokens: 4096,
    timeout_seconds: 30, response_format: { type: 'json_object' },
  } }
}

interface Props {
  purpose: LlmPurpose
  providers: ModelProviderDto[]
  onSaved: () => Promise<void>
  onClose: () => void
  onRefresh: () => Promise<void>
}

export function BindingDraftDrawer({ purpose, providers, onSaved, onClose, onRefresh }: Props) {
  const enabled = providers.filter((p) => p.enabled)
  const [primary, setPrimary] = useState(() => newTarget(enabled[0]?.id || ''))
  const [fallback, setFallback] = useState(() => newTarget(enabled[0]?.id || ''))
  const [useFallback, setUseFallback] = useState(false)
  const [authorized, setAuthorized] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const running = useRef(false)

  const save = async (event: FormEvent) => {
    event.preventDefault()
    if (running.current || (useFallback && !authorized)) return
    running.current = true
    setBusy(true)
    setError(null)
    try {
      await createLlmDraft(purpose, {
        ...primary, model_name: primary.model_name.trim(),
        ...(purpose === 'llm_analyzer' && useFallback ? {
          fallback: { ...fallback, model_name: fallback.model_name.trim() },
          fallback_data_transfer_authorized: true,
        } : {}),
      })
      await onSaved()
    } catch (saveError) {
      const view = toErrorView(saveError)
      setError(view.conflict ? '配置已更新，输入已保留；请检查最新状态后重新保存。' : view.message)
      if (view.conflict) {
        try { await onRefresh() } catch { setError('配置已更新但刷新失败，输入已保留，请刷新状态后重试。') }
      }
    } finally { running.current = false; setBusy(false) }
  }

  return <section role="dialog" aria-label="新建 LLM 配置草稿" className="rounded-xl border border-slate-300 bg-slate-50 p-4">
    <h3 className="font-semibold">新建{purpose === 'llm_analyzer' ? '切题' : '审核'}大模型草稿</h3>
    <p className="my-3 text-sm text-slate-600">保存新版本，不覆盖已生效配置；保存后必须单独测试并确认启用。</p>
    <form onSubmit={(event) => void save(event)} className="space-y-4">
      <fieldset disabled={busy} className="space-y-4">
        <TargetFields target={primary} providers={enabled} onChange={setPrimary} />
        {purpose === 'llm_analyzer' ? <>
          <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={useFallback} onChange={(event) => { setUseFallback(event.target.checked); setAuthorized(false) }} />配置独立备用模型</label>
          {useFallback ? <div className="space-y-3 rounded-lg border border-amber-200 p-3">
            <TargetFields target={fallback} providers={enabled} prefix="备用" onChange={(target) => { setFallback(target); setAuthorized(false) }} />
            <label className="flex items-start gap-2 text-sm"><input type="checkbox" checked={authorized} onChange={(event) => setAuthorized(event.target.checked)} />允许将同一输入发送到备用服务商；我已确认数据传输授权。</label>
          </div> : null}
        </> : <p className="text-xs text-slate-500">审核用途不支持备用；配置纳管不代表已启用自动 LLM 审核。</p>}
      </fieldset>
      {error ? <p role="alert" className="text-sm text-red-700">{error}</p> : null}
      <div className="flex flex-wrap gap-2">
        <button type="submit" disabled={busy || !primary.provider_id || !primary.model_name.trim() || (useFallback && (!authorized || !fallback.model_name.trim() || !fallback.provider_id))} className="rounded-lg bg-slate-950 px-3 py-2 text-sm text-white disabled:opacity-40">{busy ? '保存中' : '保存 LLM 草稿'}</button>
        <button type="button" disabled={busy} onClick={onClose} className="rounded-lg border border-slate-300 px-3 py-2 text-sm">取消</button>
      </div>
    </form>
  </section>
}

function TargetFields({ target, providers, prefix = '', onChange }: {
  target: LlmDraftTargetDto; providers: ModelProviderDto[]; prefix?: string; onChange: (target: LlmDraftTargetDto) => void
}) {
  const [discovery, setDiscovery] = useState<ModelDiscoveryDto | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [loading, setLoading] = useState(false)
  const discoveryRequest = useRef(0)
  const discover = async () => {
    const sequence = ++discoveryRequest.current
    setLoading(true); setError(null)
    try {
      const result = await getModelProviderModels(target.provider_id)
      if (sequence === discoveryRequest.current) setDiscovery(result)
    } catch (requestError) {
      if (sequence === discoveryRequest.current) setError(toErrorView(requestError).message)
    } finally { if (sequence === discoveryRequest.current) setLoading(false) }
  }
  return <div className="grid gap-3">
    <label className="grid gap-1 text-sm">{prefix}服务商<select required value={target.provider_id} onChange={(event) => { discoveryRequest.current++; setLoading(false); setDiscovery(null); setError(null); onChange({ ...target, provider_id: event.target.value, model_name: '' }) }} className="rounded-lg border border-slate-300 p-2">
      {!providers.length ? <option value="">无可用服务商</option> : null}
      {providers.map((provider) => <option key={provider.id} value={provider.id}>{provider.name}</option>)}
    </select></label>
    <label className="grid gap-1 text-sm">{prefix}模型名称<input required maxLength={256} value={target.model_name} onChange={(event) => onChange({ ...target, model_name: event.target.value })} className="rounded-lg border border-slate-300 p-2" /></label>
    <button type="button" disabled={loading || !target.provider_id} onClick={() => void discover()} className="justify-self-start rounded-lg border border-slate-300 px-3 py-2 text-sm">{loading ? '读取中' : `读取${prefix}可用模型`}</button>
    {discovery ? <>
      <p className="text-xs text-amber-800">{toModelDiscoveryView(discovery).sourceLabel}；模型名仍需能力测试。</p>
      <label className="grid gap-1 text-sm">{prefix}发现的模型<select value="" onChange={(event) => { if (event.target.value) onChange({ ...target, model_name: event.target.value }) }} className="rounded-lg border border-slate-300 p-2"><option value="">选择模型或继续手动输入</option>{discovery.models.filter((m) => m.type !== 'embedding').map((m) => <option key={m.id} value={m.id}>{m.id}（{m.type === 'unknown' ? '能力待验证' : 'chat'}）</option>)}</select></label>
    </> : null}
    {error ? <p role="alert" className="text-sm text-red-700">模型发现失败，可手动输入：{error}</p> : null}
    <div className="grid gap-3 sm:grid-cols-3">
      {([{ key: 'temperature', label: '温度', min: 0, max: 2, step: 0.1 }, { key: 'max_tokens', label: '最大输出 Token', min: 256, max: 16384, step: 1 }, { key: 'timeout_seconds', label: '超时秒数', min: 5, max: 120, step: 1 }] as const).map((field) => <label key={field.key} className="grid gap-1 text-sm">{prefix}{field.label}<input type="number" required min={field.min} max={field.max} step={field.step} value={target.parameters[field.key]} onChange={(event) => onChange({ ...target, parameters: { ...target.parameters, [field.key]: Number(event.target.value) } })} className="w-full rounded-lg border border-slate-300 p-2" /></label>)}
    </div>
    <p className="text-xs text-slate-500">结构化 JSON 输出；Prompt 与 Schema 由服务端固定版本，不能以自定义正文覆盖。</p>
  </div>
}
