// 模块职责：前端业务功能模块（frontend/src/features/questions/QuestionLibrary.tsx）。
/**
 * 模块职责：题目库列表页，支持筛选、分页、批量选择与删除。
 */

'use client'

import { CheckSquare, HelpCircle, Search, Trash2 } from 'lucide-react'
import Link from 'next/link'
import { useCallback, useEffect, useId, useRef, useState } from 'react'

import { ConfirmDialog } from '@/components/ConfirmDialog'
import { FloatingBatchBar } from '@/components/FloatingBatchBar'
import { LibrarySortHeader } from '@/components/LibrarySortHeader'
import { Pagination } from '@/components/Pagination'
import { TableSkeleton } from '@/components/Skeleton'
import type { ProcessingStatus, QuestionDto, QuestionListParams, QuestionMetadataState, QuestionTextStatus } from '@/lib/api'
import { deleteQuestion, listQuestions } from '@/lib/api'
import { useCurrentUser } from '@/lib/auth/useCurrentUser'
import { toErrorView } from '@/lib/view-models/errors'
import { DEFAULT_LIBRARY_SORT, toLibrarySort, type LibrarySort } from '@/lib/view-models/library'
import { QUESTION_LIST_COLUMNS, QuestionLibraryCard } from './QuestionLibraryCard'
import { MetadataBatchActions } from './MetadataBatchActions'
import { PROCESSING_LABELS } from '@/lib/view-models/question-processing'

const DRAFT_FILTER_KEYS = [
  'q', 'question_type', 'quality_status', 'processing_status', 'search_mode', 'source_title',
  'answer_text_status', 'solution_text_status', 'knowledge_state', 'difficulty_state',
] as const
interface FineFilterOption<Value extends string> {
  value: Value
  label: string
}
const TEXT_STATUS_OPTIONS: readonly FineFilterOption<QuestionTextStatus>[] = [
  { value: 'present', label: '有正文' },
  { value: 'missing', label: '无正文' },
]
const METADATA_STATE_OPTIONS: readonly FineFilterOption<QuestionMetadataState>[] = [
  { value: 'confirmed_current', label: '已确认（当前有效）' },
  { value: 'pending_review', label: '待人工复核' },
  { value: 'stale', label: '已过期' },
  { value: 'unrecorded', label: '未记录' },
]
const FILTER_CONTROL_CLASS = 'w-full min-w-0 rounded-lg border border-slate-300 bg-slate-50/50 px-3 py-2 text-sm text-slate-900 outline-none transition-colors focus:border-indigo-500 focus:bg-white focus:ring-2 focus:ring-indigo-500/20 disabled:opacity-50'

function draftFilterValue(filters: QuestionListParams, key: typeof DRAFT_FILTER_KEYS[number]) {
  if (key === 'source_title') return filters.source_title?.trim() ?? ''
  return filters[key] || (key === 'search_mode' ? 'keyword' : '')
}

interface DeleteOutcome {
  deleted: number
  paperCount: number
  failures: { id: string; number: number; reason: string }[]
}

function parseQuestionLibraryInitial(): { filters: QuestionListParams; params: QuestionListParams; sort: LibrarySort } {
  if (typeof window === 'undefined') {
    return { filters: {}, params: { ...DEFAULT_LIBRARY_SORT, page: 1 }, sort: DEFAULT_LIBRARY_SORT }
  }
  const sp = new URLSearchParams(window.location.search)
  const filters: QuestionListParams = {}
  const q = sp.get('q')?.trim()
  if (q) filters.q = q
  const sourceTitle = sp.get('source_title')?.trim()
  if (sourceTitle) filters.source_title = sourceTitle
  const questionType = sp.get('question_type')
  if (questionType) filters.question_type = questionType
  const qualityStatus = sp.get('quality_status')
  if (qualityStatus) filters.quality_status = qualityStatus
  const processingStatus = sp.get('processing_status') as ProcessingStatus | null
  if (processingStatus && processingStatus in PROCESSING_LABELS) filters.processing_status = processingStatus
  const searchMode = sp.get('search_mode')
  if (searchMode === 'semantic' || searchMode === 'keyword') filters.search_mode = searchMode
  const answerStatus = sp.get('answer_text_status')
  if (answerStatus === 'present' || answerStatus === 'missing') filters.answer_text_status = answerStatus
  const solutionStatus = sp.get('solution_text_status')
  if (solutionStatus === 'present' || solutionStatus === 'missing') filters.solution_text_status = solutionStatus
  const knowledgeState = sp.get('knowledge_state')
  if (METADATA_STATE_OPTIONS.some((item) => item.value === knowledgeState)) {
    filters.knowledge_state = knowledgeState as QuestionMetadataState
  }
  const difficultyState = sp.get('difficulty_state')
  if (METADATA_STATE_OPTIONS.some((item) => item.value === difficultyState)) {
    filters.difficulty_state = difficultyState as QuestionMetadataState
  }
  const sort = toLibrarySort({
    sort_by: sp.get('sort_by') === 'name' ? 'name' : 'created_at',
    sort_order: sp.get('sort_order') === 'asc' ? 'asc' : 'desc',
  })
  const rawPage = Number(sp.get('page'))
  const page = Number.isInteger(rawPage) && rawPage > 1 ? rawPage : 1
  return {
    filters,
    params: { ...filters, ...sort, page },
    sort,
  }
}

