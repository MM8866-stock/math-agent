'use client'

import { useCallback, useEffect, useRef, useState } from 'react'

import { ConfirmDialog } from '@/components/ConfirmDialog'
import {
  activateModelBinding,
  cancelEmbeddingRebuild,
  createEmbeddingDraft,
  deleteEmbeddingVectors,
  getEmbeddingRebuild,
  retryEmbeddingFailures,
  testModelBinding,
  type ActivateBindingRequest,
  type EmbeddingRebuildDto,
  type ModelBindingPurposeDto,
  type ModelProviderDto,
} from '@/lib/api'
import { useLatestRequest } from '@/lib/hooks/useLatestRequest'
import { usePolling } from '@/lib/hooks/usePolling'
import { toErrorView } from '@/lib/view-models/errors'


const REBUILD_STORAGE_KEY = 'question-bank:embedding-rebuild-id'
const POLL_INTERVAL_MS = 2000
const ACTIVE_REBUILD_STATUSES = new Set(['queued', 'running', 'ready_to_switch'])
const REBUILD_STATUS_ORDER: Record<string, number> = {
  queued: 0,
  running: 1,
  ready_to_switch: 2,
  failed: 3,
  cancelled: 3,
  completed: 3,
}

interface EmbeddingTabProps {
  purpose: ModelBindingPurposeDto | null
  providers: ModelProviderDto[]
  onRefresh: () => Promise<void>
}

