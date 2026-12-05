// 模块职责：前端业务功能模块（frontend/src/features/settings/TaskUsageDrawer.tsx）。
/**
 * 模块职责：单个导入任务的用量明细抽屉，展示任务汇总、按用途小计与逐次调用记录。
 */

'use client'

import Link from 'next/link'
import { useEffect, useId, useRef, useState } from 'react'

import { getModelUsageTask, type ModelUsageTaskDetailDto } from '@/lib/api'
import { toErrorView } from '@/lib/view-models/errors'
import {
  formatCost,
  formatCostOrPlaceholder,
  formatFullTokens,
  formatTokens,
  isMetadataUsage,
  toUsagePurposeLabel,
  toUsageStatusView,
} from '@/lib/view-models/usage'


/** 渲染任务用量抽屉；打开期间按 Esc 关闭，关闭后焦点交回触发元素。 */
export function TaskUsageDrawer({ taskId, taskTitle, onClose }: { taskId: string; taskTitle?: string; onClose: () => void }) {
  const titleId = useId()
  const [detail, setDetail] = useState<ModelUsageTaskDetailDto | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const closeRef = useRef<HTMLButtonElement>(null)

  useEffect(() => {
    let cancelled = false
    void getModelUsageTask(taskId)
      .then((result) => {
        if (cancelled) return
        setDetail(result)
        setError(null)
      })
      .catch((loadError) => {
        if (cancelled) return
        setDetail(null)
        setError(toErrorView(loadError).message)
      })
      .finally(() => {
        if (!cancelled) setLoading(false)
      })
    return () => { cancelled = true }
  }, [taskId])

  useEffect(() => {
    closeRef.current?.focus()
  }, [])

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') onClose()
    }
    document.addEventListener('keydown', onKeyDown)
    return () => document.removeEventListener('keydown', onKeyDown)
  }, [onClose])

  const task = detail?.task ?? null
  const metadataTask = detail ? isMetadataUsage(detail.by_purpose) : false
  // 导入列表可直接打开尚无调用的任务；用量接口此时无法区分未调用与已删除。
  const emptyImportUsage = taskTitle !== undefined && task?.calls === 0

  return (
    <div
      className="fixed inset-0 z-40 flex justify-end bg-slate-950/30"
      role="presentation"
      onMouseDown={(event) => { if (event.target === event.currentTarget) onClose() }}
    >
      <aside
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        className="h-full w-full max-w-3xl overflow-y-auto bg-white p-5 shadow-xl"
      >
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <h2 id={titleId} className="text-lg font-semibold text-slate-950">
              {taskTitle ?? task?.title ?? '任务用量明细'}
            </h2>
            <p className="mt-1 break-all text-xs text-slate-500">{metadataTask ? '分析运行 ID：' : '任务 ID：'}{taskId}</p>
          </div>
          <button
            ref={closeRef}
            type="button"
            onClick={onClose}
            className="rounded-lg border border-slate-300 px-3 py-1.5 text-sm font-medium text-slate-700 hover:bg-slate-50 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-slate-950"
          >
            关闭
          </button>
        </div>

        {loading ? <p className="mt-6 text-sm text-slate-600" role="status">正在加载任务用量…</p> : null}
        {error ? <p role="alert" className="mt-6 rounded-lg bg-red-50 p-3 text-sm text-red-700">{error}</p> : null}

        {detail && task ? (
          <>
            <dl className="mt-5 grid gap-3 sm:grid-cols-4">
              <div className="rounded-xl border border-slate-200 p-3">
                <dt className="text-xs text-slate-500">合计 Token</dt>
                <dd className="mt-1 text-lg font-semibold tabular-nums text-slate-950">{formatTokens(task.total_tokens)}</dd>
              </div>
              <div className="rounded-xl border border-slate-200 p-3">
                <dt className="text-xs text-slate-500">输入 / 输出</dt>
                <dd className="mt-1 text-lg font-semibold tabular-nums text-slate-950">
                  {formatTokens(task.input_tokens)} / {formatTokens(task.output_tokens)}
                </dd>
              </div>
              <div className="rounded-xl border border-slate-200 p-3">
                <dt className="text-xs text-slate-500">费用</dt>
                <dd className="mt-1 text-lg font-semibold tabular-nums text-slate-950">
                  {formatCostOrPlaceholder(task.cost_micros)}
                </dd>
              </div>
              <div className="rounded-xl border border-slate-200 p-3">
                <dt className="text-xs text-slate-500">调用（失败）</dt>
                <dd className="mt-1 text-lg font-semibold tabular-nums text-slate-950">
                  {formatFullTokens(task.calls)}
                  {task.failed_calls ? <span className="ml-1 text-red-700">({formatFullTokens(task.failed_calls)})</span> : null}
                </dd>
              </div>
            </dl>

            {emptyImportUsage ? (
              <p role="status" className="mt-3 text-sm text-slate-500">该任务暂无模型调用记录。</p>
            ) : task.task_exists && metadataTask ? (
              <p className="mt-3 text-sm text-slate-600">题目元数据分析用量，按上方题号与分析运行 ID 追溯。</p>
            ) : task.task_exists ? (
              <p className="mt-3">
                <Link
                  href={`/imports?job=${encodeURIComponent(task.task_id)}`}
                  className="text-sm font-medium text-blue-700 underline"
                >
                  在导入中心打开 →
                </Link>
              </p>
            ) : (
              <p className="mt-3 text-sm text-slate-500">该任务已被删除，用量记录仍然保留。</p>
            )}

            <section aria-label="按用途小计" className="mt-6 rounded-xl border border-slate-200 p-4">
              <h3 className="text-base font-semibold text-slate-950">按用途小计</h3>
              <div className="mt-3 overflow-x-auto">
                <table className="w-full min-w-[440px] border-collapse text-left text-sm">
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
                  {detail.by_purpose.map((row) => (
                    <tr key={row.purpose} className="border-t border-slate-100">
                      <td className="py-2">{row.label ?? toUsagePurposeLabel(row.purpose)}</td>
                      <td className="py-2 text-right tabular-nums">{formatFullTokens(row.calls)}</td>
                      <td className="py-2 text-right tabular-nums">{formatFullTokens(row.input_tokens)}</td>
                      <td className="py-2 text-right tabular-nums">{formatFullTokens(row.output_tokens)}</td>
                      <td className="py-2 text-right tabular-nums">{formatCostOrPlaceholder(row.cost_micros)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
              </div>
            </section>

            <section aria-label="调用明细" className="mt-6 rounded-xl border border-slate-200 p-4">
              <h3 className="text-base font-semibold text-slate-950">
                调用明细（{formatFullTokens(detail.calls.length)} 次）
              </h3>
              {detail.truncated ? (
                <p className="mt-2 text-sm text-amber-700">调用次数过多，仅显示最早的 1000 条。</p>
              ) : null}
              <div className="mt-3 overflow-x-auto">
                <table className="w-full min-w-[720px] border-collapse text-left text-sm">
                  <thead className="text-xs text-slate-500">
                    <tr>
                      <th scope="col" className="py-1.5">时间</th>
                      <th scope="col" className="py-1.5">用途</th>
                      <th scope="col" className="py-1.5">状态</th>
                      <th scope="col" className="py-1.5 text-right">尝试</th>
                      <th scope="col" className="py-1.5 text-right">耗时</th>
                      <th scope="col" className="py-1.5 text-right">输入</th>
                      <th scope="col" className="py-1.5 text-right">输出</th>
                      <th scope="col" className="py-1.5 text-right">费用</th>
                    </tr>
                  </thead>
                  <tbody>
                    {detail.calls.map((call) => {
                      const status = toUsageStatusView(call.status)
                      // 只有「成功但未定价」才是未定价；失败或未返回用量的调用没有费用可言。
                      const cost =
                        call.cost_micros !== null
                          ? formatCost(call.cost_micros)
                          : call.status === 'succeeded' && call.input_tokens !== null
                            ? '未定价'
                            : '—'
                      return (
                        <tr key={call.attempt_id} className="border-t border-slate-100">
                          <td className="py-2 text-xs text-slate-600">
                            {new Date(call.created_at).toLocaleString('zh-CN')}
                          </td>
                          <td className="py-2">{call.label ?? toUsagePurposeLabel(call.purpose)}</td>
                          <td className="py-2">
                            <span className={status.tone === 'success' ? 'text-slate-700' : 'text-red-700'}>
                              {status.label}
                            </span>
                            {call.status === 'succeeded' && call.input_tokens === null ? (
                              <span className="ml-1 text-xs text-slate-500">（未返回用量）</span>
                            ) : null}
                          </td>
                          <td className="py-2 text-right tabular-nums">{call.attempt}</td>
                          <td className="py-2 text-right tabular-nums">{(call.duration_ms / 1000).toFixed(1)}s</td>
                          <td className="py-2 text-right tabular-nums">{formatFullTokens(call.input_tokens)}</td>
                          <td className="py-2 text-right tabular-nums">{formatFullTokens(call.output_tokens)}</td>
                          <td className="py-2 text-right tabular-nums">{cost}</td>
                        </tr>
                      )
                    })}
                  </tbody>
                </table>
              </div>
            </section>
          </>
        ) : null}
      </aside>
    </div>
  )
}
