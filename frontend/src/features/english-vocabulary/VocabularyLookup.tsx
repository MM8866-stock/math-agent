'use client'

import { ArrowUpRight, Search, X } from 'lucide-react'
import Link from 'next/link'
import { useEffect, useRef, useState } from 'react'

import { Pagination } from '@/components/Pagination'
import { examples, suggest, type Candidate, type Example, type Results } from '@/lib/api/englishVocabulary'
import { ENGLISH_QUESTION_KIND_OPTIONS, englishQuestionKindLabel } from '@/lib/subjects'

export const posLabels = { NOUN: '名词', ADV: '副词', VERB: '动词', ADJ: '形容词' }
const roleLabels: Record<string, string> = {
  passage: '文章', item_stem: '题干', option: '选项', given_word: '提示词', word_bank: '词框', unclassified: '未分类',
}
const initial = { year: '', english_question_kind: '', position: '', sort: 'year', page: 1 }
const field = 'h-9 rounded-lg border border-slate-200 bg-white px-3 text-sm'

function label(term: Candidate) {
  return term.pos ? posLabels[term.pos] : '固定搭配'
}

function Highlight({ item }: { item: Example }) {
  // 后端按 Unicode 码点记录偏移。重叠命中取并集，原句不重复输出。
  const chars = Array.from(item.text)
  const parts = []
  let cursor = 0
  for (const hit of item.hits) {
    if (hit.char_end <= cursor) continue
    parts.push(chars.slice(cursor, hit.char_start).join(''))
    parts.push(<mark key={hit.char_end} className="rounded bg-amber-200 text-inherit">
      {chars.slice(Math.max(cursor, hit.char_start), hit.char_end).join('')}
    </mark>)
    cursor = hit.char_end
  }
  return <>{parts}{chars.slice(cursor).join('')}</>
}

function Sentence({ item }: { item: Example }) {
  const href = '/questions/' + item.question_id
  return <li className="space-y-3 px-5 py-5">
    <div className="flex flex-wrap items-center gap-2 text-xs text-slate-500">
      {[...new Set(item.hits.map(hit => hit.segment_role))].map(role => {
        const tested = item.hits.some(hit => hit.segment_role === role && hit.position === 'tested')
        return <span key={role} className={tested ? 'rounded bg-blue-50 px-2 py-1 text-blue-700' : 'rounded bg-slate-100 px-2 py-1'}>
          {tested ? '考查' : '仅出现'} · {roleLabels[role]}
        </span>
      })}
      {englishQuestionKindLabel(item.english_question_kind)} {item.reading_passage && item.reading_passage + '篇'}
      <Link href={href} className="ml-auto inline-flex items-center gap-1 text-blue-700 hover:underline">
        查看题目 #{item.question_number}<ArrowUpRight size={14} />
      </Link>
    </div>
    <p lang="en" className="whitespace-pre-wrap break-words font-serif text-lg leading-8 text-slate-900"><Highlight item={item} /></p>
    <div className="space-y-1 text-sm text-slate-500">
      {item.sources.map(s => <div key={s.paper_id + ':' + s.source_order}>
        <Link className="hover:text-blue-700 hover:underline" href={href + '?fromPaper=' + s.paper_id + '&sourceOrder=' + s.source_order}>
          {[s.exam_year, s.region, s.exam_type, s.paper_title, s.question_no ? '题号 ' + s.question_no : '卷内顺序 ' + s.source_order].filter(Boolean).join(' · ')}
        </Link>
      </div>)}
      {!item.sources.length && '暂无关联试卷'}
    </div>
  </li>
}

