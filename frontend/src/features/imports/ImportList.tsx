import type { ImportJobDto } from '@/lib/api'
import { toImportView } from '@/lib/view-models/imports'


interface ImportListProps {
  jobs: ImportJobDto[]
  selectedId: string | null
  disabled?: boolean
  onSelect: (jobId: string) => void
}

export function ImportList({ jobs, selectedId, disabled = false, onSelect }: ImportListProps) {
  return (
    <section aria-label="导入任务列表" className="overflow-hidden rounded-xl border border-slate-200 bg-white">
      {jobs.map((job) => {
        const view = toImportView(job)
        return (
          <button
            key={view.id}
            type="button"
            disabled={disabled}
            aria-pressed={view.id === selectedId}
            onClick={() => onSelect(view.id)}
            className={`grid w-full gap-2 border-b border-slate-100 p-4 text-left last:border-b-0 hover:bg-slate-50 disabled:opacity-60 ${
              view.id === selectedId ? 'bg-slate-50 ring-1 ring-inset ring-slate-300' : ''
            }`}
          >
            <span className="font-medium text-slate-950">{view.title}</span>
            <span className="flex flex-wrap gap-x-3 gap-y-1 text-xs text-slate-500">
              <span>{view.sourceLabel}</span>
              <span>{view.status.label}</span>
              <span>{view.stageLabel}</span>
              <span>{view.progressLabel}</span>
            </span>
          </button>
        )
      })}
    </section>
  )
}
