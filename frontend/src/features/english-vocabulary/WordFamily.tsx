'use client'

import { ArrowLeft, Download } from 'lucide-react'
import Link from 'next/link'
import { useEffect, useState } from 'react'

import {
  exportFamily, getFamily, getScope, type Candidate, type FamilyDetail, type FamilyFilters,
  type Frequency, type RankingSummary, type SortState,
} from '@/lib/api/englishVocabulary'
import { coverage, metrics, SortHeader } from './RankingControls'
import { field, levelLabels, ScopeFields } from './ScopeFields'
import { posLabels, VocabularyLookup } from './VocabularyLookup'

type DetailRow = FamilyDetail['members'][number] | FamilyDetail['collocations'][number]
const initialSort: SortState = { sort_by: 'papers', sort_dir: 'desc' }

function sortRows(rows: DetailRow[], sort: SortState) {
  const metric = metrics.find(([key]) => key === sort.sort_by)?.[2]
  const name = (row: DetailRow) => 'lemma' in row ? row.lemma : row.display
  const identity = (row: DetailRow) => 'lemma' in row ? row.pos : row.collocation_key + ':' + row.category
  return [...rows].sort((a, b) => {
    const alphabetical = name(a).localeCompare(name(b), 'en', { sensitivity: 'base' })
    const value = metric ? a[metric] - b[metric] : alphabetical
    return (sort.sort_dir === 'asc' ? value : -value) || alphabetical || identity(a).localeCompare(identity(b), 'en')
  })
}

const panel = 'rounded-xl border border-slate-200 bg-white'
const action = 'text-sm font-medium text-blue-700 hover:underline disabled:opacity-50'
const reset = { year_from: '', year_to: '', english_question_kind: '', tested_only: false, category: '' }

function Counts({ row, total }: { row: Frequency; total: number }) {
  return metrics.map(([, , key]) => <td className="whitespace-nowrap text-right tabular-nums" key={key}>{key === 'paper_count' ? coverage(row[key], total) : row[key]}</td>)
}

