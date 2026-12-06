'use client'

import { useState } from 'react'
import { ConfirmDialog } from '@/components/ConfirmDialog'
import {
  createRetrievalEmbeddingDraft, testModelBinding, activateModelBinding,
  deactivateModelBinding, reactivateModelBinding, deleteModelBinding, bindingTestTimeoutMs,
  type ModelBindingDto, type ModelBindingPurposeDto, type ModelProviderDto,
} from '@/lib/api'
import { toErrorView } from '@/lib/view-models/errors'
import { toBindingStatusView } from '@/lib/view-models/settings'

type Action = 'activate' | 'deactivate' | 'reactivate' | 'delete'
const BUTTON = 'rounded-lg border border-slate-300 px-3 py-2 text-sm hover:bg-slate-50 disabled:opacity-50'

/** 独立检索空间只在显式分析时生成；绝不使用去重向量面板的重建/清理操作。 */
export function RetrievalEmbeddingPanel({ purpose, providers, onRefresh }: {
  purpose: ModelBindingPurposeDto | null; providers: ModelProviderDto[]; onRefresh: () => Promise<void>
}) {
  const choices = providers.filter((p) => p.enabled && p.models.some((m) => m.supports_embeddings))
  const [providerId, setProviderId] = useState('')
  const [modelName, setModelName] = useState('')
  const [editing, setEditing] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [confirmation, setConfirmation] = useState<{ action: Action; binding: ModelBindingDto } | null>(null)
  const models = choices.find((p) => p.id === providerId)?.models.filter((m) => m.supports_embeddings) || []
  const run = async (action: () => Promise<unknown>) => {
    setBusy(true); setError(null); setNotice(null)
    let succeeded = false
    try { await action(); succeeded = true }
    catch (cause) { setError(toErrorView(cause).message) }
    try { await onRefresh() } catch { setNotice('配置列表刷新失败，请刷新页面确认最新状态。') }
    setBusy(false)
    return succeeded
  }
  const confirm = async () => {
    if (!confirmation) return
    const { action, binding } = confirmation
    const calls = { activate: activateModelBinding, deactivate: deactivateModelBinding,
      reactivate: reactivateModelBinding, delete: deleteModelBinding }
    if (await run(() => calls[action](binding.id, binding.config_version))) setConfirmation(null)
  }
  return <section aria-label="派生检索向量配置" className="space-y-4 border-t border-slate-200 pt-6">
    <div className="flex flex-wrap items-center justify-between gap-3">
      <div><h2 className="text-lg font-semibold">派生检索向量</h2><p className="mt-1 text-sm text-slate-600">独立的 1024 维摘要向量，不参与原题去重。切换只影响后续分析与语义查询，不自动重建存量；旧空间不会混合检索。第一版固定单次传输（含首次共 1 次），失败不透明重试。</p></div>
      <button type="button" className={BUTTON} disabled={busy || !choices.length} onClick={() => {
        const first = choices[0]; setProviderId(first?.id || ''); setModelName(first?.models.find((m) => m.supports_embeddings)?.id || ''); setEditing(true)
      }}>添加检索向量配置</button>
    </div>
    {!purpose?.active?.enabled ? <p className="rounded-lg bg-amber-50 p-3 text-sm text-amber-800">尚无已启用的独立检索向量配置。初加工特征卡与关键词检索仍可使用；语义索引会明确显示不可用，不会沿用去重模型。</p> : null}
    {error ? <p role="alert" className="text-sm text-rose-700">{error}</p> : null}
    {notice ? <p role="status" className="text-sm text-amber-800">{notice}</p> : null}
    {editing ? <form className="grid gap-3 rounded-lg bg-slate-50 p-4 sm:grid-cols-2" onSubmit={(e) => {
      e.preventDefault(); void run(() => createRetrievalEmbeddingDraft({ provider_id: providerId, model_name: modelName })).then((ok) => { if (ok) setEditing(false) })
    }}>
      <label className="grid gap-1 text-sm">检索向量服务商<select disabled={busy} value={providerId} onChange={(e) => {
        setProviderId(e.target.value); setModelName(choices.find((p) => p.id === e.target.value)?.models.find((m) => m.supports_embeddings)?.id || '')
      }} className={BUTTON}>{choices.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}</select></label>
      <label className="grid gap-1 text-sm">检索向量模型<select disabled={busy} value={modelName} onChange={(e) => setModelName(e.target.value)} className={BUTTON}>{models.map((m) => <option key={m.id} value={m.id}>{m.alias || m.display_name || m.id}</option>)}</select></label>
      <div className="flex gap-2"><button type="submit" disabled={busy || !modelName} className={BUTTON}>保存草稿</button><button type="button" disabled={busy} className={BUTTON} onClick={() => setEditing(false)}>取消</button></div>
    </form> : null}
    <div className="divide-y rounded-xl border border-slate-200">{purpose?.versions.length ? purpose.versions.map((binding) => {
      const provider = providers.find((p) => p.id === binding.provider_id) ?? null
      const providerUnavailable = !provider || !provider.enabled
      const providerIssue = !provider ? '服务商不存在' : !provider.enabled ? '服务商已停用' : null
      return <div key={binding.id} className="flex flex-wrap items-center justify-between gap-3 p-4">
        <div>
          <div className="flex flex-wrap items-center gap-2">
            <p className="font-medium">{binding.model_name}</p>
            {providerIssue ? <span className="rounded-full bg-amber-50 px-2 py-0.5 text-xs font-medium text-amber-800">{providerIssue}</span> : null}
          </div>
          <p className="text-xs text-slate-500">{provider?.name || '服务商不可用'} · {toBindingStatusView(binding.status, binding.id === purpose.active?.id, binding.enabled).label} · v{binding.config_version}</p>
        </div>
        <div className="flex flex-wrap gap-2">
          {['draft', 'failed'].includes(binding.status) ? <button type="button" disabled={busy || providerUnavailable} className={BUTTON} onClick={() => void run(() => testModelBinding(binding.id, binding.config_version, bindingTestTimeoutMs(binding.parameters)))}>测试</button> : null}
          {binding.status === 'ready' ? <button type="button" disabled={busy || providerUnavailable} className={BUTTON} onClick={() => setConfirmation({ action: 'activate', binding })}>启用</button> : null}
          {binding.id === purpose.active?.id ? <button type="button" disabled={busy || (!binding.enabled && providerUnavailable)} className={BUTTON} onClick={() => setConfirmation({ action: binding.enabled ? 'deactivate' : 'reactivate', binding })}>{binding.enabled ? '停用' : '恢复启用'}</button> : null}
          <button type="button" disabled={busy || binding.status === 'testing'} className={BUTTON} onClick={() => setConfirmation({ action: 'delete', binding })}>删除</button>
        </div>
      </div>
    }) : <p className="p-4 text-sm text-slate-500">尚未添加独立检索向量配置</p>}</div>
    <ConfirmDialog open={Boolean(confirmation)} title="确认变更检索向量配置" description={confirmation?.action === 'delete' ? '删除配置不可恢复；已有分析快照不改写，但后续使用此配置可能不可用。不删除原题去重向量。' : '仅影响后续新分析与语义查询的当前检索空间；已有任务继续使用冻结配置，不自动重建存量，不改变去重配置。'} confirmLabel="确认" busy={busy} onCancel={() => setConfirmation(null)} onConfirm={() => void confirm()} />
  </section>
}
