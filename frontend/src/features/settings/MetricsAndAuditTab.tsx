'use client'

import { useCallback, useEffect, useRef, useState } from 'react'
import { getModelCallAttempts, getModelMetrics, type LlmBindingPurposeDto, type MetricsPurpose, type MetricsWindow, type ModelBindingPurposeDto, type ModelCallPageDto, type ModelMetricsDto, type ModelMetricsParams, type ModelProviderDto } from '@/lib/api'
import { useLatestRequest } from '@/lib/hooks/useLatestRequest'
import { usePolling } from '@/lib/hooks/usePolling'
import { toErrorView } from '@/lib/view-models/errors'
import { isMetricTaskId, metricNumber, metricPurposeLabels } from '@/lib/view-models/model-metrics'
import { MetricsKpiGrid } from './MetricsKpiGrid'
import { ModelAuditTab } from './ModelAuditTab'
import { ModelCallTable } from './ModelCallTable'
import { ModelTaskDialog } from './ModelTaskDialog'

interface Props {
  providers: ModelProviderDto[]
  purposes: ModelBindingPurposeDto[]
  llmPurposes: LlmBindingPurposeDto[]
}

export function MetricsAndAuditTab({ providers, purposes, llmPurposes }: Props) {
  const [metricWindow, setMetricWindow] = useState<MetricsWindow>('24h')
  const [purpose, setPurpose] = useState<MetricsPurpose | ''>('')
  const [generation, setGeneration] = useState(0)
  return <section aria-label="调用监控与审计" className="min-w-0 space-y-6">
    <header><h2 className="text-lg font-semibold">调用监控</h2><p className="mt-1 text-sm text-slate-600">仅统计脱敏调用元数据，不采集题目正文。可见时每 15 秒刷新，隐藏或离开标签停止；失败退避至最多 60 秒。</p></header>
    <div className="flex flex-wrap gap-3">
      <label className="text-sm text-slate-600">统计窗口<select aria-label="统计窗口" value={metricWindow} onChange={(event) => setMetricWindow(event.target.value as MetricsWindow)} className="ml-2 rounded-lg border border-slate-300 bg-white p-2"><option value="24h">最近 24 小时</option><option value="7d">最近 7 天</option></select></label>
      <label className="text-sm text-slate-600">模型用途<select aria-label="模型用途筛选" value={purpose} onChange={(event) => setPurpose(event.target.value as MetricsPurpose | '')} className="ml-2 rounded-lg border border-slate-300 bg-white p-2"><option value="">全部用途</option>{Object.entries(metricPurposeLabels).map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></label>
    </div>
    <MetricsFeed key={`${metricWindow}:${purpose}:${generation}`} query={{ window: metricWindow, purpose: purpose || undefined }} onReset={() => setGeneration((value) => value + 1)} />
    <div className="border-t border-slate-200 pt-6"><ModelAuditTab providers={providers} purposes={purposes} llmPurposes={llmPurposes} /></div>
    <p className="text-xs leading-5 text-slate-500">默认原始明细保留 30 天，日汇总与模型配置审计保留 365 天。清理由独立维护进程负责，本页不能删除审计；实际保留期以部署策略为准。</p>
  </section>
}

function MetricsFeed({ query, onReset }: { query: ModelMetricsParams; onReset: () => void }) {
  const [data, setData] = useState<ModelMetricsDto | null>(null)
  const [page, setPage] = useState<ModelCallPageDto | null>(null)
  const [loading, setLoading] = useState(true)
  const [refreshing, setRefreshing] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [pageError, setPageError] = useState<string | null>(null)
  const [paging, setPaging] = useState(false)
  const [expanded, setExpanded] = useState(false)
  const [taskId, setTaskId] = useState<string | null>(null)
  const [checkedAt, setCheckedAt] = useState(0)
  const expandedRef = useRef(false)
  const metricsController = useRef<AbortController | null>(null)
  const pageController = useRef<AbortController | null>(null)
  const requests = useLatestRequest()
  const pageRequests = useLatestRequest()

  useEffect(() => () => {
    requests.invalidate(); pageRequests.invalidate()
    metricsController.current?.abort(); pageController.current?.abort()
  }, [pageRequests, requests])

  const refresh = useCallback(async () => {
    const request = requests.next()
    metricsController.current?.abort()
    const controller = new AbortController()
    metricsController.current = controller
    setRefreshing(true)
    setCheckedAt(Date.now())
    try {
      const result = await getModelMetrics(query, controller.signal)
      if (!request.isCurrent()) return true
      setData(result)
      if (!expandedRef.current) {
        setPage({ window: result.window, purpose: result.purpose, window_start: result.window_start,
          window_end: result.window_end, items: result.recent_calls, next_cursor: result.next_cursor })
      }
      setError(null)
      return true
    } catch (cause) {
      if (!request.isCurrent()) return true
      const view = toErrorView(cause)
      setError(view.forbidden ? '当前账号没有查看监控的权限。' : '监控数据暂不可用，正在退避重试。')
      return false
    } finally {
      if (request.isCurrent()) { setLoading(false); setRefreshing(false); setCheckedAt(Date.now()) }
    }
  }, [query, requests])

  usePolling(true, refresh, { intervalMs: 15_000, maxBackoffMs: 60_000, immediate: true })

  const more = async () => {
    if (!page?.next_cursor || pageController.current) return
    const request = pageRequests.next()
    const controller = new AbortController()
    pageController.current = controller
    expandedRef.current = true
    setExpanded(true); setPaging(true); setPageError(null)
    try {
      const result = await getModelCallAttempts({ ...query, cursor: page.next_cursor, limit: 50 }, controller.signal)
      if (!request.isCurrent()) return
      setPage((previous) => {
        if (!previous) return previous
        const existing = new Set(previous.items.map((item) => item.attempt_id))
        return { ...previous, next_cursor: result.next_cursor, items: [...previous.items, ...result.items.filter((item) => !existing.has(item.attempt_id))] }
      })
    } catch {
      if (request.isCurrent()) setPageError('更多调用暂时无法加载，请重试或刷新流水快照。')
    } finally {
      if (request.isCurrent()) { setPaging(false); pageController.current = null }
    }
  }

  const stale = Boolean(data && (error || checkedAt - Date.parse(data.generated_at) > 30_000))
  return <div className="min-w-0 space-y-5">
    <div className="flex flex-wrap items-start justify-between gap-3">
      <div className="space-y-1 text-xs text-slate-500">
        {data ? <><p><span>最后更新</span> <time dateTime={data.generated_at}>{new Date(data.generated_at).toLocaleString('zh-CN')}</time>{refreshing ? ' · 刷新中' : ''}</p><p>统计区间（本地时间）：{new Date(data.window_start).toLocaleString('zh-CN')} — {new Date(data.window_end).toLocaleString('zh-CN')}</p></> : null}
        {stale ? <p role="status" className="text-amber-800">数据可能已过期，当前仍展示上次快照。</p> : null}
      </div>
      <button type="button" disabled={loading} onClick={onReset} className="rounded-lg border border-slate-300 px-3 py-2 text-sm disabled:opacity-50">刷新监控与流水</button>
    </div>
    {error ? <p role="alert" className="rounded-lg bg-red-50 p-3 text-sm text-red-700">{error}</p> : null}
    {loading ? <p role="status" className="py-6 text-sm text-slate-500">正在加载监控数据…</p> : null}
    {data ? <>
      <MetricsKpiGrid groups={data.groups} />
      <section aria-label="最近调用" className="space-y-3"><h3 className="font-semibold">最近调用</h3><p className="text-xs text-slate-500">初始显示最近 50 条，支持游标继续加载；窄屏可左右滑动表格。</p>
        {expanded && page ? <p className="text-xs text-slate-500">流水快照已固定于 {new Date(page.window_end).toLocaleString('zh-CN')}；指标继续刷新，刷新监控可返回最新流水。</p> : null}
        <ModelCallTable calls={page?.items ?? []} onOpenTask={setTaskId} />
        {pageError ? <p role="alert" className="text-sm text-red-700">{pageError}</p> : null}
        {page?.next_cursor ? <button type="button" disabled={paging} onClick={() => void more()} className="rounded-lg border border-slate-300 px-4 py-2 text-sm disabled:opacity-50">{paging ? '加载中…' : '加载更多调用'}</button> : null}
      </section>
      {data.tasks.length ? <section aria-label="正式切题任务汇总" className="space-y-3"><h3 className="font-semibold">正式切题任务汇总</h3><p className="text-xs text-slate-500">最近最多 50 个任务，按任务 ID 汇总窗口调用。</p><ul className="space-y-2">{data.tasks.map((task) => <li key={task.task_id} className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-200 p-3 text-sm"><div><p className="break-all font-mono text-xs text-slate-600">{task.task_id}</p><p className="mt-1">{metricNumber(task.logical_calls)} 次窗口调用 · {metricNumber(task.attempts)} 次尝试 · {task.total_tokens === null ? '用量未知' : `已知 ${metricNumber(task.total_tokens)} Token`}</p></div>{isMetricTaskId(task.task_id) ? <button type="button" aria-label={`查看任务汇总 ${task.task_id}`} onClick={() => setTaskId(task.task_id)} className="text-blue-700 underline">查看任务</button> : null}</li>)}</ul></section> : null}
    </> : null}
    {taskId ? <ModelTaskDialog key={taskId} taskId={taskId} onClose={() => setTaskId(null)} /> : null}
  </div>
}
