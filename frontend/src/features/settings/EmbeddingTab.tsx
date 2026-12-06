// 模块职责：前端业务功能模块（frontend/src/features/settings/EmbeddingTab.tsx）。
/**
 * 模块职责：题目向量绑定页签，管理向量模型绑定、测试与向量重建流程。
 */

'use client'

import { useCallback, useEffect, useRef, useState } from 'react'

import { ConfirmDialog } from '@/components/ConfirmDialog'
import {
  activateModelBinding,
  bindingTestTimeoutMs,
  cancelEmbeddingRebuild,
  createEmbeddingDraft,
  deactivateModelBinding,
  reactivateModelBinding,
  deleteEmbeddingVectors,
  deleteModelBinding,
  getEmbeddingRebuild,
  retryEmbeddingFailures,
  testModelBinding,
  type EmbeddingRebuildDto,
  type ModelBindingDto,
  type ModelBindingPurposeDto,
  type ModelProviderDto,
} from '@/lib/api'
import { useLatestRequest } from '@/lib/hooks/useLatestRequest'
import { usePolling } from '@/lib/hooks/usePolling'
import { toErrorView } from '@/lib/view-models/errors'
import { toBindingStatusView } from '@/lib/view-models/settings'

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

type ConfirmAction =
  | { kind: 'activate'; binding: ModelBindingDto }
  | { kind: 'deactivate'; binding: ModelBindingDto }
  | { kind: 'reactivate'; binding: ModelBindingDto }
  | { kind: 'delete'; binding: ModelBindingDto }
  | { kind: 'cleanup'; binding: ModelBindingDto }
  | null

interface EmbeddingTabProps {
  purpose: ModelBindingPurposeDto | null
  providers: ModelProviderDto[]
  onRefresh: () => Promise<void>
}

