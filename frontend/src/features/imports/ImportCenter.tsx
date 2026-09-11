'use client'

import { Plus, RefreshCw } from 'lucide-react'
import Link from 'next/link'
import { useCallback, useEffect, useRef, useState } from 'react'

import { ConfirmDialog } from '@/components/ConfirmDialog'
import { Pagination } from '@/components/Pagination'
import type { ImportJobDto, ImportListParams, ZjwBatchDto } from '@/lib/api'
import {
  cancelZjwDiscovery,
  cancelImport,
  deleteImport,
  deleteImportResult,
  getZjwBatch,
  getImport,
  listImports,
  reprocessImport,
  retryImport,
} from '@/lib/api'
import { useCurrentUser } from '@/lib/auth/useCurrentUser'
import { useLatestRequest } from '@/lib/hooks/useLatestRequest'
import { usePolling } from '@/lib/hooks/usePolling'
import { toErrorView } from '@/lib/view-models/errors'
import { toImportView } from '@/lib/view-models/imports'
import { ImportActions, type ImportAction } from './ImportActions'
import { DiscoveryProgress } from './DiscoveryProgress'
import { ImportFilters } from './ImportFilters'
import { ImportList } from './ImportList'
import { ImportSummary } from './ImportSummary'
import { JobTimeline } from './JobTimeline'
import { ReprocessDialog } from './ReprocessDialog'
import {
  NewImportDialog,
  type ImportSubmissionResult,
} from './NewImportDialog'


interface Confirmation {
  action: ImportAction
  jobId: string
  title: string
  description: string
  confirmLabel: string
  danger?: boolean
}

