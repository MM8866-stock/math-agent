import { ChevronDown, Copy, Ellipsis, Trash2 } from 'lucide-react'
import { useEffect, useRef, useState, type ReactNode } from 'react'
import { toast } from 'sonner'
import { optionEntries } from '@/components/QuestionContent'
import type { QuestionDto } from '@/lib/api'

const button = 'inline-flex items-center justify-center gap-1.5 rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm font-medium text-slate-700 transition hover:bg-slate-50'

function ActionMenu({ label, icon, children }: {
  label: string; icon: ReactNode; children: ReactNode
}) {
  const [open, setOpen] = useState(false)
  const root = useRef<HTMLDivElement>(null)
  const trigger = useRef<HTMLButtonElement>(null)

  useEffect(() => {
    if (!open) return
    const dismiss = (event: PointerEvent) => {
      if (!root.current?.contains(event.target as Node)) setOpen(false)
    }
    document.addEventListener('pointerdown', dismiss)
    return () => document.removeEventListener('pointerdown', dismiss)
  }, [open])

  const close = () => {
    setOpen(false)
    trigger.current?.focus()
  }
  return (
    <div ref={root} className="relative flex" onBlur={(event) => {
      if (!event.currentTarget.contains(event.relatedTarget)) setOpen(false)
    }} onKeyDown={(event) => {
      if (open && event.key === 'Escape') close()
    }}>
      <button ref={trigger} type="button" aria-label={label} aria-expanded={open} title={label}
        className="flex items-center rounded-lg border border-slate-300 bg-white px-2 text-slate-700 hover:bg-slate-50 aria-expanded:bg-slate-100"
        onClick={() => setOpen(!open)}>{icon}</button>
      {open && (
        <div className={`absolute top-full z-20 mt-1.5 w-max rounded-xl border border-slate-200 bg-white p-1.5 text-sm shadow-lg [&_button]:flex [&_button]:w-full [&_button]:items-center [&_button]:gap-2 [&_button]:rounded-md [&_button]:px-3 [&_button]:py-2 right-0`}
          onClick={close}>
          {children}
        </div>
      )}
    </div>
  )
}

export function MoreQuestionActions({ onDelete }: { onDelete: () => void }) {
  return (
    <ActionMenu label="更多操作" icon={<Ellipsis size={18} />}>
      <button type="button" className="text-red-700 hover:bg-red-50" onClick={onDelete}>
        <Trash2 size={16} />删除题目
      </button>
    </ActionMenu>
  )
}

async function copy(text: string, label: string) {
  try {
    await navigator.clipboard.writeText(text)
    toast.success(`已复制${label}`)
  } catch {
    toast.error('复制失败，请手动选中文本复制')
  }
}

export function CopyQuestion({ question }: { question: QuestionDto }) {
  const options = optionEntries(question.options_json)
    .map(([label, text]) => `${label}. ${text.trim()}`.trim())
    .join('\n')
  const solution = [
    ['答案', question.answer_text], ['分析', question.analysis_text],
    ['解析', question.solution_text], ['点睛', question.key_point_text],
  ].flatMap(([label, text]) => text?.trim() ? [`【${label}】\n${text.trim()}`] : [])
  const prompt = [question.stem_text.trim(), options].filter(Boolean).join('\n\n')
  const hasMore = options || solution.length > 0
  return (
    <div className={`flex max-sm:flex-1 max-sm:[&>div>div]:right-auto max-sm:[&>div>div]:-left-24 ${hasMore ? '[&>button]:rounded-r-none [&>div>button]:rounded-l-none [&>div>button]:border-l-0' : ''}`}>
      <button type="button" aria-label="复制题干内容" title="复制题干（Markdown / LaTeX）" className={`${button} flex-1 whitespace-nowrap`}
        onClick={() => void copy(question.stem_text, '题干')}><Copy size={16} />复制题干</button>
      {hasMore && (
        <ActionMenu label="更多复制方式" icon={<ChevronDown size={15} />}>
          {options && <button type="button" className="hover:bg-slate-50" onClick={() => void copy(prompt, '题干和选项')}>复制题干和选项</button>}
          {solution.length > 0 && <button type="button" className="hover:bg-slate-50"
            onClick={() => void copy([prompt, ...solution].join('\n\n'), '题目与解答文本')}>复制题目与解答文本</button>}
          <p className="px-3 py-1 text-xs text-slate-500">Markdown / LaTeX，不含图片</p>
        </ActionMenu>
      )}
    </div>
  )
}