/** 渲染向量绑定面板：草稿创建、测试、启停与向量重建进度（含轮询、取消与重试）。 */
export function EmbeddingTab({ purpose, providers, onRefresh }: EmbeddingTabProps) {
  const [editing, setEditing] = useState(false)
  const [providerId, setProviderId] = useState('')
  const [modelName, setModelName] = useState('')
  const [busy, setBusy] = useState(false)
  const [confirmation, setConfirmation] = useState<ConfirmAction>(null)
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
  const versions = purpose?.versions || []

  const configuredEmbeddingProviders = providers.filter(
    (provider) => provider.enabled && provider.models.some((model) => model.supports_embeddings),
  )
  const configuredEmbeddingModels = (
    configuredEmbeddingProviders.find((provider) => provider.id === providerId)?.models || []
  ).filter((model) => model.supports_embeddings)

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

  const refreshAfterMutation = async (completed = true) => {
    try {
      await onRefresh()
      return true
    } catch {
      setNotice(completed
        ? '操作已完成，但配置列表刷新失败，请刷新页面确认最新状态。'
        : '配置列表刷新失败，请刷新页面确认最新状态。')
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
      const view = toErrorView(actionError)
      setError(view.conflict
        ? '配置已被其他管理员更新，已刷新配置列表并保留当前输入，请确认后重试。'
        : view.message)
      // 失败的测试同样已经写入后端状态（草稿会转为失败，但 config_version 不变）；
      // 不刷新就会一直显示旧状态，管理员会误以为配置还没被测试过。
      await refreshAfterMutation(false)
      return false
    } finally {
      setBusy(false)
    }
  }

  // 模型能力来自添加服务对话框的持久化配置，而不是临时 /models 返回值。
  const selectProvider = (nextProviderId: string) => {
    if (nextProviderId === providerId) return
    const nextProvider = configuredEmbeddingProviders.find((item) => item.id === nextProviderId)
    setProviderId(nextProviderId)
    setModelName(nextProvider?.models.find((model) => model.supports_embeddings)?.id || '')
  }

  const closeEditor = () => {
    setEditing(false)
    setModelName('')
  }

  const createDraft = async () => {
    if (!providerId) {
      setError('请先选择服务商。')
      return
    }
    if (!modelName.trim()) {
      setError('请先选择已配置的题目向量模型。')
      return
    }
    const succeeded = await run(() => createEmbeddingDraft({
      provider_id: providerId,
      model_name: modelName.trim(),
    }))
    if (succeeded) closeEditor()
  }

  const activate = async (binding: ModelBindingDto) => {
    setBusy(true)
    setError(null)
    setNotice(null)
    pollRequests.invalidate()
    try {
      const result = await activateModelBinding(binding.id, binding.config_version)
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
      setConfirmation(null)
    } catch (activateError) {
      setError(toErrorView(activateError).message)
    } finally {
      setBusy(false)
    }
  }

  const deleteBinding = async (binding: ModelBindingDto) => {
    const succeeded = await run(() => deleteModelBinding(binding.id, binding.config_version))
    if (succeeded) setConfirmation(null)
  }

  const deactivate = async (binding: ModelBindingDto) => {
    const succeeded = await run(() => deactivateModelBinding(binding.id, binding.config_version))
    if (succeeded) setConfirmation(null)
  }

  const reactivate = async (binding: ModelBindingDto) => {
    const succeeded = await run(() => reactivateModelBinding(binding.id, binding.config_version))
    if (succeeded) setConfirmation(null)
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

  const cleanup = async (binding: ModelBindingDto) => {
    const succeeded = await run(() => deleteEmbeddingVectors(binding.id))
    if (succeeded) setConfirmation(null)
  }

  const confirm = async () => {
    if (!confirmation) return
    if (confirmation.kind === 'activate') await activate(confirmation.binding)
    if (confirmation.kind === 'deactivate') await deactivate(confirmation.binding)
    if (confirmation.kind === 'reactivate') await reactivate(confirmation.binding)
    if (confirmation.kind === 'delete') await deleteBinding(confirmation.binding)
    if (confirmation.kind === 'cleanup') await cleanup(confirmation.binding)
  }

  const confirmationContent = getConfirmationContent(confirmation)

  return (
    <section aria-label="模型用途" className="space-y-4">
      <div className="flex items-center justify-between gap-3">
        <div>
          <h2 className="text-lg font-semibold">题目向量配置</h2>
          <p className="mt-1 text-sm text-slate-600">选择一个配置启用；当前配置会持续使用到切换完成。</p>
        </div>
        <button
          type="button"
          disabled={busy || configuredEmbeddingProviders.length === 0}
          onClick={() => {
            const firstProvider = configuredEmbeddingProviders[0]
            setEditing(true)
            setProviderId(firstProvider?.id || '')
            setModelName(firstProvider?.models.find((model) => model.supports_embeddings)?.id || '')
          }}
          className="rounded-lg bg-slate-950 px-4 py-2 text-sm font-medium text-white hover:bg-slate-800 disabled:cursor-not-allowed disabled:opacity-50"
        >
          添加配置
        </button>
      </div>

      {error ? <p role="alert" className="rounded-lg bg-red-50 p-3 text-sm text-red-700">{error}</p> : null}
      {notice ? <p role="status" className="rounded-lg bg-amber-50 p-3 text-sm text-amber-800">{notice}</p> : null}

      <div className="overflow-hidden rounded-2xl border border-slate-200 bg-white">
        {versions.length > 0 ? versions.map((binding) => (
          <BindingRow
            key={binding.id}
            binding={binding}
            provider={providers.find((item) => item.id === binding.provider_id) ?? null}
            isCurrent={binding.id === active?.id}
            hasRebuild={rebuild?.new_binding_id === binding.id}
            busy={busy}
            onTest={() => void run(() => testModelBinding(binding.id, binding.config_version, bindingTestTimeoutMs(binding.parameters)))}
            onActivate={() => setConfirmation({ kind: 'activate', binding })}
            onDeactivate={() => setConfirmation({ kind: 'deactivate', binding })}
            onReactivate={() => setConfirmation({ kind: 'reactivate', binding })}
            onDelete={() => setConfirmation({ kind: 'delete', binding })}
            onCleanup={() => setConfirmation({ kind: 'cleanup', binding })}
          />
        )) : (
          <div className="p-8 text-center text-sm text-slate-500">尚未添加题目向量配置</div>
        )}
      </div>

      {editing ? (
        <section className="rounded-2xl border border-blue-200 bg-blue-50/40 p-4">
          <div className="flex items-center justify-between gap-3">
            <h3 className="font-semibold text-slate-950">添加题目向量配置</h3>
            <button
              type="button"
              disabled={busy}
              onClick={closeEditor}
              className="text-sm text-slate-600 hover:text-slate-950 disabled:opacity-50"
            >
              取消
            </button>
          </div>
          <div className="mt-4 grid gap-4 sm:grid-cols-2">
            <label className="grid gap-1 text-sm font-medium text-slate-800">
              服务商
              <select
                value={providerId}
                disabled={busy}
                onChange={(event) => selectProvider(event.target.value)}
                className="rounded-lg border border-slate-300 bg-white px-3 py-2 font-normal"
              >
                <option value="">请选择</option>
                {configuredEmbeddingProviders.map((item) => (
                  <option key={item.id} value={item.id}>{item.name}</option>
                ))}
              </select>
            </label>
            <label className="grid gap-1 text-sm font-medium text-slate-800">
              题目向量模型
              <select
                value={modelName}
                disabled={busy || !providerId}
                onChange={(event) => setModelName(event.target.value)}
                className="rounded-lg border border-slate-300 bg-white px-3 py-2 font-normal"
              >
                <option value="">请选择</option>
                {configuredEmbeddingModels.map((model) => (
                  <option key={model.id} value={model.id}>{model.alias || model.display_name || model.id}</option>
                ))}
              </select>
            </label>
          </div>
          <p className="mt-3 text-xs text-slate-500">
            模型来自服务商配置中标记为“向量”的模型；创建后需先测试通过才能启用，启用会重新生成全部向量。
          </p>
          <div className="mt-4 flex gap-2">
            <button
              type="button"
              disabled={busy}
              onClick={() => void createDraft()}
              className="rounded-lg bg-slate-950 px-3 py-2 text-sm font-medium text-white hover:bg-slate-800 disabled:opacity-50"
            >
              {busy ? '保存中' : '添加'}
            </button>
          </div>
        </section>
      ) : null}

      {rebuild ? (
        <section className="rounded-2xl border border-slate-200 bg-white p-4">
          <div className="flex items-center justify-between">
            <h3 className="font-semibold">重新向量化</h3>
            <span className="text-sm text-slate-600">{Math.round(rebuild.progress * 100)}%</span>
          </div>
          <div className="mt-3 h-2 overflow-hidden rounded-full bg-slate-200">
            <div className="h-full bg-slate-950" style={{ width: `${Math.round(rebuild.progress * 100)}%` }} />
          </div>
          <p className="mt-2 text-sm text-slate-600">总计 {rebuild.total_count} · 已处理 {rebuild.processed_count} · 失败 {rebuild.failed_count}</p>
          {rebuild.current_error ? <p className="mt-2 text-sm text-red-700">{rebuild.current_error}</p> : null}
          <div className="mt-4 flex flex-wrap gap-2">
            <button type="button" disabled={busy || rebuild.cancel_requested || !['queued', 'running'].includes(rebuild.status)} onClick={() => void mutateRebuild(cancelEmbeddingRebuild)} className="rounded-lg border border-slate-300 px-3 py-2 text-sm disabled:cursor-not-allowed disabled:opacity-40">{rebuild.cancel_requested ? '正在取消' : '取消重建'}</button>
            <button type="button" disabled={busy || rebuild.status !== 'failed'} onClick={() => void mutateRebuild(retryEmbeddingFailures)} className="rounded-lg border border-slate-300 px-3 py-2 text-sm disabled:cursor-not-allowed disabled:opacity-40">重试失败项</button>
            <button type="button" disabled={busy} onClick={() => void mutateRebuild(getEmbeddingRebuild)} className="rounded-lg border border-slate-300 px-3 py-2 text-sm disabled:cursor-not-allowed disabled:opacity-40">刷新重建状态</button>
          </div>
        </section>
      ) : null}

      <ConfirmDialog
        open={confirmation !== null}
        title={confirmationContent.title}
        description={confirmationContent.description}
        confirmLabel={confirmationContent.confirmLabel}
        busyLabel={confirmationContent.busyLabel}
        busy={busy}
        danger={confirmationContent.danger}
        onCancel={() => setConfirmation(null)}
        onConfirm={confirm}
      />
    </section>
  )
}

function BindingRow({
  binding,
  provider,
  isCurrent,
  hasRebuild,
  busy,
  onTest,
  onActivate,
  onDeactivate,
  onReactivate,
  onDelete,
  onCleanup,
}: {
  binding: ModelBindingDto
  provider: ModelProviderDto | null
  isCurrent: boolean
  hasRebuild: boolean
  busy: boolean
  onTest: () => void
  onActivate: () => void
  onDeactivate: () => void
  onReactivate: () => void
  onDelete: () => void
  onCleanup: () => void
}) {
  const status = toBindingStatusView(binding.status, isCurrent, binding.enabled)
  const providerUnavailable = !provider || !provider.enabled
  const providerIssue = !provider ? '服务商不存在' : !provider.enabled ? '服务商已停用' : null
  const isDeletable = ['retired', 'active'].includes(binding.status)
    || (['draft', 'ready', 'failed'].includes(binding.status) && !hasRebuild)

  return (
    <article className={`flex flex-wrap items-center gap-x-4 gap-y-3 border-b border-slate-200 px-5 py-4 last:border-b-0 ${isCurrent ? 'bg-blue-50/60 ring-1 ring-inset ring-blue-500' : ''}`}>
      <span aria-hidden="true" className={`h-2.5 w-2.5 shrink-0 rounded-full ${status.dotClass}`} />
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-center gap-2">
          <h3 className="truncate font-semibold text-slate-950">{binding.model_name}</h3>
          <span className={`rounded-full px-2.5 py-1 text-xs font-medium ${status.badgeClass}`}>{status.label}</span>
          {providerIssue ? <span className="rounded-full bg-amber-50 px-2.5 py-1 text-xs font-medium text-amber-800">{providerIssue}</span> : null}
        </div>
        <p className="mt-1 text-sm text-slate-600">{provider?.name || '服务商不可用'} · 配置版本 {binding.config_version}</p>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        {isCurrent && binding.enabled ? <button type="button" disabled={busy} onClick={onDeactivate} className="rounded-lg border border-amber-200 px-3 py-2 text-sm font-medium text-amber-800 hover:bg-amber-50 disabled:opacity-40">停用</button> : null}
        {isCurrent && !binding.enabled ? <button type="button" disabled={busy || providerUnavailable} onClick={onReactivate} className="rounded-lg bg-blue-600 px-3 py-2 text-sm font-medium text-white hover:bg-blue-700 disabled:opacity-40">启用</button> : null}
        {binding.status === 'draft' ? <button type="button" disabled={busy || providerUnavailable} onClick={onTest} className="rounded-lg border border-slate-300 px-3 py-2 text-sm font-medium text-slate-800 hover:bg-slate-50 disabled:opacity-40">测试</button> : null}
        {binding.status === 'failed' && !hasRebuild ? <button type="button" disabled={busy || providerUnavailable} onClick={onTest} className="rounded-lg border border-slate-300 px-3 py-2 text-sm font-medium text-slate-800 hover:bg-slate-50 disabled:opacity-40">重新测试</button> : null}
        {binding.status === 'ready' ? <button type="button" disabled={busy || providerUnavailable} onClick={onActivate} className="rounded-lg bg-blue-600 px-3 py-2 text-sm font-medium text-white hover:bg-blue-700 disabled:opacity-40">启用</button> : null}
        {binding.status === 'retired' ? <button type="button" disabled={busy} onClick={onCleanup} className="rounded-lg border border-red-200 px-3 py-2 text-sm font-medium text-red-700 hover:bg-red-50 disabled:opacity-40">清理向量</button> : null}
        {isDeletable ? <button type="button" disabled={busy} onClick={onDelete} className="rounded-lg px-2 py-2 text-sm text-slate-500 hover:bg-red-50 hover:text-red-700 disabled:opacity-40">删除</button> : null}
      </div>
    </article>
  )
}


function getConfirmationContent(confirmation: ConfirmAction) {
  if (confirmation?.kind === 'activate') {
    return {
      title: '启用此配置？',
      description: '已有题目时会先重新生成全部向量；完成前当前配置会继续使用。',
      confirmLabel: '确认启用',
      busyLabel: '正在启用',
      danger: false,
    }
  }
  if (confirmation?.kind === 'deactivate') {
    return {
      title: '停用此配置？',
      description: '停用期间新建导入会被拒绝，相似检索与查重不可用；配置与向量保留，随时可恢复。',
      confirmLabel: '确认停用',
      busyLabel: '正在停用',
      danger: true,
    }
  }
  if (confirmation?.kind === 'reactivate') {
    return {
      title: '恢复此配置？',
      description: '恢复后立即作为题目向量模型生效，向量无需重新生成。',
      confirmLabel: '确认启用',
      busyLabel: '正在启用',
      danger: false,
    }
  }
  if (confirmation?.kind === 'delete') {
    const status = confirmation.binding.status
    return {
      title: '删除此配置？',
      description: status === 'active'
        ? '题库已有题目时不能直接删除：请先启用另一条向量配置，本配置会转为已停用，之后即可删除。题库为空时可直接删除并清掉该版本向量。'
        : status === 'retired'
          ? '此操作会删除已停用的历史配置、该版本的全部题目向量及已完成的重建记录，无法恢复。'
          : '此操作会删除尚未使用的配置版本，无法恢复。',
      confirmLabel: '确认删除',
      busyLabel: '正在删除',
      danger: true,
    }
  }
  if (confirmation?.kind === 'cleanup') {
    return {
      title: '清理旧版本向量？',
      description: '仅删除已停用版本的向量，当前使用的配置不受影响。',
      confirmLabel: '确认清理',
      busyLabel: '正在清理',
      danger: true,
    }
  }
  return { title: '', description: '', confirmLabel: '', busyLabel: '', danger: false }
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
  if (watermark?.id !== incoming.id) return { id: incoming.id, retryCount: incoming.retry_count }
  return { id: incoming.id, retryCount: Math.max(watermark.retryCount, incoming.retry_count) }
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
