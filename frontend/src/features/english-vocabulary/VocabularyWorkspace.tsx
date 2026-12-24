'use client'

import { BookOpenText, Download, Search } from 'lucide-react'
import { useEffect, useState } from 'react'

import { Pagination } from '@/components/Pagination'
import {
  exportRanking, getRanking, getScope, type Candidate, type DictionaryKind, type RankingFilters,
  type RankingRow, type RankingSummary, type RankingPage, type CurriculumLevel, type ExcludeLevel,
} from '@/lib/api/englishVocabulary'
import { ENGLISH_QUESTION_KIND_OPTIONS } from '@/lib/subjects'
import { VocabularyLookup, posLabels } from './VocabularyLookup'

const defaults: RankingFilters = {
  year_from: '', year_to: '', english_question_kind: '', sort_by: 'papers', prefix: '', tested_only: false,
  exclude_level: 'none', pos: '', category: '', include: 'all', page: 1,
}
const levelLabels: Record<CurriculumLevel, string> = {
  primary: '小学', junior: '初中', senior_required: '高中必修', senior_elective: '高中选修', unlisted: '未收录',
}
const field = 'h-9 max-w-full rounded-lg border border-slate-200 bg-white px-2.5 text-sm'
const tab = 'inline-flex items-center gap-2 rounded-lg px-4 py-2 text-sm font-medium aria-pressed:bg-blue-700 aria-pressed:text-white hover:bg-blue-50'
const numberCell = 'px-3 py-3 text-right tabular-nums'

function candidate(row: RankingRow): Candidate {
  const shared = { exact: true, question_count: row.question_count }
  return 'lemma' in row
    ? { ...shared, kind: 'word', key: row.lemma, display: row.lemma, pos: row.pos }
    : { ...shared, kind: 'collocation', key: row.collocation_key, display: row.display, pos: null }
}

function FrequencyTable({ words, rows, categories, onChoose }: {
  words: boolean
  rows: RankingPage
  categories: Record<string, string>
  onChoose: (term: Candidate) => void
}) {
  return <div className="overflow-x-auto rounded-xl border border-slate-200 bg-white">
    <table className="w-full min-w-[750px] text-left text-sm">
      <thead className="whitespace-nowrap bg-slate-50 text-slate-600">
        <tr>
          <th className="pl-4">排名</th>
          <th className="px-3">{words ? '原形' : '展示写法'}</th>
          <th className="px-3">{words ? '词性' : '类别'}</th>
          {words && <th className="px-3">课标等级</th>}
          <th className="px-3">{words ? '常见原文写法' : '中文释义'}</th>
          {['出现卷数', '题数', '总次数', '考查次数'].map(title => <th className={numberCell} key={title}>{title}</th>)}
        </tr>
      </thead>
      <tbody className="divide-y divide-slate-100">
        {rows.items.map((row, index) => {
          const term = candidate(row)
          const group = 'lemma' in row ? posLabels[row.pos] : categories[row.category] ?? row.category
          return <tr key={term.key + ':' + group} onClick={() => onChoose(term)} className="cursor-pointer hover:bg-blue-50 focus-within:bg-blue-50">
            <td className="pl-4 tabular-nums text-slate-400">{(rows.page - 1) * rows.page_size + index + 1}</td>
            <td className="px-3 py-3">
              <button type="button" lang="en" aria-label={'查看 ' + term.display + ' ' + group + ' 的例句'}
                className="text-left text-base font-semibold text-blue-700 hover:underline">{term.display}</button>
            </td>
            <td className="whitespace-nowrap px-3 text-slate-600">{group}</td>
            {'lemma' in row && <td className="whitespace-nowrap px-3 text-slate-600">{levelLabels[row.curriculum_level]}
              {row.derived_from && <>（派生自 {row.derived_from}）</>}
            </td>}
            <td className="max-w-xs break-words px-3 py-2 leading-6 text-slate-600">
              {'lemma' in row ? row.surface_forms.slice(0, 5).join(', ') : row.gloss || '—'}
            </td>
            <td className={numberCell}>{row.paper_count}</td>
            <td className={numberCell}>{row.question_count}</td>
            <td className={numberCell}>{row.total_count}</td>
            <td className={numberCell + ' font-medium text-blue-800'}>{row.tested_count}</td>
          </tr>
        })}
      </tbody>
    </table>
  </div>
}

