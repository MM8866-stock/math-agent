'use client'

import { useEffect, useState } from 'react'

import { ConfirmDialog } from '@/components/ConfirmDialog'
import { activateModelBinding, cancelEmbeddingRebuild, createEmbeddingDraft, deleteEmbeddingVectors, getEmbeddingRebuild, retryEmbeddingFailures, testModelBinding, type EmbeddingRebuildDto, type ModelBindingPurposeDto, type ModelProviderDto } from '@/lib/api'
import { toErrorView } from '@/lib/view-models/errors'


export function EmbeddingTab({ purpose, providers, onRefresh }: { purpose: ModelBindingPurposeDto | null; providers: ModelProviderDto[]; onRefresh: () => Promise<void> }) {
  const [editing, setEditing] = useState(false)
  const [providerId, setProviderId] = useState('')
  const [modelName, setModelName] = useState('Qwen/Qwen3-Embedding-8B')
  const [busy, setBusy] = useState(false)
  const [confirm, setConfirm] = useState<'activate' | 'cleanup' | null>(null)
  const [rebuild, setRebuild] = useState<EmbeddingRebuildDto | null>(null)
  const [error, setError] = useState<string | null>(null)
  const active = purpose?.active || null
  const candidate = purpose?.ready || purpose?.draft || null
  const retired = purpose?.versions.find((item) => item.status === 'retired') || null

  useEffect(() => {
    if (!rebuild || !['queued', 'running', 'ready_to_switch'].includes(rebuild.status)) return
    const timer = window.setTimeout(() => {
      void getEmbeddingRebuild(rebuild.id).then(setRebuild).then(onRefresh).catch(() => undefined)
    }, 2000)
    return () => window.clearTimeout(timer)
  }, [onRefresh, rebuild])

  const run = async (action: () => Promise<unknown>) => {
    setBusy(true); setError(null)
    try { await action(); await onRefresh() }
    catch (actionError) { setError(toErrorView(actionError).message) }
    finally { setBusy(false) }
  }

  const createDraft = async () => {
    if (!providerId) { setError('请先选择服务商。'); return }
    await run(async () => { await createEmbeddingDraft({ provider_id: providerId, model_name: modelName }); setEditing(false) })
  }

  const activate = async () => {
    if (!candidate) return
    setBusy(true); setError(null)
    try {
      const result = await activateModelBinding(candidate.id, candidate.config_version)
      setRebuild(result.rebuild)
      await onRefresh()
      setConfirm(null)
    } catch (activateError) { setError(toErrorView(activateError).message) }
    finally { setBusy(false) }
  }

  const cleanup = async () => {
    if (!retired) return
    await run(() => deleteEmbeddingVectors(retired.id))
    setConfirm(null)
  }

  return (
    <section aria-label="模型用途" className="space-y-4">
      <div className="flex items-center justify-between gap-3"><div><h2 className="text-lg font-semibold">题目向量</h2><p className="mt-1 text-sm text-slate-600">当前版本仅开放题目向量配置。</p></div><button type="button" disabled={!providers.some((item) => item.enabled)} onClick={() => { setEditing(true); setProviderId(providers.find((item) => item.enabled)?.id || '') }} className="rounded-lg bg-slate-950 px-4 py-2 text-sm font-medium text-white disabled:opacity-50">编辑配置</button></div>
      {error ? <p role="alert" className="rounded-lg bg-red-50 p-3 text-sm text-red-700">{error}</p> : null}
      {active ? <BindingCard title="当前生效配置" model={active.model_name} status="已生效" version={active.config_version} /> : <div className="rounded-lg border border-dashed border-slate-300 p-8 text-center text-sm text-slate-500">尚未启用题目向量配置</div>}
      {candidate?.status === 'failed' ? <div className="rounded-xl border border-red-200 bg-red-50 p-4"><h3 className="font-semibold text-red-800">重建失败</h3><p className="mt-2 text-sm text-red-700">当前检索仍使用原配置</p></div> : null}
      {candidate && candidate.status !== 'failed' ? <BindingCard title="待启用配置" model={candidate.model_name} status={candidate.status === 'ready' ? '可启用' : '配置草稿'} version={candidate.config_version} /> : null}
      {editing ? <section className="rounded-xl border border-slate-300 bg-slate-50 p-4"><h3 className="font-semibold">新建题目向量配置草稿</h3><div className="mt-4 grid gap-3 md:grid-cols-2"><label className="grid gap-1 text-sm">服务商<select value={providerId} disabled={busy} onChange={(event) => setProviderId(event.target.value)} className="rounded-lg border border-slate-300 px-3 py-2"><option value="">请选择</option>{providers.filter((item) => item.enabled).map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}</select></label><label className="grid gap-1 text-sm">Embedding 模型<input value={modelName} disabled={busy} onChange={(event) => setModelName(event.target.value)} className="rounded-lg border border-slate-300 px-3 py-2" /></label></div><p className="mt-3 text-xs text-slate-500">固定输出维度 1024，文本版本 question-v1；保存只创建草稿，不修改当前配置。</p><div className="mt-4 flex gap-2"><button type="button" disabled={busy} onClick={() => void createDraft()} className="rounded-lg bg-slate-950 px-3 py-2 text-sm text-white disabled:opacity-50">{busy ? '保存中' : '保存草稿'}</button><button type="button" disabled={busy} onClick={() => setEditing(false)} className="rounded-lg border border-slate-300 px-3 py-2 text-sm">取消</button></div></section> : null}
      {candidate && candidate.status !== 'failed' ? <div className="flex flex-wrap gap-2"><button type="button" disabled={busy || candidate.status !== 'draft'} onClick={() => void run(() => testModelBinding(candidate.id, candidate.config_version))} className="rounded-lg border border-slate-300 px-3 py-2 text-sm disabled:opacity-40">{busy ? '测试中' : '测试当前草稿'}</button><button type="button" disabled={busy || candidate.status !== 'ready'} onClick={() => setConfirm('activate')} className="rounded-lg bg-slate-950 px-3 py-2 text-sm text-white disabled:opacity-40">启用配置</button></div> : null}
      {rebuild ? <section className="rounded-xl border border-slate-200 p-4"><div className="flex items-center justify-between"><h3 className="font-semibold">重新向量化</h3><span className="text-sm text-slate-600">{Math.round(rebuild.progress * 100)}%</span></div><div className="mt-3 h-2 overflow-hidden rounded-full bg-slate-200"><div className="h-full bg-slate-950" style={{ width: `${Math.round(rebuild.progress * 100)}%` }} /></div><p className="mt-2 text-sm text-slate-600">总计 {rebuild.total_count} · 已处理 {rebuild.processed_count} · 失败 {rebuild.failed_count}</p>{rebuild.current_error ? <p className="mt-2 text-sm text-red-700">{rebuild.current_error}</p> : null}<div className="mt-4 flex gap-2"><button type="button" disabled={busy || !['queued', 'running'].includes(rebuild.status)} onClick={() => void run(async () => setRebuild(await cancelEmbeddingRebuild(rebuild.id)))} className="rounded-lg border border-slate-300 px-3 py-2 text-sm disabled:opacity-40">取消重建</button><button type="button" disabled={busy || rebuild.status !== 'failed'} onClick={() => void run(async () => setRebuild(await retryEmbeddingFailures(rebuild.id)))} className="rounded-lg border border-slate-300 px-3 py-2 text-sm disabled:opacity-40">重试失败项</button></div></section> : null}
      {retired ? <button type="button" disabled={busy} onClick={() => setConfirm('cleanup')} className="rounded-lg border border-red-200 px-3 py-2 text-sm text-red-700">清理旧向量</button> : null}
      <ConfirmDialog open={confirm !== null} title={confirm === 'activate' ? '启用新的题目向量配置？' : '清理旧版本向量？'} description={confirm === 'activate' ? '已有正式题时会先全量重建；完成前旧配置继续生效，成功后自动原子切换。' : '仅删除已停用版本的向量，当前生效版本不受影响。'} confirmLabel={confirm === 'activate' ? '确认启用' : '确认清理'} busy={busy} danger={confirm === 'cleanup'} onCancel={() => setConfirm(null)} onConfirm={confirm === 'activate' ? activate : cleanup} />
    </section>
  )
}

function BindingCard({ title, model, status, version }: { title: string; model: string; status: string; version: number }) {
  return <article className="rounded-xl border border-slate-200 p-4"><div className="flex flex-wrap items-center justify-between gap-2"><div><h3 className="font-semibold text-slate-950">{title}</h3><p className="mt-1 text-sm text-slate-600">{model} · 配置版本 {version}</p></div><span className="rounded-full bg-emerald-50 px-3 py-1 text-sm text-emerald-800">{status}</span></div></article>
}
