// 模块职责：前端业务功能模块（frontend/src/features/imports/ImportCenter.tsx）。
/**
 * 模块职责：导入中心页面，负责列表查询与轮询、详情展示和批量/单个操作的确认流程。
 */

'use client'

import { AlertTriangle, Plus, RefreshCw, RotateCcw } from 'lucide-react'
import Link from 'next/link'
import { useRouter, useSearchParams } from 'next/navigation'
import { useCallback, useEffect, useRef, useState } from 'react'
import { toast } from 'sonner'

import { ConfirmDialog } from '@/components/ConfirmDialog'
import { Pagination } from '@/components/Pagination'
import { TableSkeleton } from '@/components/Skeleton'
import type { ImportCompletion, ImportJobDto, ImportListParams, ImportRetryTargetDto, ImportSource, ImportSummaryDto, RecognitionOptionsDto, RecoverImportRegionsRequest, ZjwBatchDto, ZjwBatchSummaryDto } from '@/lib/api'
import {
  cancelZjwDiscovery,
  startZjwBatch,
  resumeZjwBatch,
  cancelZjwBatchExecution,
  deleteZjwBatch,
  retryZjwBatchItem,
  cancelImport,
  deleteImport,
  deleteImportResult,
  getRecognitionOptions,
  getZjwBatch,
  getImport,
  listImports,
  retryImport,
  retryImportAiReview,
  recoverImportRegions,
} from '@/lib/api'
import { useCurrentUser } from '@/lib/auth/useCurrentUser'
import { replaceQueryParams } from '@/lib/browser-url'
import { useLatestRequest } from '@/lib/hooks/useLatestRequest'
import { usePolling } from '@/lib/hooks/usePolling'
import { batchItemRetryError, toErrorView } from '@/lib/view-models/errors'
import { importCompletionGroup, isBatchRetryQueued, questionReviewPending } from '@/lib/view-models/imports'
import { canRetryImportJob, type ImportAction } from './ImportActions'
import { BatchManifest, type BatchActionArgs } from './BatchManifest'
import { BatchList } from './BatchList'
import { ImportFilters } from './ImportFilters'
import { ImportList } from './ImportList'
import { ImportSections } from './ImportSections'
import { ImportSummary } from './ImportSummary'
import { mineruRegionAvailable, zjwQuestionAvailable } from './MineruRegionChoice'
import {
  NewImportDialog,
  type ImportSubmissionResult,
} from './NewImportDialog'
import { ReprocessDialog } from './ReprocessDialog'
import { ZjwSourceGate } from './ZjwSourceGate'


interface SingleConfirmation {
  kind: 'single'
  action: ImportAction
  jobId: string
  title: string
  description: string
  confirmLabel: string
  danger?: boolean
  recovery?: RecoverImportRegionsRequest
  batchRetryTarget?: ImportRetryTargetDto
}

interface BatchItem {
  id: string
  title: string
}

interface BatchConfirmation {
  kind: 'batch'
  items: BatchItem[]
  title: string
  description: string
  confirmLabel: string
  danger?: boolean
}

interface BatchRetryConfirmation {
  kind: 'batch-retry'
  jobs: ImportJobDto[]
  title: string
  description: string
  confirmLabel: string
  danger?: boolean
}

interface ZjwBatchDeleteConfirmation {
  kind: 'zjw-batch-delete'
  batchId: string
  title: string
  description: string
  confirmLabel: string
  danger?: boolean
}

type Confirmation = SingleConfirmation | BatchConfirmation | BatchRetryConfirmation | ZjwBatchDeleteConfirmation

interface BatchProgress {
  operation: 'delete' | 'retry'
  current: number
  total: number
}

interface BatchFailure {
  title: string
  message: string
}

interface BatchResult {
  operation: 'delete' | 'retry'
  succeeded: number
  failures: BatchFailure[]
}

const DEFAULT_FILTERS: ImportListParams = { source: 'zjw', completion: 'other' }

function parseInitialFilters(params: URLSearchParams): ImportListParams {
  const rawSource = params.get('source')
  const source: ImportSource = rawSource === 'local_upload' ? 'local_upload' : 'zjw'
  const rawCompletion = params.get('completion')
  const completion: ImportCompletion = rawCompletion === 'completed' ? 'completed' : 'other'
  const title = params.get('title')?.trim() || undefined
  const status = completion === 'completed' ? undefined : (params.get('status')?.trim() || undefined)
  const rawPage = Number(params.get('page'))
  const page = Number.isInteger(rawPage) && rawPage > 1 ? rawPage : undefined
  return {
    source,
    completion,
    ...(title ? { title } : {}),
    ...(status ? { status } : {}),
    ...(page ? { page } : {}),
  }
}

function syncImportUrl(nextFilters: ImportListParams) {
  replaceQueryParams({
    source: nextFilters.source !== 'zjw' ? nextFilters.source : undefined,
    completion: nextFilters.completion !== 'other' ? nextFilters.completion : undefined,
    title: nextFilters.title?.trim(),
    status: nextFilters.completion !== 'completed' ? nextFilters.status : undefined,
    page: nextFilters.page && nextFilters.page > 1 ? String(nextFilters.page) : undefined,
  })
}

function isJobActive(job: Pick<ImportJobDto, 'status' | 'batch_retry_queued'>): boolean {
  return ['queued', 'running'].includes(job.status) || isBatchRetryQueued(job)
}

