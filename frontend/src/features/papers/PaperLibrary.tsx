// 模块职责：前端业务功能模块（frontend/src/features/papers/PaperLibrary.tsx）。
/**
 * 模块职责：试卷库列表页，支持搜索、分页、批量选择与批量删除。
 */

'use client'

import Link from 'next/link'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'

import { ConfirmDialog } from '@/components/ConfirmDialog'
import { Pagination } from '@/components/Pagination'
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
    <main className="mx-auto max-w-7xl space-y-5 p-4 sm:p-6 lg:p-8">
      <header className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-3xl font-semibold text-slate-950">试卷库</h1>
          <p className="mt-2 text-sm text-slate-600">管理整张试卷的信息、题目关系和历史处理结果。</p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {isAdmin ? (
            <button
              type="button"
              onClick={toggleSelectionMode}
              className={`rounded-lg border px-4 py-2 text-sm font-medium ${selecting ? 'border-slate-400 bg-slate-100 text-slate-900' : 'border-slate-300 text-slate-700 hover:border-slate-400'}`}
            >
              {selecting ? '退出批量删除' : '批量删除'}
            </button>
          ) : null}
          <Link href="/imports" className="rounded-lg bg-slate-950 px-4 py-2 text-sm font-medium text-white hover:bg-slate-800">
            新建导入
          </Link>
        </div>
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

      {selecting ? (
        <section aria-label="批量删除操作" className="flex flex-wrap items-center gap-3 rounded-xl border border-red-200 bg-red-50 px-4 py-3">
          <p className="text-sm font-medium text-red-900">
            已选 {selectedIds.length} / 本页 {papers.length} 张
          </p>
          <button
            type="button"
            onClick={toggleSelectAllOnPage}
            disabled={!papers.length || deleting}
            className="rounded-lg border border-red-300 bg-white px-3 py-1.5 text-sm font-medium text-red-800 disabled:opacity-50"
          >
            {allOnPageSelected ? '取消全选' : '全选本页'}
          </button>
          <button
            type="button"
            onClick={() => setSelectedIds([])}
            disabled={!selectedIds.length || deleting}
            className="rounded-lg border border-red-300 bg-white px-3 py-1.5 text-sm font-medium text-red-800 disabled:opacity-50"
          >
            清空选择
          </button>
          <button
            type="button"
            onClick={() => setConfirming(true)}
            disabled={!selectedIds.length || deleting}
            className="ml-auto rounded-lg bg-red-600 px-4 py-2 text-sm font-medium text-white hover:bg-red-700 disabled:opacity-50"
          >
            {deleting ? '删除中' : `删除所选（${selectedIds.length}）`}
          </button>
        </section>
      ) : null}

      {error ? <p role="alert" className="rounded-lg bg-red-50 px-4 py-3 text-sm text-red-700">{error}</p> : null}
      {outcome ? (
        <section
          role="status"
          aria-label="删除结果"
          className={`rounded-lg px-4 py-3 text-sm ${outcome.failures.length ? 'bg-amber-50 text-amber-900' : 'bg-emerald-50 text-emerald-800'}`}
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
            const body = (
              <>
                <h2 className="font-semibold text-slate-950">{view.title}</h2>
                <div className="mt-3 flex flex-wrap gap-2 text-xs text-slate-500">
                  <span>{view.sourceProviderLabel}</span>
                  {view.sourceLabel ? <span>{view.sourceLabel}</span> : null}
                  <span>{view.questionCountLabel}</span>
                </div>
              </>
            )
            if (!selecting) {
              return (
                <Link key={view.id} href={`/papers/${view.id}`} className="rounded-xl border border-slate-200 bg-white p-5 hover:border-slate-400 hover:shadow-sm">
                  {body}
                </Link>
              )
            }
            const isSelected = selected.has(view.id)
            return (
              <label
                key={view.id}
                className={`flex cursor-pointer items-start gap-3 rounded-xl border bg-white p-5 ${isSelected ? 'border-red-400 ring-1 ring-red-200' : 'border-slate-200 hover:border-slate-400'}`}
              >
                <input
                  type="checkbox"
                  checked={isSelected}
                  onChange={() => toggleSelection(view.id)}
                  className="mt-1 size-4 shrink-0"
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
    </main>
  )
}
