'use client'

import Link from 'next/link'
import { useCallback, useEffect, useRef, useState } from 'react'

import { Pagination } from '@/components/Pagination'
import type { PaperDto } from '@/lib/api'
import { listPapers } from '@/lib/api'
import { toErrorView } from '@/lib/view-models/errors'
import { toPaperView } from '@/lib/view-models/papers'


export function PaperLibrary() {
  const [papers, setPapers] = useState<PaperDto[]>([])
  const [query, setQuery] = useState('')
  const [loading, setLoading] = useState(true)
  const [searching, setSearching] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [pagination, setPagination] = useState({ page: 1, pageSize: 20, total: 0 })
  const requestRef = useRef(0)

  const load = useCallback(async (q: string, page: number, initial = false) => {
    const request = ++requestRef.current
    if (!initial) setSearching(true)
    setError(null)
    try {
      const result = await listPapers({ q, page })
      if (request !== requestRef.current) return
      setPapers(result.items)
      setPagination({ page: result.page, pageSize: result.page_size, total: result.total })
    } catch (loadError) {
      if (request === requestRef.current) setError(toErrorView(loadError).message)
    } finally {
      if (request === requestRef.current) {
        setLoading(false)
        setSearching(false)
      }
    }
  }, [])

  useEffect(() => {
    const timer = window.setTimeout(() => void load('', 1, true), 0)
    return () => {
      window.clearTimeout(timer)
      requestRef.current += 1
    }
  }, [load])

  const search = async () => {
    await load(query, 1)
  }

  return (
    <main className="mx-auto max-w-7xl space-y-5 p-4 sm:p-6 lg:p-8">
      <header className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-3xl font-semibold text-slate-950">试卷库</h1>
          <p className="mt-2 text-sm text-slate-600">管理整张试卷的信息、题目关系和历史处理结果。</p>
        </div>
        <Link href="/imports" className="rounded-lg bg-slate-950 px-4 py-2 text-sm font-medium text-white hover:bg-slate-800">
          新建导入
        </Link>
      </header>

      <form
        onSubmit={(event) => {
          event.preventDefault()
          void search()
        }}
        className="flex gap-2 rounded-xl border border-slate-200 bg-white p-4"
      >
        <label className="sr-only" htmlFor="paper-search">搜索试卷</label>
        <input
          id="paper-search"
          value={query}
          onChange={(event) => setQuery(event.target.value)}
          placeholder="搜索试卷标题、来源标题或文件名"
          className="min-w-0 flex-1 rounded-lg border border-slate-300 px-3 py-2 text-sm"
        />
        <button type="submit" disabled={searching} className="rounded-lg border border-slate-300 px-4 py-2 text-sm font-medium disabled:opacity-50">
          {searching ? '搜索中' : '搜索'}
        </button>
      </form>

      {error ? <p role="alert" className="rounded-lg bg-red-50 px-4 py-3 text-sm text-red-700">{error}</p> : null}
      {loading ? (
        <div aria-label="正在加载试卷" className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
          {[0, 1, 2].map((item) => <div key={item} className="h-36 animate-pulse rounded-xl bg-slate-200" />)}
        </div>
      ) : papers.length === 0 ? (
        <section className="rounded-xl border border-dashed border-slate-300 bg-white px-6 py-16 text-center">
          <h2 className="text-lg font-semibold text-slate-950">还没有试卷</h2>
          <p className="mt-2 text-sm text-slate-500">导入完成后，试卷会显示在这里。</p>
        </section>
      ) : (
        <section aria-label="试卷列表" className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
          {papers.map((paper) => {
            const view = toPaperView(paper)
            return (
              <Link key={view.id} href={`/papers/${view.id}`} className="rounded-xl border border-slate-200 bg-white p-5 hover:border-slate-400 hover:shadow-sm">
                <h2 className="font-semibold text-slate-950">{view.title}</h2>
                <div className="mt-3 flex flex-wrap gap-2 text-xs text-slate-500">
                  <span>{view.sourceProviderLabel}</span>
                  {view.sourceLabel ? <span>{view.sourceLabel}</span> : null}
                  <span>{view.questionCountLabel}</span>
                </div>
              </Link>
            )
          })}
        </section>
      )}
      <Pagination
        page={pagination.page}
        pageSize={pagination.pageSize}
        total={pagination.total}
        disabled={searching}
        onPageChange={(page) => void load(query, page)}
      />
    </main>
  )
}