function ExampleList({ term }: { term: Candidate }) {
  const [filters, setFilters] = useState(initial)
  const [result, setResult] = useState<Results>()
  const [error, setError] = useState(false)
  const [years, setYears] = useState<number[]>([])

  useEffect(() => {
    const controller = new AbortController()
    examples(term, filters, controller.signal).then(data => {
      if (controller.signal.aborted) return
      setResult(data)
      if (!filters.position && !filters.english_question_kind) setYears(data.years)
    }).catch(() => { if (!controller.signal.aborted) setError(true) })
    return () => controller.abort()
  }, [term, filters])

  function update(change: Partial<typeof initial>) {
    setError(false)
    setResult(undefined)
    setFilters({ ...filters, page: 1, ...change })
  }

  return <section className="space-y-4">
    <div className="flex flex-wrap items-center gap-2">
      <h2 className="mr-auto text-xl font-semibold">{term.display} <span className="text-sm font-normal text-slate-500">{label(term)}</span></h2>
      <select aria-label="年份" className={field} value={filters.year} onChange={e => update({ year: e.target.value })}>
        <option value="">全部年份</option>{years.map(y => <option key={y}>{y}</option>)}
      </select>
      <select aria-label="英语题型" className={field} value={filters.english_question_kind} onChange={e => update({ english_question_kind: e.target.value })}>
        <option value="">全部题型</option>
        {ENGLISH_QUESTION_KIND_OPTIONS.filter(o => !['translation', 'guided_writing'].includes(o.value)).map(o =>
          <option key={o.value} value={o.value}>{o.label}</option>)}
      </select>
      <select aria-label="位置" className={field} value={filters.position} onChange={e => update({ position: e.target.value })}>
        <option value="">全部位置</option><option value="tested">被考查</option><option value="context">仅出现</option>
      </select>
      <select aria-label="排序" className={field} value={filters.sort} onChange={e => update({ sort: e.target.value })}>
        <option value="year">年份从新到旧</option><option value="paper">按试卷排序</option>
      </select>
    </div>
    {error ? <p role="alert">例句加载失败。<button type="button" className="text-blue-700" onClick={() => update(filters)}>重试</button></p>
      : !result ? <p role="status">正在查找例句…</p> : <>
        <dl className="grid grid-cols-3 gap-2 sm:grid-cols-5">
          {Object.entries({ 试卷数: result.paper_count, 题数: result.question_count, 出现次数: result.occurrence_count,
            被考查: result.tested_count, 仅出现: result.context_count }).map(([name, n]) =>
            <div key={name} className="rounded-xl border border-slate-200 bg-white p-4">
              <dt className="text-sm text-slate-500">{name}</dt><dd className="mt-1 text-2xl font-semibold tabular-nums">{n}</dd>
            </div>)}
        </dl>
        <p className="text-sm text-slate-500">共 {result.total} 条例句 · 选项、词框和语法提示词计入考查，同题多卷只计一次。</p>
        {!result.total ? <p className="py-8 text-center">当前筛选条件下没有例句。<button type="button" onClick={() => update(initial)} className="text-blue-700">清空筛选</button></p>
          : <ol className="divide-y divide-slate-200 rounded-xl border border-slate-200 bg-white">
            {result.items.map(item => <Sentence key={item.question_id + ':' + item.sentence_index} item={item} />)}
          </ol>}
        <Pagination page={result.page} total={result.total} pageSize={result.page_size} onPageChange={page => update({ page })} />
      </>}
  </section>
}

