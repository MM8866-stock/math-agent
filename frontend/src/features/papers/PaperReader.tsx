'use client'

import { ChevronDown, ChevronLeft, ChevronRight, LayoutGrid, X } from 'lucide-react'
import { useCallback, useEffect, useRef, useState } from 'react'
import { toast } from 'sonner'
import { questionTypeLabel } from '@/lib/view-models/questions'
import { PaperReadingCard } from './PaperReadingCard'
import { PaperGeneration } from './PaperGeneration'
import type { ReaderRow } from './PaperReaderTypes'
import { usePaperReadingData } from './usePaperReadingData'

interface Props {
  items: ReaderRow[]
  paperId: string
  paperTitle: string
  detailHref: (item: ReaderRow) => string
  onRefresh?: () => Promise<void>
}

const button = 'inline-flex min-h-9 items-center justify-center gap-1 rounded-lg border border-slate-200 bg-white px-3 text-sm font-medium text-slate-700 enabled:hover:border-teal-600 enabled:hover:text-teal-800 disabled:opacity-40'

export function PaperReader({ items, paperId, paperTitle, detailHref, onRefresh }: Props) {
  const [revision, setRevision] = useState(0)
  const [index, setIndex] = useState(() => {
    const order = new URLSearchParams(window.location.search).get('order')
    return Math.max(0, items.findIndex(item => String(item.source_order) === order))
  })
  const nav = useRef<HTMLElement>(null)
  const directory = useRef<HTMLDialogElement>(null)
  const [search, setSearch] = useState('')
  const [filter, setFilter] = useState('')
  const move = useCallback((next: number) => {
    if (!items[next]) return
    directory.current?.close()
    setIndex(next)
    const url = new URL(window.location.href)
    url.searchParams.set('order', String(items[next].source_order))
    url.hash = ''
    window.history.replaceState(null, '', url)
    nav.current?.scrollIntoView?.({ block: 'nearest' })
  }, [items])

  useEffect(() => {
    function onKey(event: KeyboardEvent) {
      if (event.defaultPrevented || event.ctrlKey || event.metaKey || event.altKey || event.shiftKey || event.isComposing) return
      if (document.querySelector('dialog[open], [role="dialog"], [role="alertdialog"]')) return
      if (event.target instanceof HTMLElement && (event.target.isContentEditable || event.target.closest('input, select, textarea, [role=tablist]'))) return
      if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return
      event.preventDefault()
      move(index + (event.key === 'ArrowLeft' ? -1 : 1))
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [index, move])

  const row = items[index]
  if (!row) return <p className="py-8 text-center text-sm text-slate-500">暂无题目</p>
  const types = [...new Set(items.map(item => questionTypeLabel(item.question_type)))]
  const keyword = search.trim().toLowerCase()
  const matches = items.map((item, position) => ({ item, position })).filter(({ item }) => {
    if (filter && questionTypeLabel(item.question_type) !== filter) return false
    const number = String(item.question_no || item.source_order)
    return /^\d+$/.test(keyword) ? number === keyword : `第${number}题 ${item.stem_text}`.toLowerCase().includes(keyword)
  })
  return <>
    <nav ref={nav} aria-label="卷内题目导航" className="flex items-center justify-between gap-1 py-3">
      <span className="hidden text-xs text-slate-500 sm:inline">全卷 {items.length} 题 · 可用 ← → 切换</span>
      <div className="flex w-full items-center justify-between gap-2 sm:w-auto">
        <button type="button" className={button} disabled={index === 0} onClick={() => move(index - 1)}><ChevronLeft size={15} />上一题</button>
        <button type="button" className={button} aria-label={`题目目录，当前第 ${index + 1} 题，共 ${items.length} 题`} aria-haspopup="dialog"
          onClick={() => { setSearch(''); setFilter(''); directory.current?.showModal() }}>
          <LayoutGrid size={15} /><strong className="ml-1 text-teal-700" aria-live="polite">{index + 1}</strong> / {items.length} <ChevronDown size={15} />
        </button>
        <button type="button" className={button} disabled={index === items.length - 1} onClick={() => move(index + 1)}>下一题<ChevronRight size={15} /></button>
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
        {matches.map(({ item, position }) => (
          <button type="button" key={item.source_order} onClick={() => move(position)} aria-current={index === position}
            className="flex w-full items-center gap-3 rounded-lg px-3 py-3 text-left hover:bg-slate-50 aria-current:bg-teal-50 aria-current:text-teal-800">
            <strong className="shrink-0">第 {item.question_no || item.source_order} 题</strong>
            <span className="truncate">{item.stem_text}</span>
            <span className="ml-auto shrink-0 text-xs text-slate-500">{questionTypeLabel(item.question_type)}</span>
          </button>
        ))}
      </div>
    </dialog>
    <ReadingSession key={`${row.question_id}:${row.source_order}:${revision}`} row={row} paperId={paperId} paperTitle={paperTitle} detailHref={detailHref(row)}
      onRefresh={async () => {
        try {
          await onRefresh?.()
          setRevision(value => value + 1)
        } catch { toast.error('题目更新后未能重新加载，请刷新试卷') }
      }} />
  </>
}

function ReadingSession(props: { row: ReaderRow; paperId: string; paperTitle: string; detailHref: string; onRefresh: () => Promise<void> }) {
  const [action, setAction] = useState<'solution' | 'metadata' | null>(null)
  const data = usePaperReadingData(props.row, props.paperId)
  return <>
    {action && <PaperGeneration key={action} row={props.row} kind={action} onClose={changed => {
      setAction(null)
      if (changed) void props.onRefresh()
    }} />}
    <PaperReadingCard {...props} data={data} onGenerate={setAction} />
  </>
}
