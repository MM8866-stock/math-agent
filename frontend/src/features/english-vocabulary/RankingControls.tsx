import { ArrowDown, ArrowUp, ArrowUpDown } from 'lucide-react'

import { Pagination } from '@/components/Pagination'
import type { RankingFilters, RankingPage, SortState } from '@/lib/api/englishVocabulary'
import { field } from './ScopeFields'

export const metrics = [
  ['papers', '出现卷数', 'paper_count'], ['questions', '题数', 'question_count'],
  ['occurrences', '总次数', 'total_count'], ['tested', '考查次数', 'tested_count'],
] as const

export function coverage(count: number, total?: number) {
  if (total === undefined) return '—'
  return count + ' / ' + total + '（' + (total ? (100 * count / total).toFixed(1) + '%' : '—') + '）'
}

export function SortHeader({ column, label, sort, change }: {
  column: SortState['sort_by']; label: string; sort: SortState; change: (next: SortState) => void
}) {
  const current = sort.sort_by === column
  const ascending = sort.sort_dir === 'asc'
  const Icon = current ? ascending ? ArrowUp : ArrowDown : ArrowUpDown
  const nextAscending = current ? !ascending : column === 'alphabetical'
  return <th scope="col" aria-sort={current ? ascending ? 'ascending' : 'descending' : 'none'}
    className={'whitespace-nowrap px-3 ' + (column === 'alphabetical' ? 'text-left' : 'text-right')}>
    <button type="button" className={'inline-flex min-h-11 items-center gap-1 rounded hover:text-blue-700 ' + (current ? 'text-blue-700' : '')}
      title={'按' + label + (nextAscending ? '升序' : '降序')}
      onClick={() => change({ sort_by: column, sort_dir: nextAscending ? 'asc' : 'desc' })}>
      {label}<Icon aria-hidden size={14} className={current ? '' : 'text-slate-400'} />
    </button>
  </th>
}

type Update = (change: Partial<RankingFilters>) => void

export function rangeError(filters: RankingFilters) {
  for (const [key, title] of metrics) {
    const min = filters[`min_${key}`]
    const max = filters[`max_${key}`]
    if ([min, max].some(v => v && (!/^\d+$/.test(v) || !Number.isSafeInteger(Number(v))))) return title + '请填写非负整数。'
    if (min && max && Number(min) > Number(max)) return title + '的最小值不能超过最大值。'
  }
  return ''
}

export function Ranges({ filters, update }: { filters: RankingFilters; update: Update }) {
  return <fieldset className="border-t border-slate-100 pt-2">
    <legend className="pr-3 text-xs text-slate-500">数值范围 · 含上下限，留空不限</legend>
    <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
      {metrics.map(([key, title]) => <div key={key} className="flex items-center gap-2 text-sm">
        <span className="w-14 shrink-0 text-slate-600">{title}</span>
        {(['min', 'max'] as const).map(bound => {
          const name = `${bound}_${key}` as const
          const label = bound === 'min' ? '最小值' : '最大值'
          return <input key={name} aria-label={title + label} inputMode="numeric" placeholder={label}
            className={field + ' min-w-0 flex-1 tabular-nums'} value={filters[name] ?? ''}
            onChange={e => update({ [name]: e.target.value })} />
        })}
      </div>)}
    </div>
  </fieldset>
}

export function RankingPager({ rows, update }: { rows: RankingPage; update: Update }) {
  const last = Math.max(1, Math.ceil(rows.total / rows.page_size))
  const button = field + ' hover:border-blue-400 disabled:opacity-40'
  return <div className="flex flex-wrap items-center justify-between gap-3 text-sm">
    <label>每页 <select aria-label="每页条数" className={field} value={rows.page_size}
      onChange={e => update({ page_size: Number(e.target.value) })}>
      {[20, 50, 100].map(n => <option key={n} value={n}>{n} 条</option>)}
    </select></label>
    <div className="flex flex-wrap items-center gap-2">
      <button type="button" className={button} disabled={rows.page <= 1} onClick={() => update({ page: 1 })}>首页</button>
      <Pagination page={rows.page} pageSize={rows.page_size} total={rows.total} onPageChange={page => update({ page })} />
      <button type="button" className={button} disabled={rows.page >= last} onClick={() => update({ page: last })}>末页</button>
    </div>
    <form className="flex items-center gap-2" onSubmit={e => {
      e.preventDefault()
      const page = Number(new FormData(e.currentTarget).get('page'))
      if (Number.isInteger(page) && page >= 1 && page <= last) update({ page })
    }}>
      <label>跳到第 <input aria-label="跳转页码" name="page" type="number" required min={1} max={last} step={1}
        className={field + ' w-20'} placeholder={'1–' + last} /> 页</label>
      <button type="submit" className={button}>跳转</button>
    </form>
  </div>
}