export function VocabularyLookup({ initialTerm }: { initialTerm?: Candidate }) {
  const [text, setText] = useState(initialTerm?.display ?? '')
  const [term, setTerm] = useState<Candidate | undefined>(initialTerm)
  const [options, setOptions] = useState<Candidate[]>([])
  const [active, setActive] = useState(-1)
  const [open, setOpen] = useState(false)
  const [message, setMessage] = useState('')
  const [request, setRequest] = useState({ submit: false })
  const input = useRef<HTMLInputElement>(null)
  const q = text.trim()
  const valid = /^[a-zA-Z ’'-]+$/.test(q) && /[a-zA-Z]/.test(q)

  function choose(candidate: Candidate) {
    setTerm(candidate)
    setText(candidate.display)
    setOpen(false)
  }

  useEffect(() => {
    if (!open || !valid) return
    const { submit } = request
    const controller = new AbortController()
    const timer = setTimeout(async () => {
      try {
        const data = await suggest(q, controller.signal)
        if (controller.signal.aborted) return
        const exact = data.filter(item => item.exact)
        if (submit && exact.length === 1) return choose(exact[0])
        setOptions(data)
        setMessage(!data.length ? '未找到匹配词条' : submit ? '请选择词条与词性' : '')
      } catch {
        if (!controller.signal.aborted) setMessage('建议加载失败，请重新搜索')
      }
    }, submit ? 0 : 220)
    return () => { clearTimeout(timer); controller.abort() }
  }, [open, q, valid, request])

  function edit(value: string, search = false) {
    setText(value)
    setTerm(undefined)
    setActive(-1)
    setOptions([])
    setMessage('正在查找词条…')
    setOpen(Boolean(value.trim()))
    setRequest({ submit: search })
  }

  return <div className="mx-auto max-w-5xl space-y-6">
    <header className="space-y-2">
      <p className="text-sm text-slate-500">查找单词和固定搭配在真题中的用法与出处，支持输入原文词形。</p>
    </header>
    <form className="relative flex gap-2" onSubmit={event => {
      event.preventDefault()
      if (!valid) return
      if (open && options[active]) return choose(options[active])
      edit(text, true)
    }} onBlur={e => { if (!e.currentTarget.contains(e.relatedTarget)) setOpen(false) }}>
      <div className="flex min-w-0 flex-1 items-center gap-2 rounded-xl border border-slate-300 bg-white px-4 focus-within:border-blue-500">
        <Search className="shrink-0 text-slate-400" size={18} />
        <input ref={input} className="h-12 min-w-0 flex-1 outline-none" maxLength={100} autoComplete="off"
          role="combobox" aria-label="单词或固定搭配" aria-expanded={open} aria-controls="terms"
          aria-activedescendant={active >= 0 ? 'term-' + active : undefined}
          placeholder="例如 went、contribute to" value={text} onChange={e => edit(e.target.value)}
          onFocus={() => { if (!term && q && !open) edit(text) }}
          onKeyDown={e => {
            if (e.key === 'Escape') setOpen(false)
            if (options.length && ['ArrowDown', 'ArrowUp'].includes(e.key)) {
              e.preventDefault()
              const next = e.key === 'ArrowDown' ? (active + 1) % options.length : active <= 0 ? options.length - 1 : active - 1
              setActive(next)
              document.getElementById('term-' + next)?.scrollIntoView?.({ block: 'nearest' })
            }
          }} />
        {text && <button type="button" aria-label="清空搜索" onClick={() => { input.current?.focus(); edit('') }}><X size={17} /></button>}
      </div>
      <button type="submit" className="rounded-xl bg-blue-700 px-5 text-sm font-medium text-white hover:bg-blue-800 disabled:opacity-50" disabled={!valid}>搜索</button>
      {open && <div className="absolute inset-x-0 top-full z-20 mt-2 max-h-80 overflow-auto rounded-xl border border-slate-200 bg-white shadow-lg">
        {(!valid || message) && <p role="status" className="p-3 text-sm text-slate-500">{valid ? message : '请输入英文字母、空格、连字符或撇号'}</p>}
        <div id="terms" role="listbox" aria-label="候选词条">
          {options.map((candidate, index) => <button type="button" role="option" id={'term-' + index} aria-selected={active === index}
            aria-label={[candidate.display, label(candidate), candidate.question_count, '题'].join(' ')} key={[candidate.kind, candidate.key, candidate.pos].join(':')} onMouseDown={e => e.preventDefault()} onClick={() => choose(candidate)}
            className={'flex w-full items-center gap-3 px-4 py-3 text-left hover:bg-blue-50 ' + (active === index ? 'bg-blue-50' : '')}>
            <strong>{candidate.display}</strong><span className="text-xs text-slate-500">{label(candidate)}</span>
            <span className="ml-auto text-sm text-slate-500">{candidate.question_count} 题</span>
          </button>)}
        </div>
      </div>}
    </form>
    {term ? <ExampleList term={term} /> : <div className="flex flex-wrap items-center gap-3 text-sm text-slate-500">
      试试
      {['contribute', 'went', 'contribute to', 'look forward to'].map(value =>
        <button type="button" key={value} className="rounded-full border border-slate-200 bg-white px-3 py-1 text-blue-700" onClick={() => { input.current?.focus(); edit(value, true) }}>{value}</button>)}
    </div>}
  </div>
}
