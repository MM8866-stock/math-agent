'use client'

import { BookOpenText, Download, Search } from 'lucide-react'
import Link from 'next/link'
import { useSearchParams } from 'next/navigation'
import { Suspense, useEffect, useState } from 'react'

import { coverage, metrics, rangeError, Ranges, RankingPager, SortHeader } from './RankingControls'
import {
  exportRanking, getRanking, getScope,
  resetCollocationGrade, resetCurriculumOverride, setCollocationGrade, setCurriculumOverride,
  type Candidate, type CollocationVerdict, type CurriculumLevel, type DictionaryKind,
  type RankingFilters, type RankingSummary, type RankingPage, type ExcludeLevel,
} from '@/lib/api/englishVocabulary'
import { ScopeFields, levelLabels, field } from './ScopeFields'
import { VocabularyLookup, posLabels } from './VocabularyLookup'
import { UnclassifiedQuestions } from './UnclassifiedQuestions'

const defaults: RankingFilters = {
  year_from: '', year_to: '', english_question_kind: '', sort_by: 'papers', sort_dir: 'desc', page_size: 20, prefix: '', tested_only: false,
  exclude_level: 'none', pos: '', category: '', include: 'all', page: 1,
}
const tab = 'inline-flex items-center gap-2 rounded-lg px-4 py-2 text-sm font-medium aria-pressed:bg-blue-700 aria-pressed:text-white hover:bg-blue-50'
const numberCell = 'px-3 py-3 text-right tabular-nums'

function familyHref(head: string, { year_from, year_to, english_question_kind, tested_only }: RankingFilters) {
  const query = new URLSearchParams()
  if (year_from) query.set('year_from', year_from)
  if (year_to) query.set('year_to', year_to)
  if (english_question_kind) query.set('english_question_kind', english_question_kind)
  if (tested_only) query.set('tested_only', 'true')
  return '/english-vocabulary/words/' + encodeURIComponent(head) + (query.size ? '?' + query : '')
}