function syncQuestionLibraryUrl(params: QuestionListParams) {
  if (typeof window === 'undefined') return
  try {
    const url = new URL(window.location.href)
    const setOrDelete = (key: string, value: string | undefined) => {
      if (value) url.searchParams.set(key, value)
      else url.searchParams.delete(key)
    }
    setOrDelete('q', params.q?.trim() || undefined)
    setOrDelete('source_title', params.source_title?.trim() || undefined)
    setOrDelete('question_type', params.question_type || undefined)
    setOrDelete('quality_status', params.quality_status || undefined)
    setOrDelete('processing_status', params.processing_status || undefined)
    setOrDelete('search_mode', params.search_mode && params.search_mode !== 'keyword' ? params.search_mode : undefined)
    setOrDelete('answer_text_status', params.answer_text_status || undefined)
    setOrDelete('solution_text_status', params.solution_text_status || undefined)
    setOrDelete('knowledge_state', params.knowledge_state || undefined)
    setOrDelete('difficulty_state', params.difficulty_state || undefined)
    setOrDelete('sort_by', params.sort_by && params.sort_by !== DEFAULT_LIBRARY_SORT.sort_by ? params.sort_by : undefined)
    setOrDelete('sort_order', params.sort_order && params.sort_order !== DEFAULT_LIBRARY_SORT.sort_order ? params.sort_order : undefined)
    setOrDelete('page', params.page && params.page > 1 ? String(params.page) : undefined)
    window.history.replaceState(window.history.state, '', `${url.pathname}${url.search}${url.hash}`)
  } catch {
    // 忽略受限历史 API 环境
  }
}