function Dictionary({ onChoose }: { onChoose: (term: Candidate) => void }) {
  const [kind, setKind] = useState<DictionaryKind>('words')
  const [filters, setFilters] = useState(defaults)
  const [summary, setSummary] = useState<RankingSummary>()
  const [years, setYears] = useState<number[]>([])
  const [rows, setRows] = useState<RankingPage>()
  const [error, setError] = useState('')
  const [scopeError, setScopeError] = useState(false)
  const [retry, setRetry] = useState(0)
  const [exporting, setExporting] = useState(false)
  const [exportError, setExportError] = useState(false)
  const words = kind === 'words'
  const { year_from, year_to, english_question_kind, prefix } = filters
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
    if (!valid) return
    const controller = new AbortController()
    const timer = setTimeout(() => {
      getRanking(kind, { ...filters, prefix: prefix.trim() }, controller.signal).then(({ data }) => {
        if (!controller.signal.aborted) setRows(data)
      }).catch(() => { if (!controller.signal.aborted) setError('词频加载失败') })
    }, prefix ? 250 : 0)
    return () => { clearTimeout(timer); controller.abort() }
  }, [filters, kind, valid, prefix, retry])

  function update(change: Partial<RankingFilters>) {
    setRows(undefined)
    setError('')
    setExportError(false)
    setFilters({ ...filters, page: 1, ...change })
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
      <span>汉译英、作文不计入</span>
      {words && rows && filters.exclude_level !== 'none' && <span className="text-blue-700">
        已排除 {rows.excluded_count?.toLocaleString('zh-CN')} 条基础词汇（按原形和词性计）
      </span>}
    </div>
    <div className="space-y-3 rounded-xl border border-slate-200 bg-white p-4">
      <div className="flex flex-wrap items-center gap-2">
        <button type="button" className={tab} aria-pressed={words} onClick={() => { setKind('words'); update({}) }}>单词</button>
        <button type="button" className={tab} aria-pressed={!words} onClick={() => { setKind('collocations'); update({}) }}>固定搭配</button>
        <label className="flex h-9 min-w-44 flex-1 items-center gap-2 rounded-lg border border-slate-200 px-3 focus-within:border-blue-500">
          <Search size={16} className="text-slate-400" />
          <input type="search" maxLength={100} aria-label="前缀搜索" className="min-w-0 flex-1 text-sm outline-none"
            placeholder={words ? '按原形前缀搜索' : '按搭配键或展示写法搜索'} value={prefix} onChange={e => update({ prefix: e.target.value })} />
        </label>
        <select className={field} aria-label="排行排序" value={filters.sort_by} onChange={e => update({ sort_by: e.target.value })}>
          <option value="papers">按卷数排序</option><option value="questions">按题数排序</option>
          <option value="occurrences">按总次数排序</option><option value="tested">按考查次数排序</option>
        </select>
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
        <select className={field} aria-label="起始年份" value={year_from} onChange={e => update({ year_from: e.target.value })}>
          <option value="">起始年份</option>{years.map(y => <option disabled={!!year_to && y > Number(year_to)} key={y}>{y}</option>)}
        </select>
        <span className="text-slate-400">至</span>
        <select className={field} aria-label="结束年份" value={year_to} onChange={e => update({ year_to: e.target.value })}>
          <option value="">结束年份</option>{years.map(y => <option disabled={!!year_from && y < Number(year_from)} key={y}>{y}</option>)}
        </select>
        <select disabled={!summary} aria-label="英语题型" className={field} value={english_question_kind} onChange={e => update({ english_question_kind: e.target.value })}>
          <option value="">全部题型</option>
          {ENGLISH_QUESTION_KIND_OPTIONS.filter(o => !['translation', 'guided_writing'].includes(o.value)).map(o =>
            <option key={o.value} value={o.value}>{o.label}</option>)}
        </select>
        <label className="inline-flex items-center gap-2 px-2 text-sm">
          <input type="checkbox" checked={filters.tested_only} onChange={e => update({ tested_only: e.target.checked })} />只看考查位置
        </label>
        <button type="button" className="text-sm text-blue-700 hover:underline" onClick={() => update(defaults)}>重置筛选</button>
      </div>
      {words && <p className="text-xs leading-5 text-slate-500">
        课标等级按原形或别名匹配，不区分词性。词典关系和词缀变化都符合的派生词随词根一起排除，只追溯一层。未收录的词仍保留。
      </p>}
    </div>
    <div className="flex flex-wrap items-center justify-between gap-2">
      <p className="text-sm text-slate-500">{rows && '共 ' + rows.total.toLocaleString('zh-CN') + ' 条 · '}点击词条查看例句。选项、词框和提示词计入考查。</p>
      <button type="button" className={field + ' inline-flex items-center gap-2 text-blue-700 disabled:opacity-50'}
        disabled={!rows?.total || exporting} onClick={download}><Download size={15} />{exporting ? '导出中…' : '导出 CSV'}</button>
    </div>
    {exportError && <p role="alert">导出失败，请重试。</p>}
    {(error || scopeError) && <p role="alert">{error} <button type="button" className="text-blue-700" onClick={() => { update({}); setRetry(n => n + 1) }}>重新加载</button></p>}
    {!valid ? <p role="alert">请输入英文字母、空格、连字符或撇号。</p>
      : !rows ? !error && <p role="status" className="py-8 text-center text-slate-500">正在统计词频…</p>
        : !rows.total ? <p className="py-8 text-center">当前筛选条件下没有词条。</p> : <>
          <FrequencyTable words={words} rows={rows} categories={summary?.categories ?? {}} onChoose={onChoose} />
          <Pagination page={rows.page} pageSize={rows.page_size} total={rows.total} onPageChange={page => update({ page })} />
        </>}
  </section>
}

export function VocabularyWorkspace() {
  const [lookup, setLookup] = useState(false)
  const [selected, setSelected] = useState<Candidate>()
  function showExamples(term?: Candidate) {
    setSelected(term)
    setLookup(true)
    document.getElementById('vocabulary-title')?.scrollIntoView?.({ block: 'start' })
  }
  return <div className="mx-auto max-w-6xl space-y-5">
    <header className="flex flex-wrap items-center justify-between gap-3">
      <h1 id="vocabulary-title" className="scroll-mt-6 text-2xl font-semibold tracking-tight">英语词汇</h1>
      <div className="flex rounded-xl border border-slate-200 bg-white p-1">
        <button type="button" className={tab} aria-pressed={!lookup} onClick={() => setLookup(false)}><BookOpenText size={16} />词频词典</button>
        <button type="button" className={tab} aria-pressed={lookup} onClick={() => showExamples()}><Search size={16} />例句检索</button>
      </div>
    </header>
    <div hidden={lookup}><Dictionary onChoose={showExamples} /></div>
    {lookup && <VocabularyLookup initialTerm={selected} />}
  </div>
}
