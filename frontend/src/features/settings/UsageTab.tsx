// 模块职责：前端业务功能模块（frontend/src/features/settings/UsageTab.tsx）。
/**
 * 模块职责：模型用量统计页签，展示时间窗内的 token/费用总览、趋势、分组与导入任务明细。
 */

'use client'

import { useCallback, useEffect, useRef, useState } from 'react'

import {
  getModelUsageSummary,
  getModelUsageTasks,
  type ModelPriceResultDto,
  type ModelUsageModelDto,
  type ModelUsageSort,
  type ModelUsageSummaryDto,
  type ModelUsageTaskPageDto,
  type ModelUsageWindow,
} from '@/lib/api'
import { toErrorView } from '@/lib/view-models/errors'
import {
  formatCostOrPlaceholder,
  formatFullTokens,
  formatTokens,
  toUsagePurposeLabel,
} from '@/lib/view-models/usage'
import { PriceDialog } from './PriceDialog'
import { TaskUsageDrawer } from './TaskUsageDrawer'


const WINDOWS: ReadonlyArray<readonly [ModelUsageWindow, string]> = [
  ['today', '今天'],
  ['7d', '近 7 天'],
  ['30d', '近 30 天'],
  ['all', '全部'],
]

const SORTS: ReadonlyArray<readonly [ModelUsageSort, string]> = [
  ['recent', '最近调用'],
  ['tokens', 'Token 用量'],
  ['cost', '费用'],
]

const PAGE_SIZE = 20

/** 趋势图：输入与输出堆叠柱，每根柱子的标题里给出该时间桶的完整数值。 */
function UsageChart({ summary }: { summary: ModelUsageSummaryDto }) {
  const series = summary.series
  const max = Math.max(1, ...series.map((point) => point.input_tokens + point.output_tokens))
  const width = Math.max(series.length * 24, 240)
  return (
    <div className="mt-3">
      <svg
        viewBox={`0 0 ${width} 120`}
        preserveAspectRatio="none"
        role="img"
        aria-label={summary.series_granularity === 'month' ? '每月 token 用量' : '每日 token 用量'}
        className="h-40 w-full"
      >
        <line x1="0" y1="100" x2={width} y2="100" stroke="#e2e8f0" />
        {series.map((point, index) => {
          const slot = 24
          const barWidth = 14
          const inputHeight = (point.input_tokens / max) * 90
          const outputHeight = (point.output_tokens / max) * 90
          const x = index * slot + (slot - barWidth) / 2
          const tooltip = `${point.bucket} 输入 ${formatFullTokens(point.input_tokens)} · 输出 ${formatFullTokens(point.output_tokens)} · ${point.calls} 次 · ${formatCostOrPlaceholder(point.cost_micros)}`
          return (
            <g key={point.bucket}>
              <rect x={x} y={100 - inputHeight} width={barWidth} height={inputHeight} fill="#2563eb" rx="1">
                <title>{tooltip}</title>
              </rect>
              <rect
                x={x}
                y={100 - inputHeight - outputHeight}
                width={barWidth}
                height={outputHeight}
                fill="#f59e0b"
                rx="1"
              >
                <title>{tooltip}</title>
              </rect>
            </g>
          )
        })}
      </svg>
      <p className="mt-1 flex gap-4 text-xs text-slate-600">
        <span>
          <span aria-hidden="true" className="mr-1 inline-block size-2.5 rounded-sm bg-blue-600" />
          输入
        </span>
        <span>
          <span aria-hidden="true" className="mr-1 inline-block size-2.5 rounded-sm bg-amber-500" />
          输出
        </span>
        <span className="text-slate-500">
          {series.length ? `${series[0].bucket} 起 ${series.length} 个${summary.series_granularity === 'month' ? '月' : '日'}桶` : '无数据'}
        </span>
      </p>
    </div>
  )
}