/** 渲染题目库：筛选、分页、批量删除与删除结果反馈。 */
export function QuestionLibrary() {
  const [initialState] = useState(parseQuestionLibraryInitial)
  const [questions, setQuestions] = useState<QuestionDto[]>([])
  const [filters, setFilters] = useState<QuestionListParams>(initialState.filters)
  const [appliedFilters, setAppliedFilters] = useState<QuestionListParams>(initialState.params)
  const [sort, setSort] = useState<LibrarySort>(initialState.sort)
  const [hasLoaded, setHasLoaded] = useState(false)
  const [listError, setListError] = useState<string | null>(null)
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
  const appliedFiltersRef = useRef<QuestionListParams>(initialState.params)
  const fineFilterHintId = useId()

  const load = useCallback(async (params: QuestionListParams, initial = false) => {
    const request = ++requestRef.current
    if (!initial) setSearching(true)
    setError(null)
    setListError(null)
    // 选择仅在当前页有效，不能把看不见的题目带进下一次操作。
    setSelectedIds([])
    try {
      const result = await listQuestions(params)
      if (request !== requestRef.current) return
      const nextApplied = { ...params, page: result.page, page_size: result.page_size }
      appliedFiltersRef.current = nextApplied
      setAppliedFilters(nextApplied)
      setSort(toLibrarySort(params))
      setQuestions(result.items)
      setPagination({ page: result.page, pageSize: result.page_size, total: result.total })
      setHasLoaded(true)
      if (!initial) syncQuestionLibraryUrl(nextApplied)
    } catch (loadError) {
      if (request !== requestRef.current) return
      setListError(toErrorView(loadError).message)
      setSort(toLibrarySort(appliedFiltersRef.current))
    } finally {
      if (request === requestRef.current) {
        setLoading(false)
        setSearching(false)
      }
    }
  }, [])

  useEffect(() => {
    const timer = window.setTimeout(() => void load(appliedFiltersRef.current, true), 0)
    return () => {
      window.clearTimeout(timer)
      requestRef.current += 1
    }
  }, [load])

  const busy = loading || searching || deleting || pendingDelete.length > 0
  const selected = new Set(selectedIds)
  const selectedQuestions = questions.filter((question) => selected.has(question.id))
  const allOnPageSelected = questions.length > 0 && selectedQuestions.length === questions.length

  const hasDraftChanges = DRAFT_FILTER_KEYS.some(
    (key) => draftFilterValue(filters, key) !== draftFilterValue(appliedFilters, key),
  )
  const hasAppliedFilters = DRAFT_FILTER_KEYS.some(
    (key) => draftFilterValue(appliedFilters, key) !== draftFilterValue({}, key),
  )

  const search = async () => {
    if (busy) return
    setOutcome(null)
    await load({ ...filters, source_title: filters.source_title?.trim() || undefined, ...toLibrarySort(appliedFiltersRef.current), page: 1 })
  }

  const resetFilters = () => {
    if (busy) return
    setFilters({})
    if (!hasAppliedFilters && pagination.page === 1) return
    setOutcome(null)
    void load({ ...toLibrarySort(appliedFiltersRef.current), page: 1 })
  }

  const changeSort = (nextSort: LibrarySort) => {
    if (busy) return
    setSort(nextSort)
    setOutcome(null)
    // 排序立即查询，但不应用尚未点击搜索的筛选草稿。
    void load({ ...appliedFiltersRef.current, ...nextSort, page: 1 })
  }

  const clearSelection = () => { if (!busy) setSelectedIds([]) }

  const requestDelete = (targets: QuestionDto[]) => {
    if (!busy && admin && targets.length) setPendingDelete(targets)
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
    <main className="mx-auto max-w-7xl space-y-6 p-4 sm:p-6 lg:p-8">
      <header className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <div className="flex items-center gap-2">
            <span className="inline-flex items-center rounded-md bg-indigo-50 px-2 py-0.5 text-xs font-medium text-indigo-700 ring-1 ring-inset ring-indigo-700/10">
              题库索引
            </span>
          </div>
          <h1 className="mt-1 text-2xl font-bold tracking-tight text-slate-900 sm:text-3xl">题目库</h1>
          <p className="mt-1.5 text-sm text-slate-500">
            支持公式与题干检索、多维度题型状态筛选、引用关系与批量管理。
          </p>
        </div>
        <button
          type="button"
          aria-pressed={selecting}
          disabled={busy}
          onClick={toggleSelectionMode}
          className={`inline-flex items-center gap-1.5 rounded-xl border px-3.5 py-2 text-sm font-medium transition-all disabled:opacity-50 ${
            selecting
              ? 'border-indigo-300 bg-indigo-50 text-indigo-700'
              : 'border-slate-300 bg-white text-slate-700 shadow-2xs hover:bg-slate-50'
          }`}
        >
          <CheckSquare className="size-4" />
          {selecting ? '退出多选' : '多选'}
        </button>
      </header>

      <form
        onSubmit={(event) => {
          event.preventDefault()
          void search()
        }}
        className="card-elevated grid min-w-0 gap-4 rounded-xl border border-slate-200/80 bg-white p-4"
      >
        <div className="grid min-w-0 gap-3 sm:grid-cols-2 xl:grid-cols-[minmax(0,2fr)_repeat(4,minmax(0,1fr))]">
          <label className="grid min-w-0 gap-1.5 text-xs font-medium text-slate-600">
            题干、知识与方法
            <div className="relative min-w-0">
              <Search aria-hidden="true" className="pointer-events-none absolute left-3 top-1/2 size-4 -translate-y-1/2 text-slate-400" />
              <input
                value={filters.q || ''}
                disabled={busy}
                onChange={(event) => setFilters({ ...filters, q: event.target.value })}
                className="w-full rounded-lg border border-slate-300 bg-slate-50/50 py-2 pl-9 pr-3 text-sm text-slate-900 outline-none transition-colors placeholder:text-slate-400 focus:border-indigo-500 focus:bg-white focus:ring-2 focus:ring-indigo-500/20"
                placeholder={filters.search_mode === 'semantic' ? '描述要找的题意或解题方法' : '输入题干、知识点或方法关键词'}
              />
            </div>
          </label>
          <label className="grid min-w-0 gap-1.5 text-xs font-medium text-slate-600">
            检索模式
            <select aria-label="检索模式" value={filters.search_mode || 'keyword'} disabled={busy} onChange={(event) => setFilters({ ...filters, search_mode: event.target.value as 'keyword' | 'semantic' })} className={FILTER_CONTROL_CLASS}>
              <option value="keyword">关键词</option><option value="semantic">语义（独立向量）</option>
            </select>
          </label>
          <label className="grid min-w-0 gap-1.5 text-xs font-medium text-slate-600">
            初加工状态
            <select aria-label="初加工状态" value={filters.processing_status || ''} disabled={busy} onChange={(event) => setFilters({ ...filters, processing_status: event.target.value as ProcessingStatus | '' })} className={FILTER_CONTROL_CLASS}>
              <option value="">全部加工状态</option>{Object.entries(PROCESSING_LABELS).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
            </select>
          </label>
          <label className="grid min-w-0 gap-1.5 text-xs font-medium text-slate-600">
            题型
            <select
              value={filters.question_type || ''}
              disabled={busy}
              onChange={(event) => setFilters({ ...filters, question_type: event.target.value })}
              className={FILTER_CONTROL_CLASS}
            >
              <option value="">全部题型</option>
              <option value="choice">选择题</option>
              <option value="fill_blank">填空题</option>
              <option value="subjective">解答题</option>
              <option value="proof">证明题</option>
            </select>
          </label>
          <label className="grid min-w-0 gap-1.5 text-xs font-medium text-slate-600">
            状态
            <select
              value={filters.quality_status || ''}
              disabled={busy}
              onChange={(event) => setFilters({ ...filters, quality_status: event.target.value })}
              className={FILTER_CONTROL_CLASS}
            >
              <option value="">全部状态</option>
              <option value="active">已入库</option>
              <option value="provisional">建议复核</option>
            </select>
          </label>
        </div>

        <fieldset className="min-w-0 border-t border-slate-200" aria-describedby={fineFilterHintId} disabled={busy}>
          <legend className="pr-2 text-sm font-medium text-slate-900">细筛选</legend>
          <p id={fineFilterHintId} className="mt-2 text-xs leading-5 text-slate-500">答案与解析仅检查库内正文是否有非空白文字，不检查配图，也不判断原卷是否提供答案或解析。</p>
          <div className="mt-2 grid min-w-0 gap-3 sm:grid-cols-2 xl:grid-cols-[minmax(0,2fr)_repeat(4,minmax(0,1fr))]">
            <label className="grid min-w-0 gap-1.5 text-xs font-medium text-slate-600">
              来源标题
              <input
                value={filters.source_title ?? ''}
                maxLength={120}
                onChange={(event) => setFilters({ ...filters, source_title: event.target.value })}
                className={`${FILTER_CONTROL_CLASS} placeholder:text-slate-400`}
                placeholder="输入试卷标题片段"
              />
            </label>
            <FineFilterSelect label="答案正文" options={TEXT_STATUS_OPTIONS} value={filters.answer_text_status} onChange={(answer_text_status) => setFilters({ ...filters, answer_text_status })} />
            <FineFilterSelect label="解析正文" options={TEXT_STATUS_OPTIONS} value={filters.solution_text_status} onChange={(solution_text_status) => setFilters({ ...filters, solution_text_status })} />
            <FineFilterSelect label="知识点状态" options={METADATA_STATE_OPTIONS} value={filters.knowledge_state} onChange={(knowledge_state) => setFilters({ ...filters, knowledge_state })} />
            <FineFilterSelect label="难度状态" options={METADATA_STATE_OPTIONS} value={filters.difficulty_state} onChange={(difficulty_state) => setFilters({ ...filters, difficulty_state })} />
          </div>
        </fieldset>

        <div className="flex flex-wrap items-center gap-2">
          <button
            type="submit"
            disabled={busy}
            className="inline-flex items-center gap-1.5 rounded-lg bg-slate-900 px-4 py-2 text-sm font-medium text-white shadow-xs transition-all hover:bg-slate-800 active:scale-95 disabled:opacity-50"
          >
            {searching ? '搜索中' : '搜索'}
          </button>
          <button
            type="button"
            onClick={resetFilters}
            disabled={busy || (!hasAppliedFilters && !hasDraftChanges && !filters.source_title && pagination.page === 1)}
            className="rounded-lg border border-slate-300 bg-white px-4 py-2 text-sm font-medium text-slate-700 shadow-2xs hover:bg-slate-50 disabled:opacity-50"
          >
            重置筛选
          </button>
        </div>
      </form>

      <div className="min-w-0 text-xs leading-5 text-slate-500">
        <p>{hasLoaded ? `共 ${pagination.total} 道题目 · ${appliedFilters.search_mode === 'semantic' ? '语义检索（按相似度排序）' : '关键词检索'}` : loading || searching ? '正在获取题目列表' : '尚未加载题目列表'}</p>
        <p className="mt-1">关键词覆盖原题与有效特征卡；语义检索仅查当前独立向量空间，始终按相似度排序，模型或索引不可用会明确报错，不会自动回退。</p>
        <p role="status" className={hasDraftChanges ? 'mt-1 text-amber-700' : undefined}>
          {hasDraftChanges ? '筛选有未应用的修改，点击“搜索”后生效；翻页和排序仅使用已应用条件。' : null}
        </p>
      </div>

      {selecting ? (
        <section aria-label="题目多选操作" className="card-elevated flex flex-wrap items-center gap-3 rounded-xl border border-slate-200/80 bg-slate-50/80 p-4">
          <p role="status" className="text-sm font-medium text-slate-900">已选 {selectedQuestions.length} / 本页 {questions.length} 道</p>
          <button
            type="button"
            disabled={busy || !questions.length}
            onClick={() => { if (!busy) setSelectedIds(allOnPageSelected ? [] : questions.map((question) => question.id)) }}
            className="rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-sm font-medium text-slate-700 shadow-2xs hover:bg-slate-50 disabled:opacity-50"
          >
            {allOnPageSelected ? '取消全选' : '全选本页'}
          </button>
          <button
            type="button"
            disabled={busy || !selectedQuestions.length}
            onClick={clearSelection}
            className="rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-sm font-medium text-slate-700 shadow-2xs hover:bg-slate-50 disabled:opacity-50"
          >
            清空选择
          </button>
          {admin ? (
            <button
              type="button"
              disabled={busy || !selectedQuestions.length}
              onClick={() => requestDelete(selectedQuestions)}
              className="ml-auto inline-flex items-center gap-1.5 rounded-lg bg-rose-600 px-4 py-2 text-sm font-medium text-white shadow-xs transition-all hover:bg-rose-700 active:scale-95 disabled:opacity-50"
            >
              <Trash2 className="size-3.5" />
              {deleting ? '删除中' : `删除所选（${selectedQuestions.length}）`}
            </button>
          ) : null}
        </section>
      ) : null}
      {selecting ? <MetadataBatchActions questions={selectedQuestions} disabled={busy} /> : null}

      {outcome ? (
        <section role="status" aria-label="删除结果" className={`rounded-xl border px-4 py-3 text-sm shadow-2xs ${outcome.failures.length ? 'border-amber-200 bg-amber-50/80 text-amber-900' : 'border-emerald-200 bg-emerald-50/80 text-emerald-800'}`}>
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
      {error ? <p role="alert" className="rounded-xl border border-rose-200 bg-rose-50/80 px-4 py-3 text-sm text-rose-700 shadow-2xs">{error}</p> : null}
      {listError ? (
        <div role="alert" className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-rose-200 bg-rose-50/80 px-4 py-3 text-sm text-rose-700">
          <p>列表未更新：{listError}。{hasLoaded ? '仍显示上次成功加载的结果（已删除项已移除）。' : '尚未加载到题目列表。'}</p>
          <button type="button" disabled={busy} onClick={() => { if (!busy) void load({ ...appliedFiltersRef.current, page: pagination.page }) }} className="rounded-lg border border-rose-300 px-3 py-1.5 font-medium disabled:opacity-50">重试当前列表</button>
        </div>
      ) : null}
      <section aria-label="题目列表" aria-busy={loading || searching || deleting} className="card-elevated min-w-0 overflow-hidden rounded-xl border border-slate-200/80 bg-white">
        <div className={`flex flex-wrap items-center justify-between gap-x-4 border-b border-slate-200 bg-slate-50/80 px-4 py-2 text-xs font-medium text-slate-500 xl:grid ${QUESTION_LIST_COLUMNS}`}>
          <LibrarySortHeader field="name" value={sort} disabled={busy || appliedFilters.search_mode === 'semantic'} onChange={changeSort} />
          <span className="hidden xl:block">题型 / 状态</span>
          <span className="hidden xl:block">来源</span>
          <span className="hidden xl:block">引用数量</span>
          <LibrarySortHeader field="created_at" value={sort} disabled={busy || appliedFilters.search_mode === 'semantic'} onChange={changeSort} />
          <span className="hidden xl:block">操作</span>
        </div>
        {loading || searching ? (
          <div className="min-w-0 overflow-hidden" aria-busy="true"><TableSkeleton aria-label="正在加载题目" rows={6} /></div>
        ) : !hasLoaded ? null : questions.length === 0 ? (
          <div className="px-6 py-16 text-center">
            <div className="mx-auto flex size-12 items-center justify-center rounded-xl bg-slate-100 text-slate-400">
              <HelpCircle className="size-6" />
            </div>
            <h2 className="mt-3 text-lg font-semibold text-slate-900">没有符合条件的题目</h2>
            <p className="mt-1 text-sm text-slate-500">
              {hasAppliedFilters ? '可调整搜索词或筛选条件，或一键重置筛选重试。' : '在导入中心完成解析与审核后，正式题目会收录在这里。'}
            </p>
            <div className="mt-4 flex flex-wrap items-center justify-center gap-2">
              {hasAppliedFilters ? (
                <button
                  type="button"
                  disabled={busy}
                  onClick={resetFilters}
                  className="rounded-lg bg-slate-900 px-3.5 py-2 text-sm font-medium text-white hover:bg-slate-800 disabled:opacity-50"
                >
                  重置当前筛选
                </button>
              ) : (
                <Link
                  href="/imports"
                  className="rounded-lg bg-slate-900 px-3.5 py-2 text-sm font-medium text-white hover:bg-slate-800"
                >
                  前往导入中心
                </Link>
              )}
            </div>
          </div>
        ) : (
          <div className="divide-y divide-slate-100">
            {questions.map((question) => (
              <QuestionLibraryCard
                key={question.id}
                question={question}
                selecting={selecting}
                selected={selected.has(question.id)}
                disabled={busy}
                onToggle={() => toggleSelection(question.id)}
                onDelete={admin ? () => requestDelete([question]) : undefined}
              />
            ))}
          </div>
        )}
      </section>
      <Pagination
        page={pagination.page}
        pageSize={pagination.pageSize}
        total={pagination.total}
        disabled={busy || !hasLoaded}
        onPageChange={(page) => { if (!busy) void load({ ...appliedFiltersRef.current, page }) }}
      />
      <ConfirmDialog
        open={pendingDelete.length > 0}
        title={pendingDelete.length === 1 ? '删除这道题目？' : '删除所选题目？'}
        description={deleteDescription(pendingDelete)}
        confirmLabel={pendingDelete.length === 1 ? '确认删除题目' : '确认删除'}
        busyLabel="删除中"
        busy={deleting}
        danger
        onCancel={() => { if (!deleting) setPendingDelete([]) }}
        onConfirm={confirmDelete}
      />

      {admin ? (
        <FloatingBatchBar
          selectedCount={selectedQuestions.length}
          itemLabel="道题目"
          onClearSelection={clearSelection}
          disabled={busy}
        >
          <button
            type="button"
            aria-label="悬浮删除所选"
            disabled={busy || !selectedQuestions.length}
            onClick={() => requestDelete(selectedQuestions)}
            className="inline-flex items-center gap-1.5 rounded-xl bg-rose-600 px-3.5 py-1.5 text-xs font-semibold text-white shadow-xs transition-all hover:bg-rose-500 active:scale-95 disabled:opacity-50"
          >
            <Trash2 className="size-3.5" />
            <span>{deleting ? '删除中...' : '删除题目'}</span>
          </button>
        </FloatingBatchBar>
      ) : null}
    </main>
  )
}

interface FineFilterSelectProps<Value extends string> {
  label: string
  options: readonly FineFilterOption<Value>[]
  value: Value | undefined
  onChange: (value: Value | undefined) => void
}

function FineFilterSelect<Value extends string>({ label, options, value, onChange }: FineFilterSelectProps<Value>) {
  return (
    <label className="grid min-w-0 gap-1.5 text-xs font-medium text-slate-600">
      {label}
      <select
        value={value ?? ''}
        onChange={(event) => onChange(options.find((option) => option.value === event.target.value)?.value)}
        className={FILTER_CONTROL_CLASS}
      >
        <option value="">不限</option>
        {options.map((option) => <option key={option.value} value={option.value}>{option.label}</option>)}
      </select>
    </label>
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