function FrequencyTable({
  words, rows, categories, onChoose, filters, update, paperTotal,
  busyKey, onSetGrade, onResetGrade,
  levelEditingWord, setLevelEditingWord, levelBusyWord, onSetLevel, onResetLevel,
}: {
  update: (change: Partial<RankingFilters>) => void
  paperTotal?: number
  words: boolean
  rows: RankingPage
  categories: Record<string, string>
  onChoose: (term: Candidate) => void
  filters: RankingFilters
  busyKey: string | null
  onSetGrade: (key: string, verdict: CollocationVerdict) => void
  onResetGrade: (key: string) => void
  levelEditingWord: string | null
  setLevelEditingWord: (word: string | null) => void
  levelBusyWord: string | null
  onSetLevel: (lemma: string, level: CurriculumLevel) => void
  onResetLevel: (lemma: string) => void
}) {
  const verdictLabels: Record<string, string> = { gaokao: '高考常见', rare: '生僻' }
  return <div className="overflow-x-auto rounded-xl border border-slate-200 bg-white">
    <table className="w-full min-w-[750px] text-left text-sm">
      <thead className="whitespace-nowrap bg-slate-50 text-slate-600">
        <tr>
          <th className="pl-4">排名</th>
          <SortHeader column="alphabetical" label={words ? '词头' : '展示写法'} sort={filters} change={update} />
          <th className="px-3">{words ? '派生词数' : '类别'}</th>
          {words && <th className="px-3">课标等级</th>}
          <th className="px-3">{words ? '词族成员' : '中文释义'}</th>
          <th className="px-3">{words ? '操作' : '分级'}</th>
          {metrics.map(([key, title]) => <SortHeader key={key} column={key} label={title} sort={filters} change={update} />)}
        </tr>
      </thead>
      <tbody className="divide-y divide-slate-100">
        {rows.items.map((row, index) => {
          const family = 'headword' in row
          const key = family ? row.headword : row.collocation_key + ':' + row.category
          const group = family ? row.derived_count : categories[row.category] ?? row.category
          const busy = !family && busyKey === row.collocation_key
          const isGaokao = !family && row.verdict === 'gaokao'
          const isManual = !family && row.grade_source === 'manual'
          const levelManual = family && row.curriculum_source === 'manual'
          const levelBusy = family && levelBusyWord === row.headword
          return <tr key={key} onClick={family ? undefined : () => onChoose({
            kind: 'collocation', key: row.collocation_key, display: row.display, exact: true, pos: null, question_count: row.question_count,
          })} className="relative cursor-pointer hover:bg-blue-50 focus-within:bg-blue-50">
            <td className="pl-4 tabular-nums text-slate-400">{(rows.page - 1) * rows.page_size + index + 1}</td>
            <td className="px-3 py-3">
              {family ? <Link href={familyHref(row.headword, filters)} prefetch={false} lang="en"
                className="text-base font-semibold text-blue-700 after:absolute after:inset-0 hover:underline">{row.headword}</Link>
                : <button type="button" lang="en" aria-label={'查看 ' + row.display + ' ' + group + ' 的例句'}
                  className="text-left text-base font-semibold text-blue-700 hover:underline">{row.display}</button>}
            </td>
            <td className="whitespace-nowrap px-3 text-slate-600">{group}</td>
            {family && <td className="whitespace-nowrap px-3 text-slate-600">
              {levelLabels[row.curriculum_level]}
              {levelManual && <span className="ml-1 rounded bg-blue-50 px-1.5 py-0.5 text-xs text-blue-700">人工</span>}
            </td>}
            <td className="max-w-xs break-words px-3 py-2 leading-6 text-slate-600">
              {family ? row.members.join(' · ') : row.gloss || '—'}
            </td>
            {family ? <td className="relative z-10 whitespace-nowrap px-3 py-2" onClick={e => e.stopPropagation()}>
              <div className="flex flex-wrap items-center gap-1.5 text-xs">
                {levelEditingWord === row.headword ? <>
                  <select
                    aria-label={'选择 ' + row.headword + ' 课标等级'}
                    className="h-7 rounded border border-slate-200 bg-white px-1.5 text-xs"
                    disabled={levelBusy}
                    value={row.curriculum_level}
                    onChange={e => onSetLevel(row.headword, e.target.value as CurriculumLevel)}
                  >
                    {Object.entries(levelLabels).map(([k, title]) => <option key={k} value={k}>{title}</option>)}
                  </select>
                  <button
                    type="button"
                    className="text-slate-500 hover:underline"
                    onClick={() => setLevelEditingWord(null)}
                  >取消</button>
                </> : <button
                  type="button"
                  disabled={levelBusy}
                  aria-label={'调整 ' + row.headword + ' 课标等级'}
                  className="text-blue-700 hover:underline disabled:opacity-50"
                  onClick={() => setLevelEditingWord(row.headword)}
                >改等级</button>}
                {levelManual && <button
                  type="button"
                  disabled={levelBusy}
                  aria-label={'恢复 ' + row.headword + ' 默认等级'}
                  className="text-slate-500 hover:text-slate-800 hover:underline disabled:opacity-50"
                  onClick={() => onResetLevel(row.headword)}
                >恢复默认</button>}
              </div>
            </td> : <td className="whitespace-nowrap px-3 py-2" onClick={e => e.stopPropagation()}>
              <div className="flex flex-wrap items-center gap-1.5">
                <span className={isGaokao ? 'rounded bg-emerald-50 px-1.5 py-0.5 text-xs text-emerald-700' : row.verdict === 'rare' ? 'rounded bg-slate-100 px-1.5 py-0.5 text-xs text-slate-600' : 'rounded bg-amber-50 px-1.5 py-0.5 text-xs text-amber-700'}>
                  {row.verdict ? verdictLabels[row.verdict] : '未分级'}
                </span>
                {isManual && <span className="rounded bg-blue-50 px-1.5 py-0.5 text-xs text-blue-700">人工</span>}
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => onSetGrade(row.collocation_key, isGaokao ? 'rare' : 'gaokao')}
                  aria-label={`${isGaokao ? '将 ' + row.display + ' 标为生僻' : '将 ' + row.display + ' 标为高考常见'}`}
                  className="text-xs text-blue-700 hover:underline disabled:opacity-50"
                >
                  {isGaokao ? '标为生僻' : '标为高考常见'}
                </button>
                {isManual && <button
                  type="button"
                  disabled={busy}
                  onClick={() => onResetGrade(row.collocation_key)}
                  aria-label={`恢复 ${row.display} 自动分级`}
                  className="text-xs text-slate-500 hover:text-slate-800 hover:underline disabled:opacity-50"
                >
                  恢复自动
                </button>}
              </div>
            </td>}
            <td className={numberCell + ' whitespace-nowrap'}>{coverage(row.paper_count, paperTotal)}</td>
            <td className={numberCell}>{row.question_count}</td>
            <td className={numberCell}>{row.total_count}</td>
            <td className={numberCell + ' font-medium text-blue-800'}>{row.tested_count}</td>
          </tr>
        })}
      </tbody>
    </table>
  </div>
}

