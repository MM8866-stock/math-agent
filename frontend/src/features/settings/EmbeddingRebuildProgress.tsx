'use client'

import { useCallback, useEffect, useRef, useState } from 'react'

import {
  activateModelBinding,
  cancelEmbeddingRebuild,
  getEmbeddingRebuild,
  retryEmbeddingFailures,
  type EmbeddingRebuildDto,
  type ModelBindingDto,
} from '@/lib/api'
import { useLatestRequest } from '@/lib/hooks/useLatestRequest'
import { usePolling } from '@/lib/hooks/usePolling'
import { toErrorView } from '@/lib/view-models/errors'

import { cropSecondaryClass } from './cropModelSettings'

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

const REBUILD_STATUS_LABELS: Record<string, string> = {
  queued: '排队中',
  running: '重建中',
  ready_to_switch: '等待切换',
  failed: '重建失败',
  cancelled: '已取消',
  completed: '已完成',
}

function rebuildInProgress(rebuild: EmbeddingRebuildDto) {
  return ACTIVE_REBUILD_STATUSES.has(rebuild.status) || (rebuild.status === 'failed' && rebuild.cancel_requested)
}

/** 权威重建响应优先于列表快照，重试次数和请求世代防止迟到的响应覆盖撤销或重试。 */
export function useEmbeddingRebuild(
  latestRebuild: EmbeddingRebuildDto | null | undefined,
  onRefresh: () => Promise<void>,
) {
  const [rebuild, setRebuild] = useState(latestRebuild ?? null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const mutationRef = useRef(false)
  const rebuildRef = useRef(rebuild)
  const supersededRebuildIdsRef = useRef(new Set<string>())
  const restoreRequests = useLatestRequest()
  const pollRequests = useLatestRequest()
  const maxRetryRef = useRef(
    rebuild ? { id: rebuild.id, retryCount: rebuild.retry_count } : null,
  )
  const authoritativeRebuildRef = useRef<{ id: string; retryCount: number } | null>(null)

  const refreshBindings = useCallback(async (isCurrent?: () => boolean) => {
    try {
      await onRefresh()
    } catch {
      if (!isCurrent || isCurrent()) setNotice('重建状态已更新，但配置列表刷新失败。')
    }
  }, [onRefresh])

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
    const request = restoreRequests.next()
    if (latestRebuild) {
      adoptLatestRebuild(latestRebuild)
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
  }, [adoptLatestRebuild, latestRebuild, restoreRequests])

  useEffect(() => pollRequests.invalidate, [pollRequests])

  const rebuildActive = Boolean(
    rebuild && rebuildInProgress(rebuild),
  )
  usePolling(
    rebuildActive,
    useCallback(async () => {
      const current = rebuildRef.current
      if (mutationRef.current || !current || !rebuildInProgress(current)) return true
      const request = pollRequests.next()
      try {
        const result = await getEmbeddingRebuild(current.id)
        if (!request.isCurrent()) return true
        if (!adoptAuthoritativeRebuild(result)) return true
        setError(null)
        if (!rebuildInProgress(result)) {
          await refreshBindings(request.isCurrent)
        }
        return true
      } catch (pollError) {
        if (request.isCurrent()) {
          setError(`重建状态刷新失败，将自动重试：${toErrorView(pollError).message}`)
        }
        return false
      }
    }, [adoptAuthoritativeRebuild, pollRequests, refreshBindings]),
    { intervalMs: POLL_INTERVAL_MS },
  )

  const beginMutation = () => {
    if (mutationRef.current) return false
    mutationRef.current = true
    restoreRequests.invalidate()
    pollRequests.invalidate()
    setBusy(true)
    setError(null)
    setNotice(null)
    return true
  }

  const finishMutation = () => {
    mutationRef.current = false
    setBusy(false)
  }

  const activate = async (binding: ModelBindingDto, confirmRebuild: boolean) => {
    if (!beginMutation()) throw new Error('向量重建操作正在进行，请稍后重试。')
    const previousRebuildId = rebuildRef.current?.id
    try {
      const result = await activateModelBinding(binding.id, binding.config_version, confirmRebuild)
      if (result.confirmation_question_count !== undefined) return result
      if (result.rebuild) {
        adoptLatestRebuild(result.rebuild)
      } else if (rebuildRef.current?.id === previousRebuildId) {
        const current = rebuildRef.current
        if (current) supersededRebuildIdsRef.current.add(current.id)
        rebuildRef.current = null
        setRebuild(null)
        storeRebuildId(null)
      }
      return result
    } finally {
      finishMutation()
    }
  }

  const updateRebuild = async (
    action: (rebuildId: string) => Promise<EmbeddingRebuildDto>,
  ) => {
    const current = rebuildRef.current
    if (!current || !beginMutation()) return
    try {
      const result = await action(current.id)
      adoptAuthoritativeRebuild(result)
      await refreshBindings()
    } catch (actionError) {
      setError(toErrorView(actionError).message)
    } finally {
      finishMutation()
    }
  }

  const forgetTarget = (bindingId: string) => {
    const current = rebuildRef.current
    if (current?.new_binding_id !== bindingId) return
    pollRequests.invalidate()
    restoreRequests.invalidate()
    supersededRebuildIdsRef.current.add(current.id)
    rebuildRef.current = null
    setRebuild(null)
    storeRebuildId(null)
  }

  return {
    rebuild,
    active: rebuildActive,
    busy,
    error,
    notice,
    activate,
    forgetTarget,
    cancel: () => updateRebuild(cancelEmbeddingRebuild),
    retry: () => updateRebuild(retryEmbeddingFailures),
    refresh: () => updateRebuild(getEmbeddingRebuild),
  }
}

