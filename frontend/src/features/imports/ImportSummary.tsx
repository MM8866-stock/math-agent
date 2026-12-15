// 模块职责：前端业务功能模块（frontend/src/features/imports/ImportSummary.tsx）。
/**
 * 模块职责：导入中心顶部的汇总指标卡，优先展示后端全局统计，缺省时兼容旧当前页口径。
 */

import Link from 'next/link'
import type { ImportJobDto, ImportSource, ImportSummaryDto } from '@/lib/api'
import { isBatchRetryQueued } from '@/lib/view-models/imports'


interface ImportSummaryProps {
  jobs: ImportJobDto[]
  summary?: ImportSummaryDto | null
  source?: ImportSource
  activeStatus?: string
  allowStatusFilter?: boolean
  onSelectStatus?: (status: string | undefined) => void
}

interface MetricCard {
  label: string
  hint: string
  value: number
  dot: string
  filterStatus?: string
  href?: string
}

/** 渲染导入任务汇总指标：有后端全局汇总时只展示核心 3~4 项，简洁直观且支持一键筛选。 */
export function ImportSummary({
  jobs,
  summary = null,
  source,
  activeStatus,
  allowStatusFilter = false,
  onSelectStatus,
}: ImportSummaryProps) {
  const metrics: MetricCard[] = summary
    ? [
        {
          label: '处理中',
          hint: '排队或解析中',
          value: summary.active_count,
          dot: 'bg-blue-500',
          filterStatus: 'active',
        },
        ...(source !== 'zjw'
          ? [{
              label: '待裁剪',
              hint: '等待人工核对题框',
              value: summary.awaiting_crop_count,
              dot: 'bg-indigo-500',
              filterStatus: 'awaiting_region_review',
            }]
          : []),
        {
          label: '待审核',
          hint: '识别完成待人工定稿',
          value: summary.review_pending_count,
          dot: 'bg-amber-500',
          filterStatus: 'succeeded',
        },
        {
          label: '失败',
          hint: '可展开重试或接管',
          value: summary.failed_count,
          dot: 'bg-rose-500',
          filterStatus: 'failed',
        },
      ]
    : [
        {
          label: '当前页处理中',
          hint: '排队或正在解析',
          value: jobs.filter((job) => ['queued', 'running'].includes(job.status) || isBatchRetryQueued(job)).length,
          dot: 'bg-blue-500',
          filterStatus: 'running',
        },
        {
          label: '当前页失败',
          hint: '可展开重试或人工接管',
          value: jobs.filter((job) => job.status === 'failed' && !isBatchRetryQueued(job)).length,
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

  const gridClass = summary
    ? (metrics.length === 3 ? 'grid gap-3 sm:grid-cols-3' : 'grid gap-3 sm:grid-cols-2 lg:grid-cols-4')
    : 'grid gap-3 sm:grid-cols-2 xl:grid-cols-6'

  return (
    <section aria-label="导入汇总" className={gridClass}>
      {metrics.map((metric) => {
        const canFilter = Boolean(allowStatusFilter && onSelectStatus && metric.filterStatus)
        const isActive = canFilter && activeStatus === metric.filterStatus
        const cardClass = `card-elevated relative overflow-hidden rounded-xl border bg-white px-4 py-3.5 text-left transition-all duration-150 ${
          isActive
            ? 'border-indigo-500 ring-2 ring-indigo-500/20'
            : 'border-slate-200/80 hover:border-slate-300'
        }`

        const body = (
          <>
            <div className="flex items-center justify-between gap-2">
              <span className="inline-flex items-center gap-1.5 text-xs font-medium text-slate-600">
                <span className={`size-1.5 rounded-full ${metric.dot}`} />
                {metric.label}
              </span>
              <span className="text-xl font-bold tracking-tight tabular-nums text-slate-900">{metric.value}</span>
            </div>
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
