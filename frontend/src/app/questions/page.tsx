'use client'

import React, { useCallback, useEffect, useMemo, useState } from 'react'
import Link from 'next/link'
import LatexRenderer from '@/components/LatexRenderer'
import { searchQuestions, getQuestionDetail, type QuestionDetail, type QuestionSummary } from '@/lib/api'

type ViewMode = 'cards' | 'table'

const TYPE_LABEL: Record<string, string> = {
  choice: '选择题',
  fill_blank: '填空题',
  subjective: '解答题',
  proof: '证明题',
}

function highlightText(text: string, keyword: string): React.ReactNode {
  const trimmed = keyword.trim()
  if (!trimmed) return text

  const escaped = trimmed.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
  const keywordPattern = new RegExp(`(${escaped})`, 'gi')
  const normalizedKeyword = trimmed.toLocaleLowerCase()

  return text.split(keywordPattern).map((part, index) => {
    if (part.toLocaleLowerCase() !== normalizedKeyword) return part
    return <mark key={`${part}-${index}`} className="rounded bg-yellow-200 px-1">{part}</mark>
  })
}

function FieldBlock({ label, children }: { label: string; children: React.ReactNode }) {
  return <div className="rounded-2xl border bg-white p-4"><p className="mb-2 text-xs font-semibold uppercase tracking-wide text-slate-400">{label}</p><div className="text-sm text-slate-800">{children}</div></div>
}