/** 渲染用量统计页签：时间窗、测试开关、总览卡片、趋势、分组表与导入任务列表。 */
export function UsageTab() {
  const [timeWindow, setTimeWindow] = useState<ModelUsageWindow>('7d')
  const [includeTests, setIncludeTests] = useState(false)
  const [sort, setSort] = useState<ModelUsageSort>('recent')
  const [page, setPage] = useState(1)
  const [summary, setSummary] = useState<ModelUsageSummaryDto | null>(null)
  const [tasks, setTasks] = useState<ModelUsageTaskPageDto | null>(null)
  const [summaryLoading, setSummaryLoading] = useState(true)
  const [tasksLoading, setTasksLoading] = useState(true)
  const [summaryError, setSummaryError] = useState<string | null>(null)
  const [tasksError, setTasksError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [openTaskId, setOpenTaskId] = useState<string | null>(null)
  const [priceModel, setPriceModel] = useState<ModelUsageModelDto | null>(null)
  const [reloadKey, setReloadKey] = useState(0)
  const drawerTrigger = useRef<HTMLElement | null>(null)

  useEffect(() => {
    let cancelled = false
    void getModelUsageSummary({ window: timeWindow, include_tests: includeTests })
      .then((summaryResult) => {
        if (cancelled) return
        setSummary(summaryResult)
        setSummaryError(null)
      })
      .catch((loadError) => {
        if (cancelled) return
        setSummary(null)
        setSummaryError(toErrorView(loadError).message)
      })
      .finally(() => {
        if (!cancelled) setSummaryLoading(false)
      })
    return () => { cancelled = true }
  }, [timeWindow, includeTests, reloadKey])

  useEffect(() => {
    let cancelled = false
    void getModelUsageTasks({
      window: timeWindow,
      sort,
      page,
      page_size: PAGE_SIZE,
      include_tests: includeTests,
    })
      .then((taskResult) => {
        if (cancelled) return
        setTasks(taskResult)
        setTasksError(null)
      })
      .catch((loadError) => {
        if (cancelled) return
        setTasks(null)
        setTasksError(toErrorView(loadError).message)
      })
      .finally(() => {
        if (!cancelled) setTasksLoading(false)
      })
    return () => { cancelled = true }
  }, [timeWindow, includeTests, sort, page, reloadKey])

  const closeDrawer = useCallback(() => {
    setOpenTaskId(null)
    drawerTrigger.current?.focus()
  }, [])

  const closePriceDialog = useCallback(() => setPriceModel(null), [])

  const onPriceSaved = useCallback((result: ModelPriceResultDto) => {
    setPriceModel(null)
    setNotice(
      result.backfilled
        ? `已保存单价，并为 ${formatFullTokens(result.backfilled)} 次此前未定价的调用补算费用。`
        : '已保存单价，只对之后的调用生效。',
    )
    setReloadKey((current) => current + 1)
  }, [])

  const openTask = (taskId: string, trigger: HTMLElement | null) => {
    drawerTrigger.current = trigger
    setOpenTaskId(taskId)
  }

  const error = summaryError ?? tasksError

  if (summaryLoading && tasksLoading && !summary && !tasks && !error) {
    return <section aria-label="正在加载用量统计" className="h-72 animate-pulse rounded-xl bg-slate-200" />
  }

  const totals = summary?.summary
  const taskItems = tasks?.items ?? []
  const totalPages = Math.max(1, Math.ceil((tasks?.total ?? 0) / PAGE_SIZE))
  const purposeMax = Math.max(1, ...(summary?.by_purpose ?? []).map((row) => row.total_tokens))
  const modelMax = Math.max(1, ...(summary?.by_model ?? []).map((row) => row.total_tokens))

  return (
    <section aria-label="用量统计" className="space-y-5">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h2 className="text-lg font-semibold text-slate-950">Token 用量与费用</h2>
          <p className="mt-1 text-sm text-slate-600">
            以服务商返回的用量为准，按调用时的模型单价计费；按北京时间分日。
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-4">
          <div className="inline-flex overflow-hidden rounded-lg border border-slate-200" role="group" aria-label="时间范围">
            {WINDOWS.map(([value, label]) => (
              <button
                key={value}
                type="button"
                aria-pressed={timeWindow === value}
                onClick={() => { setTimeWindow(value); setPage(1) }}
                className={`px-3 py-1.5 text-sm ${timeWindow === value ? 'bg-slate-100 font-semibold text-slate-950' : 'bg-white text-slate-600'}`}
              >
                {label}
              </button>
            ))}
          </div>
          <label className="flex items-center gap-2 text-sm text-slate-600">
            <input
              type="checkbox"
              checked={includeTests}
              onChange={(event) => { setIncludeTests(event.target.checked); setPage(1) }}
              className="size-4 rounded border-slate-300 text-slate-950 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-slate-950"
            />
            包含测试调用
          </label>
        </div>
      </div>

      {error ? (
        <div role="alert" className="flex flex-wrap items-center justify-between gap-3 rounded-lg bg-red-50 p-3 text-sm text-red-700">
          <span>{error}</span>
          <button
            type="button"
            onClick={() => setReloadKey((current) => current + 1)}
            className="rounded-md border border-red-200 bg-white px-3 py-1 text-xs font-medium text-red-700 hover:bg-red-50"
          >
            重试
          </button>
        </div>
      ) : null}

      {notice ? (
        <p role="status" className="rounded-lg bg-emerald-50 p-3 text-sm text-emerald-800">{notice}</p>
      ) : null}

      {!error && totals && totals.calls === 0 ? (
        <p role="status" className="rounded-xl border border-slate-200 bg-white p-10 text-center text-sm text-slate-500">
          该时间段内没有模型调用记录
        </p>
      ) : null}

      {totals && totals.calls > 0 ? (
        <>
          <dl className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
            <div className="rounded-xl border border-slate-200 bg-white p-4">
              <dt className="text-xs text-slate-500">总 Token</dt>
              <dd className="mt-1 text-2xl font-semibold tabular-nums text-slate-950">{formatTokens(totals.total_tokens)}</dd>
              <p className="mt-1 text-xs text-slate-500">
                输入 {formatTokens(totals.input_tokens)} · 输出 {formatTokens(totals.output_tokens)}
              </p>
            </div>
            <div className="rounded-xl border border-slate-200 bg-white p-4">
              <dt className="text-xs text-slate-500">费用</dt>
              <dd className="mt-1 text-2xl font-semibold tabular-nums text-slate-950">
                {formatCostOrPlaceholder(totals.cost_micros)}
              </dd>
              <p className="mt-1 text-xs text-slate-500">
                {totals.unpriced_calls ? `${formatFullTokens(totals.unpriced_calls)} 次调用未定价` : '全部已定价'}
              </p>
            </div>
            <div className="rounded-xl border border-slate-200 bg-white p-4">
              <dt className="text-xs text-slate-500">调用次数</dt>
              <dd className="mt-1 text-2xl font-semibold tabular-nums text-slate-950">{formatFullTokens(totals.calls)}</dd>
              <p className="mt-1 text-xs text-red-700">失败 {formatFullTokens(totals.failed_calls)} 次</p>
            </div>
            <div className="rounded-xl border border-slate-200 bg-white p-4">
              <dt className="text-xs text-slate-500">模型任务</dt>
              <dd className="mt-1 text-2xl font-semibold tabular-nums text-slate-950">{formatFullTokens(tasks?.total ?? 0)}</dd>
              <p className="mt-1 text-xs text-slate-500">有模型调用的任务</p>
            </div>
          </dl>

          <section aria-label="用量趋势" className="rounded-xl border border-slate-200 bg-white p-4">
            <h3 className="text-base font-semibold text-slate-950">
              {summary?.series_granularity === 'month' ? '每月趋势' : '每日趋势'}
            </h3>
            {summary ? <UsageChart summary={summary} /> : null}
          </section>

          <div className="grid gap-5 lg:grid-cols-2">
            <section aria-label="按用途" className="rounded-xl border border-slate-200 bg-white p-4">
              <h3 className="text-base font-semibold text-slate-950">按用途</h3>
              <div className="mt-3 overflow-x-auto">
                <table className="w-full min-w-[420px] border-collapse text-left text-sm">
                  <thead className="text-xs text-slate-500">
                    <tr>
                      <th scope="col" className="py-1.5">用途</th>
                      <th scope="col" className="py-1.5 text-right">调用</th>
                      <th scope="col" className="py-1.5 text-right">输入</th>
                      <th scope="col" className="py-1.5 text-right">输出</th>
                      <th scope="col" className="py-1.5 text-right">费用</th>
                    </tr>
                  </thead>
                  <tbody>
                    {(summary?.by_purpose ?? []).map((row) => (
                      <tr key={row.purpose} className="border-t border-slate-100">
                        <td className="py-2">
                          {row.label ?? toUsagePurposeLabel(row.purpose)}
                          <span
                            aria-hidden="true"
                            className="mt-1 block h-1.5 rounded-full bg-slate-950"
                            style={{ width: `${Math.max(2, (row.total_tokens / purposeMax) * 100)}%` }}
                          />
                        </td>
                        <td className="py-2 text-right tabular-nums">{formatFullTokens(row.calls)}</td>
                        <td className="py-2 text-right tabular-nums">{formatTokens(row.input_tokens)}</td>
                        <td className="py-2 text-right tabular-nums">{formatTokens(row.output_tokens)}</td>
                        <td className="py-2 text-right tabular-nums">{formatCostOrPlaceholder(row.cost_micros)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>

            <section aria-label="按模型" className="rounded-xl border border-slate-200 bg-white p-4">
              <h3 className="text-base font-semibold text-slate-950">按模型</h3>
              <div className="mt-3 overflow-x-auto">
                <table className="w-full min-w-[380px] border-collapse text-left text-sm">
                  <thead className="text-xs text-slate-500">
                    <tr>
                      <th scope="col" className="py-1.5">模型 / 单价（元/百万 token）</th>
                      <th scope="col" className="py-1.5 text-right">合计</th>
                      <th scope="col" className="py-1.5 text-right">费用</th>
                    </tr>
                  </thead>
                  <tbody>
                    {(summary?.by_model ?? []).map((row) => (
                      <tr key={`${row.provider_name}-${row.model}`} className="border-t border-slate-100">
                        <td className="py-2">
                          {row.model}
                          <span className="mt-0.5 block text-xs text-slate-500">
                            {row.provider_name} ·{' '}
                            {row.input_price === null || row.output_price === null
                              ? '未定价'
                              : `输入 ¥${row.input_price} / 输出 ¥${row.output_price}`}
                            {row.provider_model_id ? (
                              <>
                                {' · '}
                                <button
                                  type="button"
                                  onClick={() => setPriceModel(row)}
                                  className="font-medium text-blue-700 underline"
                                >
                                  设置单价
                                </button>
                              </>
                            ) : null}
                          </span>
                          <span
                            aria-hidden="true"
                            className="mt-1 block h-1.5 rounded-full bg-slate-950"
                            style={{ width: `${Math.max(2, (row.total_tokens / modelMax) * 100)}%` }}
                          />
                        </td>
                        <td className="py-2 text-right tabular-nums">{formatTokens(row.total_tokens)}</td>
                        <td className="py-2 text-right tabular-nums">{formatCostOrPlaceholder(row.cost_micros)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>
          </div>

          <section aria-label="模型任务" className="rounded-xl border border-slate-200 bg-white p-4">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <h3 className="text-base font-semibold text-slate-950">模型任务（导入 / 元数据分析）</h3>
              <div className="flex items-center gap-2">
                <span className="text-xs text-slate-500">排序</span>
                <div className="inline-flex overflow-hidden rounded-lg border border-slate-200" role="group" aria-label="任务排序">
                  {SORTS.map(([value, label]) => (
                    <button
                      key={value}
                      type="button"
                      aria-pressed={sort === value}
                      onClick={() => { setSort(value); setPage(1) }}
                      className={`px-3 py-1.5 text-sm ${sort === value ? 'bg-slate-100 font-semibold text-slate-950' : 'bg-white text-slate-600'}`}
                    >
                      {label}
                    </button>
                  ))}
                </div>
              </div>
            </div>

            <div className="mt-3 overflow-x-auto">
              <table className="w-full min-w-[820px] border-collapse text-left text-sm">
                <thead className="text-xs text-slate-500">
                  <tr>
                    <th scope="col" className="py-1.5">任务</th>
                    <th scope="col" className="py-1.5 text-right">调用（失败）</th>
                    <th scope="col" className="py-1.5 text-right">输入</th>
                    <th scope="col" className="py-1.5 text-right">输出</th>
                    <th scope="col" className="py-1.5 text-right">合计</th>
                    <th scope="col" className="py-1.5 text-right">费用</th>
                    <th scope="col" className="py-1.5 text-right">最近调用</th>
                  </tr>
                </thead>
                <tbody>
                  {taskItems.length === 0 ? (
                    <tr>
                      <td colSpan={7} className="py-8 text-center text-sm text-slate-500">该时间段内没有模型调用记录</td>
                    </tr>
                  ) : taskItems.map((task) => (
                    <tr key={task.task_id} className="border-t border-slate-100">
                      <td className="py-2">
                        <button
                          type="button"
                          onClick={(event) => openTask(task.task_id, event.currentTarget)}
                          className="text-left font-medium text-blue-700 underline"
                        >
                          {task.task_exists ? task.title : '已删除的任务'}
                        </button>
                      </td>
                      <td className="py-2 text-right tabular-nums">
                        {formatFullTokens(task.calls)}
                        {task.failed_calls ? <span className="ml-1 text-red-700">({formatFullTokens(task.failed_calls)})</span> : null}
                      </td>
                      <td className="py-2 text-right tabular-nums">{formatTokens(task.input_tokens)}</td>
                      <td className="py-2 text-right tabular-nums">{formatTokens(task.output_tokens)}</td>
                      <td className="py-2 text-right font-medium tabular-nums">{formatTokens(task.total_tokens)}</td>
                      <td className="py-2 text-right tabular-nums">{formatCostOrPlaceholder(task.cost_micros)}</td>
                      <td className="py-2 text-right text-xs text-slate-600">
                        {new Date(task.last_call_at).toLocaleString('zh-CN')}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>

            <div className="mt-3 flex flex-wrap items-center justify-between gap-3 text-sm text-slate-600">
              <span>第 {page} / {totalPages} 页 · 共 {formatFullTokens(tasks?.total ?? 0)} 个任务</span>
              <span className="flex gap-2">
                <button
                  type="button"
                  disabled={page <= 1}
                  onClick={() => setPage((current) => Math.max(1, current - 1))}
                  className="rounded-lg border border-slate-300 px-3 py-1.5 font-medium text-slate-700 disabled:cursor-not-allowed disabled:opacity-50"
                >
                  上一页
                </button>
                <button
                  type="button"
                  disabled={page >= totalPages}
                  onClick={() => setPage((current) => current + 1)}
                  className="rounded-lg border border-slate-300 px-3 py-1.5 font-medium text-slate-700 disabled:cursor-not-allowed disabled:opacity-50"
                >
                  下一页
                </button>
              </span>
            </div>
          </section>

          {totals.unknown_usage_calls || totals.unpriced_calls ? (
            <div role="note" className="rounded-lg bg-amber-50 p-3 text-sm text-amber-800">
              {totals.unknown_usage_calls ? (
                <p>{formatFullTokens(totals.unknown_usage_calls)} 次调用上游未返回用量，未计入合计。</p>
              ) : null}
              {totals.unpriced_calls ? (
                <p>{formatFullTokens(totals.unpriced_calls)} 次调用的模型未定价，未计入费用。</p>
              ) : null}
            </div>
          ) : null}
        </>
      ) : null}

      {openTaskId ? <TaskUsageDrawer key={openTaskId} taskId={openTaskId} onClose={closeDrawer} /> : null}
      {priceModel ? (
        <PriceDialog model={priceModel} onClose={closePriceDialog} onSaved={onPriceSaved} />
      ) : null}
    </section>
  )
}