export function EmbeddingTab({ purpose, providers, onRefresh }: EmbeddingTabProps) {
  const [editing, setEditing] = useState(false)
  const [providerId, setProviderId] = useState('')
  const [busy, setBusy] = useState(false)
  const [confirm, setConfirm] = useState<'activate' | 'cleanup' | null>(null)
  const [activationIntent, setActivationIntent] = useState<{ bindingId: string; request: ActivateBindingRequest } | null>(null)
  const [rebuild, setRebuild] = useState<EmbeddingRebuildDto | null>(
    purpose?.latest_rebuild || null,
  )
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const rebuildRef = useRef(rebuild)
  const supersededRebuildIdsRef = useRef(new Set<string>())
  const restoreRequests = useLatestRequest()
  const pollRequests = useLatestRequest()
  const maxRetryRef = useRef(
    rebuild ? { id: rebuild.id, retryCount: rebuild.retry_count } : null,
  )
  const authoritativeRebuildRef = useRef<{ id: string; retryCount: number } | null>(null)
  const active = purpose?.active || null
  const candidate = purpose?.ready
    || purpose?.draft
    || purpose?.versions.find((item) => ['failed', 'rebuilding'].includes(item.status))
    || null
  const retired = purpose?.versions.find((item) => item.status === 'retired') || null

  const adoptLatestRebuild = useCallback((incoming: EmbeddingRebuildDto) => {
    const current = rebuildRef.current
    if (isBelowRetryWatermark(maxRetryRef.current, incoming)) return false
    if (current?.id === incoming.id) {
      const authoritative = authoritativeRebuildRef.current
      if (
        authoritative?.id === incoming.id
        && incoming.retry_count <= authoritative.retryCount
      ) {
        storeRebuildId(current.id)
        return false
      }
      const next = newerRebuildSnapshot(current, incoming)
      if (next === current) {
        storeRebuildId(current.id)
        return false
      }
      pollRequests.invalidate()
      maxRetryRef.current = raiseRetryWatermark(maxRetryRef.current, incoming)
      rebuildRef.current = next
      setRebuild(next)
      storeRebuildId(next.id)
      return true
    }
    if (supersededRebuildIdsRef.current.has(incoming.id)) return false
    if (current) supersededRebuildIdsRef.current.add(current.id)
    pollRequests.invalidate()
    maxRetryRef.current = { id: incoming.id, retryCount: incoming.retry_count }
    rebuildRef.current = incoming
    setRebuild(incoming)
    storeRebuildId(incoming.id)
    return true
  }, [pollRequests])

  const adoptAuthoritativeRebuild = useCallback((incoming: EmbeddingRebuildDto) => {
    const current = rebuildRef.current
    if (isBelowRetryWatermark(maxRetryRef.current, incoming)) return false
    if (current && current.id !== incoming.id) return false
    maxRetryRef.current = raiseRetryWatermark(maxRetryRef.current, incoming)
    const authoritative = authoritativeRebuildRef.current
    if (
      !authoritative
      || authoritative.id !== incoming.id
      || incoming.retry_count > authoritative.retryCount
    ) {
      authoritativeRebuildRef.current = {
        id: incoming.id,
        retryCount: incoming.retry_count,
      }
    }
    rebuildRef.current = incoming
    setRebuild(incoming)
    storeRebuildId(incoming.id)
    return true
  }, [])

  useEffect(() => {
    const serverRebuild = purpose?.latest_rebuild
    const request = restoreRequests.next()
    if (serverRebuild) {
      adoptLatestRebuild(serverRebuild)
      return
    }
    if (rebuildRef.current) return
    const rebuildId = readStoredRebuildId()
    if (!rebuildId) return
    void getEmbeddingRebuild(rebuildId)
      .then((result) => {
        if (request.isCurrent()) adoptLatestRebuild(result)
      })
      .catch((restoreError) => {
        if (request.isCurrent()) {
          setError(`无法恢复重建状态：${toErrorView(restoreError).message}`)
        }
      })
    return () => {
      restoreRequests.invalidate()
    }
  }, [adoptLatestRebuild, purpose?.latest_rebuild, restoreRequests])

  // 只轮询 rebuild 接口；进入终态后刷新一次 bindings，避免双通道竞态。
  const rebuildActive = Boolean(
    rebuild && ACTIVE_REBUILD_STATUSES.has(rebuild.status),
  )
  usePolling(
    rebuildActive,
    useCallback(async () => {
      const current = rebuildRef.current
      if (!current || !ACTIVE_REBUILD_STATUSES.has(current.status)) return true
      const request = pollRequests.next()
      try {
        const result = await getEmbeddingRebuild(current.id)
        if (!request.isCurrent()) return true
        if (!adoptAuthoritativeRebuild(result)) return true
        setError(null)
        if (!ACTIVE_REBUILD_STATUSES.has(result.status)) {
          try {
            await onRefresh()
          } catch {
            if (request.isCurrent()) {
              setNotice('重建状态已更新，但配置列表刷新失败。')
            }
          }
        }
        return true
      } catch (pollError) {
        if (request.isCurrent()) {
          setError(`重建状态刷新失败，将自动重试：${toErrorView(pollError).message}`)
        }
        return false
      }
    }, [adoptAuthoritativeRebuild, onRefresh, pollRequests]),
    { intervalMs: POLL_INTERVAL_MS },
  )

  const refreshAfterMutation = async () => {
    try {
      await onRefresh()
      return true
    } catch {
      setNotice('操作已完成，但配置列表刷新失败，请刷新页面确认最新状态。')
      return false
    }
  }

  const run = async (action: () => Promise<unknown>) => {
    setBusy(true)
    setError(null)
    setNotice(null)
    try {
      await action()
      await refreshAfterMutation()
      return true
    } catch (actionError) {
      setError(toErrorView(actionError).message)
      return false
    } finally {
      setBusy(false)
    }
  }

  const createDraft = async () => {
    if (!providerId) {
      setError('请先选择服务商。')
      return
    }
    const succeeded = await run(() => createEmbeddingDraft({
      provider_id: providerId,
    }))
    if (succeeded) setEditing(false)
  }

  const activate = async () => {
    if (!activationIntent) return
    setBusy(true)
    setError(null)
    setNotice(null)
    pollRequests.invalidate()
    try {
      const result = await activateModelBinding(activationIntent.bindingId, activationIntent.request)
      if (result.rebuild) {
        adoptLatestRebuild(result.rebuild)
      } else {
        const current = rebuildRef.current
        if (current) supersededRebuildIdsRef.current.add(current.id)
        rebuildRef.current = null
        setRebuild(null)
        storeRebuildId(null)
      }
      await refreshAfterMutation()
      setConfirm(null)
    } catch (activateError) {
      const view = toErrorView(activateError)
      if (view.conflict) {
        setConfirm(null)
        setActivationIntent(null)
        try {
          await onRefresh()
          setError('配置已更新，草稿已保留；请查看当前版本并重新确认启用。')
        } catch { setError('版本冲突且刷新失败，请刷新页面后重新确认启用。') }
      } else setError(view.message)
    } finally {
      setBusy(false)
    }
  }

  const mutateRebuild = async (
    action: (rebuildId: string) => Promise<EmbeddingRebuildDto>,
  ) => {
    if (!rebuild) return
    setBusy(true)
    setError(null)
    setNotice(null)
    pollRequests.invalidate()
    try {
      const result = await action(rebuild.id)
      adoptAuthoritativeRebuild(result)
      await refreshAfterMutation()
    } catch (actionError) {
      setError(toErrorView(actionError).message)
    } finally {
      setBusy(false)
    }
  }

  const cleanup = async () => {
    if (!retired) return
    const succeeded = await run(() => deleteEmbeddingVectors(retired.id))
    if (succeeded) setConfirm(null)
  }

  return (
    <section aria-label="模型用途" className="space-y-4">
      <div className="flex items-center justify-between gap-3">
        <div>
          <h2 className="text-lg font-semibold">题目向量</h2>
          <p className="mt-1 text-sm text-slate-600">管理题目向量版本及安全重建；完成前保留当前配置。</p>
        </div>
        <button type="button" disabled={!providers.some((item) => item.enabled)} onClick={() => { setEditing(true); setProviderId(providers.find((item) => item.enabled)?.id || '') }} className="rounded-lg bg-slate-950 px-4 py-2 text-sm font-medium text-white disabled:opacity-50">编辑配置</button>
      </div>
      {error ? <p role="alert" className="rounded-lg bg-red-50 p-3 text-sm text-red-700">{error}</p> : null}
      {notice ? <p role="status" className="rounded-lg bg-amber-50 p-3 text-sm text-amber-800">{notice}</p> : null}
      {active ? <BindingCard title="当前生效配置" model={active.model_name} status={active.namespace_state === 'quarantined' ? '隔离中' : '已生效'} version={active.config_version} /> : <div className="rounded-lg border border-dashed border-slate-300 p-8 text-center text-sm text-slate-500">尚未启用题目向量配置</div>}
      {active?.namespace_state === 'quarantined' ? <p role="alert" className="rounded-lg border border-red-200 bg-red-50 p-3 text-sm text-red-800">当前题目向量已隔离，检索将在修复重建完成后恢复。</p> : null}
      {candidate?.status === 'failed' ? <div className="rounded-xl border border-red-200 bg-red-50 p-4"><h3 className="font-semibold text-red-800">重建失败</h3><p className="mt-2 text-sm text-red-700">{active?.namespace_state === 'quarantined' ? '检索保持暂停，请重试修复任务。' : '当前检索仍使用原配置'}</p></div> : null}
      {candidate && candidate.status !== 'failed' ? <BindingCard title="待启用配置" model={candidate.model_name} status={candidate.status === 'ready' ? '可启用' : '配置草稿'} version={candidate.config_version} /> : null}

      {editing ? (
        <section className="rounded-xl border border-slate-300 bg-slate-50 p-4">
          <h3 className="font-semibold">新建题目向量配置草稿</h3>
          <div className="mt-4 grid gap-3">
            <label className="grid gap-1 text-sm">服务商<select value={providerId} disabled={busy} onChange={(event) => setProviderId(event.target.value)} className="rounded-lg border border-slate-300 px-3 py-2"><option value="">请选择</option>{providers.filter((item) => item.enabled).map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}</select></label>
          </div>
          <p className="mt-3 text-xs text-slate-500">保存只创建草稿，不修改当前配置。</p>
          <div className="mt-4 flex gap-2">
            <button type="button" disabled={busy} onClick={() => void createDraft()} className="rounded-lg bg-slate-950 px-3 py-2 text-sm text-white disabled:opacity-50">{busy ? '保存中' : '保存草稿'}</button>
            <button type="button" disabled={busy} onClick={() => setEditing(false)} className="rounded-lg border border-slate-300 px-3 py-2 text-sm">取消</button>
          </div>
        </section>
      ) : null}

      {candidate && candidate.status !== 'failed' ? (
        <div className="flex flex-wrap gap-2">
          <button type="button" disabled={busy || candidate.status !== 'draft'} onClick={() => void run(() => testModelBinding(candidate.id, candidate.config_version))} className="rounded-lg border border-slate-300 px-3 py-2 text-sm disabled:opacity-40">{busy ? '测试中' : '测试当前草稿'}</button>
          <button type="button" disabled={busy || candidate.status !== 'ready' || purpose?.generation === undefined} onClick={() => {
            if (purpose?.generation === undefined) return
            setActivationIntent({ bindingId: candidate.id, request: { version: candidate.config_version, expected_generation: purpose.generation, expected_active_binding_id: active?.id || null, idempotency_key: crypto.randomUUID() } })
            setConfirm('activate')
          }} className="rounded-lg bg-slate-950 px-3 py-2 text-sm text-white disabled:opacity-40">启用配置</button>
        </div>
      ) : null}

      {rebuild ? (
        <section className="rounded-xl border border-slate-200 p-4">
          <div className="flex items-center justify-between"><h3 className="font-semibold">重新向量化</h3><span className="text-sm text-slate-600">{Math.round(rebuild.progress * 100)}%</span></div>
          <div className="mt-3 h-2 overflow-hidden rounded-full bg-slate-200"><div className="h-full bg-slate-950" style={{ width: `${Math.round(rebuild.progress * 100)}%` }} /></div>
          <p className="mt-2 text-sm text-slate-600">总计 {rebuild.total_count} · 已处理 {rebuild.processed_count} · 失败 {rebuild.failed_count}</p>
          {rebuild.current_error ? <p className="mt-2 text-sm text-red-700">{rebuild.current_error}</p> : null}
          <div className="mt-4 flex flex-wrap gap-2">
            <button type="button" disabled={busy || rebuild.cancel_requested || !['queued', 'running'].includes(rebuild.status)} onClick={() => void mutateRebuild(cancelEmbeddingRebuild)} className="rounded-lg border border-slate-300 px-3 py-2 text-sm disabled:opacity-40">{rebuild.cancel_requested ? '正在取消' : '取消重建'}</button>
            <button type="button" disabled={busy || rebuild.status !== 'failed'} onClick={() => void mutateRebuild(retryEmbeddingFailures)} className="rounded-lg border border-slate-300 px-3 py-2 text-sm disabled:opacity-40">重试失败项</button>
            <button type="button" disabled={busy} onClick={() => void mutateRebuild(getEmbeddingRebuild)} className="rounded-lg border border-slate-300 px-3 py-2 text-sm disabled:opacity-40">刷新重建状态</button>
          </div>
        </section>
      ) : null}
      {retired ? <button type="button" disabled={busy} onClick={() => setConfirm('cleanup')} className="rounded-lg border border-red-200 px-3 py-2 text-sm text-red-700">清理旧向量</button> : null}
      <ConfirmDialog open={confirm !== null} title={confirm === 'activate' ? '启用新的题目向量配置？' : '清理旧版本向量？'} description={confirm === 'activate' ? '已有正式题时会先全量重建；完成前旧配置继续生效，成功后自动原子切换。' : '仅删除已停用版本的向量，当前生效版本不受影响。'} confirmLabel={confirm === 'activate' ? '确认启用' : '确认清理'} busy={busy} danger={confirm === 'cleanup'} onCancel={() => setConfirm(null)} onConfirm={confirm === 'activate' ? activate : cleanup} />
    </section>
  )
}