export default function QuestionsPage() {
  const [query, setQuery] = useState('')
  const [subject, setSubject] = useState('')
  const [questionType, setQuestionType] = useState('')
  const [hasAnswer, setHasAnswer] = useState('')
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(100)
  const [total, setTotal] = useState(0)
  const [results, setResults] = useState<QuestionSummary[]>([])
  const [details, setDetails] = useState<Record<string, QuestionDetail>>({})
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [loading, setLoading] = useState(false)
  const [viewMode, setViewMode] = useState<ViewMode>('cards')
  const [expanded, setExpanded] = useState<Set<string>>(new Set())

  const doSearch = useCallback(async (nextPage = page) => {
    setLoading(true)
    try {
      const res = await searchQuestions({ q: query, subject, question_type: questionType, has_answer: hasAnswer === '' ? undefined : hasAnswer === 'true', page: nextPage, page_size: pageSize })
      setResults(res.items)
      setTotal(res.total)
      setPage(res.page)
      const detailPairs = await Promise.allSettled(res.items.map(async (item) => [item.question_id, await getQuestionDetail(item.question_id)] as const))
      const detailMap: Record<string, QuestionDetail> = {}
      detailPairs.forEach((pair) => { if (pair.status === 'fulfilled') detailMap[pair.value[0]] = pair.value[1] })
      setDetails(detailMap)
      setSelectedId(res.items[0]?.question_id ?? null)
    } finally {
      setLoading(false)
    }
  }, [hasAnswer, page, pageSize, query, questionType, subject])

  useEffect(() => {
    const timer = window.setTimeout(() => {
      void doSearch(1)
    }, 0)
    return () => window.clearTimeout(timer)
  }, [doSearch]) // initial full database browse

  const selected = selectedId ? details[selectedId] : null
  const facets = useMemo(() => {
    const byType = new Map<string, number>()
    const bySubject = new Map<string, number>()
    results.forEach((item) => {
      byType.set(item.question_type, (byType.get(item.question_type) || 0) + 1)
      bySubject.set(item.subject, (bySubject.get(item.subject) || 0) + 1)
    })
    return { byType, bySubject, withAnswer: results.filter((item) => Boolean(item.answer_text)).length }
  }, [results])

  const toggleExpanded = (id: string) => setExpanded((prev) => { const next = new Set(prev); if (next.has(id)) next.delete(id); else next.add(id); return next })

  return (
    <main className="min-h-screen bg-slate-50 p-8">
      <div className="mx-auto max-w-7xl space-y-6">
        <header className="flex flex-wrap items-end justify-between gap-4">
          <div>
            <p className="text-sm font-semibold text-blue-600">Question Bank Explorer</p>
            <h1 className="text-3xl font-bold text-slate-950">题库浏览</h1>
            <p className="mt-2 text-slate-600">默认拉取数据库题库内容，并补充详情接口数据，完整展示题干、选项、答案、解析、来源、质量状态和版本信息。</p>
          </div>
          <Link href="/" className="rounded-full border bg-white px-4 py-2 text-sm text-blue-700 hover:bg-blue-50">← 返回上传页</Link>
        </header>

        <section className="grid gap-4 md:grid-cols-4">
          <div className="rounded-2xl bg-white p-5 shadow-sm"><p className="text-sm text-slate-500">当前结果</p><p className="mt-2 text-2xl font-bold">{total}</p></div>
          <div className="rounded-2xl bg-white p-5 shadow-sm"><p className="text-sm text-slate-500">本页有答案</p><p className="mt-2 text-2xl font-bold">{facets.withAnswer}</p></div>
          <div className="rounded-2xl bg-white p-5 shadow-sm"><p className="text-sm text-slate-500">题型分布</p><p className="mt-2 text-sm text-slate-700">{Array.from(facets.byType).map(([k, v]) => `${TYPE_LABEL[k] || k} ${v}`).join(' · ') || '-'}</p></div>
          <div className="rounded-2xl bg-white p-5 shadow-sm"><p className="text-sm text-slate-500">学科分布</p><p className="mt-2 text-sm text-slate-700">{Array.from(facets.bySubject).map(([k, v]) => `${k} ${v}`).join(' · ') || '-'}</p></div>
        </section>

        <form onSubmit={(e) => { e.preventDefault(); void doSearch(1) }} className="rounded-3xl bg-white p-4 shadow-sm">
          <div className="grid gap-3 lg:grid-cols-[1fr_140px_140px_140px_120px_120px]">
            <input value={query} onChange={(e) => setQuery(e.target.value)} placeholder="搜索关键词..." className="rounded-xl border px-4 py-2" />
            <select value={subject} onChange={(e) => setSubject(e.target.value)} className="rounded-xl border px-3 py-2"><option value="">全部学科</option><option value="math">数学</option><option value="physics">物理</option><option value="chemistry">化学</option></select>
            <select value={questionType} onChange={(e) => setQuestionType(e.target.value)} className="rounded-xl border px-3 py-2"><option value="">全部题型</option><option value="choice">选择题</option><option value="fill_blank">填空题</option><option value="subjective">解答题</option><option value="proof">证明题</option></select>
            <select value={hasAnswer} onChange={(e) => setHasAnswer(e.target.value)} className="rounded-xl border px-3 py-2"><option value="">答案不限</option><option value="true">有答案</option><option value="false">无答案</option></select>
            <select value={pageSize} onChange={(e) => setPageSize(Number(e.target.value))} className="rounded-xl border px-3 py-2"><option value={20}>20/页</option><option value={50}>50/页</option><option value={100}>100/页</option></select>
            <button type="submit" className="rounded-xl bg-blue-600 px-5 py-2 font-medium text-white hover:bg-blue-700">搜索</button>
          </div>
          <div className="mt-3 flex flex-wrap gap-2 text-sm"><button type="button" onClick={() => setViewMode('cards')} className={`rounded-full px-3 py-1 ${viewMode === 'cards' ? 'bg-blue-600 text-white' : 'bg-slate-100'}`}>卡片视图</button><button type="button" onClick={() => setViewMode('table')} className={`rounded-full px-3 py-1 ${viewMode === 'table' ? 'bg-blue-600 text-white' : 'bg-slate-100'}`}>表格视图</button><button type="button" onClick={() => { setQuery(''); setSubject(''); setQuestionType(''); setHasAnswer(''); void doSearch(1) }} className="rounded-full bg-slate-100 px-3 py-1">重置筛选</button></div>
        </form>

        <div className="grid gap-6 xl:grid-cols-[1.2fr_0.8fr]">
          <section className="space-y-4">
            <div className="text-sm text-slate-500">{loading ? '加载数据库内容中...' : `共 ${total} 条结果；已加载 ${Object.keys(details).length} 条详情`}</div>
            {viewMode === 'table' ? <div className="overflow-hidden rounded-2xl border bg-white"><table className="w-full text-left text-sm"><thead className="bg-slate-100 text-slate-500"><tr><th className="p-3">题型</th><th className="p-3">题干</th><th className="p-3">答案</th><th className="p-3">版本</th></tr></thead><tbody>{results.map((q) => <tr key={q.question_id} onClick={() => setSelectedId(q.question_id)} className="cursor-pointer border-t hover:bg-blue-50"><td className="p-3">{TYPE_LABEL[q.question_type] || q.question_type}</td><td className="p-3"><LatexRenderer text={q.stem_text} /></td><td className="p-3">{q.answer_text || '-'}</td><td className="p-3">{details[q.question_id]?.version ?? '-'}</td></tr>)}</tbody></table></div> : results.map((q) => {
              const detail = details[q.question_id]
              const isExpanded = expanded.has(q.question_id)
              return <article key={q.question_id} className={`rounded-2xl border bg-white p-5 shadow-sm transition hover:shadow-md ${selectedId === q.question_id ? 'ring-2 ring-blue-400' : ''}`}>
                <div className="flex flex-wrap items-center justify-between gap-3"><div className="flex flex-wrap gap-2"><span className="rounded-full bg-blue-100 px-2 py-1 text-xs text-blue-800">{TYPE_LABEL[q.question_type] || q.question_type}</span><span className="rounded-full bg-slate-100 px-2 py-1 text-xs text-slate-600">{q.subject}</span>{detail?.quality_status && <span className="rounded-full bg-emerald-100 px-2 py-1 text-xs text-emerald-700">{detail.quality_status}</span>}</div><button onClick={() => setSelectedId(q.question_id)} className="text-sm text-blue-700 hover:underline">查看完整详情</button></div>
                <div className="mt-3 text-slate-900">{q.stem_highlight ? <span dangerouslySetInnerHTML={{ __html: q.stem_highlight }} /> : <span>{highlightText(q.stem_text, query)}</span>}</div>
                {q.answer_text && <div className="mt-3 text-sm text-slate-600"><span className="font-medium">答案: </span><LatexRenderer text={q.answer_text} /></div>}
                <button onClick={() => toggleExpanded(q.question_id)} className="mt-3 text-sm text-blue-700 hover:underline">{isExpanded ? '收起扩展信息' : '展开选项/解析/来源'}</button>
                {isExpanded && <div className="mt-4 grid gap-3 md:grid-cols-2"><FieldBlock label="选项">{detail?.options_json ? Object.entries(detail.options_json).map(([key, value]) => <p key={key}>{key}. {value}</p>) : '-'}</FieldBlock><FieldBlock label="解析">{detail?.solution_text ? <LatexRenderer text={detail.solution_text} /> : '-'}</FieldBlock><FieldBlock label="来源">文件 {q.source_file_id || '-'}<br />草稿 {detail?.source_draft_id || '-'}</FieldBlock><FieldBlock label="审计">版本 {detail?.version ?? '-'}<br />更新 {detail?.updated_at ? new Date(detail.updated_at).toLocaleString() : '-'}</FieldBlock></div>}
              </article>
            })}
            {total > pageSize && <div className="flex justify-center gap-2 pt-4"><button onClick={() => void doSearch(Math.max(1, page - 1))} disabled={page <= 1} className="rounded-lg border bg-white px-3 py-1 disabled:opacity-50">上一页</button><span className="px-3 py-1 text-sm">第 {page} 页</span><button onClick={() => void doSearch(page + 1)} disabled={page * pageSize >= total} className="rounded-lg border bg-white px-3 py-1 disabled:opacity-50">下一页</button></div>}
          </section>

          <aside className="sticky top-8 h-fit rounded-3xl border bg-white p-6 shadow-sm">
            <h2 className="text-xl font-semibold">完整详情面板</h2>
            {selected ? <div className="mt-4 space-y-3"><FieldBlock label="题干"><LatexRenderer text={selected.stem_text} /></FieldBlock><FieldBlock label="答案">{selected.answer_text ? <LatexRenderer text={selected.answer_text} /> : '-'}</FieldBlock><FieldBlock label="解析">{selected.solution_text ? <LatexRenderer text={selected.solution_text} /> : '-'}</FieldBlock><FieldBlock label="选项 JSON"><pre className="overflow-auto text-xs">{JSON.stringify(selected.options_json || {}, null, 2)}</pre></FieldBlock><FieldBlock label="元数据"><pre className="overflow-auto text-xs">{JSON.stringify({ question_id: selected.question_id, subject: selected.subject, stage: selected.stage, grade: selected.grade, license_type: selected.license_type, source_pages: selected.source_pages, source_bbox: selected.source_bbox, figures: selected.figures, formulas: selected.formulas, version: selected.version, created_at: selected.created_at, updated_at: selected.updated_at }, null, 2)}</pre></FieldBlock></div> : <p className="mt-4 text-sm text-slate-500">请选择一道题查看数据库完整内容。</p>}
          </aside>
        </div>
      </div>
    </main>
  )
}
