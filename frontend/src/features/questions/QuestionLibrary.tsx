'use client'

import Link from 'next/link'
import { useCallback, useEffect, useRef, useState } from 'react'

import { ConfirmDialog } from '@/components/ConfirmDialog'
import { Pagination } from '@/components/Pagination'
import { QuestionContent } from '@/components/QuestionContent'
import type { QuestionDto, QuestionListParams } from '@/lib/api'
import { deleteQuestion, listQuestions } from '@/lib/api'
import { useCurrentUser } from '@/lib/auth/useCurrentUser'
import { toErrorView } from '@/lib/view-models/errors'
import { toQuestionView } from '@/lib/view-models/questions'

export function QuestionLibrary() {
  const [questions, setQuestions] = useState<QuestionDto[]>([])
  const [filters, setFilters] = useState<QuestionListParams>({})
  const [loading, setLoading] = useState(true)
  const [searching, setSearching] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [pagination, setPagination] = useState({ page: 1, pageSize: 20, total: 0 })
  const [pendingDelete, setPendingDelete] = useState<QuestionDto | null>(null)
  const [deleting, setDeleting] = useState(false)
  const [notice, setNotice] = useState<string | null>(null)
  const user = useCurrentUser()
  const admin = user.role === 'admin'
  const requestRef = useRef(0)

  const load = useCallback(async (params: QuestionListParams, initial = false) => {
    const request = ++requestRef.current
    if (!initial) setSearching(true)
    setError(null)
    try {
      const result = await listQuestions(params)
      if (request !== requestRef.current) return
      setQuestions(result.items)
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
    const timer = window.setTimeout(() => void load({}, true), 0)
    return () => {
      window.clearTimeout(timer)
      requestRef.current += 1
    }
  }, [load])

  const search = async () => {
    const nextFilters = { ...filters, page: 1 }
    setFilters(nextFilters)
    await load(nextFilters)
  }

  const confirmDelete = async () => {
    if (!pendingDelete) return
    setDeleting(true)
    setError(null)
    setNotice(null)
    try {
      const result = await deleteQuestion(pendingDelete.id)
      setNotice(
        result.detached_papers > 0
          ? `题目已删除，并从 ${result.detached_papers} 份试卷中移除。`
          : '题目已删除。',
      )
      setPendingDelete(null)
      // 删除当前页最后一条时要回退到最后一个有效页，否则列表会空着而前页仍有数据。
      const remaining = Math.max(pagination.total - 1, 0)
      const lastPage = Math.max(Math.ceil(remaining / pagination.pageSize), 1)
      const nextPage = Math.min(pagination.page, lastPage)
      const nextFilters = { ...filters, page: nextPage }
      setFilters(nextFilters)
      await load(nextFilters)
    } catch (deleteError) {
      setError(toErrorView(deleteError).message)
      setPendingDelete(null)
    } finally {
      setDeleting(false)
    }
  }

  return (
    <main className="mx-auto max-w-7xl space-y-5 p-4 sm:p-6 lg:p-8">
      <header>
        <h1 className="text-3xl font-semibold text-slate-950">题目库</h1>
        <p className="mt-2 text-sm text-slate-600">共享正式题库包含已入库和建议复核题目。</p>
      </header>

      <form
        onSubmit={(event) => {
          event.preventDefault()
          void search()
        }}
        className="grid gap-3 rounded-xl border border-slate-200 bg-white p-4 md:grid-cols-[1fr_160px_160px_auto]"
      >
        <label className="grid gap-1 text-sm text-slate-600">
          题干或题目编号
          <input
            value={filters.q || ''}
            onChange={(event) => setFilters({ ...filters, q: event.target.value })}
            className="rounded-lg border border-slate-300 px-3 py-2 text-slate-900"
            placeholder="输入题干关键词或编号"
          />
        </label>
        <label className="grid gap-1 text-sm text-slate-600">
          题型
          <select
            value={filters.question_type || ''}
            onChange={(event) => setFilters({ ...filters, question_type: event.target.value })}
            className="rounded-lg border border-slate-300 px-3 py-2 text-slate-900"
          >
            <option value="">全部题型</option>
            <option value="choice">选择题</option>
            <option value="fill_blank">填空题</option>
            <option value="subjective">解答题</option>
            <option value="proof">证明题</option>
          </select>
        </label>
        <label className="grid gap-1 text-sm text-slate-600">
          状态
          <select
            value={filters.quality_status || ''}
            onChange={(event) => setFilters({ ...filters, quality_status: event.target.value })}
            className="rounded-lg border border-slate-300 px-3 py-2 text-slate-900"
          >
            <option value="">全部状态</option>
            <option value="active">已入库</option>
            <option value="provisional">建议复核</option>
          </select>
        </label>
        <button type="submit" disabled={searching} className="self-end rounded-lg bg-slate-950 px-4 py-2 text-sm font-medium text-white disabled:opacity-50">
          {searching ? '搜索中' : '搜索'}
        </button>
      </form>

      {notice ? (
        <p role="status" className="rounded-lg bg-emerald-50 px-4 py-3 text-sm text-emerald-700">{notice}</p>
      ) : null}
      {error ? <p role="alert" className="rounded-lg bg-red-50 px-4 py-3 text-sm text-red-700">{error}</p> : null}
      {loading ? (
        <div aria-label="正在加载题目" className="space-y-3">
          {[0, 1, 2].map((item) => <div key={item} className="h-32 animate-pulse rounded-xl bg-slate-200" />)}
        </div>
      ) : questions.length === 0 ? (
        <section className="rounded-xl border border-dashed border-slate-300 bg-white px-6 py-16 text-center">
          <h2 className="text-lg font-semibold text-slate-950">没有符合条件的题目</h2>
        </section>
      ) : (
        <section aria-label="题目列表" className="space-y-3">
          {questions.map((question) => {
            const view = toQuestionView(question)
            return (
              <div
                key={view.id}
                className="flex flex-wrap items-stretch gap-3 rounded-xl border border-slate-200 bg-white p-5 hover:border-slate-400 hover:shadow-sm"
              >
                <Link href={`/questions/${view.id}`} className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-2 text-xs text-slate-500">
                    <span className="rounded-full bg-slate-100 px-2 py-1 text-slate-700">{view.typeLabel}</span>
                    <span>{view.status.label}</span>
                    <span>{view.paperCountLabel}</span>
                  </div>
                  <div className="mt-3 font-semibold leading-7 text-slate-950">
                    <QuestionContent text={view.stemPreview} className="max-h-28 overflow-hidden" />
                  </div>
                  <p className="mt-3 text-xs text-slate-400">{view.numberLabel}</p>
                </Link>
                {admin ? (
                  <button
                    type="button"
                    onClick={() => setPendingDelete(question)}
                    className="self-start rounded-lg border border-red-200 px-3 py-2 text-sm font-medium text-red-700 hover:bg-red-50"
                  >
                    删除题目
                  </button>
                ) : null}
              </div>
            )
          })}
        </section>
      )}
      <Pagination
        page={pagination.page}
        pageSize={pagination.pageSize}
        total={pagination.total}
        disabled={searching}
        onPageChange={(page) => {
          const nextFilters = { ...filters, page }
          setFilters(nextFilters)
          void load(nextFilters)
        }}
      />
      <ConfirmDialog
        open={pendingDelete !== null}
        title="删除这道题目？"
        description={deleteDescription(pendingDelete)}
        confirmLabel="确认删除题目"
        busyLabel="删除中"
        busy={deleting}
        danger
        onCancel={() => setPendingDelete(null)}
        onConfirm={confirmDelete}
      />
    </main>
  )
}


function deleteDescription(question: QuestionDto | null) {
  if (!question) return ''
  const count = question.paper_count
  if (count <= 0) return '该题目当前未被任何试卷引用。此操作不可撤销。'
  return `该题目被 ${count} 份试卷引用，删除后会从这些试卷中移除。此操作不可撤销。`
}