/** 渲染导入中心：筛选、汇总、任务列表、采集进度与各类操作确认弹窗。 */
export function ImportCenter({ initialJobId = null }: { initialJobId?: string | null }) {
  const router = useRouter()
  const searchParams = useSearchParams()
  const batchId = searchParams.get('batch')
  const [executionBusy, setExecutionBusy] = useState(false)
  const [zjwBatchDeleting, setZjwBatchDeleting] = useState(false)
  const [batchReload, setBatchReload] = useState(0)
  const [batchListRefreshKey, setBatchListRefreshKey] = useState(0)
  const batchScope = useRef(0)
  const batchStateKey = useRef<string | null>(null)
  const user = useCurrentUser()
  const isAdmin = user.role === 'admin'
  const [filters, setFilters] = useState<ImportListParams>(() => parseInitialFilters(searchParams))
  const [recognitionOptions, setRecognitionOptions] = useState<RecognitionOptionsDto | null>(null)
  const [jobs, setJobs] = useState<ImportJobDto[]>([])
  const [summary, setSummary] = useState<ImportSummaryDto | null>(null)
  // selectedId 代表当前展开的详情行；勾选集合独立保存批量操作选择。
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [selectedIds, setSelectedIds] = useState<Set<string>>(() => new Set())
  const [detail, setDetail] = useState<ImportJobDto | null>(null)
  const [detailLoading, setDetailLoading] = useState(false)
  const [detailError, setDetailError] = useState<string | null>(null)
  // 从用量统计页带 ?job= 跳转进来时单独保存的详情：该任务可能不在当前列表页，
  // 与列表内的展开状态分开保存，避免被列表刷新逻辑清掉。
  const [standaloneDetail, setStandaloneDetail] = useState<ImportJobDto | null>(null)
  // 带 ?job= 进入时详情立刻处于加载中，避免在 effect 里同步 setState。
  const [standaloneLoading, setStandaloneLoading] = useState(Boolean(initialJobId))
  const [standaloneError, setStandaloneError] = useState<string | null>(null)
  const [loading, setLoading] = useState(true)
  const [refreshing, setRefreshing] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [listFailed, setListFailed] = useState(false)
  const [success, setSuccess] = useState<string | null>(null)
  const [confirmation, setConfirmation] = useState<Confirmation | null>(null)
  const [busyAction, setBusyAction] = useState<ImportAction | null>(null)
  const [batchProgress, setBatchProgress] = useState<BatchProgress | null>(null)
  const [retryScanBusy, setRetryScanBusy] = useState(false)
  const [batchResult, setBatchResult] = useState<BatchResult | null>(null)
  const [newImportOpen, setNewImportOpen] = useState(false)
  const [duplicatePaper, setDuplicatePaper] = useState<{ id: string; title: string } | null>(null)
  const [discovery, setDiscovery] = useState<ZjwBatchDto | null>(null)
  const [cancellingDiscovery, setCancellingDiscovery] = useState(false)
  const [pagination, setPagination] = useState({ page: 1, pageSize: 20, total: 0 })
  const selectedIdRef = useRef<string | null>(null)
  const filtersRef = useRef(filters)
  const listRequests = useLatestRequest()
  const detailRequests = useLatestRequest()
  const discoveryRequests = useLatestRequest()
  const standaloneRequests = useLatestRequest()
  // 收到成功响应前保留操作标识；请求失败后即使关闭并重开确认，也不能刷新调用预算。
  const reviewRetryOperations = useRef(new Map<string, string>())
  const singleActionInFlight = useRef(false)
  const previousJobStatuses = useRef(new Map<string, string>())
  const loadRef = useRef<((
    nextFilters: ImportListParams,
    refresh?: boolean,
    preferredId?: string | null,
    loadExpandedDetail?: boolean,
    preserveError?: boolean,
  ) => Promise<boolean>) | null>(null)

  const selectId = useCallback((jobId: string | null) => {
    selectedIdRef.current = jobId
    setSelectedId(jobId)
  }, [])

  const closeDetail = useCallback(() => {
    detailRequests.invalidate()
    selectId(null)
    setDetail(null)
    setDetailLoading(false)
    setDetailError(null)
  }, [detailRequests, selectId])

  const clearSelection = useCallback(() => {
    setBatchResult(null)
    setSelectedIds((current) => (current.size === 0 ? current : new Set()))
  }, [])

  const clearStandalone = useCallback(() => {
    standaloneRequests.invalidate()
    setStandaloneDetail(null)
    setStandaloneLoading(false)
    setStandaloneError(null)
  }, [standaloneRequests])

  const loadDetail = useCallback(async (jobId: string) => {
    const request = detailRequests.next()
    if (selectedIdRef.current === jobId) {
      setDetailLoading(true)
      setDetailError(null)
    }
    try {
      const result = await getImport(jobId)
      if (request.isCurrent() && selectedIdRef.current === jobId) {
        setDetail(result)
        setJobs((current) => current.map((item) => (item.id === result.id ? result : item)))
        setDetailError(null)
        const prevStatus = previousJobStatuses.current.get(result.id)
        if (prevStatus !== undefined && prevStatus !== result.status && !isJobActive(result)) {
          previousJobStatuses.current.set(result.id, result.status)
          void loadRef.current?.(filtersRef.current, false, selectedIdRef.current, false, true)
        }
      }
      return true
    } catch (loadDetailError) {
      if (!request.isCurrent() || selectedIdRef.current !== jobId) return true
      const message = toErrorView(loadDetailError).message
      setError(message)
      setDetailError(message)
      return false
    } finally {
      if (request.isCurrent() && selectedIdRef.current === jobId) {
        setDetailLoading(false)
      }
    }
  }, [detailRequests])

  const load = useCallback(async (
    nextFilters: ImportListParams,
    refresh = false,
    preferredId: string | null = selectedIdRef.current,
    loadExpandedDetail = true,
    preserveError = false,
  ) => {
    const request = listRequests.next()
    // 轮询发起时锁定展开意图；响应不能覆盖用户在请求期间的新选择。
    const intent = selectedIdRef.current
    if (refresh) setRefreshing(true)
    if (!preserveError) setError(null)
    try {
      let result = await listImports(nextFilters)
      if (!request.isCurrent()) return true
      setListFailed(false)
      // 删除当前页全部记录后回退一页重载一次，避免分页被空状态吞掉。
      if (result.page > 1 && result.items.length === 0 && result.total > 0) {
        const fallbackFilters = { ...nextFilters, page: result.page - 1 }
        setFilters(fallbackFilters)
        filtersRef.current = fallbackFilters
        syncImportUrl(fallbackFilters)
        result = await listImports(fallbackFilters)
        if (!request.isCurrent()) return true
      }
      // 仅在轮询/刷新期间观察到「进行中 → 待处理/失败/完成」跃迁时给出非侵入 Toast 提醒。
      if (refresh && previousJobStatuses.current.size > 0) {
        for (const item of result.items) {
          const prev = previousJobStatuses.current.get(item.id)
          if (prev && ['queued', 'running'].includes(prev) && prev !== item.status) {
            if (item.status === 'awaiting_region_review') {
              toast.info(`《${item.paper_title}》已完成定位裁剪，待人工校对`)
            } else if (item.status === 'failed') {
              toast.error(`《${item.paper_title}》处理失败，可展开查看原因或重试`)
            } else if (item.status === 'succeeded') {
              toast.success(
                questionReviewPending(item)
                  ? `《${item.paper_title}》识别完成，待人工审核`
                  : `《${item.paper_title}》处理完成`,
              )
            }
          }
        }
      }
      const nextStatusMap = new Map<string, string>()
      for (const item of result.items) nextStatusMap.set(item.id, item.status)
      previousJobStatuses.current = nextStatusMap
      setJobs(result.items)
      setSummary(result.summary ?? null)
      setPagination({ page: result.page, pageSize: result.page_size, total: result.total })
      // 列表仅代表当前页：刷新后同步清掉不再可见的勾选项。
      const visibleIds = new Set(result.items.map((job) => job.id))
      setSelectedIds((current) => {
        const next = new Set([...current].filter((id) => visibleIds.has(id)))
        return next.size === current.size ? current : next
      })

      // 用户已收起或切换展开行时，只保留列表刷新，不触碰详情状态。
      if (selectedIdRef.current !== intent) return true

      const nextSelected = preferredId && result.items.some((job) => job.id === preferredId)
        ? preferredId
        : null
      const selectionChanged = selectedIdRef.current !== nextSelected
      if (nextSelected === null || selectionChanged) {
        detailRequests.invalidate()
        setDetail(null)
        setDetailLoading(false)
        setDetailError(null)
        if (selectionChanged) selectId(nextSelected)
      }
      if (nextSelected && loadExpandedDetail) return await loadDetail(nextSelected)
      return true
    } catch (loadError) {
      if (!request.isCurrent()) return true
      setError(toErrorView(loadError).message)
      setListFailed(true)
      return false
    } finally {
      if (request.isCurrent()) {
        setLoading(false)
        setRefreshing(false)
      }
    }
  }, [detailRequests, listRequests, loadDetail, selectId])

  useEffect(() => {
    loadRef.current = load
  }, [load])

  const applyFilters = useCallback((nextFilters: ImportListParams, preferredId: string | null = null) => {
    filtersRef.current = nextFilters
    setFilters(nextFilters)
    syncImportUrl(nextFilters)
    clearSelection()
    closeDetail()
    clearStandalone()
    setJobs([])
    setPagination({ page: nextFilters.page ?? 1, pageSize: nextFilters.page_size ?? 20, total: 0 })
    setLoading(true)
    return load(nextFilters, true, preferredId)
  }, [clearSelection, closeDetail, clearStandalone, load])

  useEffect(() => {
    const timer = window.setTimeout(() => void load(filtersRef.current), 0)
    return () => {
      window.clearTimeout(timer)
      listRequests.invalidate()
      detailRequests.invalidate()
      discoveryRequests.invalidate()
    }
  }, [detailRequests, discoveryRequests, listRequests, load])

  useEffect(() => {
    let cancelled = false
    void getRecognitionOptions()
      .then((options) => {
        if (!cancelled && options && typeof options === 'object' && ('zjw_question' in options || 'mineru_region' in options)) {
          setRecognitionOptions(options)
        }
      })
      .catch(() => {
        // 仅用于导入中心顶部就绪提示，读取失败时不干扰主列表
      })
    return () => {
      cancelled = true
    }
  }, [])

  useEffect(() => {
    const scope = ++batchScope.current
    discoveryRequests.invalidate()
    const timer = window.setTimeout(() => {
      setDiscovery(null)
      setExecutionBusy(false)
      setCancellingDiscovery(false)
      batchStateKey.current = null
      if (!batchId) return
      if (filtersRef.current.source !== 'zjw') void applyFilters(DEFAULT_FILTERS)
      void getZjwBatch(batchId).then((result) => {
        if (scope === batchScope.current) setDiscovery(result)
      }).catch((cause) => {
        if (scope === batchScope.current) setError(toErrorView(cause).message)
      })
    }, 0)
    return () => { window.clearTimeout(timer); batchScope.current = scope + 1; discoveryRequests.invalidate() }
  }, [batchId, batchReload, discoveryRequests, applyFilters])

  const openBatch = (id: string) => {
    if (id === batchId && discovery) return
    if (id === batchId) {
      setBatchReload((current) => current + 1)
      return
    }
    ++batchScope.current
    discoveryRequests.invalidate()
    setDiscovery(null)
    router.replace(`/imports?batch=${encodeURIComponent(id)}`)
  }

  const closeBatch = () => {
    ++batchScope.current
    discoveryRequests.invalidate()
    setDiscovery(null)
    router.replace('/imports')
  }

  const executeBatch = async (...[action]: BatchActionArgs) => {
    if (!discovery || executionBusy) return
    const scope = batchScope.current
    discoveryRequests.invalidate()
    setExecutionBusy(true)
    setError(null)
    try {
      const result = action === 'start' ? await startZjwBatch(discovery.batch_id)
        : action === 'resume' ? await resumeZjwBatch(discovery.batch_id)
        : await cancelZjwBatchExecution(discovery.batch_id)
      if (scope === batchScope.current) setDiscovery(result)
    } catch (cause) {
      if (scope === batchScope.current) {
        setError(toErrorView(cause).message)
      }
    } finally {
      if (scope === batchScope.current) setExecutionBusy(false)
    }
  }

  // discovery 活跃时轮询 batch；批次状态变化时顺带刷新任务列表，让派发的新任务出现。
  const discoveryActive = Boolean(
    discovery && (['pending', 'running'].includes(discovery.status) || discovery.execution_status === 'running'),
  )
  usePolling(
    discoveryActive && !executionBusy && !cancellingDiscovery,
    useCallback(async () => {
      if (!discovery) return false
      const request = discoveryRequests.next()
      try {
        const result = await getZjwBatch(discovery.batch_id)
        if (!request.isCurrent()) return true
        // 指纹包含当前执行项与其 job：同批 running 期间换到下一份（或首份从无到有）时
        // 指纹变化，刷新一次列表让新建的 job 出现；同一份处理期间指纹稳定，不会每秒重拉。
        const stateKey = [
          result.status,
          result.execution_status ?? '',
          result.current_item?.id ?? '',
          result.current_item?.job_id ?? '',
        ].join('|')
        if (batchStateKey.current !== stateKey) {
          if (!['pending', 'running'].includes(result.status)) {
            const loaded = await load(filtersRef.current, true, selectedIdRef.current)
            if (!request.isCurrent()) return true
            if (!loaded) return false
          }
          batchStateKey.current = stateKey
        }
        setDiscovery(result)
        return true
      } catch (pollError) {
        if (request.isCurrent()) {
          setError(`${toErrorView(pollError).message}，将自动重试采集状态。`)
        }
        return false
      }
    }, [discovery, discoveryRequests, load]),
    { intervalMs: 1000 },
  )

  // 展开任务仍在排队/运行时单独刷新详情，避免列表轮询覆盖用户的展开意图。
  const detailActive = Boolean(
    selectedId && detail && isJobActive(detail),
  )
  // 独立定位的任务可能不在当前列表页，重审后也需持续更新其详情。
  const standaloneActive = Boolean(standaloneDetail && isJobActive(standaloneDetail))
  // 当前页、展开详情、独立详情或全局存在活跃任务时持续刷新列表与汇总，避免行状态或汇总停留在旧值。
  const hasActiveJobs = jobs.some(isJobActive) || (summary?.active_count ?? 0) > 0 || detailActive || standaloneActive

  // 在浏览器标签页标题上呈现待处理/运行中状态，方便用户切去其他标签页办公时掌握进度。
  useEffect(() => {
    if (typeof document === 'undefined') return
    const actionableCount = jobs.filter(
      (job) => job.status === 'awaiting_region_review' || (job.status === 'failed' && !isBatchRetryQueued(job)),
    ).length
    const activeCount = jobs.filter(isJobActive).length
    const baseTitle = '导入中心 · MathAgent'
    if (actionableCount > 0) {
      document.title = `(${actionableCount} 待处理) ${baseTitle}`
    } else if (activeCount > 0) {
      document.title = `(${activeCount} 处理中) ${baseTitle}`
    } else {
      document.title = baseTitle
    }
    return () => {
      document.title = baseTitle
    }
  }, [jobs])
  usePolling(
    hasActiveJobs,
    useCallback(async () => {
      return await load(filtersRef.current, false, selectedIdRef.current, false, true)
    }, [load]),
    { intervalMs: 2000 },
  )

  usePolling(
    detailActive,
    useCallback(async () => {
      const jobId = selectedIdRef.current
      if (!jobId) return false
      return await loadDetail(jobId)
    }, [loadDetail]),
    { intervalMs: 2000 },
  )

  usePolling(
    standaloneActive,
    useCallback(async () => {
      if (!standaloneDetail) return false
      const request = standaloneRequests.next()
      try {
        const result = await getImport(standaloneDetail.id)
        if (request.isCurrent()) {
          setStandaloneDetail(result)
          setJobs((current) => current.map((item) => (item.id === result.id ? result : item)))
          setStandaloneError(null)
        }
        return true
      } catch (pollError) {
        if (request.isCurrent()) setStandaloneError(toErrorView(pollError).message)
        return false
      }
    }, [standaloneDetail, standaloneRequests]),
    { intervalMs: 2000 },
  )

  const toggleJob = async (jobId: string) => {
    if (selectedIdRef.current === jobId) {
      closeDetail()
      return
    }
    detailRequests.invalidate()
    setDetail(null)
    setDetailLoading(false)
    setDetailError(null)
    selectId(jobId)
    setError(null)
    await loadDetail(jobId)
  }

  // 带 ?job= 进入时直接加载该任务详情；即使它不在当前页也单独展示一行。
  useEffect(() => {
    if (!initialJobId) return
    const request = standaloneRequests.next()
    const timer = window.setTimeout(() => {
      setStandaloneLoading(true)
      setStandaloneDetail(null)
      setStandaloneError(null)
      void getImport(initialJobId)
        .then((job) => {
          if (!request.isCurrent()) return
          const nextFilters: ImportListParams = {
            source: job.source, completion: importCompletionGroup(job), page: 1,
          }
          filtersRef.current = nextFilters
          setFilters(nextFilters)
          clearSelection()
          closeDetail()
          setJobs([])
          setLoading(true)
          setStandaloneDetail(job)
          void load(nextFilters, true, null)
        })
        .catch((loadError) => {
          if (request.isCurrent()) setStandaloneError(toErrorView(loadError).message)
        })
        .finally(() => {
          if (request.isCurrent()) setStandaloneLoading(false)
        })
    }, 0)
    return () => {
      window.clearTimeout(timer)
      standaloneRequests.invalidate()
    }
  }, [initialJobId, standaloneRequests, clearSelection, closeDetail, load])

  const toggleSelected = useCallback((jobId: string) => {
    setBatchResult(null)
    setSelectedIds((current) => {
      const next = new Set(current)
      if (next.has(jobId)) {
        next.delete(jobId)
      } else {
        next.add(jobId)
      }
      return next
    })
  }, [])

  const toggleAll = () => {
    setBatchResult(null)
    setSelectedIds((current) => {
      const allCurrentSelected = jobs.length > 0 && jobs.every((job) => current.has(job.id))
      const next = new Set(current)
      if (allCurrentSelected) {
        jobs.forEach((job) => next.delete(job.id))
      } else {
        jobs.forEach((job) => next.add(job.id))
      }
      return next
    })
  }


  const runSingleAction = async (singleConfirmation: SingleConfirmation) => {
    if (singleActionInFlight.current) return
    singleActionInFlight.current = true
    const action = singleConfirmation.action
    const jobId = singleConfirmation.jobId
    const selectedAtStart = selectedIdRef.current
    setBusyAction(action)
    setBatchResult(null)
    setError(null)
    setSuccess(null)
    try {
      if (action === 'recover-crop') {
        if (!singleConfirmation.recovery) {
          setError('缺少当前来源快照，请刷新任务详情后重新选择人工接管。')
          return
        }
        const recovered = await recoverImportRegions(jobId, singleConfirmation.recovery)
        if (recovered.job_id !== jobId || recovered.recovery?.schema_version !== 'crop-review-draft-v1') {
          setError('接管结果与当前任务不匹配，请刷新详情核对；无需重试失败阶段。')
          setConfirmation(null)
          return
        }
        setConfirmation(null)
        router.push(`/imports/crop-review?job=${encodeURIComponent(jobId)}`)
        return
      }
      if (action === 'retry' && singleConfirmation.batchRetryTarget) {
        const target = singleConfirmation.batchRetryTarget
        const updatedBatch = await retryZjwBatchItem(
          target.item_id,
          false,
          target.failure_at ?? undefined,
          jobId,
        )
        setDiscovery((current) => (current?.batch_id === updatedBatch.batch_id ? updatedBatch : current))
        await load(filtersRef.current, true, selectedIdRef.current)
        if (standaloneDetail?.id === jobId) {
          try {
            const refreshed = await getImport(jobId)
            standaloneRequests.invalidate()
            setStandaloneDetail(refreshed)
            setStandaloneError(null)
          } catch {
            // 主列表已刷新；单任务视图刷新失败不掩盖已受理的批次排队。
          }
        }
        setSuccess('已重新加入批次重试队列。')
        setConfirmation(null)
        return
      }
      let updated: ImportJobDto | null = null
      if (action === 'cancel') updated = await cancelImport(jobId)
      if (action === 'retry') updated = await retryImport(jobId)
      if (action === 'retry-ai-review') {
        let operationId = reviewRetryOperations.current.get(jobId)
        if (!operationId) {
          operationId = crypto.randomUUID()
          reviewRetryOperations.current.set(jobId, operationId)
        }
        updated = await retryImportAiReview(jobId, operationId)
        reviewRetryOperations.current.delete(jobId)
      }
      if (action === 'delete-result') await deleteImportResult(jobId)
      if (action === 'delete-import') await deleteImport(jobId)

      if (updated) {
        setJobs((current) => current.map((job) => (job.id === jobId ? updated : job)))
        if (standaloneDetail?.id === jobId) {
          standaloneRequests.invalidate()
          setStandaloneDetail(updated)
          setStandaloneError(null)
        }
        if (selectedIdRef.current === jobId) {
          detailRequests.invalidate()
          setDetail(updated)
          setDetailLoading(false)
          selectId(updated.id)
        }
        if (action === 'retry-ai-review') {
          // 以接纳响应立即启用轮询，再刷新列表；刷新失败不再重提交付费操作。
          await load(filtersRef.current, true, selectedIdRef.current)
        }
      } else if (action === 'delete-import' || action === 'delete-result') {
        const preferred =
          selectedIdRef.current === jobId
            ? null
            : selectedIdRef.current ?? selectedAtStart
        await load(filtersRef.current, true, preferred)
      } else {
        await load(
          filtersRef.current,
          true,
          selectedIdRef.current === jobId ? null : selectedIdRef.current,
        )
      }
      setSuccess(successMessage(action))
      setConfirmation(null)
    } catch (actionError) {
      setError(
        action === 'retry' && singleConfirmation.batchRetryTarget
          ? batchItemRetryError(actionError)
          : toErrorView(actionError).message,
      )
      setConfirmation(null)
    } finally {
      singleActionInFlight.current = false
      setBusyAction(null)
    }
  }

  const runBatchDelete = async ({ items }: BatchConfirmation) => {
    const completedIds = new Set<string>()
    const failures: BatchFailure[] = []
    let succeeded = 0

    setBatchProgress({ operation: 'delete', current: 0, total: items.length })
    setBatchResult(null)
    setError(null)
    setSuccess(null)
    try {
      // 删除接口逐条串行调用，避免对后端的权限与引用检查造成并发压力。
      for (let index = 0; index < items.length; index += 1) {
        const item = items[index]
        setBatchProgress({ operation: 'delete', current: index + 1, total: items.length })
        try {
          await deleteImport(item.id)
          succeeded += 1
          completedIds.add(item.id)
        } catch (deleteError) {
          failures.push({
            title: item.title,
            message: toErrorView(deleteError).message,
          })
        }
      }

      // 先在当前视图收敛，重载失败时不会留下已经删除或跳过的可操作行。
      setJobs((current) => (
        completedIds.size === 0
          ? current
          : current.filter((job) => !completedIds.has(job.id))
      ))
      const expandedId = selectedIdRef.current
      if (expandedId && completedIds.has(expandedId)) closeDetail()
      setSelectedIds((current) => {
        const next = new Set([...current].filter((id) => !completedIds.has(id)))
        return next.size === current.size ? current : next
      })
      setBatchResult({ operation: 'delete', succeeded, failures })
      await load(filtersRef.current, true, selectedIdRef.current)
      setConfirmation(null)
    } catch (batchError) {
      setError(toErrorView(batchError).message)
      setConfirmation(null)
    } finally {
      setBatchProgress(null)
    }
  }

  const openBatchRetryConfirmation = (
    targetJobs: ImportJobDto[],
    { titlePrefix, truncated = false }: { titlePrefix: string; truncated?: boolean },
  ) => {
    const batchItemCount = targetJobs.filter((job) => job.retry_action === 'batch_item' && job.retry_target).length
    const resumesBatchCount = targetJobs.filter((job) => job.retry_action === 'batch_item' && job.retry_target?.resumes_batch).length
    const highRiskCount = targetJobs.filter((job) => job.retry_action === 'batch_item' && job.retry_target?.requires_confirmation).length
    const parts: string[] = [
      `系统将串行逐条提交这 ${targetJobs.length} 份可重试的失败试卷（已自动剔除已被替代的历史旧尝试并按试卷去重）。`,
    ]
    if (batchItemCount > 0) {
      parts.push(
        resumesBatchCount > 0
          ? `其中 ${batchItemCount} 份属于批量采集清单，将按序重新加入对应批次重试队列，并恢复已暂停或已完成的整批调度。`
          : `其中 ${batchItemCount} 份属于批量采集清单，将按序加入所在批次的重试队列等待执行。`,
      )
    }
    if (highRiskCount > 0) {
      parts.push(`包含 ${highRiskCount} 份高风险失败（如来源访问受限、限流、登录态或识别回执未知），请确认已核对来源权限与失败原因。`)
    }
    if (truncated) {
      parts.push('当前失败记录超过 1000 条，本次先处理前 10 页内筛选出的可重试任务。')
    }
    parts.push('批量重试可能产生额外的模型调用费用。')
    setConfirmation({
      kind: 'batch-retry',
      jobs: targetJobs,
      title: `${titlePrefix} ${targetJobs.length} 条失败任务？`,
      description: parts.join(''),
      confirmLabel: highRiskCount > 0 ? '确认核对并一键重试' : '确认一键重试',
    })
  }

  const triggerRetryAllFailed = async () => {
    if (retryScanBusy || actionBusy) return
    setRetryScanBusy(true)
    setBatchResult(null)
    setError(null)
    setSuccess(null)
    try {
      const collected: ImportJobDto[] = []
      let page = 1
      let total = 0
      const maxPages = 10
      while (page <= maxPages) {
        const response = await listImports({
          source,
          completion: 'other',
          status: 'failed',
          title: filtersRef.current.title,
          page,
          page_size: 100,
        })
        collected.push(...response.items)
        total = response.total
        if (response.items.length === 0 || page * 100 >= total) break
        page += 1
      }
      const retryable = dedupeRetryableJobs(collected)
      if (retryable.length === 0) {
        setSuccess('当前筛选范围内没有可重试的失败任务（历史已被替代或已取消的失败记录不会重复启动）。')
        return
      }
      openBatchRetryConfirmation(retryable, {
        titlePrefix: '确认一键重试',
        truncated: total > maxPages * 100,
      })
    } catch (scanError) {
      setError(toErrorView(scanError).message)
    } finally {
      setRetryScanBusy(false)
    }
  }

  const runBatchRetry = async ({ jobs: targetJobs }: BatchRetryConfirmation) => {
    const completedIds = new Set<string>()
    const failures: BatchFailure[] = []
    let succeeded = 0

    setBatchProgress({ operation: 'retry', current: 0, total: targetJobs.length })
    setBatchResult(null)
    setError(null)
    setSuccess(null)
    try {
      for (let index = 0; index < targetJobs.length; index += 1) {
        const job = targetJobs[index]
        setBatchProgress({ operation: 'retry', current: index + 1, total: targetJobs.length })
        const isBatchItem = job.retry_action === 'batch_item' && Boolean(job.retry_target?.item_id)
        try {
          if (isBatchItem && job.retry_target) {
            const updatedBatch = await retryZjwBatchItem(
              job.retry_target.item_id,
              false,
              job.retry_target.failure_at ?? undefined,
              job.id,
            )
            setDiscovery((current) => (current?.batch_id === updatedBatch.batch_id ? updatedBatch : current))
          } else {
            await retryImport(job.id)
          }
          succeeded += 1
          completedIds.add(job.id)
        } catch (retryError) {
          failures.push({
            title: job.paper_title || job.id,
            message: isBatchItem ? batchItemRetryError(retryError) : toErrorView(retryError).message,
          })
        }
      }

      setSelectedIds((current) => {
        const next = new Set([...current].filter((id) => !completedIds.has(id)))
        return next.size === current.size ? current : next
      })
      setBatchResult({ operation: 'retry', succeeded, failures })
      await load(filtersRef.current, true, selectedIdRef.current)
      if (standaloneDetail && completedIds.has(standaloneDetail.id)) {
        try {
          const refreshed = await getImport(standaloneDetail.id)
          standaloneRequests.invalidate()
          setStandaloneDetail(refreshed)
          setStandaloneError(null)
        } catch {
          // 主列表已刷新；单任务视图刷新失败不掩盖已受理的批次排队。
        }
      }
      setConfirmation(null)
    } catch (batchError) {
      setError(toErrorView(batchError).message)
      setConfirmation(null)
    } finally {
      setBatchProgress(null)
    }
  }

  const runZjwBatchDelete = async ({ batchId: targetBatchId }: ZjwBatchDeleteConfirmation) => {
    setZjwBatchDeleting(true)
    setError(null)
    setSuccess(null)
    try {
      await deleteZjwBatch(targetBatchId)
      if (discovery?.batch_id === targetBatchId || batchId === targetBatchId) {
        closeBatch()
      }
      setBatchListRefreshKey((current) => current + 1)
      await load(filtersRef.current, true, selectedIdRef.current)
      setSuccess('已删除取消的采集批次。')
      setConfirmation(null)
    } catch (deleteError) {
      setError(toErrorView(deleteError).message)
      setConfirmation(null)
    } finally {
      setZjwBatchDeleting(false)
    }
  }

  const confirmDeleteZjwBatch = (target: Pick<ZjwBatchSummaryDto, 'batch_id'>) => {
    setConfirmation({
      kind: 'zjw-batch-delete',
      batchId: target.batch_id,
      title: '删除已取消的采集批次？',
      description: `将删除采集批次 ${target.batch_id} 及其清单记录，不会影响已创建的导入任务、试卷和题目。`,
      confirmLabel: '确认删除批次',
      danger: true,
    })
  }

  const runConfirmedAction = async () => {
    if (!confirmation) return
    if (confirmation.kind === 'batch') {
      await runBatchDelete(confirmation)
      return
    }
    if (confirmation.kind === 'batch-retry') {
      await runBatchRetry(confirmation)
      return
    }
    if (confirmation.kind === 'zjw-batch-delete') {
      await runZjwBatchDelete(confirmation)
      return
    }
    await runSingleAction(confirmation)
  }

  const confirmBatchDelete = () => {
    if (!isAdmin) return
    const items = jobs
      .filter((job) => selectedIds.has(job.id))
      .map((job) => ({ id: job.id, title: job.paper_title }))
    if (items.length === 0) return
    setBatchResult(null)
    setConfirmation({
      kind: 'batch',
      items,
      title: `确认删除 ${items.length} 次导入？`,
      description: '只删除这些导入任务及其不再被题目使用的产物，不会删除试卷和已入库题目。试卷请到试卷库单独删除。',
      confirmLabel: '批量删除导入',
      danger: true,
    })
  }

  const imported = async (submission: ImportSubmissionResult) => {
    setDuplicatePaper(null)
    if (submission.kind === 'zjw') {
      void applyFilters({ ...DEFAULT_FILTERS, page: 1 })
      setSuccess('已提交组卷网采集任务。')
      discoveryRequests.invalidate()
      setDiscovery(submission.result)
      router.replace(`/imports?batch=${encodeURIComponent(submission.result.batch_id)}`)
      return
    }
    if (submission.kind === 'pdf-batch') {
      setSuccess(`PDF 批量提交：新建 ${submission.successCount}，重复 ${submission.duplicateCount}，失败 ${submission.failedCount}，取消 ${submission.cancelledCount}。已接纳的任务将在后台继续处理。`)
      // 一轮结束后只刷新一次；不逐文件重筛，也不自动展开任一任务。
      if (!await applyFilters({ source: 'local_upload', completion: 'other', page: 1 })) {
        throw new Error('PDF 任务列表未能刷新，请重新刷新列表；无需重新上传已接纳的文件。')
      }
      return
    }
    if (submission.result.duplicate) {
      const refreshed = await applyFilters({ source: 'local_upload', completion: 'other', page: 1 })
      setSuccess('检测到重复试卷，本次未重复导入。')
      setDuplicatePaper({
        id: submission.result.paper_id,
        title: submission.result.paper_title,
      })
      if (!refreshed) throw new Error('PDF 任务列表未能刷新，请重新刷新列表；无需重新上传。')
      return
    }
    setSuccess('PDF 已提交，任务将在后台继续处理。')
    if (!await applyFilters({ source: 'local_upload', completion: 'other', page: 1 }, submission.result.job_id)) {
      throw new Error('PDF 任务列表或详情未能刷新，请重新刷新列表；无需重新上传。')
    }
  }

  const cancelDiscovery = async () => {
    if (!discovery) return
    const batchId = discovery.batch_id
    const scope = batchScope.current
    discoveryRequests.invalidate()
    setCancellingDiscovery(true)
    setError(null)
    try {
      const result = await cancelZjwDiscovery(batchId)
      if (scope === batchScope.current && result.batch_id === batchId) setDiscovery(result)
    } catch (cancelError) {
      if (scope === batchScope.current) setError(toErrorView(cancelError).message)
    } finally {
      if (scope === batchScope.current) setCancellingDiscovery(false)
    }
  }

  const selectedCount = selectedIds.size
  const source: ImportSource = filters.source === 'local_upload' ? 'local_upload' : 'zjw'
  const completion = filters.completion ?? 'other'
  const visibleJobs = standaloneDetail && !jobs.some((job) => job.id === standaloneDetail.id)
    ? [standaloneDetail, ...jobs] : jobs

  const switchSection = (nextSource: ImportSource, nextCompletion: ImportCompletion) => {
    if (source === nextSource && completion === nextCompletion) return
    setSuccess(null)
    setDuplicatePaper(null)
    if (source !== nextSource) {
      ++batchScope.current
      discoveryRequests.invalidate()
      setDiscovery(null)
      setExecutionBusy(false)
      setCancellingDiscovery(false)
      if (nextSource !== 'zjw' && batchId) router.replace('/imports')
    }
    void applyFilters({
      ...filtersRef.current, source: nextSource, completion: nextCompletion,
      status: undefined, page: 1,
    })
  }
  const actionBusy = busyAction !== null || batchProgress !== null || retryScanBusy || zjwBatchDeleting
  const controlsDisabled = refreshing || actionBusy || confirmation !== null
  const currentPageRetryableCount = jobs.filter((job) => canRetryImportJob(job)).length
  const selectedRetryableJobs = dedupeRetryableJobs(visibleJobs.filter((job) => selectedIds.has(job.id)))
  const confirmationBusyLabel = batchProgress
    ? `${batchProgress.operation === 'retry' ? '正在重试' : '正在删除'} ${batchProgress.current}/${batchProgress.total}`
    : zjwBatchDeleting
      ? '删除中'
      : busyAction === 'cancel'
        ? '取消中'
        : busyAction?.startsWith('delete')
          ? '删除中'
          : '提交中'

  return (
    <main className="mx-auto max-w-[1500px] space-y-6 p-4 sm:p-6 lg:p-8">
      <header className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <div className="flex items-center gap-2">
            <span className="inline-flex items-center rounded-md bg-indigo-50 px-2 py-0.5 text-xs font-medium text-indigo-700 ring-1 ring-inset ring-indigo-700/10">
              数据接入引擎
            </span>
          </div>
          <h1 className="mt-1 text-2xl font-bold tracking-tight text-slate-900 sm:text-3xl">导入中心</h1>
          <p className="mt-1.5 text-sm text-slate-500">
            监控试卷解析流水线，支持组卷网与本地 PDF 处理、逐阶段审核与重试。
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2.5">
          {source === 'zjw' ? <BatchList onSelect={openBatch} onDelete={confirmDeleteZjwBatch} refreshKey={batchListRefreshKey} disabled={controlsDisabled || executionBusy || cancellingDiscovery} /> : null}
          {completion === 'other' && (currentPageRetryableCount > 0 || (summary?.failed_count ?? 0) > 0) ? (
            <button
              type="button"
              disabled={controlsDisabled}
              onClick={() => void triggerRetryAllFailed()}
              className="inline-flex items-center gap-1.5 rounded-xl border border-rose-200 bg-rose-50/80 px-3.5 py-2 text-sm font-medium text-rose-700 shadow-2xs transition-all hover:bg-rose-100 active:scale-95 disabled:cursor-not-allowed disabled:opacity-60"
            >
              <RotateCcw aria-hidden="true" className={`size-3.5 ${retryScanBusy ? 'animate-spin' : ''}`} />
              {retryScanBusy ? '检查失败任务…' : '一键重试失败任务'}
            </button>
          ) : null}
          <button
            type="button"
            disabled={controlsDisabled}
            onClick={() => {
              void load(filtersRef.current, true, selectedIdRef.current)
              // 批次详情没加载出来（例如上一次加载失败）时，刷新同时重试该批次，
              // 否则列表刷新会清掉错误提示，页面也没有恢复入口。
              if (batchId && !discovery) setBatchReload((current) => current + 1)
            }}
            className="inline-flex items-center gap-1.5 rounded-xl border border-slate-300 bg-white px-3.5 py-2 text-sm font-medium text-slate-700 shadow-2xs transition-all hover:bg-slate-50 active:scale-95 disabled:cursor-not-allowed disabled:opacity-60"
          >
            <RefreshCw aria-hidden="true" className={`size-3.5 ${refreshing ? 'animate-spin text-indigo-600' : 'text-slate-500'}`} />
            {refreshing ? '刷新中' : '刷新'}
          </button>
          <button
            type="button"
            disabled={controlsDisabled}
            onClick={() => setNewImportOpen(true)}
            className="inline-flex items-center gap-2 rounded-xl bg-gradient-to-r from-slate-900 to-indigo-950 px-4 py-2 text-sm font-medium text-white shadow-sm shadow-slate-900/10 transition-all hover:from-slate-800 hover:to-indigo-900 active:scale-95 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-indigo-600 disabled:cursor-not-allowed disabled:opacity-60"
          >
            <Plus aria-hidden="true" className="size-4" />
            新建导入
          </button>
        </div>
      </header>

      <ImportSections source={source} completion={completion} disabled={controlsDisabled || loading} onChange={switchSection} />

      {source === 'zjw' ? <ZjwSourceGate isAdmin={isAdmin} /> : null}

      {recognitionOptions && (source === 'zjw' ? !zjwQuestionAvailable(recognitionOptions.zjw_question) : !mineruRegionAvailable(recognitionOptions.mineru_region)) ? (
        <section
          aria-label="导入通道就绪提示"
          className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-amber-200 bg-amber-50/90 px-4 py-3 text-sm text-amber-950"
        >
          <div className="flex min-w-0 flex-1 items-start gap-2.5">
            <AlertTriangle aria-hidden="true" className="mt-0.5 size-4 shrink-0 text-amber-600" />
            <div className="min-w-0">
              <p className="font-medium">
                当前「{source === 'zjw' ? '组卷网' : 'PDF 导入'}」通道尚未完成模型配置，暂不可新建此类导入
              </p>
              <p className="mt-0.5 text-xs text-amber-800">
                {(source === 'zjw' ? recognitionOptions.zjw_question?.reason : recognitionOptions.mineru_region?.reason)
                  || (isAdmin ? '请先在系统设置中完成服务商连接及对应识别/审核模型配置。' : '请联系管理员完成模型服务配置后再试。')}
              </p>
            </div>
          </div>
          {isAdmin ? (
            <Link
              href="/settings/models"
              className="shrink-0 rounded-lg bg-amber-900 px-3 py-1.5 text-xs font-medium text-white transition-colors hover:bg-amber-800"
            >
              前往配置模型
            </Link>
          ) : null}
        </section>
      ) : null}

      {loading && jobs.length === 0 ? (
        <TableSkeleton aria-label="正在加载导入任务" rows={6} />
      ) : (
        <>
          <ImportSummary
            jobs={jobs}
            summary={summary}
            source={source}
            activeStatus={completion === 'other' ? filters.status : undefined}
            allowStatusFilter={!controlsDisabled}
            onSelectStatus={(nextStatus) => void applyFilters({ ...filtersRef.current, completion: 'other', status: nextStatus, page: 1 })}
          />
          <ImportFilters
            value={filters}
            disabled={controlsDisabled}
            onChange={(nextFilters) => {
              setFilters(nextFilters)
            }}
            onSubmit={(submitted) => void applyFilters({ ...submitted, page: 1 })}
          />
          {error ? (
            <p role="alert" className="rounded-xl border border-rose-200 bg-rose-50/80 px-4 py-3 text-sm text-rose-700 shadow-2xs">
              {error}
            </p>
          ) : null}
          {standaloneLoading ? <p role="status" className="text-sm text-slate-500">正在定位任务…</p> : null}
          {standaloneError ? (
            <p role="alert" className="rounded-xl border border-rose-200 bg-rose-50/80 px-4 py-3 text-sm text-rose-700">
              定位任务失败：{standaloneError}
            </p>
          ) : null}
          {success ? (
            <p role="status" className="rounded-xl border border-emerald-200 bg-emerald-50/80 px-4 py-3 text-sm text-emerald-700 shadow-2xs">
              {success}
            </p>
          ) : null}
          {batchResult ? <BatchResultNotice result={batchResult} /> : null}
          {source === 'zjw' && discovery ? <BatchManifest key={discovery.batch_id} batch={discovery} onUpdated={(next) => { setDiscovery((value) => value?.batch_id === next.batch_id ? next : value); setSuccess('未开始条目的配置已刷新，批次未自动继续。') }} cancelling={cancellingDiscovery} busy={controlsDisabled || executionBusy || cancellingDiscovery} onCancelDiscovery={() => void cancelDiscovery()} onAction={(...args) => void executeBatch(...args)} onDelete={() => confirmDeleteZjwBatch(discovery)} onClose={closeBatch} /> : null}
          {duplicatePaper ? (
            <p className="rounded-xl border border-blue-200 bg-blue-50/80 px-4 py-3 text-sm text-blue-800 shadow-2xs">
              已有试卷：
              <Link href={`/papers/${duplicatePaper.id}`} className="ml-1 font-medium underline hover:text-blue-900">
                {duplicatePaper.title}
              </Link>
            </p>
          ) : null}

          {pagination.total === 0 && !listFailed && !standaloneDetail && !standaloneLoading ? (
            <section className="rounded-xl border border-dashed border-slate-300 bg-white px-6 py-14 text-center">
              <h2 className="text-lg font-semibold text-slate-950">
                {filters.title || filters.status ? '没有匹配的任务' : `暂无${source === 'zjw' ? '组卷网' : 'PDF 导入'}的${completion === 'other' ? '其他任务' : '已完成任务'}`}
              </h2>
              <p className="mt-2 text-sm text-slate-500">
                {filters.title || filters.status
                  ? '当前标题或状态筛选下没有结果，可一键清空筛选后查看全部任务。'
                  : '可以切换到另一来源或完成分组查看已有任务，或直接发起新的导入。'}
              </p>
              <div className="mt-5 flex flex-wrap items-center justify-center gap-2.5">
                {filters.title || filters.status ? (
                  <button
                    type="button"
                    disabled={controlsDisabled}
                    onClick={() => void applyFilters({ source, completion, page: 1 })}
                    className="rounded-lg bg-slate-900 px-3.5 py-2 text-sm font-medium text-white hover:bg-slate-800 disabled:opacity-50"
                  >
                    清空筛选条件
                  </button>
                ) : (
                  <button
                    type="button"
                    disabled={controlsDisabled}
                    onClick={() => setNewImportOpen(true)}
                    className="rounded-lg bg-slate-900 px-3.5 py-2 text-sm font-medium text-white hover:bg-slate-800 disabled:opacity-50"
                  >
                    立即新建导入
                  </button>
                )}
                <button
                  type="button"
                  disabled={controlsDisabled}
                  onClick={() => switchSection(source === 'zjw' ? 'local_upload' : 'zjw', completion)}
                  className="rounded-lg border border-slate-300 bg-white px-3.5 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
                >
                  切换到{source === 'zjw' ? ' PDF 导入' : '组卷网'}
                </button>
                <button
                  type="button"
                  disabled={controlsDisabled}
                  onClick={() => switchSection(source, completion === 'other' ? 'completed' : 'other')}
                  className="rounded-lg border border-slate-300 bg-white px-3.5 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
                >
                  查看{completion === 'other' ? '已完成任务' : '其他任务'}
                </button>
              </div>
            </section>
          ) : null}
          {pagination.total > 0 || standaloneDetail ? (
            <div className="space-y-3">
              {selectedCount > 0 ? (
                <section aria-label="批量操作" className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-200 bg-white p-4">
                  <div>
                    <p className="text-sm font-medium text-slate-950">已选 {selectedCount} 项</p>
                    {batchProgress ? (
                      <p role="status" className="mt-1 text-sm text-slate-500">
                        {batchProgress.operation === 'retry' ? '正在重试' : '正在删除'} {batchProgress.current}/{batchProgress.total}
                      </p>
                    ) : !isAdmin && selectedRetryableJobs.length === 0 ? (
                      <p className="mt-1 text-sm text-slate-500">需要管理员权限才能执行批量删除。</p>
                    ) : null}
                  </div>
                  <div className="flex flex-wrap items-center gap-2">
                    {selectedRetryableJobs.length > 0 ? (
                      <button
                        type="button"
                        disabled={controlsDisabled}
                        onClick={() => {
                          setBatchResult(null)
                          openBatchRetryConfirmation(selectedRetryableJobs, { titlePrefix: '确认重试已选' })
                        }}
                        className="rounded-lg border border-rose-200 bg-rose-50/70 px-3 py-2 text-sm font-medium text-rose-700 transition-[background-color,border-color,color,transform] duration-150 ease-out hover:bg-rose-100 active:translate-y-px focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-rose-700 disabled:cursor-not-allowed disabled:opacity-50 motion-reduce:transition-none"
                      >
                        {`重试已选失败任务 (${selectedRetryableJobs.length})`}
                      </button>
                    ) : null}
                    {isAdmin ? (
                      <>
                        <button
                          type="button"
                          disabled={controlsDisabled}
                          onClick={confirmBatchDelete}
                          className="rounded-lg border border-red-200 px-3 py-2 text-sm font-medium text-red-700 transition-[background-color,border-color,color,transform] duration-150 ease-out hover:bg-red-50 active:translate-y-px focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-red-700 disabled:cursor-not-allowed disabled:opacity-50 motion-reduce:transition-none"
                        >
                          批量删除导入
                        </button>

                      </>
                    ) : null}
                    <button
                      type="button"
                      disabled={controlsDisabled}
                      onClick={clearSelection}
                      className="rounded-lg border border-slate-300 px-3 py-2 text-sm font-medium text-slate-700 transition-[background-color,border-color,color,transform] duration-150 ease-out hover:bg-slate-50 active:translate-y-px focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-slate-950 disabled:cursor-not-allowed disabled:opacity-50 motion-reduce:transition-none"
                    >
                      清空选择
                    </button>
                  </div>
                </section>
              ) : null}
              <ImportList
                jobs={visibleJobs}
                completion={completion}
                expandedId={standaloneDetail ? standaloneDetail.id : selectedId}
                selectedIds={selectedIds}
                detail={standaloneDetail ?? detail}
                detailLoading={standaloneDetail ? standaloneLoading : detailLoading}
                detailError={standaloneDetail ? standaloneError : detailError}
                admin={isAdmin}
                busyAction={busyAction}
                disabled={controlsDisabled}
                onToggleExpanded={(jobId) => {
                  if (standaloneDetail) {
                    const wasStandalone = jobId === standaloneDetail.id
                    clearStandalone()
                    if (wasStandalone) {
                      closeDetail()
                      return
                    }
                  }
                  void toggleJob(jobId)
                }}
                onToggleSelected={toggleSelected}
                onToggleAll={toggleAll}
                onAction={(action, jobId) => {
                  const job = detail?.id === jobId ? detail : standaloneDetail?.id === jobId ? standaloneDetail : jobs.find((item) => item.id === jobId)
                  setConfirmation(confirmAction(action, jobId, job))
                }}
              />
              <Pagination
                page={pagination.page}
                pageSize={pagination.pageSize}
                total={pagination.total}
                disabled={controlsDisabled}
                onPageChange={(page) => void applyFilters({ ...filtersRef.current, page })}
              />
            </div>
          ) : null}
        </>
      )}

      {confirmation?.kind === 'single' && (confirmation.action === 'reparse' || confirmation.action === 'resplit' || confirmation.action === 'relocate') ? (
        <ReprocessDialog
          key={`${confirmation.jobId}:${confirmation.action}`}
          jobId={confirmation.jobId}
          mode={confirmation.action}
          parentPipeline={(jobs.find((job) => job.id === confirmation.jobId)
            ?? (standaloneDetail?.id === confirmation.jobId ? standaloneDetail : undefined))?.pipeline_version}
          parentSource={(jobs.find((job) => job.id === confirmation.jobId)
            ?? (standaloneDetail?.id === confirmation.jobId ? standaloneDetail : undefined))?.source}
          onClose={() => setConfirmation(null)}
          onSubmitted={async (child) => {
            // 子任务不覆盖父任务行；清掉父任务勾选并刷新列表。
            setSelectedIds((current) => {
              const next = new Set(current)
              next.delete(confirmation.jobId)
              return next
            })
            setBatchResult(null)
            await applyFilters({ source: child.source, completion: importCompletionGroup(child), page: 1 }, child.id)
            setSuccess(successMessage(confirmation.action))
          }}
        />
      ) : null}
      <ConfirmDialog
        open={confirmation !== null && !(confirmation.kind === 'single' && (confirmation.action === 'reparse' || confirmation.action === 'resplit' || confirmation.action === 'relocate'))}
        title={confirmation?.title || ''}
        description={confirmation?.description || ''}
        confirmLabel={confirmation?.confirmLabel || '确认'}
        busyLabel={confirmationBusyLabel}
        busy={actionBusy}
        danger={confirmation?.danger}
        onCancel={() => setConfirmation(null)}
        onConfirm={runConfirmedAction}
      />
      <NewImportDialog
        open={newImportOpen}
        initialSource={source}
        onClose={() => setNewImportOpen(false)}
        onImported={imported}
      />
    </main>
  )
}

