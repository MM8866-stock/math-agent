import { ChevronRight } from 'lucide-react'
import { useId, useState, type ReactNode } from 'react'

interface AnalysisPanelProps {
  label: string
  title: string
  description: string
  status: string
  attention: boolean
  expanded?: boolean
  onExpandedChange?: (open: boolean) => void
  children: ReactNode
}

/** 收起时保留手动选择、复核草稿和进行中的状态轮询。 */
export function AnalysisPanel({ label, title, description, status, attention, expanded, onExpandedChange, children }: AnalysisPanelProps) {
  const [localOpen, setLocalOpen] = useState(false)
  const open = expanded ?? localOpen
  const setOpen = onExpandedChange ?? setLocalOpen
  const id = useId()
  return (
    <section aria-label={label} className="min-w-0">
      <h3>
        <button type="button" aria-expanded={open} aria-controls={id} onClick={() => setOpen(!open)}
          className="grid w-full cursor-pointer grid-cols-[1fr_auto_auto] items-center gap-x-3 gap-y-1 rounded-xl px-4 py-4 text-left hover:bg-slate-50 sm:px-6 lg:grid-cols-[8rem_1fr_auto_auto]">
          <span className="text-[15px] font-semibold text-slate-900">{title}</span>
          <span className="col-span-full row-start-2 text-sm font-normal text-slate-500 lg:col-span-1 lg:row-start-auto">{description}</span>
          <span aria-live="polite" className={`rounded-md px-2.5 py-1 text-xs font-medium ${attention ? 'bg-amber-50 text-amber-800' : 'bg-slate-100 text-slate-600'}`}>{status}</span>
          <ChevronRight size={17} className={`text-slate-500 motion-safe:transition-transform ${open ? 'rotate-90' : ''}`} />
        </button>
      </h3>
      <div id={id} hidden={!open} className="space-y-4 px-4 pb-5 [overflow-wrap:anywhere] sm:px-6">
        {children}
      </div>
    </section>
  )
}
