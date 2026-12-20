// 模块职责：只展示当前已验证用户的 saved 组卷分页，不缓存其他用户或旧页数据。

'use client'

import Link from 'next/link'
import { useEffect, useState, type ReactElement } from 'react'

import { listPapers } from '@/lib/api/paper-composer'

import { paperDate, totalActual, totalShortfall } from './CountTable'
import { composerErrorMessage, ComposerProtocolError, isComposerAccessError } from './errors'
import { conditionsSubject, isShanghaiComposerSubject, paperScopeBadge } from './subject'
import type { PaperListView } from './types'
import { isPaperList } from './validation'

interface SavedPaperListProps {
  ownerId: string
  onAccessError(error: unknown): void
}

export function SavedPaperList({ ownerId, onAccessError }: SavedPaperListProps): ReactElement {
  const [page, setPage] = useState(1)
  const [attempt, setAttempt] = useState(0)
  const [result, setResult] = useState<{ ownerId: string; view: PaperListView } | null>(null)
  const [failure, setFailure] = useState<{ ownerId: string; page: number; message: string } | null>(null)
  const pageSize = 20

  useEffect(() => {
    const controller = new AbortController()
    let active = true
    async function load() {
      setResult(null)
      setFailure(null)
      try {
        const response: unknown = await listPapers(page, pageSize, controller.signal)
        if (!active || controller.signal.aborted) return
        if (!isPaperList(response, page, pageSize)) throw new ComposerProtocolError('组卷列表格式异常，请重新加载。')
        setResult({ ownerId, view: response })
      } catch (error: unknown) {
        if (!active || controller.signal.aborted) return
        if (isComposerAccessError(error)) onAccessError(error)
        setFailure({ ownerId, page, message: composerErrorMessage(error, '列表加载失败，请稍后重试。') })
      }
    }
    void load()
    return () => { active = false; controller.abort() }
  }, [ownerId, page, attempt, onAccessError])

  const view = result?.ownerId === ownerId && result.view.page === page ? result.view : null
  const error = failure?.ownerId === ownerId && failure.page === page ? failure.message : null

  return (
    <section className="min-w-0 space-y-4 rounded-xl border border-slate-200 bg-white p-4 shadow-sm sm:p-6" aria-labelledby="my-composed-papers-heading">
      <div>
        <h2 id="my-composed-papers-heading" className="text-lg font-semibold text-slate-900">我的组卷</h2>
        <p className="mt-1 text-sm text-slate-500">仅当前创建者可见，保存后使用独立题目与配图快照。</p>
      </div>
      {error !== null ? (
        <div className="space-y-3">
          <p role="alert" className="rounded-lg bg-rose-50 p-3 text-sm text-rose-800">{error}</p>
          <button type="button" onClick={() => setAttempt((value) => value + 1)} className="rounded-lg border border-slate-300 px-4 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50">重试列表</button>
        </div>
      ) : view === null ? <p role="status" className="py-6 text-sm text-slate-500">正在加载我的组卷…</p> : (
        <>
          {view.items.length === 0 ? <p className="rounded-lg bg-slate-50 p-6 text-sm text-slate-500">暂无已保存的组卷。</p> : (
            <ul className="space-y-3" aria-label="已保存组卷">
              {view.items.map((paper) => {
                const isRollout = isShanghaiComposerSubject(conditionsSubject(paper.conditions))
                return (
                  <li key={paper.id} className="min-w-0 rounded-lg border border-slate-200 p-4">
                    <div className="flex flex-wrap items-center gap-2">
                      <Link href={`/paper-composer/${encodeURIComponent(paper.id)}`} className="break-words font-semibold text-indigo-700 underline-offset-4 hover:underline">{paper.title}</Link>
                      <span className={isRollout ? 'rounded-full bg-sky-50 px-2.5 py-0.5 text-xs font-medium text-sky-800' : 'rounded-full bg-slate-100 px-2.5 py-0.5 text-xs font-medium text-slate-700'}>
                        {paperScopeBadge(paper.conditions)}
                      </span>
                      {Array.isArray(paper.conditions.question_ids) ? (
                        <span className="rounded-full bg-indigo-50 px-2 py-0.5 text-xs font-medium text-indigo-700">手选题</span>
                      ) : null}
                    </div>
                    <p className="mt-2 text-sm text-slate-600">实际 {totalActual(paper.counts)} 题 · 缺口 {totalShortfall(paper.counts)} 题</p>
                    <p className="mt-1 text-xs text-slate-500">保存于 {paperDate(paper.saved_at)}</p>
                  </li>
                )
              })}
            </ul>
          )}
          <div className="flex flex-wrap items-center justify-between gap-3 border-t border-slate-100 pt-4 text-sm">
            <span className="text-slate-500">第 {page} 页，共 {view.total} 份</span>
            <div className="flex gap-2">
              <button type="button" disabled={page <= 1} onClick={() => setPage((value) => value - 1)} className="rounded-lg border border-slate-300 px-3 py-2 text-slate-700 hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-40">上一页</button>
              <button type="button" disabled={page * pageSize >= view.total} onClick={() => setPage((value) => value + 1)} className="rounded-lg border border-slate-300 px-3 py-2 text-slate-700 hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-40">下一页</button>
            </div>
          </div>
        </>
      )}
    </section>
  )
}