export function WordFamily({ headword, initial }: { headword: string; initial: FamilyFilters }) {
  const [sorts, setSorts] = useState({ members: initialSort, collocations: initialSort })
  const [filters, setFilters] = useState(initial)
  const [scope, setScope] = useState<RankingSummary>()
  const [detail, setDetail] = useState<FamilyDetail>()
  const [term, setTerm] = useState<Candidate>()
  const [error, setError] = useState(false)
  const [retry, setRetry] = useState(0)
  const [exporting, setExporting] = useState(false)
  const [exportError, setExportError] = useState(false)

  useEffect(() => {
    const controller = new AbortController()
    getScope(resetScope, controller.signal).then(({ data }) => {
      if (!controller.signal.aborted) setScope(data)
    }).catch(() => { if (!controller.signal.aborted) setError(true) })
    return () => controller.abort()
  }, [retry])

  useEffect(() => {
    const controller = new AbortController()
    getFamily(headword, filters, controller.signal).then(({ data }) => {
      if (!controller.signal.aborted) setDetail(data)
    }).catch(() => { if (!controller.signal.aborted) setError(true) })
    return () => controller.abort()
  }, [headword, filters, retry])

  function update(change: Partial<FamilyFilters>) {
    const next = { ...filters, ...change }
    const query = new URLSearchParams()
    for (const [key, value] of Object.entries(next)) if (value) query.set(key, String(value))
    window.history.replaceState(null, '', window.location.pathname + (query.size ? '?' + query : ''))
    setFilters(next)
    setDetail(undefined)
    setError(false)
    setExportError(false)
    if (!scope) setRetry(n => n + 1)
  }

  async function download(table: 'members' | 'collocations') {
    setExporting(true)
    setExportError(false)
    try {
      await exportFamily(headword, filters, table)
    } catch {
      setExportError(true)
    } finally {
      setExporting(false)
    }
  }

  if (term) return <div className="mx-auto max-w-6xl space-y-5">
    <button type="button" className={action} onClick={() => setTerm(undefined)}>← 返回 {headword} 词族</button>
    <VocabularyLookup initialTerm={term} />
  </div>

  return <main className="mx-auto max-w-6xl space-y-5">
    <Link className={action + ' inline-flex items-center gap-1'} href="/english-vocabulary"><ArrowLeft size={16} />词频词典</Link>
    <header className="flex flex-wrap items-center gap-3">
      <h1 className="break-all text-3xl font-semibold tracking-tight">{headword}</h1>
      {detail && <span className="rounded-full bg-blue-50 px-3 py-1 text-sm text-blue-800">{levelLabels[detail.curriculum_level]}</span>}
    </header>
    <div className={panel + ' flex flex-wrap items-center gap-2 p-4'}>
      <ScopeFields filters={filters} years={scope?.years ?? []} ready={!!scope} update={update} />
      <button type="button" className={action} onClick={() => update(reset)}>重置筛选</button>
    </div>
    {error ? <p role="alert">未找到词族或加载失败。<button type="button" className={action} onClick={() => { setError(false); setRetry(n => n + 1) }}>重新加载</button></p>
      : !detail || !scope ? <p role="status">正在统计词族…</p> : <>
        <dl className="grid grid-cols-2 gap-3 sm:grid-cols-4">
          {metrics.map(([, label, key]) => <div key={key} className={panel + ' p-4'}>
            <dt className="text-sm text-slate-500">{label}</dt><dd className="mt-1 text-xl font-semibold tabular-nums">{key === 'paper_count' ? coverage(detail[key], detail.paper_total) : detail[key].toLocaleString('zh-CN')}</dd>
          </div>)}
        </dl>
        <section className={panel + ' flex flex-wrap items-center gap-4 p-4 text-sm'}>
          <h2 className="font-medium">各年出现卷数</h2>
          {Object.entries(detail.years).reverse().map(([year, count]) => <span key={year} className="text-slate-500">{year} 年 <strong className="text-slate-900">{count}</strong></span>)}
          {!Object.keys(detail.years).length && <span>暂无有年份的试卷</span>}
        </section>
        {exportError && <p role="alert">导出失败，请重试。</p>}
        {(['members', 'collocations'] as const).map(table => {
          const sort = sorts[table]
          const change = (next: SortState) => setSorts(current => ({ ...current, [table]: next }))
          const members = table === 'members'
          const label = members ? '词族成员' : '固定搭配'
          const columns = members ? ['原形', '词性', '派生自', '依据', '课标等级', '原文写法'] : ['展示写法', '类别', '中文释义']
          return <section key={table} className="space-y-3">
            <div className="flex flex-wrap items-center gap-3">
              <h2 className="mr-auto text-lg font-semibold">{label} · {detail[table].length}</h2>
              {!members && <select aria-label="搭配类别" className={field} value={filters.category} onChange={e => update({ category: e.target.value })}>
                <option value="">全部类别</option>{Object.entries(scope.categories).map(([k, title]) => <option key={k} value={k}>{title}</option>)}
              </select>}
              <button type="button" className={action + ' inline-flex items-center gap-1'} disabled={exporting || !detail[table].length}
                onClick={() => download(table)}><Download size={15} />导出{label} CSV</button>
            </div>
            {!detail[table].length ? <p className="text-sm text-slate-500">当前筛选下没有{label}。</p> :
              <div className={panel + ' overflow-x-auto'}>
                <table className="w-full text-left text-sm [&_td]:px-3 [&_td]:py-3 [&_th]:whitespace-nowrap [&_th]:p-3">
                  <thead className="bg-slate-50 text-slate-600"><tr>
                    <SortHeader column="alphabetical" label={columns[0]} sort={sort} change={change} />
                    {columns.slice(1).map(c => <th key={c}>{c}</th>)}
                    {metrics.map(([key, title]) => <SortHeader key={key} column={key} label={title} sort={sort} change={change} />)}
                  </tr></thead>
                  <tbody className="divide-y divide-slate-100">
                    {sortRows(detail[table], sort).map(row => {
                      const word = 'lemma' in row
                      const candidate: Candidate = { exact: true, question_count: row.question_count, ...(word
                        ? { kind: 'word' as const, display: row.lemma, key: row.lemma, pos: row.pos }
                        : { kind: 'collocation' as const, display: row.display, key: row.collocation_key, pos: null }) }
                      const group = word ? posLabels[row.pos] : scope.categories[row.category]
                      return <tr key={candidate.key + ':' + group} className="cursor-pointer hover:bg-blue-50" onClick={() => { setTerm(candidate); window.scrollTo(0, 0) }}>
                        <td><button type="button" className={action} aria-label={'查看 ' + candidate.display + ' ' + group + ' 的例句'}>{candidate.display}</button></td>
                        <td className="whitespace-nowrap">{group}</td>
                        {word ? <>
                          <td>{row.derived_from ?? '—'}</td>
                          <td className="min-w-48 text-xs text-slate-500">{row.evidence.join(' · ') || '词头'}</td>
                          <td className="whitespace-nowrap">{levelLabels[row.curriculum_level]}</td>
                          <td className="min-w-36">{row.surface_forms.join(', ')}</td>
                        </> : <td>{row.gloss || '—'}</td>}
                        <Counts row={row} total={detail.paper_total} />
                      </tr>
                    })}
                  </tbody>
                </table>
              </div>}
          </section>
        })}
      </>}
  </main>
}

const resetScope = { year_from: '', year_to: '', english_question_kind: '' }
