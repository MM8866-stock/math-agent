// 模块职责：前端业务功能模块（frontend/src/features/papers/PaperLibrary.tsx）。
/**
 * 模块职责：试卷库列表页，支持搜索、分页、批量选择与批量删除。
 */

'use client'

import { FileText, Plus, Search, Trash2 } from 'lucide-react'
import Link from 'next/link'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'

import { ConfirmDialog } from '@/components/ConfirmDialog'
import { FloatingBatchBar } from '@/components/FloatingBatchBar'
import { Pagination } from '@/components/Pagination'
import { CardGridSkeleton } from '@/components/Skeleton'
import type { PaperDeletionResultDto, PaperDto } from '@/lib/api'
import { deletePapers, listPapers } from '@/lib/api'
import { useCurrentUser } from '@/lib/auth/useCurrentUser'
import { describeErrorCode, toErrorView } from '@/lib/view-models/errors'
import { toPaperView } from '@/lib/view-models/papers'



// 删除失败时优先给出可行动的原因；未登记的错误码回落到全局文案。
const failureReasons: Record<string, string> = {
  RESOURCE_IN_USE: '图片还被其他试卷的题目使用，删掉这张卷那些题会丢图',
  RESULT_IS_CURRENT: '当前生效结果不允许删除',
  RESOURCE_NOT_FOUND: '试卷已不存在',
}

function failureReason(result: PaperDeletionResultDto): string {
  if (!result.code) return result.message || '未知原因'
  return failureReasons[result.code] || describeErrorCode(result.code, result.message || '未知原因')
}

interface DeleteOutcome {
  deleted: number
  failures: { title: string; reason: string }[]
}

