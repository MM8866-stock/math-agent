// 模块职责：前端业务功能模块（frontend/src/features/imports/ImportSummary.tsx）。

import type { ImportJobDto } from '@/lib/api'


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

function sumRoutingCount(jobs: ImportJobDto[], key: string) {
  return jobs.reduce((total, job) => {
    const routing = job.stage_states.routing
    const value = routing?.[key]
    return total + (typeof value === 'number' ? value : 0)
  }, 0)
}