export function ImportCenter() {
  const user = useCurrentUser()
  const [filters, setFilters] = useState<ImportListParams>({})
  const [jobs, setJobs] = useState<ImportJobDto[]>([])
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [detail, setDetail] = useState<ImportJobDto | null>(null)
  const [loading, setLoading] = useState(true)
  const [refreshing, setRefreshing] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [success, setSuccess] = useState<string | null>(null)
  const [confirmation, setConfirmation] = useState<Confirmation | null>(null)
  const [busyAction, setBusyAction] = useState<ImportAction | null>(null)
  const [newImportOpen, setNewImportOpen] = useState(false)
  const [duplicatePaper, setDuplicatePaper] = useState<{ id: string; title: string; jobId: string; strategy: string } | null>(null)
  const [reprocess, setReprocess] = useState<{ jobId: string; mode: 'resplit' | 'reparse' } | null>(null)
  const [discovery, setDiscovery] = useState<ZjwBatchDto | null>(null)
  const [cancellingDiscovery, setCancellingDiscovery] = useState(false)
  const [pagination, setPagination] = useState({ page: 1, pageSize: 20, total: 0 })
  const selectedIdRef = useRef<string | null>(null)
  const filtersRef = useRef(filters)
  const listRequests = useLatestRequest()
  const detailRequests = useLatestRequest()
  const discoveryRequests = useLatestRequest()

  useEffect(() => {
    filtersRef.current = filters
  })

  const selectId = useCallback((jobId: string | null) => {
    selectedIdRef.current = jobId
    setSelectedId(jobId)
  }, [])

  const loadDetail = useCallback(async (jobId: string) => {
    const request = detailRequests.next()
    try {
      const result = await getImport(jobId)
      if (request.isCurrent() && selectedIdRef.current === jobId) {
        setDetail(result)
      }
      return true
    } catch (detailError) {
      if (!request.isCurrent() || selectedIdRef.current !== jobId) return true
      setError(toErrorView(detailError).message)
      return false
    }
  }, [detailRequests])

  const load = useCallback(async (
    nextFilters: ImportListParams,
    refresh = false,
    preferredId: string | null = null,
  ) => {
    const request = listRequests.next()
    if (refresh) setRefreshing(true)
    setError(null)
    try {
      const result = await listImports(nextFilters)
      if (!request.isCurrent()) return true
      setJobs(result.items)
      setPagination({ page: result.page, pageSize: result.page_size, total: result.total })
      const nextSelected =
        (preferredId && result.items.some((job) => job.id === preferredId) && preferredId) ||
        result.items[0]?.id ||
        null
      if (selectedIdRef.current !== nextSelected) setDetail(null)
      selectId(nextSelected)
      if (nextSelected) {
        return await loadDetail(nextSelected)
      } else {
        detailRequests.invalidate()
        setDetail(null)
        return true
      }
    } catch (loadError) {
      if (!request.isCurrent()) return true
      setError(toErrorView(loadError).message)
      return false
    } finally {
      if (request.isCurrent()) {
        setLoading(false)
        setRefreshing(false)
      }
    }
  }, [detailRequests, listRequests, loadDetail, selectId])

  useEffect(() => {
    const timer = window.setTimeout(() => void load({}), 0)
    return () => {
      window.clearTimeout(timer)
      listRequests.invalidate()
      detailRequests.invalidate()
      discoveryRequests.invalidate()
    }
  }, [detailRequests, discoveryRequests, listRequests, load])

  // discovery 活跃时轮询 batch；终态时顺带刷新任务列表，让派发的新任务出现。
  const discoveryActive = Boolean(
    discovery && ['pending', 'running'].includes(discovery.status),
  )
  usePolling(
    discoveryActive,
    useCallback(async () => {
      if (!discovery) return false
      const request = discoveryRequests.next()
      try {
        const result = await getZjwBatch(discovery.batch_id)
        if (!request.isCurrent()) return true
        if (!['pending', 'running'].includes(result.status)) {
          const loaded = await load(filtersRef.current, true, selectedIdRef.current)
          if (!request.isCurrent()) return true
          if (!loaded) return false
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

  // 选中任务仍在排队/运行时自动刷新详情与列表，消费后端 polling 语义。
  const detailActive = Boolean(
    detail && ['queued', 'running'].includes(detail.status),
  )
  usePolling(
    detailActive && !discoveryActive,
    useCallback(async () => {
      const jobId = selectedIdRef.current
      if (!jobId) return false
      return await load(filtersRef.current, false, jobId)
    }, [load]),
    { intervalMs: 2000 },
  )

  const selectJob = async (jobId: string) => {
    if (selectedIdRef.current !== jobId) {
      detailRequests.invalidate()
      setDetail(null)
    }
    selectId(jobId)
    setError(null)
    await loadDetail(jobId)
  }

  const runConfirmedAction = async () => {
    if (!confirmation) return
    const action = confirmation.action
    const jobId = confirmation.jobId
    const selectedAtStart = selectedIdRef.current
    setBusyAction(action)
    setError(null)
    setSuccess(null)
    try {
      let updated: ImportJobDto | null = null
      if (action === 'cancel') updated = await cancelImport(jobId)
      if (action === 'retry') updated = await retryImport(jobId)
      if (action === 'reparse') updated = await reprocessImport(jobId, { mode: 'reparse' })
      if (action === 'resplit') updated = await reprocessImport(jobId, { mode: 'resplit' })
      if (action === 'delete-result') await deleteImportResult(jobId)
      if (action === 'delete-import') await deleteImport(jobId)

      if (updated) {
        setJobs((current) => current.map((job) => (job.id === jobId ? updated : job)))
        if (selectedIdRef.current === jobId) {
          setDetail(updated)
          selectId(updated.id)
        }
      } else if (action === 'delete-import' || action === 'delete-result') {
        const preferred =
          selectedIdRef.current === jobId
            ? null
            : selectedIdRef.current ?? selectedAtStart
        await load(filters, true, preferred)
      } else {
        await load(
          filters,
          true,
          selectedIdRef.current === jobId ? null : selectedIdRef.current,
        )
      }
      setSuccess(successMessage(action))
      setConfirmation(null)
    } catch (actionError) {
      setError(toErrorView(actionError).message)
    } finally {
      setBusyAction(null)
    }
  }

  const imported = async (submission: ImportSubmissionResult) => {
    setDuplicatePaper(null)
    if (submission.kind === 'zjw') {
      setSuccess('已提交组卷网采集任务。')
      discoveryRequests.invalidate()
      setDiscovery(submission.result)
      return
    }
    if (submission.result.duplicate) {
      setSuccess('检测到重复试卷，本次未重复导入。')
      setDuplicatePaper({
        id: submission.result.paper_id,
        title: submission.result.paper_title,
        jobId: submission.result.job_id,
        strategy: submission.result.split_strategy === 'llm' ? '大模型切题' : '规则切题',
      })
      return
    }
    setSuccess('PDF 已提交，任务将在后台继续处理。')
    await load(filters, true, submission.result.job_id)
  }

  const cancelDiscovery = async () => {
    if (!discovery) return
    const batchId = discovery.batch_id
    discoveryRequests.invalidate()
    setCancellingDiscovery(true)
    setError(null)
    try {
      const result = await cancelZjwDiscovery(batchId)
      if (result.batch_id === batchId) setDiscovery(result)
    } catch (cancelError) {
      setError(toErrorView(cancelError).message)
    } finally {
      setCancellingDiscovery(false)
    }
  }

  return (
    <main className="mx-auto max-w-[1500px] space-y-5 p-4 sm:p-6 lg:p-8">
      <header className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <p className="text-sm font-medium text-slate-500">持续运营工作区</p>
          <h1 className="mt-1 text-3xl font-semibold tracking-tight text-slate-950">导入中心</h1>
          <p className="mt-2 text-sm text-slate-600">任务在后台持续执行，可随时查看阶段、取消或重试。</p>
        </div>
        <div className="flex gap-2">
          <button
            type="button"
            onClick={() => setNewImportOpen(true)}
            className="inline-flex items-center gap-2 rounded-lg bg-slate-950 px-4 py-2 text-sm font-medium text-white hover:bg-slate-800"
          >
            <Plus aria-hidden="true" className="size-4" />
            新建导入
          </button>
          <button
            type="button"
            disabled={refreshing}
            onClick={() => void load(filters, true, selectedId)}
            className="inline-flex items-center gap-2 rounded-lg border border-slate-300 bg-white px-4 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-60"
          >
            <RefreshCw aria-hidden="true" className={`size-4 ${refreshing ? 'animate-spin' : ''}`} />
            {refreshing ? '刷新中' : '刷新'}
          </button>
        </div>
      </header>

      {loading && jobs.length === 0 ? (
        <div aria-label="正在加载导入任务" className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_minmax(360px,0.8fr)]">
          <div className="h-64 animate-pulse rounded-xl bg-slate-200" />
          <div className="h-64 animate-pulse rounded-xl bg-slate-200" />
        </div>
      ) : (
        <>
          <ImportSummary jobs={jobs} />
          <ImportFilters
            value={filters}
            disabled={refreshing}
            onChange={setFilters}
            onSubmit={() => {
              const nextFilters = { ...filters, page: 1 }
              setFilters(nextFilters)
              void load(nextFilters, true, selectedIdRef.current)
            }}
          />
          {error ? (
            <p role="alert" className="rounded-lg border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-700">
              {error}
            </p>
          ) : null}
          {success ? (
            <p role="status" className="rounded-lg border border-emerald-200 bg-emerald-50 px-4 py-3 text-sm text-emerald-700">
              {success}
            </p>
          ) : null}
          {discovery ? <DiscoveryProgress batch={discovery} cancelling={cancellingDiscovery} onCancel={() => void cancelDiscovery()} /> : null}
          {duplicatePaper ? (
            <p className="rounded-lg border border-blue-200 bg-blue-50 px-4 py-3 text-sm text-blue-800">
              已有试卷：
              <Link href={`/papers/${duplicatePaper.id}`} className="ml-1 font-medium underline">
                {duplicatePaper.title}
              </Link>
              <span className="ml-2">实际保留策略：{duplicatePaper.strategy}；本次未执行新的切题模型。</span>
              {user.role === 'admin' ? <button type="button" className="ml-3 underline" onClick={() => setReprocess({ jobId: duplicatePaper.jobId, mode: 'resplit' })}>更换策略并重新切题</button> : null}
            </p>
          ) : null}

          {jobs.length === 0 ? (
            <section className="rounded-xl border border-dashed border-slate-300 bg-white px-6 py-16 text-center">
              <h2 className="text-lg font-semibold text-slate-950">还没有导入任务</h2>
              <p className="mt-2 text-sm text-slate-500">新建导入后，处理进度会显示在这里。</p>
            </section>
          ) : (
            <div className="grid items-start gap-5 lg:grid-cols-[minmax(320px,0.8fr)_minmax(0,1.2fr)]">
              <div className="space-y-3">
                <ImportList jobs={jobs} selectedId={selectedId} disabled={refreshing || busyAction !== null || confirmation !== null || reprocess !== null} onSelect={(id) => void selectJob(id)} />
                <Pagination
                  page={pagination.page}
                  pageSize={pagination.pageSize}
                  total={pagination.total}
                  disabled={refreshing || busyAction !== null || confirmation !== null}
                  onPageChange={(page) => {
                    const nextFilters = { ...filters, page }
                    setFilters(nextFilters)
                    void load(nextFilters, true)
                  }}
                />
              </div>
              {detail ? (
                <section aria-label="任务详情" className="space-y-5 rounded-xl border border-slate-200 bg-white p-5">
                  <div className="flex flex-wrap items-start justify-between gap-3">
                    <div>
                      <p className="text-xs font-medium text-slate-500">任务详情</p>
                      <h2 className="mt-1 text-xl font-semibold text-slate-950">{detail.paper_title}</h2>
                      <p className="mt-1 text-sm text-slate-500">
                        {toImportView(detail).status.label} · {toImportView(detail).progressLabel}
                      </p>
                    </div>
                    <ImportActions
                      job={detail}
                      admin={user.role === 'admin'}
                      busyAction={busyAction}
                      onAction={(action) => {
                        if (action === 'reparse' || action === 'resplit') setReprocess({ jobId: detail.id, mode: action })
                        else setConfirmation(confirmAction(action, detail.id))
                      }}
                    />
                  </div>
                  <JobTimeline job={detail} />
                  {detail.error_code && detail.split_strategy !== 'llm' ? (
                    <div className="rounded-lg bg-red-50 p-4 text-sm text-red-700">
                      当前阶段处理失败，请查看审计记录或重试失败阶段。
                    </div>
                  ) : null}
                </section>
              ) : selectedId ? (
                <section aria-label="正在加载任务详情" className="flex min-h-64 items-center justify-center rounded-xl border border-dashed border-slate-300 bg-white p-5 text-sm text-slate-500">
                  正在加载任务详情
                </section>
              ) : null}
            </div>
          )}
        </>
      )}

      {reprocess ? <ReprocessDialog key={`${reprocess.jobId}:${reprocess.mode}`} jobId={reprocess.jobId} mode={reprocess.mode}
        onClose={() => setReprocess(null)} onSubmitted={async (job) => { setSuccess(successMessage(reprocess.mode)); await load(filters, true, job.id) }} /> : null}
      <ConfirmDialog
        open={confirmation !== null}
        title={confirmation?.title || ''}
        description={confirmation?.description || ''}
        confirmLabel={confirmation?.confirmLabel || '确认'}
        busyLabel={busyAction === 'cancel' ? '取消中' : busyAction?.startsWith('delete') ? '删除中' : '提交中'}
        busy={busyAction !== null}
        danger={confirmation?.danger}
        onCancel={() => setConfirmation(null)}
        onConfirm={runConfirmedAction}
      />
      <NewImportDialog
        open={newImportOpen}
        onClose={() => setNewImportOpen(false)}
        onImported={imported}
      />
    </main>
  )
}

function confirmAction(action: ImportAction, jobId: string): Confirmation {
  const configurations: Record<ImportAction, Omit<Confirmation, 'jobId'>> = {
    cancel: {
      action,
      title: '取消当前任务？',
      description: '取消后将停止当前及后续处理，已生成的排错信息会保留。',
      confirmLabel: '确认取消',
      danger: true,
    },
    retry: {
      action,
      title: '重试失败阶段？',
      description: '系统将从失败阶段继续处理，并保留已有有效产物。',
      confirmLabel: '确认重试',
    },
    reparse: {
      action,
      title: '重新解析试卷？',
      description: '将重新调用 MinerU，并在完成后重建后续处理结果。',
      confirmLabel: '确认重新解析',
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
      description: '此操作删除该次历史处理产物，但不会自动删除共享正式题。',
      confirmLabel: '确认删除结果',
      danger: true,
    },
    'delete-import': {
      action,
      title: '删除整次导入？',
      description: '将删除本次导入及可删除的关联内容；仍被其他试卷引用的题目会保留。',
      confirmLabel: '确认删除导入',
      danger: true,
    },
  }
  return { ...configurations[action], jobId }
}

function successMessage(action: ImportAction) {
  if (action === 'cancel') return '任务已取消。'
  if (action === 'retry') return '任务已重新提交。'
  if (action === 'reparse') return '已创建重新解析任务。'
  if (action === 'resplit') return '已创建重新切题任务。'
  return '删除操作已完成。'
}
