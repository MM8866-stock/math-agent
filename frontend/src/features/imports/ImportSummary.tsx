// 模块职责：前端业务功能模块（frontend/src/features/imports/ImportSummary.tsx）。
/**
 * 模块职责：导入中心顶部的汇总指标卡，只统计当前页数据。
 */

import Link from 'next/link'
import type { ImportJobDto } from '@/lib/api'


interface ImportSummaryProps {
  jobs: ImportJobDto[]
  activeStatus?: string
  allowStatusFilter?: boolean
  onSelectStatus?: (status: string | undefined) => void
}

/** 渲染当前页导入任务的汇总指标（处理中、失败与路由结果计数），支持点击快筛与待审直达。 */
export function ImportSummary({
  jobs,
  activeStatus,
  allowStatusFilter = false,
  onSelectStatus,
}: ImportSummaryProps) {
  const metrics = [
    {
      label: '当前页处理中',
      hint: '排队或正在解析',
      value: jobs.filter((job) => ['queued', 'running'].includes(job.status)).length,
      dot: 'bg-blue-500',
      filterStatus: 'running',
    },
    {
      label: '当前页失败',
      hint: '可展开重试或人工接管',
      value: jobs.filter((job) => job.status === 'failed').length,
      dot: 'bg-rose-500',
      filterStatus: 'failed',
    },
    {
      label: '当前页已路由题',
      hint: '已拆出的候选题总数',
      value: sumRoutingCount(jobs, 'candidate_count'),
      dot: 'bg-indigo-500',
    },
    {
      label: '当前页待审核',
      hint: '需人工确认后入库',
      value: sumRoutingCount(jobs, 'review_required_count'),
      dot: 'bg-amber-500',
      href: '/reviews',
    },
    {
      label: '当前页新增题',
      hint: '本批新入库题目',
      value: sumRoutingCount(jobs, 'created_count'),
      dot: 'bg-emerald-500',
    },
    {
      label: '当前页重复复用',
      hint: '已命中题库旧题',
      value: sumRoutingCount(jobs, 'duplicate_count'),
      dot: 'bg-slate-400',
    },
  ]

  return (
    <section aria-label="导入汇总" className="grid gap-3 sm:grid-cols-2 xl:grid-cols-6">
      {metrics.map((metric) => {
        const canFilter = Boolean(allowStatusFilter && onSelectStatus && metric.filterStatus)
        const isActive = canFilter && activeStatus === metric.filterStatus
        const cardClass = `card-elevated relative overflow-hidden rounded-xl border bg-white p-4 text-left transition-all duration-200 ${
          isActive
            ? 'border-indigo-500 ring-2 ring-indigo-500/20'
            : 'border-slate-200/80 hover:-translate-y-0.5'
        }`

        const body = (
          <>
            <div className="flex items-center gap-1.5">
              <span className={`size-1.5 rounded-full ${metric.dot}`} />
              <p className="text-xs font-medium text-slate-500">{metric.label}</p>
            </div>
            <p className="mt-2 text-2xl font-bold tracking-tight text-slate-900">{metric.value}</p>
            <p className="mt-1 text-[11px] text-slate-400">
              {isActive ? '已按此状态筛选（再点取消）' : metric.hint}
            </p>
          </>
        )

        if (canFilter && metric.filterStatus) {
          return (
            <button
              key={metric.label}
              type="button"
              aria-pressed={isActive}
              onClick={() => onSelectStatus?.(isActive ? undefined : metric.filterStatus)}
              className={`${cardClass} cursor-pointer focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-indigo-600`}
            >
              {body}
            </button>
          )
        }

        if (metric.href && metric.value > 0) {
          return (
            <Link
              key={metric.label}
              href={metric.href}
              className={`${cardClass} block focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-indigo-600`}
            >
              {body}
            </Link>
          )
        }

        return (
          <div key={metric.label} className={cardClass}>
            {body}
          </div>
        )
      })}
    </section>
  )
}

// 路由阶段的计数写在后端 stage_states.routing 里，缺字段按 0 处理。
function sumRoutingCount(jobs: ImportJobDto[], key: string) {
  return jobs.reduce((total, job) => {
    const routing = job.stage_states.routing
    const value = routing?.[key]
    return total + (typeof value === 'number' ? value : 0)
  }, 0)
}