function Dictionary({ onChoose, onOpenUnclassified }: { onChoose: (term: Candidate) => void; onOpenUnclassified: () => void }) {
  const query = useSearchParams()
  const [kind, setKind] = useState<DictionaryKind>(query.get('kind') === 'collocations' ? 'collocations' : 'words')
  const [filters, setFilters] = useState<RankingFilters>(() => {
    const key = query.get('sort_by')
    const sort_by = key === 'alphabetical' ? key : metrics.find(([name]) => name === key)?.[0] ?? 'papers'
    const dir = query.get('sort_dir')
    return { ...defaults, sort_by, sort_dir: dir === 'asc' || dir === 'desc' ? dir : sort_by === 'alphabetical' ? 'asc' : 'desc' }
  })
  const [summary, setSummary] = useState<RankingSummary>()
  const [years, setYears] = useState<number[]>([])
  const [rows, setRows] = useState<RankingPage>()
  const [error, setError] = useState('')
  const [scopeError, setScopeError] = useState(false)
  const [retry, setRetry] = useState(0)
  const [exporting, setExporting] = useState(false)
  const [exportError, setExportError] = useState(false)
  const [gradeBusyKey, setGradeBusyKey] = useState<string | null>(null)
  const [gradeError, setGradeError] = useState('')
  const [levelEditingWord, setLevelEditingWord] = useState<string | null>(null)
  const [levelBusyWord, setLevelBusyWord] = useState<string | null>(null)
  const words = kind === 'words'
  const pending = summary?.pending_question_count ?? 0
  const ungraded = summary?.ungraded_collocation_count ?? 0
  const unclassified = summary?.unclassified_question_count ?? 0
  const syncHint = [
    pending > 0 && `待分词 ${pending} 题`,
    ungraded > 0 && `待分级搭配 ${ungraded} 条`,
  ].filter(Boolean).join(' · ')
  const { year_from, year_to, english_question_kind, prefix } = filters
  const invalidRange = rangeError(filters)
  const valid = !prefix.trim() || (/^[a-zA-Z ’'-]+$/.test(prefix) && /[a-zA-Z]/.test(prefix))

  useEffect(() => {
    const controller = new AbortController()
    getScope({ year_from, year_to, english_question_kind }, controller.signal).then(({ data }) => {
      if (controller.signal.aborted) return
      setSummary(data)
      setScopeError(false)
      if (!year_from && !year_to && !english_question_kind) setYears(data.years)
    }).catch(() => { if (!controller.signal.aborted) setScopeError(true) })
    return () => controller.abort()
  }, [year_from, year_to, english_question_kind, retry])

  useEffect(() => {
    if (!valid || invalidRange) return
    const controller = new AbortController()
    const timer = setTimeout(() => {
      getRanking(kind, { ...filters, prefix: prefix.trim() }, controller.signal).then(({ data }) => {
        if (!controller.signal.aborted) setRows(data)
      }).catch(() => { if (!controller.signal.aborted) setError('词频加载失败') })
    }, prefix ? 250 : 0)
    return () => { clearTimeout(timer); controller.abort() }
  }, [filters, kind, valid, invalidRange, prefix, retry])

  function update(change: Partial<RankingFilters>, nextKind = kind, reset = false) {
    const next = reset ? defaults : { ...filters, page: 1, ...change }
    const url = new URL(window.location.href)
    url.searchParams.set('sort_by', next.sort_by)
    url.searchParams.set('sort_dir', next.sort_dir)
    url.searchParams.set('kind', nextKind)
    window.history.replaceState(null, '', url)
    if (next.year_from !== year_from || next.year_to !== year_to || next.english_question_kind !== english_question_kind) setSummary(undefined)
    setKind(nextKind)
    setRows(undefined)
    setError('')
    setExportError(false)
    setFilters(next)
  }

  async function handleSetGrade(collocationKey: string, verdict: CollocationVerdict) {
    setGradeBusyKey(collocationKey)
    setGradeError('')
    try {
      await setCollocationGrade(collocationKey, verdict)
      setRetry(n => n + 1)
    } catch {
      setGradeError('分级更新失败，请重试。')
    } finally {
      setGradeBusyKey(null)
    }
  }

  async function handleResetGrade(collocationKey: string) {
    setGradeBusyKey(collocationKey)
    setGradeError('')
    try {
      await resetCollocationGrade(collocationKey)
      setRetry(n => n + 1)
    } catch {
      setGradeError('恢复自动分级失败，请重试。')
    } finally {
      setGradeBusyKey(null)
    }
  }

  async function handleSetLevel(lemma: string, level: CurriculumLevel) {
    setLevelBusyWord(lemma)
    setGradeError('')
    try {
      await setCurriculumOverride(lemma, level)
      setLevelEditingWord(null)
      setRetry(n => n + 1)
    } catch {
      setGradeError('课标等级调整失败，请重试。')
    } finally {
      setLevelBusyWord(null)
    }
  }

  async function handleResetLevel(lemma: string) {
    setLevelBusyWord(lemma)
    setGradeError('')
    try {
      await resetCurriculumOverride(lemma)
      setRetry(n => n + 1)
    } catch {
      setGradeError('恢复默认课标等级失败，请重试。')
    } finally {
      setLevelBusyWord(null)
    }
  }

  async function download() {
    setExporting(true)
    setExportError(false)
    try {
      await exportRanking(kind, { ...filters, prefix: prefix.trim() })
    } catch {
      setExportError(true)
    } finally {
      setExporting(false)
    }
  }

  return <section className="space-y-4">
    <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-sm text-slate-600">
      {scopeError ? <span role="alert">统计范围加载失败</span> : summary
        ? <span>统计范围 · <strong>{summary.paper_count}</strong> 份试卷 · <strong>{summary.question_count}</strong> 道题 · 分析版本 {summary.versions.join('、') || summary.analyzer_version}</span>
        : <span>正在统计试卷范围…</span>}
      {!scopeError && syncHint && <span role="status" className="text-slate-500">后台同步中 · {syncHint}</span>}
      {unclassified > 0 && <button type="button" className="text-blue-700 hover:underline" onClick={onOpenUnclassified}>未分类 {unclassified} 题 · 去排查</button>}
      <span>汉译英、作文不计入</span>
      {words && rows && filters.exclude_level !== 'none' && <span className="text-blue-700">
        已排除 {rows.excluded_count?.toLocaleString('zh-CN')} 条基础词汇（按词族计）
      </span>}
    </div>
    <div className="space-y-3 rounded-xl border border-slate-200 bg-white p-4">
      <div className="flex flex-wrap items-center gap-2">
        <button type="button" className={tab} aria-pressed={words} onClick={() => update({}, 'words')}>单词</button>
        <button type="button" className={tab} aria-pressed={!words} onClick={() => update({}, 'collocations')}>固定搭配</button>
        <label className="flex h-9 min-w-44 flex-1 items-center gap-2 rounded-lg border border-slate-200 px-3 focus-within:border-blue-500">
          <Search size={16} className="text-slate-400" />
          <input type="search" maxLength={100} aria-label="前缀搜索" className="min-w-0 flex-1 text-sm outline-none"
            placeholder={words ? '按词头或成员前缀搜索' : '按搭配键或展示写法搜索'} value={prefix} onChange={e => update({ prefix: e.target.value })} />
        </label>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        {words ? <>
          <label className="inline-flex items-center gap-2 text-sm">
            排除基础词汇
            <select aria-label="排除基础词汇" className={field} value={filters.exclude_level}
              onChange={e => update({ exclude_level: e.target.value as ExcludeLevel })}>
              <option value="none">不排除</option>
              <option value="primary">排除小学词汇</option>
              <option value="junior">排除小学和初中词汇</option>
            </select>
          </label>
          <select aria-label="词性" className={field} value={filters.pos} onChange={e => update({ pos: e.target.value })}>
          <option value="">全部词性</option>{Object.entries(posLabels).map(([key, title]) => <option key={key} value={key}>{title}</option>)}
          </select>
        </> : <>
          <select aria-label="搭配类别" className={field} value={filters.category} onChange={e => update({ category: e.target.value })}>
            <option value="">全部类别</option>{Object.entries(summary?.categories ?? {}).map(([k, title]) => <option key={k} value={k}>{title}</option>)}
          </select>
          <select aria-label="搭配分级" className={field} value={filters.include} onChange={e => update({ include: e.target.value })}>
            <option value="all">全部分级</option><option value="gaokao">仅高考常见</option><option value="rare">仅生僻</option><option value="ungraded">未分级</option>
          </select>
        </>}
        <ScopeFields filters={filters} years={years} ready={!!summary} update={update} />
        <button type="button" className="text-sm text-blue-700 hover:underline" onClick={() => update({}, kind, true)}>重置筛选</button>
      </div>
      <Ranges filters={filters} update={update} />
      {words && <p className="text-xs leading-5 text-slate-500">
        每行合并词头的各词性和意思可逐步推导的派生词。词性和前缀用于筛选词族，次数仍按整族统计。按词头等级排除整族，词头未收录时取成员最低等级。
      </p>}
    </div>
    <div className="flex flex-wrap items-center justify-between gap-2">
      <p className="text-sm text-slate-500">{rows && '共 ' + rows.total.toLocaleString('zh-CN') + ' 条 · '}{words ? '点击词头查看成员、搭配和例句。' : '点击搭配查看例句。'}选项、词框和提示词计入考查。</p>
      <button type="button" className={field + ' inline-flex items-center gap-2 text-blue-700 disabled:opacity-50'}
        disabled={!rows?.total || exporting} onClick={download}><Download size={15} />{exporting ? '导出中…' : '导出 CSV'}</button>
    </div>
    {exportError && <p role="alert">导出失败，请重试。</p>}
    {gradeError && <p role="alert">{gradeError}</p>}
    {(error || scopeError) && <p role="alert">{error} <button type="button" className="text-blue-700" onClick={() => { update({}); setRetry(n => n + 1) }}>重新加载</button></p>}
    {!valid ? <p role="alert">请输入英文字母、空格、连字符或撇号。</p>
      : invalidRange ? <p role="alert">{invalidRange}</p>
      : !rows ? !error && <p role="status" className="py-8 text-center text-slate-500">正在统计词频…</p>
        : !rows.total ? <p className="py-8 text-center">当前筛选条件下没有词条。</p> : <>
          <FrequencyTable update={update} paperTotal={summary?.paper_count} filters={filters} words={words} rows={rows} categories={summary?.categories ?? {}} onChoose={onChoose} busyKey={gradeBusyKey} onSetGrade={handleSetGrade} onResetGrade={handleResetGrade} levelEditingWord={levelEditingWord} setLevelEditingWord={setLevelEditingWord} levelBusyWord={levelBusyWord} onSetLevel={handleSetLevel} onResetLevel={handleResetLevel} />
          <RankingPager rows={rows} update={update} />
        </>}
  </section>
}

export function VocabularyWorkspace() {
  const [view, setView] = useState<'dictionary' | 'lookup' | 'unclassified'>('dictionary')
  const [selected, setSelected] = useState<Candidate>()
  function showExamples(term?: Candidate) {
    setSelected(term)
    setView('lookup')
    document.getElementById('vocabulary-title')?.scrollIntoView?.({ block: 'start' })
  }
  return <div className="mx-auto max-w-6xl space-y-5">
    <header className="flex flex-wrap items-center justify-between gap-3">
      <h1 id="vocabulary-title" className="scroll-mt-6 text-2xl font-semibold tracking-tight">英语词汇</h1>
      <div className="flex rounded-xl border border-slate-200 bg-white p-1">
        <button type="button" className={tab} aria-pressed={view === 'dictionary'} onClick={() => setView('dictionary')}><BookOpenText size={16} />词频词典</button>
        <button type="button" className={tab} aria-pressed={view === 'lookup'} onClick={() => showExamples()}><Search size={16} />例句检索</button>
        <button type="button" className={tab} aria-pressed={view === 'unclassified'} onClick={() => setView('unclassified')}>异常排查</button>
      </div>
    </header>
    <div hidden={view !== 'dictionary'}><Suspense fallback={<p>正在加载词典…</p>}><Dictionary onChoose={showExamples} onOpenUnclassified={() => setView('unclassified')} /></Suspense></div>
    {view === 'lookup' && <VocabularyLookup initialTerm={selected} />}
    {view === 'unclassified' && <UnclassifiedQuestions />}
  </div>
}
