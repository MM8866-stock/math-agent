'use client'

import { ChevronDown, ChevronLeft, ChevronRight, LayoutGrid, X } from 'lucide-react'
import { useCallback, useEffect, useRef, useState } from 'react'
import { toast } from 'sonner'
import { EnglishReadingPassageBadge } from '@/components/EnglishGroupContent'
import { englishGroupDirectoryPreview, resolveEnglishGroup } from '@/lib/english-group'
import { isEnglishSubject, normalizeEnglishReadingPassage, subjectQuestionTypeLabel } from '@/lib/subjects'
import { questionTypeLabel } from '@/lib/view-models/questions'
import { QuestionDetail } from '@/features/questions/QuestionDetail'
import type { ReaderRow } from './PaperReaderTypes'

interface Props {
  items: ReaderRow[]
  paperId: string
  paperTitle: string
  paperSubject?: string | null
  onRefresh?: () => Promise<void>
}

const button = 'inline-flex min-h-9 items-center justify-center gap-1 rounded-lg border border-slate-200 bg-white px-3 text-sm font-medium text-slate-700 enabled:hover:border-teal-600 enabled:hover:text-teal-800 disabled:opacity-40'

export function PaperReader({ items, paperId, paperTitle, paperSubject, onRefresh }: Props) {
  const [navigationLocked, setNavigationLocked] = useState(false)
  const [index, setIndex] = useState(() => {
    const order = new URLSearchParams(window.location.search).get('order')
    return Math.max(0, items.findIndex(item => String(item.source_order) === order))
  })
  const nav = useRef<HTMLElement>(null)
  const directory = useRef<HTMLDialogElement>(null)
  const [search, setSearch] = useState('')
  const [filter, setFilter] = useState('')
  const move = useCallback((next: number) => {
    if (navigationLocked || !items[next]) return
    directory.current?.close()
    setIndex(next)
    const url = new URL(window.location.href)
    url.searchParams.set('order', String(items[next].source_order))
    url.hash = ''
    window.history.replaceState(null, '', url)
    nav.current?.scrollIntoView?.({ block: 'nearest' })
  }, [items, navigationLocked])

  useEffect(() => {
    if (navigationLocked) return
    function onKey(event: KeyboardEvent) {
      if (event.defaultPrevented || event.ctrlKey || event.metaKey || event.altKey || event.shiftKey || event.isComposing) return
      if (document.querySelector('dialog[open], [role="dialog"], [role="alertdialog"]')) return
      // 聚焦实际超宽的公式时，方向键交给浏览器横向滚动，不切走当前题。
      if (event.target instanceof HTMLElement && (event.target.isContentEditable ||
        event.target.closest('input, select, textarea, [role=tablist], [data-math-scroll]'))) return
      if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return
      event.preventDefault()
      move(index + (event.key === 'ArrowLeft' ? -1 : 1))
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [index, move, navigationLocked])

  const row = items[index]
  if (!row) return <p className="py-8 text-center text-sm text-slate-500">暂无题目</p>
  const rowTypeLabel = (item: ReaderRow) => subjectQuestionTypeLabel(
    paperSubject,
    item.question_type,
    questionTypeLabel(item.question_type),
    item.english_question_kind,
  )
  const rowReadingPassage = (item: ReaderRow) => (
    isEnglishSubject(paperSubject)
      ? normalizeEnglishReadingPassage(item.english_question_kind, item.english_reading_passage)
      : null
  )
  const types = [...new Set(items.map(rowTypeLabel))]
  const keyword = search.trim().toLowerCase()
  const matches = items.map((item, position) => ({ item, position })).filter(({ item }) => {
    if (filter && rowTypeLabel(item) !== filter) return false
    const number = String(item.question_no || item.source_order)
    const passage = rowReadingPassage(item)
    const searchable = `第${number}题 ${passage ? `${passage}篇 ` : ''}${item.stem_text}`.toLowerCase()
    return /^\d+$/.test(keyword) ? number === keyword : searchable.includes(keyword)
  })
  return <>
    <nav ref={nav} aria-label="卷内题目导航" className="flex items-center justify-between gap-1 py-3">
      <span className="hidden text-xs text-slate-500 sm:inline">全卷 {items.length} 题 · 可用 ← → 切换</span>
      <div className="flex w-full items-center justify-between gap-2 sm:w-auto">
        <button type="button" className={button} disabled={navigationLocked || index === 0} onClick={() => move(index - 1)}><ChevronLeft size={15} />上一题</button>
        <button type="button" className={button} disabled={navigationLocked} aria-label={`题目目录，当前第 ${index + 1} 题，共 ${items.length} 题`} aria-haspopup="dialog"
          onClick={() => { setSearch(''); setFilter(''); directory.current?.showModal() }}>
          <LayoutGrid size={15} /><strong className="ml-1 text-teal-700" aria-live="polite">{index + 1}</strong> / {items.length} <ChevronDown size={15} />
        </button>
        <button type="button" className={button} disabled={navigationLocked || index === items.length - 1} onClick={() => move(index + 1)}>下一题<ChevronRight size={15} /></button>
      </div>
    </nav>
    <dialog ref={directory} aria-label="题目目录" className="m-auto w-[min(32rem,94vw)] rounded-2xl bg-white p-4 text-slate-800 shadow-xl backdrop:bg-slate-900/30">
      <div className="mb-3 flex items-center justify-between"><strong>题目目录</strong>
        <button className="p-2" type="button" aria-label="关闭目录" onClick={() => directory.current?.close()}><X size={17} /></button>
      </div>
      <div className="mb-3 flex gap-2 text-sm">
        <input className="min-w-0 flex-1 rounded-lg border p-2" type="search" aria-label="搜索题号或题干" placeholder="搜索题号或题干" value={search} onChange={e => setSearch(e.target.value)} />
        <select className="max-w-32 rounded-lg border p-2" aria-label="筛选题型" value={filter} onChange={e => setFilter(e.target.value)}>
          <option value="">全部题型</option>{types.map(type => <option key={type}>{type}</option>)}
        </select>
      </div>
      <div className="max-h-[55dvh] overflow-auto text-sm">
        {!matches.length && <p className="p-4 text-center text-slate-500">没有匹配的题目</p>}
        {matches.map(({ item, position }) => {
          const readingPassage = rowReadingPassage(item)
          const englishGroup = resolveEnglishGroup({
            kind: item.english_question_kind,
            group: item.english_group,
            stemText: item.stem_text,
          })
          return (
            <button type="button" key={item.source_order} onClick={() => move(position)} aria-current={index === position}
              className="flex w-full items-center gap-3 rounded-lg px-3 py-3 text-left hover:bg-slate-50 aria-current:bg-teal-50 aria-current:text-teal-800">
              <strong className="shrink-0">第 {item.question_no || item.source_order} 题</strong>
              <span className="truncate">{englishGroup ? englishGroupDirectoryPreview(englishGroup) : item.stem_text}</span>
              <span className="ml-auto flex shrink-0 items-center gap-1.5 text-xs text-slate-500">
                {readingPassage ? <EnglishReadingPassageBadge passage={readingPassage} compact /> : null}
                <span>{rowTypeLabel(item)}</span>
              </span>
            </button>
          )
        })}
      </div>
    </dialog>
    <QuestionDetail
      questionId={row.question_id}
      fromPaperId={paperId}
      sourceOrder={String(row.source_order)}
      solutionSourceId={row.has_zjw_annotated_source ? row.solution_source_id ?? undefined : undefined}
      paperRow={row}
      paperTitle={paperTitle}
      paperSubject={paperSubject}
      onNavigationLockChange={setNavigationLocked}
      onQuestionEdited={async () => {
        try { await onRefresh?.() }
        catch { toast.error('题目已保存，试卷目录刷新失败，请刷新试卷') }
      }}
    />
  </>
}
