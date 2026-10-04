// 模块职责：前端业务功能模块（frontend/src/features/questions/QuestionLibrary.tsx）。
/**
 * 模块职责：题目库列表页，支持筛选、分页、批量选择与删除。
 */

'use client'

import { useCallback, useEffect, useRef, useState } from 'react'

import { ConfirmDialog } from '@/components/ConfirmDialog'
import { Pagination } from '@/components/Pagination'
import type { QuestionDto, QuestionListParams } from '@/lib/api'
import { deleteQuestion, listQuestions } from '@/lib/api'
import { useCurrentUser } from '@/lib/auth/useCurrentUser'
import { toErrorView } from '@/lib/view-models/errors'
import { QuestionLibraryCard } from './QuestionLibraryCard'

interface DeleteOutcome {
  deleted: number
  paperCount: number
  failures: { id: string; number: number; reason: string }[]
}

/** 渲染题目库：筛选、分页、批量删除与删除结果反馈。 */
export function QuestionLibrary() {
  const [questions, setQuestions] = useState<QuestionDto[]>([])
  const [filters, setFilters] = useState<QuestionListParams>({})
  const [loading, setLoading] = useState(true)
  const [searching, setSearching] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [pagination, setPagination] = useState({ page: 1, pageSize: 20, total: 0 })
  const [selecting, setSelecting] = useState(false)
  const [selectedIds, setSelectedIds] = useState<string[]>([])
  const [pendingDelete, setPendingDelete] = useState<QuestionDto[]>([])
  const [deleting, setDeleting] = useState(false)
  const [outcome, setOutcome] = useState<DeleteOutcome | null>(null)
  const user = useCurrentUser()
  const admin = user.role === 'admin'
  const requestRef = useRef(0)
  const appliedFiltersRef = useRef<QuestionListParams>({})

  const load = useCallback(async (params: QuestionListParams, initial = false) => {
    const request = ++requestRef.current
    if (!initial) setSearching(true)
    setError(null)
    // 选择仅在当前页有效，不能把看不见的题目带进下一次操作。
    setSelectedIds([])
    try {
      const result = await listQuestions(params)
      if (request !== requestRef.current) return
      appliedFiltersRef.current = { ...params }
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

  const busy = loading || searching || deleting || pendingDelete.length > 0
  const selected = new Set(selectedIds)
  const selectedQuestions = questions.filter((question) => selected.has(question.id))
  const allOnPageSelected = questions.length > 0 && selectedQuestions.length === questions.length

  const search = async () => {
    if (busy) return
    setOutcome(null)
    await load({ ...filters, page: 1 })
  }

  const toggleSelectionMode = () => {
    if (busy) return
    setSelectedIds([])
    setOutcome(null)
    setSelecting((current) => !current)
  }

  const toggleSelection = (questionId: string) => {
    if (busy) return
    setSelectedIds((current) => current.includes(questionId)
      ? current.filter((id) => id !== questionId)
      : [...current, questionId])
  }

  const confirmDelete = async () => {
    if (!admin || !pendingDelete.length || deleting || loading || searching) return
    const targets = [...pendingDelete]
    const deletedIds = new Set<string>()
    const paperIds = new Set<string>()
    const failures: DeleteOutcome['failures'] = []
    setDeleting(true)
    setError(null)
    setOutcome(null)
    try {
      // 沿用单题删除权限与引用清理规则；一题失败不影响后续题目。
      for (const question of targets) {
        try {
          const result = await deleteQuestion(question.id)
          deletedIds.add(question.id)
          result.paper_ids.forEach((paperId) => paperIds.add(paperId))
          // 每题成功即移除卡片，后续删除或刷新失败也不能恢复已删除项。
          setQuestions((current) => current.filter((item) => item.id !== question.id))
        } catch (deleteError) {
          failures.push({ id: question.id, number: question.question_number, reason: toErrorView(deleteError).message })
        }
      }
      setOutcome({ deleted: deletedIds.size, paperCount: paperIds.size, failures })
      setPendingDelete([])
      const remaining = Math.max(pagination.total - deletedIds.size, 0)
      const lastPage = Math.max(Math.ceil(remaining / pagination.pageSize), 1)
      const nextPage = Math.min(pagination.page, lastPage)
      setPagination((current) => ({ ...current, page: nextPage, total: remaining }))
      // 翻页和删除刷新使用已提交的筛选，不应用输入框里尚未搜索的草稿。
      await load({ ...appliedFiltersRef.current, page: nextPage })
    } finally {
      setDeleting(false)
    }
  }

  return (
    <main className="mx-auto max-w-7xl space-y-5 p-4 sm:p-6 lg:p-8">
      <header className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-3xl font-semibold text-slate-950">题目库</h1>
          <p className="mt-2 text-sm text-slate-600">共享正式题库包含已入库和建议复核题目，点击卡片查看详情。</p>
        </div>
        <button
          type="button"
          aria-pressed={selecting}
          disabled={busy}
          onClick={toggleSelectionMode}
          className={`rounded-lg border px-4 py-2 text-sm font-medium disabled:opacity-50 ${selecting ? 'border-slate-400 bg-slate-100 text-slate-900' : 'border-slate-300 text-slate-700 hover:border-slate-400'}`}
        >
          {selecting ? '退出多选' : '多选'}
        </button>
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
            disabled={busy}
            onChange={(event) => setFilters({ ...filters, q: event.target.value })}
            className="rounded-lg border border-slate-300 px-3 py-2 text-slate-900"
            placeholder="输入题干关键词或编号"
          />
        </label>
        <label className="grid gap-1 text-sm text-slate-600">
          题型
          <select
            value={filters.question_type || ''}
            disabled={busy}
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
            disabled={busy}
            onChange={(event) => setFilters({ ...filters, quality_status: event.target.value })}
            className="rounded-lg border border-slate-300 px-3 py-2 text-slate-900"
          >
            <option value="">全部状态</option>
            <option value="active">已入库</option>
            <option value="provisional">建议复核</option>
          </select>
        </label>
        <button type="submit" disabled={busy} className="self-end rounded-lg bg-slate-950 px-4 py-2 text-sm font-medium text-white disabled:opacity-50">
          {searching ? '搜索中' : '搜索'}
        </button>
      </form>

      {selecting ? (
        <section aria-label="题目多选操作" className="flex flex-wrap items-center gap-3 rounded-xl border border-slate-200 bg-slate-50 px-4 py-3">
          <p role="status" className="text-sm font-medium text-slate-900">已选 {selectedQuestions.length} / 本页 {questions.length} 道</p>
          <button
            type="button"
            disabled={busy || !questions.length}
            onClick={() => setSelectedIds(allOnPageSelected ? [] : questions.map((question) => question.id))}
            className="rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-sm font-medium text-slate-700 disabled:opacity-50"
          >
            {allOnPageSelected ? '取消全选' : '全选本页'}
          </button>
          <button
            type="button"
            disabled={busy || !selectedQuestions.length}
            onClick={() => setSelectedIds([])}
            className="rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-sm font-medium text-slate-700 disabled:opacity-50"
          >
            清空选择
          </button>
          {admin ? (
            <button
              type="button"
              disabled={busy || !selectedQuestions.length}
              onClick={() => setPendingDelete(selectedQuestions)}
              className="ml-auto rounded-lg bg-red-600 px-4 py-2 text-sm font-medium text-white hover:bg-red-700 disabled:opacity-50"
            >
              {deleting ? '删除中' : `删除所选（${selectedQuestions.length}）`}
            </button>
          ) : null}
        </section>
      ) : null}

      {outcome ? (
        <section role="status" aria-label="删除结果" className={`rounded-lg px-4 py-3 text-sm ${outcome.failures.length ? 'bg-amber-50 text-amber-900' : 'bg-emerald-50 text-emerald-800'}`}>
          <p className="font-medium">已删除 {outcome.deleted} 道题目。</p>
          {outcome.paperCount > 0 ? <p className="mt-1">已从 {outcome.paperCount} 张试卷中移除，试卷本身仍保留。</p> : null}
          {outcome.failures.length ? (
            <>
              <p className="mt-2">{outcome.failures.length} 道题目未能删除：</p>
              <ul className="mt-1 list-disc space-y-1 pl-5">
                {outcome.failures.map((failure) => <li key={failure.id}>题目 {failure.number}：{failure.reason}</li>)}
              </ul>
            </>
          ) : null}
        </section>
      ) : null}
      {error ? <p role="alert" className="rounded-lg bg-red-50 px-4 py-3 text-sm text-red-700">{error}</p> : null}
      {loading ? (
        <div aria-label="正在加载题目" className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
          {[0, 1, 2].map((item) => <div key={item} className="h-48 animate-pulse rounded-xl bg-slate-200" />)}
        </div>
      ) : questions.length === 0 ? (
        <section className="rounded-xl border border-dashed border-slate-300 bg-white px-6 py-16 text-center">
          <h2 className="text-lg font-semibold text-slate-950">没有符合条件的题目</h2>
        </section>
      ) : (
        <section aria-label="题目列表" aria-busy={searching || deleting} className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
          {questions.map((question) => (
            <QuestionLibraryCard
              key={question.id}
              question={question}
              selecting={selecting}
              selected={selected.has(question.id)}
              disabled={busy}
              onToggle={() => toggleSelection(question.id)}
              onDelete={admin ? () => setPendingDelete([question]) : undefined}
            />
          ))}
        </section>
      )}
      <Pagination
        page={pagination.page}
        pageSize={pagination.pageSize}
        total={pagination.total}
        disabled={busy}
        onPageChange={(page) => void load({ ...appliedFiltersRef.current, page })}
      />
      <ConfirmDialog
        open={pendingDelete.length > 0}
        title={pendingDelete.length === 1 ? '删除这道题目？' : '删除所选题目？'}
        description={deleteDescription(pendingDelete)}
        confirmLabel={pendingDelete.length === 1 ? '确认删除题目' : '确认删除'}
        busyLabel="删除中"
        busy={deleting}
        danger
        onCancel={() => setPendingDelete([])}
        onConfirm={confirmDelete}
      />
    </main>
  )
}


function deleteDescription(questions: QuestionDto[]) {
  if (!questions.length) return ''
  if (questions.length === 1) {
    const count = questions[0].paper_count
    if (count <= 0) return '该题目当前未被任何试卷引用。此操作不可撤销。'
    return `该题目被 ${count} 份试卷引用，删除后会从这些试卷中移除。此操作不可撤销。`
  }
  const referencedCount = questions.filter((question) => question.paper_count > 0).length
  const references = referencedCount > 0
    ? `其中 ${referencedCount} 道题目被试卷引用，删除后会从相关试卷中移除，不会删除试卷本身。`
    : '这些题目当前未被任何试卷引用。'
  return `将删除这 ${questions.length} 道题目。${references}此操作不可撤销。`
}
