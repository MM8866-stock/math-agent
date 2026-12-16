import Link from 'next/link'
import type { ReactNode } from 'react'
import { QuestionContent } from '@/components/QuestionContent'
import type { TextbookRole, TextbookView } from '@/lib/api'

export const TEXTBOOK_ROLES: Record<TextbookRole, string> = {
  primary: '主考', supporting: '辅助', prerequisite: '前置',
}

export function TextbookSummary({ view, actions, changed, children }: {
  view: TextbookView
  actions?: ReactNode
  changed?: boolean
  children?: ReactNode
}) {
  const title = view.state === 'linked' ? (view.source === 'ai' ? 'AI 关联' : '人工关联')
    : view.state === 'skipped' ? '暂不关联' : '未关联'
  return (
    <section aria-label="沪教版教材章节" className="min-w-0 rounded-2xl border border-slate-200 bg-white p-4 sm:px-6 sm:py-5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <h2 className="font-semibold text-slate-950">沪教版教材章节</h2>
          <span className="rounded-md bg-slate-100 px-2 py-0.5 text-xs text-slate-600">{title}</span>
          {view.state === 'skipped' && view.reason && <QuestionContent text={view.reason} className="text-sm text-slate-600" />}
        </div>
        {actions}
      </div>
      {changed && <p role="status" className="mt-2 text-sm font-medium text-amber-900">以下是最新关联，原草稿仍保留在下方。</p>}
      {view.links.length > 0 && (
        <ul className="mt-2 divide-y divide-slate-100 text-sm">
          {[...view.links].sort((a, b) => Number(b.role === 'primary') - Number(a.role === 'primary')).map((link) => (
            <li key={`${link.scope_key}:${link.node_id}`} className="grid min-w-0 grid-cols-[auto_minmax(0,1fr)] items-baseline gap-x-3 gap-y-1 py-2 last:pb-0 sm:grid-cols-[auto_minmax(0,1fr)_auto]">
              <span className={`shrink-0 rounded px-2 py-0.5 text-xs font-medium ${link.role === 'primary' ? 'bg-teal-50 text-teal-800' : 'bg-slate-100 text-slate-600'}`}>
                {link.scope_key !== 'whole' && `第 ${link.scope_key} 问 · `}{TEXTBOOK_ROLES[link.role]}
              </span>
              <Link className="min-w-0 leading-6 text-slate-800 hover:text-teal-800 hover:underline [overflow-wrap:anywhere]" href={`/questions?${new URLSearchParams({
                textbook_node: link.node_id, ...(link.role === 'primary' ? {}
                  : { textbook_scope: link.role === 'supporting' ? 'supporting' : 'all' }),
              })}`}>
                {link.display_path.map((part, i) => <span key={i} className={i === link.display_path.length - 1 ? 'font-medium text-teal-800' : 'text-slate-500'}>
                  {i > 0 && <span className="px-1.5 text-slate-400">›</span>}{part}
                </span>)}
              </Link>
              {link.printed_page !== null && <span className="col-start-2 whitespace-nowrap text-xs text-slate-500 sm:col-start-3">· 第 {link.printed_page} 页</span>}
              {(changed || view.source === 'manual') && <QuestionContent className="col-span-full text-sm text-slate-600" text={link.evidence} />}
            </li>
          ))}
        </ul>
      )}
      {children}
    </section>
  )
}