function BatchResultNotice({ result }: { result: BatchResult }) {
  const failed = result.failures.length > 0
  return (
    <section
      role={failed ? 'alert' : 'status'}
      className={`rounded-lg border px-4 py-3 text-sm ${
        failed
          ? 'border-red-200 bg-red-50 text-red-700'
          : 'border-emerald-200 bg-emerald-50 text-emerald-700'
      }`}
    >
      <p>
        {result.operation === 'retry' ? '批量重试完成' : '批量删除导入完成'}：成功 {result.succeeded} 项 / 失败 {result.failures.length} 项。
      </p>
      {failed ? (
        <ul className="mt-2 list-inside list-disc space-y-1">
          {result.failures.map((failure, index) => (
            <li key={`${failure.title}-${failure.message}-${index}`}>
              {failure.title}：{failure.message}
            </li>
          ))}
        </ul>
      ) : null}
    </section>
  )
}

function dedupeRetryableJobs(list: ImportJobDto[]): ImportJobDto[] {
  const seenJobs = new Set<string>()
  const seenPapers = new Set<string>()
  const result: ImportJobDto[] = []
  for (const job of list) {
    if (!canRetryImportJob(job)) continue
    if (seenJobs.has(job.id)) continue
    if (job.paper_id && seenPapers.has(job.paper_id)) continue
    seenJobs.add(job.id)
    if (job.paper_id) seenPapers.add(job.paper_id)
    result.push(job)
  }
  return result
}

