import type { ImportJobDto } from '@/lib/api'


export function ImportSummary({ jobs, total }: { jobs: ImportJobDto[]; total: number }) {
  const metrics = [
    { label: '任务总数', value: total },
    { label: '当前页处理中', value: jobs.filter((job) => ['queued', 'running'].includes(job.status)).length },
    { label: '当前页失败', value: jobs.filter((job) => job.status === 'failed').length },
    { label: '当前页完成', value: jobs.filter((job) => job.status === 'succeeded').length },
    { label: '当前页已路由题', value: sumRoutedCandidates(jobs) },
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

function sumRoutedCandidates(jobs: ImportJobDto[]) {
  return jobs.reduce((total, job) => {
    const routing = job.stage_states.routing
    const value = routing?.candidate_count
    return total + (typeof value === 'number' ? value : 0)
  }, 0)
}
