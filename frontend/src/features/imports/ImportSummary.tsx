// 模块职责：前端业务功能模块（frontend/src/features/imports/ImportSummary.tsx）。
/**
 * 模块职责：导入中心顶部的汇总指标卡，只统计当前页数据。
 */

import type { ImportJobDto } from '@/lib/api'


/** 渲染当前页导入任务的汇总指标（处理中、失败与路由结果计数）。 */
export function ImportSummary({ jobs }: { jobs: ImportJobDto[] }) {
  const metrics = [
    { label: '当前页处理中', value: jobs.filter((job) => ['queued', 'running'].includes(job.status)).length },
    { label: '当前页失败', value: jobs.filter((job) => job.status === 'failed').length },
    { label: '当前页已路由题', value: sumRoutingCount(jobs, 'candidate_count') },
    { label: '当前页待审核', value: sumRoutingCount(jobs, 'review_required_count') },
    { label: '当前页新增题', value: sumRoutingCount(jobs, 'created_count') },
    { label: '当前页重复复用', value: sumRoutingCount(jobs, 'duplicate_count') },
  ]

  return (
    <section aria-label="导入汇总" className="grid gap-3 sm:grid-cols-2 xl:grid-cols-6">
      {metrics.map((metric) => (
        <div key={metric.label} className="rounded-xl border border-slate-200 bg-white p-4">
          <p className="text-sm text-slate-500">{metric.label}</p>
          <p className="mt-1 text-2xl font-semibold text-slate-950">{metric.value}</p>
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
