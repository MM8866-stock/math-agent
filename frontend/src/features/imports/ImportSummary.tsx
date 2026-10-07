// 模块职责：前端业务功能模块（frontend/src/features/imports/ImportSummary.tsx）。
/**
 * 模块职责：导入中心顶部的汇总指标卡，只统计当前页数据。
 */

import type { ImportJobDto } from '@/lib/api'


/** 渲染当前页导入任务的汇总指标（处理中、失败与路由结果计数）。 */
export function ImportSummary({ jobs }: { jobs: ImportJobDto[] }) {
  const metrics = [
    {
      label: '当前页处理中',
      value: jobs.filter((job) => ['queued', 'running'].includes(job.status)).length,
      tone: 'text-blue-600 bg-blue-50/70 border-blue-200/60',
      dot: 'bg-blue-500',
    },
    {
      label: '当前页失败',
      value: jobs.filter((job) => job.status === 'failed').length,
      tone: 'text-rose-600 bg-rose-50/70 border-rose-200/60',
      dot: 'bg-rose-500',
    },
    {
      label: '当前页已路由题',
      value: sumRoutingCount(jobs, 'candidate_count'),
      tone: 'text-indigo-600 bg-indigo-50/70 border-indigo-200/60',
      dot: 'bg-indigo-500',
    },
    {
      label: '当前页待审核',
      value: sumRoutingCount(jobs, 'review_required_count'),
      tone: 'text-amber-600 bg-amber-50/70 border-amber-200/60',
      dot: 'bg-amber-500',
    },
    {
      label: '当前页新增题',
      value: sumRoutingCount(jobs, 'created_count'),
      tone: 'text-emerald-600 bg-emerald-50/70 border-emerald-200/60',
      dot: 'bg-emerald-500',
    },
    {
      label: '当前页重复复用',
      value: sumRoutingCount(jobs, 'duplicate_count'),
      tone: 'text-slate-600 bg-slate-50/70 border-slate-200/60',
      dot: 'bg-slate-400',
    },
  ]

  return (
    <section aria-label="导入汇总" className="grid gap-3 sm:grid-cols-2 xl:grid-cols-6">
      {metrics.map((metric) => (
        <div
          key={metric.label}
          className="card-elevated relative overflow-hidden rounded-xl border border-slate-200/80 bg-white p-4 transition-all duration-200 hover:-translate-y-0.5"
        >
          <div className="flex items-center gap-1.5">
            <span className={`size-1.5 rounded-full ${metric.dot}`} />
            <p className="text-xs font-medium text-slate-500">{metric.label}</p>
          </div>
          <p className="mt-2 text-2xl font-bold tracking-tight text-slate-900">{metric.value}</p>
        </div>
      ))}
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