function confirmAction(action: ImportAction, jobId: string, job?: ImportJobDto): SingleConfirmation {
  const batchTarget = action === 'retry' && job?.retry_action === 'batch_item' && job.retry_target
    ? job.retry_target
    : undefined
  const configurations: Record<ImportAction, Omit<SingleConfirmation, 'kind' | 'jobId'>> = {
    cancel: {
      action,
      title: '取消当前任务？',
      description: '取消后将停止当前及后续处理，已生成的排错信息会保留。',
      confirmLabel: '确认取消',
      danger: true,
    },
    retry: batchTarget ? {
      action,
      title: '重试失败阶段？',
      description: [
        '系统将把这份试卷重新加入所在批次的重试队列等待串行调度。',
        batchTarget.resumes_batch
          ? '重试后将恢复该批次调度，队列中其他待处理试卷也会按顺序继续处理。'
          : '当前批次仍在运行中，本次重试将排队等待当前试卷完成后执行。',
        batchTarget.requires_confirmation
          ? '本次失败属于高风险异常（如来源访问受限、限流、登录态或识别回执未知），请先核对来源权限与失败原因后再确认。'
          : '系统将优先在原任务记录上直接重试并保留已完成进度；若配置已更新则重建任务并自动清理旧失败记录，不会保留重复任务。',
        '重试可能产生模型调用费用。',
      ].join(''),
      confirmLabel: batchTarget.requires_confirmation ? '确认核对并重试' : '确认重试',
      batchRetryTarget: batchTarget,
    } : {
      action,
      title: '重试失败阶段？',
      description: '系统将从失败阶段继续处理，并保留已有有效产物。若失败发生在逐题主识别或独立 AI 审核（含独立二审），将重置失败题本轮已用调用次数并复用已完成题目结果（若模型设置已切换新模型则按最新启用模型续跑）；保留已确认裁剪、成功题结果和历史调用记录。重试可能产生模型调用费用。',
      confirmLabel: '确认重试',
    },
    'recover-crop': {
      action,
      title: '人工接管裁剪？',
      description: '只核验和使用已有 PDF 与来源产物，不重试失败阶段、不调用模型、不产生模型费用。原失败原因与调用记录保留；进入未确认草稿后需人工画框、处置来源并逐页核对。确认裁片后仅生成待补录题目，不自动识别或批准。',
      confirmLabel: '人工接管裁剪（不调用模型）',
    },
    'retry-ai-review': {
      action,
      title: '重新审核失败题？',
      description: `本次可重审 ${job?.ai_review_retryable_count ?? 0} 题。初审仅重新审核网络、超时或返回格式等技术失败题，每题最多尝试 5 次（含首次），重试前等待 10 秒。仅独立二审超时或调用失败时，复用初审结果，只重跑二审，次数沿用任务保存的二审上限。二审格式无效、核对不全或题目不符时请人工核对。不重审正常通过题或语义疑问题。保留已有裁剪、主识别结果和人工结论，不重新调用 MinerU，初审使用当前启用的审核模型和超时设置。可能产生模型调用费用。`,
      confirmLabel: '重新审核失败题',
    },
    reparse: {
      action,
      title: '重新解析试卷？',
      description: '将重新调用 MinerU，并在完成后重建后续处理结果。',
      confirmLabel: '确认重新解析',
    },
    relocate: {
      action,
      title: '重新定位题目？',
      description: '复用已核验的 MinerU 版面产物，跳过 OCR 直达整卷定位阶段。',
      confirmLabel: '确认重新定位',
    },
    resplit: {
      action,
      title: '重新切题？',
      description: '将使用已有 Markdown 重新切题，并重建后续处理结果。',
      confirmLabel: '确认重新切题',
    },
    'delete-result': {
      action,
      title: '删除历史结果？',
      description: '只清除这次处理留下的候选题和文件，试卷和已入库题目都保留。当前生效的结果不能这样删。',
      confirmLabel: '确认删除结果',
      danger: true,
    },
    'delete-import': {
      action,
      title: '删除这条导入？',
      description: '只删除这条导入任务及其不再被题目使用的产物，不会删除试卷。试卷请到试卷库单独删除。',
      confirmLabel: '确认删除导入',
      danger: true,
    },
  }
  const source = job?.crop_recovery
  const recovery: RecoverImportRegionsRequest | undefined = action === 'recover-crop' && source?.available && source.expected_source_sha256
    ? { operation_id: crypto.randomUUID(), expected_source_sha256: source.expected_source_sha256, expected_revision: source.expected_revision, expected_evidence_hash: source.expected_evidence_hash }
    : undefined
  return { kind: 'single', ...configurations[action], jobId, recovery }
}

function successMessage(action: ImportAction) {
  if (action === 'cancel') return '任务已取消。'
  if (action === 'retry') return '任务已重新提交。'
  if (action === 'retry-ai-review') return '技术失败题已提交重新审核，将自动刷新任务状态。'
  if (action === 'reparse') return '已创建重新解析任务。'
  if (action === 'relocate') return '已创建重新定位任务（复用 MinerU 产物）。'
  if (action === 'resplit') return '已创建重新切题任务。'
  return '删除操作已完成。'
}
