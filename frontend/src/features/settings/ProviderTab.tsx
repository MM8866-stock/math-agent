'use client'

import { useState } from 'react'

import { ConfirmDialog } from '@/components/ConfirmDialog'
import { createModelProvider, deleteModelProvider, disableModelProvider, probeModelProviderDraft, testModelProvider, type ModelProviderDto, type ModelProviderProbeDto, updateModelProvider } from '@/lib/api'
import { toErrorView } from '@/lib/view-models/errors'
import { toProviderView } from '@/lib/view-models/settings'


interface ProviderTabProps {
  providers: ModelProviderDto[]
  boundProviderIds: Set<string>
  onRefresh: () => Promise<void>
}

const emptyForm = { name: '', apiUrl: '', apiKey: '', modelName: '' }

export function ProviderTab({ providers, boundProviderIds, onRefresh }: ProviderTabProps) {
  const [adding, setAdding] = useState(false)
  const [editingId, setEditingId] = useState<string | null>(null)
  const [replacingId, setReplacingId] = useState<string | null>(null)
  const [confirmAction, setConfirmAction] = useState<{ kind: 'replace' | 'disable' | 'delete'; provider: ModelProviderDto } | null>(null)
  const [form, setForm] = useState(emptyForm)
  const [probe, setProbe] = useState<ModelProviderProbeDto | null>(null)
  const [probing, setProbing] = useState(false)
  const [busyId, setBusyId] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [message, setMessage] = useState<string | null>(null)

  const run = async (providerId: string, action: () => Promise<unknown>, success: string) => {
    setBusyId(providerId)
    setError(null)
    setMessage(null)
    try {
      await action()
    } catch (actionError) {
      const view = toErrorView(actionError)
      if (view.conflict) {
        await onRefresh().catch(() => undefined)
        setError('配置已被其他管理员更新，已刷新列表并保留当前输入，请确认后重试。')
      } else setError(view.message)
      setBusyId(null)
      return false
    }
    setMessage(success)
    try {
      await onRefresh()
    } catch {
      setError('操作已完成，但服务商列表刷新失败，请刷新页面确认最新状态。')
    } finally {
      setBusyId(null)
    }
    return true
  }

  // 表单改动后上一次探测结论即失效，避免把旧结果当成新配置的结论。
  const updateForm = (next: typeof emptyForm) => {
    setForm(next)
    setProbe(null)
  }

  const add = async () => {
    if (!form.name.trim() || !form.apiUrl.trim() || !form.apiKey.trim()) { setError('名称、API 地址和 API Key 均为必填项。'); return }
    const succeeded = await run('new', () => createModelProvider({ name: form.name.trim(), api_url: form.apiUrl.trim(), api_key: form.apiKey, model_name: form.modelName.trim() || undefined, enabled: true }), '服务商已添加。')
    if (succeeded) {
      setAdding(false)
      setForm(emptyForm)
      setProbe(null)
    }
  }

  const probeDraft = async () => {
    if (!form.apiUrl.trim() || !form.apiKey.trim() || !form.modelName.trim()) { setError('测试连接需要填写 API 地址、API Key 和模型。'); return }
    setProbing(true)
    setError(null)
    setMessage(null)
    try {
      setProbe(await probeModelProviderDraft({ api_url: form.apiUrl.trim(), api_key: form.apiKey, model_name: form.modelName.trim() }))
    } catch (probeError) {
      setError(toErrorView(probeError).message)
    } finally {
      setProbing(false)
    }
  }

  const saveEdit = async (provider: ModelProviderDto) => {
    const succeeded = await run(provider.id, () => updateModelProvider(provider.id, { version: provider.version, name: form.name.trim(), api_url: form.apiUrl.trim() }), '服务商信息已更新。')
    if (succeeded) setEditingId(null)
  }

  const confirm = async () => {
    if (!confirmAction) return
    const provider = confirmAction.provider
    if (confirmAction.kind === 'replace') {
      const succeeded = await run(provider.id, () => updateModelProvider(provider.id, { version: provider.version, api_key: form.apiKey, replace_api_key: true, confirm_replace_api_key: true }), '密钥已替换并通过连接测试。')
      if (succeeded) {
        setReplacingId(null)
        setForm(emptyForm)
      }
    } else if (confirmAction.kind === 'disable') {
      await run(provider.id, () => disableModelProvider(provider.id, provider.version), '服务商已停用。')
    } else {
      await run(provider.id, () => deleteModelProvider(provider.id, provider.version), '服务商配置已删除。')
    }
    setConfirmAction(null)
  }

  return (
    <section aria-label="服务商连接" className="space-y-4">
      <div className="flex items-center justify-between gap-3"><div><h2 className="text-lg font-semibold">服务商连接</h2><p className="mt-1 text-sm text-slate-600">密钥保存后只显示掩码，连接测试由后端发起。</p></div><button type="button" onClick={() => { setAdding(true); setForm(emptyForm); setProbe(null) }} className="rounded-lg bg-slate-950 px-4 py-2 text-sm font-medium text-white">添加服务商</button></div>
      {error ? <p role="alert" className="rounded-lg bg-red-50 p-3 text-sm text-red-700">{error}</p> : null}
      {message ? <p className="rounded-lg bg-emerald-50 p-3 text-sm text-emerald-800">{message}</p> : null}
      {adding ? <ProviderForm title="添加服务商" form={form} busy={busyId === 'new'} includeKey includeModel onChange={updateForm} onCancel={() => { setAdding(false); setProbe(null) }} onSave={() => void add()} probe={probe} probing={probing} onProbe={() => void probeDraft()} /> : null}
      {!providers.length ? <div className="rounded-lg border border-dashed border-slate-300 p-10 text-center text-sm text-slate-500">还没有服务商</div> : null}
      <div className="space-y-3">
        {providers.map((provider) => {
          const view = toProviderView(provider)
          const bound = boundProviderIds.has(provider.id)
          if (editingId === provider.id) return <ProviderForm key={provider.id} title={`编辑 ${provider.name}`} form={form} busy={busyId === provider.id} onChange={updateForm} onCancel={() => setEditingId(null)} onSave={() => void saveEdit(provider)} />
          if (replacingId === provider.id) return <ProviderForm key={provider.id} title={`替换 ${provider.name} 的密钥`} form={form} busy={busyId === provider.id} includeKey keyOnly onChange={updateForm} onCancel={() => setReplacingId(null)} onSave={() => { if (form.apiKey.length < 8) setError('API Key 至少需要 8 个字符。'); else setConfirmAction({ kind: 'replace', provider }) }} />
          return (
            <article key={provider.id} className="rounded-xl border border-slate-200 p-4">
              <div className="flex flex-wrap items-start justify-between gap-3"><div><h3 className="font-semibold text-slate-950">{view.name}</h3><p className="mt-1 text-sm text-slate-600">{provider.api_url}</p><p className="mt-1 text-sm text-slate-600">{view.keyLabel}</p></div><div className="text-right text-xs text-slate-500"><p>{view.enabledLabel}</p><p className="mt-1">{view.connectionStatus.label}</p></div></div>
              {bound ? <p className="mt-3 rounded-lg bg-amber-50 p-2 text-xs text-amber-800">当前被题目向量配置使用，不能停用或删除。</p> : null}
              <div className="mt-4 flex flex-wrap gap-2">
                <button type="button" disabled={busyId === provider.id} onClick={() => void run(provider.id, () => testModelProvider(provider.id, provider.version), '连接测试成功。')} className="rounded-lg border border-slate-300 px-3 py-2 text-sm disabled:opacity-50">{busyId === provider.id ? '测试中' : '测试连接'}</button>
                <button type="button" onClick={() => { setEditingId(provider.id); setForm({ name: provider.name, apiUrl: provider.api_url, apiKey: '', modelName: '' }) }} className="rounded-lg border border-slate-300 px-3 py-2 text-sm">编辑</button>
                <button type="button" onClick={() => { setReplacingId(provider.id); setForm({ name: '', apiUrl: '', apiKey: '', modelName: '' }) }} className="rounded-lg border border-slate-300 px-3 py-2 text-sm">替换密钥</button>
                <button type="button" disabled={!provider.enabled || bound} onClick={() => setConfirmAction({ kind: 'disable', provider })} className="rounded-lg border border-amber-200 px-3 py-2 text-sm text-amber-800 disabled:opacity-40">停用</button>
                <button type="button" disabled={provider.enabled || bound} onClick={() => setConfirmAction({ kind: 'delete', provider })} className="rounded-lg border border-red-200 px-3 py-2 text-sm text-red-700 disabled:opacity-40">删除</button>
              </div>
            </article>
          )
        })}
      </div>
      <ConfirmDialog open={confirmAction !== null} title={confirmAction?.kind === 'replace' ? '确认替换 API Key？' : confirmAction?.kind === 'disable' ? '确认停用服务商？' : '确认删除服务商？'} description={confirmAction?.kind === 'replace' ? '旧密钥不会回显；后端会先测试新密钥，失败时保留旧配置。' : confirmAction?.kind === 'disable' ? '停用后不能用于新的模型请求。' : '配置删除后不可恢复，但审计记录会保留。'} confirmLabel={confirmAction?.kind === 'replace' ? '替换并测试' : confirmAction?.kind === 'disable' ? '确认停用' : '确认删除'} busy={confirmAction ? busyId === confirmAction.provider.id : false} danger={confirmAction?.kind === 'delete'} onCancel={() => setConfirmAction(null)} onConfirm={confirm} />
    </section>
  )
}