export function EmbeddingRebuildProgress({
  controller,
  disabled,
  target,
}: {
  controller: ReturnType<typeof useEmbeddingRebuild>
  disabled: boolean
  target?: string
}) {
  const { rebuild, busy, error, notice } = controller
  if (!rebuild && !error && !notice) return null
  const progress = Math.round((rebuild?.progress ?? 0) * 100)
  const blocked = disabled || busy
  const canCancel = rebuild && !rebuild.cancel_requested && (rebuildInProgress(rebuild) || rebuild.status === 'failed')

  return (
    <section aria-label="向量重建进度" className="space-y-3 rounded-lg border border-slate-200 bg-slate-50/70 px-4 py-3">
      {rebuild ? (
        <>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h3 className="break-all text-sm font-semibold text-slate-900">重新向量化{target && ` · ${target}`}</h3>
            <p className="flex items-center gap-2 text-xs text-slate-600">
              <span className={rebuild.status === 'failed' ? 'font-medium text-amber-800' : ''}>
                {REBUILD_STATUS_LABELS[rebuild.status] ?? rebuild.status}
              </span>
              <span className="font-medium tabular-nums">{progress}%</span>
            </p>
          </div>
          <div
            role="progressbar"
            aria-label="向量重建"
            aria-valuenow={progress}
            className="h-2 overflow-hidden rounded-full bg-slate-200"
          >
            <div className={`h-full ${rebuild.status === 'failed' ? 'bg-amber-500' : 'bg-blue-600'}`} style={{ width: `${progress}%` }} />
          </div>
          <p className="text-xs text-slate-600">总计 {rebuild.total_count} · 已处理 {rebuild.processed_count} · 失败 {rebuild.failed_count}</p>
          {rebuild.current_error ? (
            <details className="text-xs text-red-700">
              <summary className="cursor-pointer font-medium">查看失败详情</summary>
              <p className="mt-1 max-h-36 overflow-auto break-words">{rebuild.current_error}</p>
            </details>
          ) : null}
          <div className="flex flex-wrap gap-2">
            <button type="button" disabled={blocked || !canCancel} onClick={() => void controller.cancel()} className={cropSecondaryClass}>
              {rebuild.cancel_requested && controller.active ? '正在取消' : rebuild.status === 'failed' ? '取消并清理未完成向量' : '取消重建'}
            </button>
            <button type="button" disabled={blocked || rebuild.cancel_requested || rebuild.status !== 'failed'} onClick={() => void controller.retry()} className={cropSecondaryClass}>重试失败项</button>
            <button type="button" disabled={blocked} onClick={() => void controller.refresh()} className={cropSecondaryClass}>刷新重建状态</button>
          </div>
        </>
      ) : null}
      {error ? <p role="alert" className="text-sm text-red-700">{error}</p> : null}
      {notice ? <p role="status" className="text-sm text-amber-800">{notice}</p> : null}
    </section>
  )
}

function newerRebuildSnapshot(
  current: EmbeddingRebuildDto,
  incoming: EmbeddingRebuildDto,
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
  if (firstDifference > 0) return incoming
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