function BindingCard({ title, model, status, version }: { title: string; model: string; status: string; version: number }) {
  return <article className="rounded-xl border border-slate-200 p-4"><div className="flex flex-wrap items-center justify-between gap-2"><div><h3 className="font-semibold text-slate-950">{title}</h3><p className="mt-1 text-sm text-slate-600">{model} · 配置版本 {version}</p></div><span className="rounded-full bg-emerald-50 px-3 py-1 text-sm text-emerald-800">{status}</span></div></article>
}

function newerRebuildSnapshot(
  current: EmbeddingRebuildDto,
  incoming: EmbeddingRebuildDto,
  acceptEqual = false,
) {
  const comparisons = [
    incoming.retry_count - current.retry_count,
    Number(incoming.cancel_requested) - Number(current.cancel_requested),
    incoming.processed_count - current.processed_count,
    incoming.progress - current.progress,
    (REBUILD_STATUS_ORDER[incoming.status] ?? 0) - (REBUILD_STATUS_ORDER[current.status] ?? 0),
    incoming.failed_count - current.failed_count,
  ]
  const firstDifference = comparisons.find((value) => value !== 0) || 0
  if (firstDifference > 0 || (firstDifference === 0 && acceptEqual)) return incoming
  return current
}

function isBelowRetryWatermark(
  watermark: { id: string; retryCount: number } | null,
  incoming: EmbeddingRebuildDto,
) {
  return watermark?.id === incoming.id && incoming.retry_count < watermark.retryCount
}

function raiseRetryWatermark(
  watermark: { id: string; retryCount: number } | null,
  incoming: EmbeddingRebuildDto,
) {
  if (watermark?.id !== incoming.id) {
    return { id: incoming.id, retryCount: incoming.retry_count }
  }
  return {
    id: incoming.id,
    retryCount: Math.max(watermark.retryCount, incoming.retry_count),
  }
}

function readStoredRebuildId() {
  try {
    return window.localStorage.getItem(REBUILD_STORAGE_KEY)
  } catch {
    return null
  }
}

function storeRebuildId(rebuildId: string | null) {
  try {
    if (rebuildId) window.localStorage.setItem(REBUILD_STORAGE_KEY, rebuildId)
    else window.localStorage.removeItem(REBUILD_STORAGE_KEY)
  } catch {
    // Storage can be unavailable in privacy-restricted browser contexts.
  }
}