function probeStatusView(probe: ModelProviderProbeDto): { text: string; tone: string } {
  if (probe.status === 'success') {
    return {
      text: `连接成功 · 延迟 ${Math.round(probe.latency_ms)} ms · 上游返回 ${probe.response_model ?? '未知模型'} · 维度 ${probe.response_dimension ?? '未知'}`,
      tone: 'bg-emerald-50 text-emerald-800',
    }
  }
  if (probe.response_dimension !== null && probe.response_dimension !== probe.expected_dimension) {
    return {
      text: `维度不匹配：期望 ${probe.expected_dimension}，实际 ${probe.response_dimension}。该模型产出的向量无法写入题库。`,
      tone: 'bg-red-50 text-red-700',
    }
  }
  return { text: `连接失败（${probe.failure_reason ?? '未知原因'}）`, tone: 'bg-red-50 text-red-700' }
}

function ProviderForm({ title, form, busy, includeKey = false, keyOnly = false, includeModel = false, onChange, onCancel, onSave, probe = null, probing = false, onProbe }: { title: string; form: typeof emptyForm; busy: boolean; includeKey?: boolean; keyOnly?: boolean; includeModel?: boolean; onChange: (form: typeof emptyForm) => void; onCancel: () => void; onSave: () => void; probe?: ModelProviderProbeDto | null; probing?: boolean; onProbe?: () => void }) {
  const status = probe ? probeStatusView(probe) : null
  return (
    <section className="rounded-xl border border-slate-300 bg-slate-50 p-4">
      <h3 className="font-semibold">{title}</h3>
      <div className="mt-4 grid gap-3">
        {!keyOnly ? <>
          <label className="grid gap-1 text-sm">显示名称<input value={form.name} disabled={busy} onChange={(event) => onChange({ ...form, name: event.target.value })} className="rounded-lg border border-slate-300 px-3 py-2" /></label>
          <label className="grid gap-1 text-sm">API 地址<input value={form.apiUrl} disabled={busy} placeholder="https://api.example.com/v1" onChange={(event) => onChange({ ...form, apiUrl: event.target.value })} className="rounded-lg border border-slate-300 px-3 py-2" /></label>
        </> : null}
        {includeKey ? <label className="grid gap-1 text-sm">API Key<input type="password" autoComplete="new-password" value={form.apiKey} disabled={busy} onChange={(event) => onChange({ ...form, apiKey: event.target.value })} className="rounded-lg border border-slate-300 px-3 py-2" /></label> : null}
        {includeModel ? <label className="grid gap-1 text-sm">模型<input value={form.modelName} disabled={busy} placeholder="Qwen/Qwen3-Embedding-8B" onChange={(event) => onChange({ ...form, modelName: event.target.value })} className="rounded-lg border border-slate-300 px-3 py-2" /></label> : null}
      </div>
      {status ? <p role="status" className={`mt-3 rounded-lg p-2 text-xs ${status.tone}`}>{status.text}</p> : null}
      <div className="mt-4 flex gap-2">
        <button type="button" disabled={busy} onClick={onSave} className="rounded-lg bg-slate-950 px-3 py-2 text-sm text-white disabled:opacity-50">{busy ? '保存中' : '保存'}</button>
        {onProbe ? <button type="button" disabled={busy || probing} onClick={onProbe} className="rounded-lg border border-slate-300 px-3 py-2 text-sm disabled:opacity-50">{probing ? '测试中' : '测试连接'}</button> : null}
        <button type="button" disabled={busy} onClick={onCancel} className="rounded-lg border border-slate-300 px-3 py-2 text-sm">取消</button>
      </div>
    </section>
  )
}
