// 模块职责：按服务端冻结计数展示对应学科题型的需求、可用量和缺口，不从草稿重新计算。

import type { ReactElement } from 'react'

import { questionKindLabel, questionKindsForSubject } from './subject'
import { QUESTION_KINDS, type ComposerSubject, type CountRow, type QuestionKind } from './types'

export function CountTable({
  counts,
  subject = 'math',
}: {
  counts: Record<QuestionKind, CountRow>
  subject?: ComposerSubject
}): ReactElement {
  const kinds = questionKindsForSubject(subject)
  return (
    <div className="max-w-full overflow-x-auto rounded-xl border border-slate-200" tabIndex={0} aria-label="组卷题量统计，窄屏可横向滚动">
      <table className="w-full min-w-[520px] border-collapse text-sm">
        <caption className="sr-only">本次组卷的需求、可用、实际题量与缺口</caption>
        <thead className="bg-slate-50 text-left text-slate-600">
          <tr>
            {['题型', '需求', '可用', '实际', '缺口'].map((label) => (
              <th key={label} scope="col" className="px-4 py-3 font-semibold">{label}</th>
            ))}
          </tr>
        </thead>
        <tbody className="divide-y divide-slate-100 bg-white">
          {kinds.map((kind) => (
            <tr key={kind}>
              <th scope="row" className="whitespace-nowrap px-4 py-3 text-left font-medium text-slate-800">{questionKindLabel(kind, subject)}</th>
              <td className="px-4 py-3 tabular-nums text-slate-600">{counts[kind].requested}</td>
              <td className="px-4 py-3 tabular-nums text-slate-600">{counts[kind].available}</td>
              <td className="px-4 py-3 font-semibold tabular-nums text-indigo-700">{counts[kind].actual}</td>
              <td className={`px-4 py-3 tabular-nums ${counts[kind].shortfall > 0 ? 'font-semibold text-amber-800' : 'text-slate-500'}`}>{counts[kind].shortfall}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

export function totalActual(counts: Record<QuestionKind, CountRow>): number {
  return QUESTION_KINDS.reduce((total, kind) => total + counts[kind].actual, 0)
}

export function totalShortfall(counts: Record<QuestionKind, CountRow>): number {
  return QUESTION_KINDS.reduce((total, kind) => total + counts[kind].shortfall, 0)
}

export function paperDate(value: string | null): string {
  return value === null ? '未保存' : new Intl.DateTimeFormat('zh-CN', { dateStyle: 'medium', timeStyle: 'short' }).format(new Date(value))
}