/** 渲染试卷库：搜索、分页、批量删除与删除结果反馈。 */
export function PaperLibrary() {
  const currentUser = useCurrentUser()
  const isAdmin = currentUser.role === 'admin'
  const [papers, setPapers] = useState<PaperDto[]>([])
  const [query, setQuery] = useState('')
  const [loading, setLoading] = useState(true)
  const [searching, setSearching] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [pagination, setPagination] = useState({ page: 1, pageSize: 20, total: 0 })
  // 选择只在当前页有效：翻页或重新搜索会清空，避免删掉看不见的试卷。
  const [selecting, setSelecting] = useState(false)
  const [selectedIds, setSelectedIds] = useState<string[]>([])
  const [confirming, setConfirming] = useState(false)
  const [deleting, setDeleting] = useState(false)
  const [outcome, setOutcome] = useState<DeleteOutcome | null>(null)
  const requestRef = useRef(0)

  const load = useCallback(async (q: string, page: number, initial = false) => {
    const request = ++requestRef.current
    if (!initial) setSearching(true)
    setError(null)
    setSelectedIds([])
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

  const selected = useMemo(() => new Set(selectedIds), [selectedIds])
  const allOnPageSelected = papers.length > 0 && selectedIds.length === papers.length

  const toggleSelection = (paperId: string) => {
    setSelectedIds((current) =>
      current.includes(paperId)
        ? current.filter((item) => item !== paperId)
        : [...current, paperId],
    )
  }

  const toggleSelectAllOnPage = () => {
    setSelectedIds(allOnPageSelected ? [] : papers.map((paper) => paper.id))
  }

  const toggleSelectionMode = () => {
    setOutcome(null)
    setSelectedIds([])
    setSelecting((current) => !current)
  }

  const removeSelected = async () => {
    const targetIds = [...selectedIds]
    if (!targetIds.length) return
    const titles = new Map(papers.map((paper) => [paper.id, paper.paper_title]))
    setDeleting(true)
    setError(null)
    setOutcome(null)
    try {
      const result = await deletePapers(targetIds)
      setOutcome({
        deleted: result.deleted_count,
        failures: result.results
          .filter((item) => item.status !== 'deleted')
          .map((item) => ({
            title: titles.get(item.paper_id) || '未知试卷',
            reason: failureReason(item),
          })),
      })
      setConfirming(false)
      // 整页被删空时退回上一页，否则停在当前页。
      const remains = papers.length - result.deleted_count
      const targetPage = remains <= 0 && pagination.page > 1 ? pagination.page - 1 : pagination.page
      await load(query, targetPage)
    } catch (deleteError) {
      setError(toErrorView(deleteError).message)
    } finally {
      setDeleting(false)
    }
  }

  return (
    <main className="mx-auto max-w-7xl space-y-6 p-4 sm:p-6 lg:p-8">
      <header className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <div className="flex items-center gap-2">
            <span className="inline-flex items-center rounded-md bg-indigo-50 px-2 py-0.5 text-xs font-medium text-indigo-700 ring-1 ring-inset ring-indigo-700/10">
              试卷资产
            </span>
          </div>
          <h1 className="mt-1 text-2xl font-bold tracking-tight text-slate-900 sm:text-3xl">试卷库</h1>
          <p className="mt-1.5 text-sm text-slate-500">
            集中管理试卷元数据、题目归属与版本快照。
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2.5">
          {isAdmin ? (
            <button
              type="button"
              onClick={toggleSelectionMode}
              className={`inline-flex items-center gap-1.5 rounded-xl border px-3.5 py-2 text-sm font-medium transition-all ${
                selecting
                  ? 'border-indigo-300 bg-indigo-50 text-indigo-700'
                  : 'border-slate-300 bg-white text-slate-700 shadow-2xs hover:bg-slate-50'
              }`}
            >
              <Trash2 className="size-4" />
              {selecting ? '退出批量删除' : '批量删除'}
            </button>
          ) : null}
          <Link
            href="/imports"
            className="inline-flex items-center gap-2 rounded-xl bg-gradient-to-r from-slate-900 to-indigo-950 px-4 py-2 text-sm font-medium text-white shadow-sm transition-all hover:from-slate-800 hover:to-indigo-900 active:scale-95"
          >
            <Plus className="size-4" />
            新建导入
          </Link>
        </div>
      </header>

      <form
        onSubmit={(event) => {
          event.preventDefault()
          void search()
        }}
        className="card-elevated flex gap-2.5 rounded-xl border border-slate-200/80 bg-white p-3.5"
      >
        <label className="sr-only" htmlFor="paper-search">搜索试卷</label>
        <div className="relative min-w-0 flex-1">
          <Search className="pointer-events-none absolute left-3 top-1/2 size-4 -translate-y-1/2 text-slate-400" />
          <input
            id="paper-search"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="搜索试卷标题、来源标题或文件名"
            className="w-full rounded-lg border border-slate-300 bg-slate-50/50 py-2 pl-9 pr-3 text-sm text-slate-900 outline-none transition-colors placeholder:text-slate-400 focus:border-indigo-500 focus:bg-white focus:ring-2 focus:ring-indigo-500/20"
          />
        </div>
        <button
          type="submit"
          disabled={searching}
          className="inline-flex items-center gap-1.5 rounded-lg bg-slate-900 px-4 py-2 text-sm font-medium text-white shadow-xs transition-all hover:bg-slate-800 active:scale-95 disabled:opacity-50"
        >
          {searching ? '搜索中' : '搜索'}
        </button>
      </form>

      {selecting ? (
        <section aria-label="批量删除操作" className="card-elevated flex flex-wrap items-center gap-3 rounded-xl border border-rose-200/80 bg-rose-50/70 p-4">
          <p className="text-sm font-medium text-rose-900">
            已选 {selectedIds.length} / 本页 {papers.length} 张
          </p>
          <button
            type="button"
            onClick={toggleSelectAllOnPage}
            disabled={!papers.length || deleting}
            className="rounded-lg border border-rose-300 bg-white px-3 py-1.5 text-sm font-medium text-rose-800 shadow-2xs hover:bg-rose-50 disabled:opacity-50"
          >
            {allOnPageSelected ? '取消全选' : '全选本页'}
          </button>
          <button
            type="button"
            onClick={() => setSelectedIds([])}
            disabled={!selectedIds.length || deleting}
            className="rounded-lg border border-rose-300 bg-white px-3 py-1.5 text-sm font-medium text-rose-800 shadow-2xs hover:bg-rose-50 disabled:opacity-50"
          >
            清空选择
          </button>
          <button
            type="button"
            onClick={() => setConfirming(true)}
            disabled={!selectedIds.length || deleting}
            className="ml-auto inline-flex items-center gap-1.5 rounded-lg bg-rose-600 px-4 py-2 text-sm font-medium text-white shadow-xs transition-all hover:bg-rose-700 active:scale-95 disabled:opacity-50"
          >
            <Trash2 className="size-3.5" />
            {deleting ? '删除中' : `删除所选（${selectedIds.length}）`}
          </button>
        </section>
      ) : null}

      {error ? <p role="alert" className="rounded-xl border border-rose-200 bg-rose-50/80 px-4 py-3 text-sm text-rose-700 shadow-2xs">{error}</p> : null}
      {outcome ? (
        <section
          role="status"
          aria-label="删除结果"
          className={`rounded-xl border px-4 py-3 text-sm shadow-2xs ${outcome.failures.length ? 'border-amber-200 bg-amber-50/80 text-amber-900' : 'border-emerald-200 bg-emerald-50/80 text-emerald-800'}`}
        >
          <p className="font-medium">已删除 {outcome.deleted} 张试卷。</p>
          {outcome.failures.length ? (
            <>
              <p className="mt-2">{outcome.failures.length} 张未能删除：</p>
              <ul className="mt-1 list-disc space-y-1 pl-5">
                {outcome.failures.map((failure) => (
                  <li key={failure.title}>{failure.title}：{failure.reason}</li>
                ))}
              </ul>
            </>
          ) : null}
        </section>
      ) : null}

      {loading ? (
        <CardGridSkeleton aria-label="正在加载试卷" count={6} />
      ) : papers.length === 0 ? (
        <section className="card-elevated rounded-2xl border border-dashed border-slate-300 bg-white px-6 py-16 text-center">
          <div className="mx-auto flex size-12 items-center justify-center rounded-xl bg-slate-100 text-slate-400">
            <FileText className="size-6" />
          </div>
          <h2 className="mt-3 text-lg font-semibold text-slate-900">还没有试卷</h2>
          <p className="mt-1 text-sm text-slate-500">在导入中心提交解析任务后，完成的试卷会收录在这里。</p>
        </section>
      ) : (
        <section aria-label="试卷列表" className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
          {papers.map((paper) => {
            const view = toPaperView(paper)
            const body = (
              <>
                <div className="flex items-start gap-3">
                  <div className="flex size-9 shrink-0 items-center justify-center rounded-lg bg-indigo-50 text-indigo-600">
                    <FileText className="size-5" />
                  </div>
                  <div className="min-w-0 flex-1">
                    <h2 className="font-semibold text-slate-900 line-clamp-2 leading-snug">{view.title}</h2>
                  </div>
                </div>
                <div className="mt-4 flex flex-wrap items-center gap-1.5 text-xs">
                  <span className="rounded-md bg-slate-100 px-2 py-0.5 font-medium text-slate-600">
                    {view.sourceProviderLabel}
                  </span>
                  {view.sourceLabel ? (
                    <span className="rounded-md bg-slate-100 px-2 py-0.5 text-slate-600">
                      {view.sourceLabel}
                    </span>
                  ) : null}
                  <span className="ml-auto rounded-md bg-indigo-50 px-2 py-0.5 font-medium text-indigo-700">
                    {view.questionCountLabel}
                  </span>
                </div>
              </>
            )
            if (!selecting) {
              return (
                <Link
                  key={view.id}
                  href={`/papers/${view.id}`}
                  className="card-elevated group rounded-xl border border-slate-200/80 bg-white p-5 transition-all duration-200 hover:-translate-y-0.5 hover:border-indigo-200 hover:shadow-md"
                >
                  {body}
                </Link>
              )
            }
            const isSelected = selected.has(view.id)
            return (
              <label
                key={view.id}
                className={`card-elevated flex cursor-pointer items-start gap-3 rounded-xl border p-5 transition-all ${
                  isSelected
                    ? 'border-rose-400 bg-rose-50/20 ring-2 ring-rose-200/50'
                    : 'border-slate-200/80 bg-white hover:border-slate-300'
                }`}
              >
                <input
                  type="checkbox"
                  checked={isSelected}
                  onChange={() => toggleSelection(view.id)}
                  className="mt-1 size-4 shrink-0 rounded border-slate-300 text-rose-600 focus:ring-rose-500"
                  aria-label={`选择试卷 ${view.title}`}
                />
                <span className="min-w-0 flex-1">{body}</span>
              </label>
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

      <ConfirmDialog
        open={confirming}
        title="删除所选试卷？"
        description={`将删除这 ${selectedIds.length} 张试卷，以及只属于它们的题目和图片。别的试卷还在用的题目会留下来。删了不能恢复。`}
        confirmLabel="确认删除"
        busyLabel="删除中"
        busy={deleting}
        danger
        onCancel={() => setConfirming(false)}
        onConfirm={removeSelected}
      />

      <FloatingBatchBar
        selectedCount={selectedIds.length}
        itemLabel="张试卷"
        onClearSelection={() => setSelectedIds([])}
        disabled={deleting}
      >
        <button
          type="button"
          aria-label="悬浮删除所选"
          disabled={!selectedIds.length || deleting}
          onClick={() => setConfirming(true)}
          className="inline-flex items-center gap-1.5 rounded-xl bg-rose-600 px-3.5 py-1.5 text-xs font-semibold text-white shadow-xs transition-all hover:bg-rose-500 active:scale-95 disabled:opacity-50"
        >
          <Trash2 className="size-3.5" />
          <span>{deleting ? '删除中...' : '删除试卷'}</span>
        </button>
      </FloatingBatchBar>
    </main>
  )
}
