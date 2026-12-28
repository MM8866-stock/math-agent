'use client'

import { ArrowLeft, Download } from 'lucide-react'
import Link from 'next/link'
import { useEffect, useState } from 'react'

import {
  exportFamily, getFamily, getScope,
  resetCurriculumOverride, resetFamilyOverride, setCurriculumOverride, setFamilyOverride,
  type Candidate, type CurriculumLevel, type FamilyDetail, type FamilyFilters,
  type Frequency, type RankingSummary, type SortState,
} from '@/lib/api/englishVocabulary'
import { coverage, metrics, SortHeader } from './RankingControls'
import { ExcludeLevelField, field, levelLabels, ScopeFields } from './ScopeFields'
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

const isMisspelled = (row: DetailRow) => 'lemma' in row && !!row.misspelling

function errorMessage(err: unknown, fallback: string) {
  const response = (err as { response?: { data?: { error?: { message?: string }; detail?: string } } })?.response?.data
  return response?.error?.message || response?.detail || fallback
}

const panel = 'rounded-xl border border-slate-200 bg-white'
const action = 'text-sm font-medium text-blue-700 hover:underline disabled:opacity-50'
const reset: FamilyFilters = { year_from: '', year_to: '', english_question_kind: '', tested_only: false, category: '', exclude_level: 'none' }
const validWordKey = (raw: string) => /^[a-zA-Z]+(?:-[a-zA-Z]+)*$/.test(raw.trim())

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
  const [busyKey, setBusyKey] = useState<string | null>(null)
  const [actionError, setActionError] = useState('')
  const [mergedTarget, setMergedTarget] = useState<string | null>(null)
  const [mergeOpen, setMergeOpen] = useState(false)
  const [mergeInput, setMergeInput] = useState('')
  const [editingMember, setEditingMember] = useState<string | null>(null)
  const [memberTarget, setMemberTarget] = useState('')
  const [showMisspellings, setShowMisspellings] = useState(false)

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
    for (const [key, value] of Object.entries(next)) if (value && value !== 'none') query.set(key, String(value))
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

  async function handleLevelChange(next: CurriculumLevel) {
    setBusyKey('curriculum:' + headword)
    setActionError('')
    try {
      await setCurriculumOverride(headword, next)
      setRetry(n => n + 1)
    } catch (err) {
      setActionError(errorMessage(err, '课标等级调整失败，请重试。'))
    } finally {
      setBusyKey(null)
    }
  }

  async function handleLevelReset() {
    setBusyKey('curriculum:' + headword)
    setActionError('')
    try {
      await resetCurriculumOverride(headword)
      setRetry(n => n + 1)
    } catch (err) {
      setActionError(errorMessage(err, '恢复默认课标等级失败，请重试。'))
    } finally {
      setBusyKey(null)
    }
  }

  async function handleMergeHeadword() {
    const target = mergeInput.trim().toLowerCase()
    if (!validWordKey(target)) {
      setActionError('请输入有效的英文目标词头。')
      return
    }
    setBusyKey('family:' + headword)
    setActionError('')
    try {
      await setFamilyOverride(headword, target)
      setMergeOpen(false)
      setMergeInput('')
      if (target !== headword) {
        setMergedTarget(target)
      } else {
        setRetry(n => n + 1)
      }
    } catch (err) {
      setActionError(errorMessage(err, '并入词族失败，请重试。'))
    } finally {
      setBusyKey(null)
    }
  }

  async function handleMemberOverride(lemma: string, targetHead: string) {
    const target = targetHead.trim().toLowerCase()
    if (!validWordKey(target)) {
      setActionError('请输入有效的英文目标词头。')
      return
    }
    setBusyKey('family:' + lemma)
    setActionError('')
    try {
      await setFamilyOverride(lemma, target)
      setEditingMember(null)
      setMemberTarget('')
      setRetry(n => n + 1)
    } catch (err) {
      setActionError(errorMessage(err, '词族归属调整失败，请重试。'))
    } finally {
      setBusyKey(null)
    }
  }

  async function handleMemberReset(lemma: string) {
    setBusyKey('family:' + lemma)
    setActionError('')
    try {
      await resetFamilyOverride(lemma)
      setRetry(n => n + 1)
    } catch (err) {
      setActionError(errorMessage(err, '恢复默认词族归属失败，请重试。'))
    } finally {
      setBusyKey(null)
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
      {detail && <>
        <span className="rounded-full bg-blue-50 px-3 py-1 text-sm text-blue-800">{levelLabels[detail.curriculum_level]}</span>
        {detail.curriculum_source === 'manual' && <span className="rounded bg-blue-100 px-2 py-0.5 text-xs text-blue-800">人工</span>}
        <select
          title="课标未收录的成员随词头等级"
          aria-label="调整词头课标等级"
          className={field}
          disabled={busyKey === 'curriculum:' + headword}
          value={detail.curriculum_level}
          onChange={e => handleLevelChange(e.target.value as CurriculumLevel)}
        >
          {Object.entries(levelLabels).map(([key, title]) => <option key={key} value={key}>{title}</option>)}
        </select>
        {detail.curriculum_source === 'manual' && <button
          type="button"
          className="text-xs text-slate-600 hover:text-slate-900 hover:underline disabled:opacity-50"
          disabled={busyKey === 'curriculum:' + headword}
          onClick={handleLevelReset}
        >恢复默认等级</button>}
        {!mergeOpen ? <button
          type="button"
          className={action}
          disabled={busyKey === 'family:' + headword}
          onClick={() => { setMergeOpen(true); setActionError('') }}
        >并入其他词族</button> : <span className="inline-flex flex-wrap items-center gap-2">
          <input
            type="text"
            aria-label="目标词头"
            placeholder="输入目标词头"
            className={field + ' w-36'}
            value={mergeInput}
            onChange={e => setMergeInput(e.target.value)}
          />
          <button
            type="button"
            className={action}
            disabled={busyKey === 'family:' + headword}
            onClick={handleMergeHeadword}
          >确认并入</button>
          <button
            type="button"
            className="text-xs text-slate-500 hover:text-slate-800 hover:underline"
            onClick={() => { setMergeOpen(false); setMergeInput('') }}
          >取消</button>
        </span>}
      </>}
    </header>
    {actionError && <p role="alert" className="text-sm text-rose-700">{actionError}</p>}
    {mergedTarget && <div role="status" className={panel + ' flex flex-wrap items-center gap-3 p-4 text-sm text-emerald-800'}>
      <span>已将 <strong>{headword}</strong> 并入 <strong>{mergedTarget}</strong> 词族。</span>
      <Link className={action} href={'/english-vocabulary/words/' + encodeURIComponent(mergedTarget)}>前往 {mergedTarget} 词族</Link>
    </div>}
    <div className={panel + ' flex flex-wrap items-center gap-2 p-4'}>
      <ExcludeLevelField value={filters.exclude_level} onChange={exclude_level => update({ exclude_level })} />
      <ScopeFields filters={filters} years={scope?.years ?? []} ready={!!scope} update={update} />
      <button type="button" className={action} onClick={() => update(reset)}>重置筛选</button>
    </div>
    {error ? <p role="alert">未找到词族或加载失败。<button type="button" className={action} onClick={() => { setError(false); setRetry(n => n + 1) }}>重新加载</button></p>
      : !detail || !scope ? <p role="status">正在统计词族…</p> : <>
        {filters.exclude_level !== 'none' && <p className="text-sm text-slate-600">
          汇总和各年卷数只计未排除的成员，灰色成员仅列出自身数据。固定搭配不按课标等级排除。
        </p>}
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
          const columns = members ? ['原形', '词性', '派生自', '依据', '课标等级', '原文写法', '操作'] : ['展示写法', '类别', '中文释义']
          const rows = sortRows(detail[table], sort)
          const misspelled = rows.filter(isMisspelled)
          const renderRow = (row: DetailRow) => {
            const word = 'lemma' in row
            const candidate: Candidate = { exact: true, question_count: row.question_count, ...(word
              ? { kind: 'word' as const, display: row.lemma, key: row.lemma, pos: row.pos }
              : { kind: 'collocation' as const, display: row.display, key: row.collocation_key, pos: null }) }
            const group = word ? posLabels[row.pos] : scope.categories[row.category]
            const busy = word && busyKey === 'family:' + row.lemma
            const excluded = word && !!row.excluded
            return <tr key={candidate.key + ':' + group} className={'cursor-pointer hover:bg-blue-50' + (excluded ? ' bg-slate-50 text-slate-400' : '')} onClick={() => { setTerm(candidate); window.scrollTo(0, 0) }}>
              <td>
                <button type="button" className={excluded ? 'text-sm font-medium text-slate-500 hover:underline' : action} aria-label={'查看 ' + candidate.display + ' ' + group + ' 的例句'}>{candidate.display}</button>
                {word && row.misspelling && <span className="block text-xs text-slate-500" title={row.misspelling.reason + '。来源：' + row.misspelling.source}>应为 {row.misspelling.correct_form}</span>}
                {excluded && <span className="ml-1 whitespace-nowrap rounded bg-slate-200 px-1.5 py-0.5 text-xs text-slate-600">不计入</span>}
              </td>
              <td className="whitespace-nowrap">{group}</td>
              {word ? <>
                <td>{row.derived_from ?? '—'}</td>
                <td className="min-w-48 text-xs text-slate-500">{row.evidence.join(' · ') || '词头'}</td>
                <td className="whitespace-nowrap">
                  {levelLabels[row.curriculum_level]}
                  {row.curriculum_source === 'manual' && <span className="ml-1 rounded bg-blue-50 px-1.5 py-0.5 text-xs text-blue-700">人工</span>}
                  {row.curriculum_source === 'inherited' && <span className="ml-1 text-xs text-slate-400">随词族</span>}
                </td>
                <td className="min-w-36">{row.surface_forms.join(', ')}</td>
                <td className="whitespace-nowrap" onClick={e => e.stopPropagation()}>
                  <div className="flex flex-wrap items-center gap-2 text-xs">
                    {row.family_source === 'manual' && <span className="rounded bg-blue-50 px-1.5 py-0.5 text-blue-700">人工</span>}
                    {row.lemma !== detail.headword && <>
                      <button
                        type="button"
                        disabled={busy}
                        aria-label={`将 ${row.lemma} 拆为独立词族`}
                        className="text-blue-700 hover:underline disabled:opacity-50"
                        onClick={() => handleMemberOverride(row.lemma, row.lemma)}
                      >拆为独立词族</button>
                      {editingMember === row.lemma ? <>
                        <input
                          type="text"
                          aria-label={`将 ${row.lemma} 改归目标词头`}
                          placeholder="目标词头"
                          className="h-7 w-28 rounded border border-slate-200 bg-white px-2 text-xs"
                          value={memberTarget}
                          onChange={e => setMemberTarget(e.target.value)}
                        />
                        <button
                          type="button"
                          disabled={busy}
                          className="text-blue-700 hover:underline disabled:opacity-50"
                          onClick={() => handleMemberOverride(row.lemma, memberTarget)}
                        >确认</button>
                        <button
                          type="button"
                          className="text-slate-500 hover:underline"
                          onClick={() => { setEditingMember(null); setMemberTarget('') }}
                        >取消</button>
                      </> : <button
                        type="button"
                        disabled={busy}
                        aria-label={`改归 ${row.lemma} 词族`}
                        className="text-blue-700 hover:underline disabled:opacity-50"
                        onClick={() => { setEditingMember(row.lemma); setMemberTarget(''); setActionError('') }}
                      >改归词族</button>}
                    </>}
                    {row.family_source === 'manual' && <button
                      type="button"
                      disabled={busy}
                      aria-label={`恢复 ${row.lemma} 默认归属`}
                      className="text-slate-500 hover:text-slate-800 hover:underline disabled:opacity-50"
                      onClick={() => handleMemberReset(row.lemma)}
                    >恢复默认</button>}
                    {row.lemma === detail.headword && row.family_source !== 'manual' && <span className="text-slate-400">—</span>}
                  </div>
                </td>
              </> : <td>{row.gloss || '—'}</td>}
              <Counts row={row} total={detail.paper_total} />
            </tr>
          }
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
                    {rows.filter(row => !isMisspelled(row)).map(renderRow)}
                    {misspelled.length > 0 && <tr className="bg-amber-50">
                      <td colSpan={columns.length + metrics.length}>
                        <button type="button" className={action} aria-expanded={showMisspellings} onClick={() => setShowMisspellings(v => !v)}>
                          {showMisspellings ? '收起' : '展开'}原卷错拼 · {misspelled.length} 条 · 共 {misspelled.reduce((sum, row) => sum + row.total_count, 0)} 次
                        </button>
                        <span className="ml-3 text-xs text-slate-600">题面保留原文，次数照常计入本族。</span>
                      </td>
                    </tr>}
                    {showMisspellings && misspelled.map(renderRow)}
                  </tbody>
                </table>
              </div>}
          </section>
        })}
      </>}
  </main>
}

const resetScope = { year_from: '', year_to: '', english_question_kind: '' }
