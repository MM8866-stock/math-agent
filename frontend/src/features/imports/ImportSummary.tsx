import type { ImportJobDto } from '@/lib/api'


export function ImportSummary({ jobs }: { jobs: ImportJobDto[] }) {
  const metrics = [
    { label: '处理中', value: jobs.filter((job) => ['queued', 'running'].includes(job.status)).length },
    { label: '失败', value: jobs.filter((job) => job.status === 'failed').length },
    { label: '待审核', value: sumStageCount(jobs, 'review_required_count') },
    { label: '新增题', value: sumStageCount(jobs, 'created_count') },
    { label: '重复复用', value: sumStageCount(jobs, 'duplicate_count') },
  ]

  return (
    <section aria-label="导入汇总" className="grid gap-3 sm:grid-cols-2 xl:grid-cols-5">
      {metrics.map((metric) => (
        <div key={metric.label} className="rounded-xl border border-slate-200 bg-white p-4">
          <p className="text-sm text-slate-500">{metric.label}</p>
          <p className="mt-1 text-2xl font-semibold text-slate-950">{metric.value}</p>
        </div>
      ))}
    </section>
  )
}

function sumStageCount(jobs: ImportJobDto[], key: string) {
  return jobs.reduce((total, job) => {
    const routing = job.stage_states.routing
    const value = routing?.[key]
    return total + (typeof value === 'number' ? value : 0)
  }, 0)
}
