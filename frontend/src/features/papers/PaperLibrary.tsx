/** 试卷库：仿组卷网分类导航、多维胶囊筛选、排序分页与管理员批量删除。 */

'use client'

import { FileText, Plus, Search, Trash2 } from 'lucide-react'
import Link from 'next/link'
import { useCallback, useEffect, useRef, useState } from 'react'

import { ConfirmDialog } from '@/components/ConfirmDialog'
import { FloatingBatchBar } from '@/components/FloatingBatchBar'
import { Pagination } from '@/components/Pagination'
import { TableSkeleton } from '@/components/Skeleton'
import { ZujuanFilterRow, ZujuanSchoolRow, ZujuanStandardFilterRows } from '@/components/ZujuanFilterPills'
import type { PaperDeletionResultDto, PaperDto, PaperListParams } from '@/lib/api'
import { deletePapers, listPapers } from '@/lib/api'
import { useCurrentUser } from '@/lib/auth/useCurrentUser'
import { replaceQueryParams } from '@/lib/browser-url'
import { normalizeSubjectParam, SUBJECT_OPTIONS, subjectLabel } from '@/lib/subjects'
import { describeErrorCode, toErrorView } from '@/lib/view-models/errors'
import { DEFAULT_LIBRARY_SORT, toLibrarySort, type LibrarySort } from '@/lib/view-models/library'
import { buildPaperFilters, describePaperFilters, EMPTY_PAPER_FILTERS, type PaperFilters } from '@/lib/view-models/paper-filters'
import {
  sectionForExamType,
  ZUJUAN_SECTIONS,
  type ZujuanSectionKey,
} from '@/lib/view-models/zujuan-filters'
import { PaperLibraryRow } from './PaperLibraryRow'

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

const filterInputClass =
  'min-w-0 w-full rounded-lg border border-slate-300 bg-slate-50/50 px-3 py-1.5 text-sm text-slate-900 outline-none transition-colors focus:border-blue-500 focus:bg-white focus:ring-2 focus:ring-blue-500/20 disabled:opacity-50'

type PaperLibraryFilters = PaperFilters & { subject: string }

const EMPTY_LIBRARY_FILTERS: PaperLibraryFilters = {
  ...EMPTY_PAPER_FILTERS,
  subject: '',
}

function buildPaperLibraryFilters(
  filters: PaperLibraryFilters,
): { params: PaperListParams; error: null } | { params: null; error: string } {
  const built = buildPaperFilters(filters)
  if (built.error !== null) return built
  const params: PaperListParams = { ...built.params }
  if (filters.subject) params.subject = filters.subject
  return { params, error: null }
}

function describePaperLibraryFilters(params: PaperListParams): string {
  const base = describePaperFilters(params)
  if (!params.subject) return base
  const subjectText = subjectLabel(params.subject)
  return base === '全部试卷' ? subjectText : `${subjectText} · ${base}`
}

function parsePaperLibraryInitial(query?: string): { filters: PaperLibraryFilters; params: PaperListParams; sort: LibrarySort } {
  if (query === undefined && typeof window === 'undefined') {
    return { filters: EMPTY_LIBRARY_FILTERS, params: { ...DEFAULT_LIBRARY_SORT, page: 1 }, sort: DEFAULT_LIBRARY_SORT }
  }
  const sp = new URLSearchParams(query ?? window.location.search)
  const rawSource = sp.get('source')
  const rawYear = sp.get('exam_year') ?? ''
  const rawYearMax = sp.get('exam_year_max')
  const yearFilter = rawYearMax === '2019' ? 'earlier' : (/^\d{4}$/.test(rawYear) ? rawYear : '')
  const filters: PaperLibraryFilters = {
    subject: normalizeSubjectParam(sp.get('subject')) ?? '',
    q: sp.get('q') ?? '',
    source: rawSource === 'zjw' || rawSource === 'local_upload' ? rawSource : '',
    grade: sp.get('grade') ?? '',
    semester: sp.get('semester') ?? '',
    yearFilter,
    region: sp.get('region') ?? '',
    school: sp.get('school') ?? '',
    examType: sp.get('exam_type') ?? '',
    createdFrom: sp.get('created_from') ?? '',
    createdTo: sp.get('created_to') ?? '',
  }
  const built = buildPaperLibraryFilters(filters)
  const sort = toLibrarySort({
    sort_by: sp.get('sort_by') === 'name' ? 'name' : 'created_at',
    sort_order: sp.get('sort_order') === 'asc' ? 'asc' : 'desc',
  })
  const rawPage = Number(sp.get('page'))
  const page = Number.isInteger(rawPage) && rawPage > 1 ? rawPage : 1
  return {
    filters: built.error === null ? filters : EMPTY_LIBRARY_FILTERS,
    params: { ...(built.error === null ? built.params : {}), ...sort, page },
    sort,
  }
}

function syncPaperLibraryUrl(params: PaperListParams) {
  replaceQueryParams({
    subject: params.subject,
    q: params.q?.trim(),
    source: params.source,
    grade: params.grade,
    semester: params.semester,
    exam_year: params.exam_year !== undefined ? String(params.exam_year) : undefined,
    exam_year_max: params.exam_year_max !== undefined ? String(params.exam_year_max) : undefined,
    region: params.region,
    school: params.school?.trim(),
    exam_type: params.exam_type,
    created_from: params.created_from,
    created_to: params.created_to,
    sort_by: params.sort_by !== DEFAULT_LIBRARY_SORT.sort_by ? params.sort_by : undefined,
    sort_order: params.sort_order !== DEFAULT_LIBRARY_SORT.sort_order ? params.sort_order : undefined,
    page: params.page && params.page > 1 ? String(params.page) : undefined,
  })
}

export function PaperLibrary({ initialQuery }: { initialQuery?: string } = {}) {
  const [initialState] = useState(() => parsePaperLibraryInitial(initialQuery))
  const currentUser = useCurrentUser()
  const isAdmin = currentUser.role === 'admin'
  const [papers, setPapers] = useState<PaperDto[]>([])
  const [filters, setFilters] = useState<PaperLibraryFilters>(initialState.filters)
  const [activeSection, setActiveSection] = useState<ZujuanSectionKey>(() =>
    sectionForExamType(initialState.filters.examType),
  )
  const [appliedFilters, setAppliedFilters] = useState<PaperListParams>(initialState.params)
  const [sort, setSort] = useState<LibrarySort>(initialState.sort)
  const [filterError, setFilterError] = useState<string | null>(null)
  const [loading, setLoading] = useState(true)
  const [searching, setSearching] = useState(false)
  const [hasLoaded, setHasLoaded] = useState(false)
  const [listError, setListError] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [pagination, setPagination] = useState({ page: 1, pageSize: 20, total: 0 })
  const [selecting, setSelecting] = useState(false)
  const [selectedIds, setSelectedIds] = useState<string[]>([])
  const [confirming, setConfirming] = useState(false)
  const [deleting, setDeleting] = useState(false)
  const [outcome, setOutcome] = useState<DeleteOutcome | null>(null)
  const requestRef = useRef(0)
  const appliedFiltersRef = useRef<PaperListParams>(initialState.params)

  const load = useCallback(async (params: PaperListParams, initial = false) => {
    const request = ++requestRef.current
    if (!initial) setSearching(true)
    setError(null)
    setListError(null)
    setSelectedIds([])
    try {
      const result = await listPapers(params)
      if (request !== requestRef.current) return
      const nextApplied = { ...params, page: result.page, page_size: result.page_size }
      appliedFiltersRef.current = nextApplied
      setAppliedFilters(nextApplied)
      setSort(toLibrarySort(params))
      setPapers(result.items)
      setPagination({ page: result.page, pageSize: result.page_size, total: result.total })
      setHasLoaded(true)
      if (!initial) syncPaperLibraryUrl(nextApplied)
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

  const busy = loading || searching || confirming || deleting
  const selected = new Set(selectedIds)
  const selectedPapers = papers.filter((paper) => selected.has(paper.id))
  const allOnPageSelected = papers.length > 0 && selectedPapers.length === papers.length
  const draft = buildPaperLibraryFilters(filters)
  const applied = appliedFilters
  const hasDraftChanges =
    draft.error !== null
    || (['q', 'school', 'source', 'created_from', 'created_to'] as const).some((key) => draft.params?.[key] !== applied[key])
  const hasAppliedFilters = Boolean(
    applied.subject || applied.q || applied.source || applied.grade || applied.semester || applied.exam_year !== undefined
    || applied.exam_year_max !== undefined || applied.region || applied.school || applied.exam_type || applied.created_from || applied.created_to,
  )

  const applyImmediate = (patch: Partial<PaperLibraryFilters>) => {
    if (busy) return
    const nextFilters = { ...filters, ...patch }
    setFilters(nextFilters)
    const built = buildPaperLibraryFilters(nextFilters)
    if (built.error !== null) {
      setFilterError(built.error)
      return
    }
    setFilterError(null)
    setOutcome(null)
    void load({ ...built.params, ...toLibrarySort(appliedFiltersRef.current), page: 1 })
  }

  const search = async () => {
    if (busy) return
    if (draft.error !== null) {
      setFilterError(draft.error)
      return
    }
    setFilterError(null)
    setOutcome(null)
    await load({ ...draft.params, ...toLibrarySort(appliedFiltersRef.current), page: 1 })
  }

  const resetFilters = () => {
    if (busy) return
    setFilters({ ...EMPTY_LIBRARY_FILTERS })
    setActiveSection('all')
    setFilterError(null)
    setOutcome(null)
    void load({ ...toLibrarySort(appliedFiltersRef.current), page: 1 })
  }

  const changeSort = (nextSort: LibrarySort) => {
    if (busy) return
    setSort(nextSort)
    setOutcome(null)
    void load({ ...appliedFiltersRef.current, ...nextSort, page: 1 })
  }

  const updateFilter = (key: keyof PaperLibraryFilters, value: string) => {
    if (busy) return
    setFilters((current) => ({ ...current, [key]: value }))
    setFilterError(null)
  }

  const selectSection = (sectionKey: ZujuanSectionKey) => {
    setActiveSection(sectionKey)
    const targetSection = ZUJUAN_SECTIONS.find((sec) => sec.key === sectionKey)
    if (filters.examType && targetSection && !targetSection.examTypes.includes(filters.examType)) {
      applyImmediate({ examType: '' })
    }
  }

  const clearSelection = () => { if (!busy) setSelectedIds([]) }
  const toggleSelection = (paperId: string) => {
    if (busy || !isAdmin) return
    setSelectedIds((current) => (current.includes(paperId) ? current.filter((id) => id !== paperId) : [...current, paperId]))
  }
  const toggleSelectAllOnPage = () => {
    if (busy || !isAdmin) return
    setSelectedIds(allOnPageSelected ? [] : papers.map((paper) => paper.id))
  }
  const toggleSelectionMode = () => {
    if (busy || !isAdmin) return
    setOutcome(null)
    setSelectedIds([])
    setSelecting((current) => !current)
  }
  const requestDelete = () => {
    if (!busy && isAdmin && selectedPapers.length) setConfirming(true)
  }

  const removeSelected = async () => {
    if (!isAdmin || !confirming || deleting || loading || searching || !selectedPapers.length) return
    const targetIds = selectedPapers.map((paper) => paper.id)
    const titles = new Map(papers.map((paper) => [paper.id, paper.paper_title]))
    setDeleting(true)
    setError(null)
    setOutcome(null)
    try {
      const result = await deletePapers(targetIds)
      const deletedIds = new Set(result.results.filter((item) => item.status === 'deleted').map((item) => item.paper_id))
      setPapers((current) => current.filter((paper) => !deletedIds.has(paper.id)))
      setOutcome({
        deleted: result.deleted_count,
        failures: result.results.filter((item) => item.status !== 'deleted').map((item) => ({
          title: titles.get(item.paper_id) || '未知试卷',
          reason: failureReason(item),
        })),
      })
      setConfirming(false)
      const remaining = Math.max(pagination.total - result.deleted_count, 0)
      const lastPage = Math.max(Math.ceil(remaining / pagination.pageSize), 1)
      const targetPage = Math.min(pagination.page, lastPage)
      setPagination((current) => ({ ...current, page: targetPage, total: remaining }))
      await load({ ...appliedFiltersRef.current, page: targetPage })
    } catch (deleteError) {
      setConfirming(false)
      setError(toErrorView(deleteError).message)
    } finally {
      setDeleting(false)
    }
  }

  const currentSection = ZUJUAN_SECTIONS.find((sec) => sec.key === activeSection) ?? ZUJUAN_SECTIONS[0]

  return (
    <main className="mx-auto max-w-7xl space-y-5 p-4 sm:p-6 lg:p-8">
      <header className="flex flex-wrap items-end justify-between gap-4 border-b border-slate-200 pb-3">
        <div>
          <span className="inline-flex items-center rounded-md bg-blue-50 px-2 py-0.5 text-xs font-medium text-blue-700 ring-1 ring-inset ring-blue-700/10">
            组卷中心 · 试卷库
          </span>
          <h1 className="mt-1 text-2xl font-bold tracking-tight text-slate-900 sm:text-3xl">试卷库</h1>
        </div>
        <div className="flex flex-wrap items-center gap-2.5">
          {isAdmin ? (
            <button
              type="button"
              onClick={toggleSelectionMode}
              aria-pressed={selecting}
              disabled={busy}
              className={`inline-flex items-center gap-1.5 rounded-xl border px-3.5 py-2 text-sm font-medium transition-all disabled:opacity-50 ${
                selecting ? 'border-blue-300 bg-blue-50 text-blue-700' : 'border-slate-300 bg-white text-slate-700 shadow-2xs hover:bg-slate-50'
              }`}
            >
              <Trash2 className="size-4" />{selecting ? '退出批量删除' : '批量删除'}
            </button>
          ) : null}
          <Link href="/imports" className="inline-flex items-center gap-2 rounded-xl bg-blue-600 px-4 py-2 text-sm font-medium text-white shadow-sm transition-all hover:bg-blue-700 active:scale-95">
            <Plus className="size-4" />新建导入
          </Link>
        </div>
      </header>

      <nav aria-label="试卷大类切换" className="flex flex-wrap items-center gap-6 border-b border-slate-200 px-1 text-sm">
        {ZUJUAN_SECTIONS.map((sec) => {
          const active = activeSection === sec.key
          return (
            <button
              key={sec.key}
              type="button"
              onClick={() => selectSection(sec.key)}
              className={`relative pb-2.5 font-medium transition-colors ${
                active ? 'text-blue-600' : 'text-slate-600 hover:text-slate-900'
              }`}
            >
              {sec.label}
              {active ? <span className="absolute inset-x-0 bottom-0 h-0.5 rounded-full bg-blue-600" /> : null}
            </button>
          )
        })}
      </nav>

      <div className="grid gap-5 lg:grid-cols-[12.5rem_minmax(0,1fr)]">
        <aside aria-label="试卷类型分类" className="card-elevated h-fit rounded-xl border border-slate-200/80 bg-white p-3">
          <div className="mb-2 flex items-center gap-2 border-b border-slate-100 px-2 pb-2 text-sm font-semibold text-blue-600">
            <FileText className="size-4" />
            <span>{currentSection.label}</span>
          </div>
          <ul className="space-y-0.5 text-sm">
            <li>
              <button
                type="button"
                disabled={busy}
                onClick={() => applyImmediate({ examType: '' })}
                className={`flex w-full items-center rounded-lg px-3 py-1.5 text-left transition-colors ${
                  filters.examType === '' ? 'bg-blue-50 font-medium text-blue-700' : 'text-slate-700 hover:bg-slate-50'
                }`}
              >
                全部
              </button>
            </li>
            {currentSection.examTypes.map((typeName) => (
              <li key={typeName}>
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => applyImmediate({ examType: typeName })}
                  className={`flex w-full items-center rounded-lg px-3 py-1.5 text-left transition-colors ${
                    filters.examType === typeName ? 'bg-blue-50 font-medium text-blue-700' : 'text-slate-600 hover:bg-slate-50 hover:text-slate-900'
                  }`}
                >
                  {typeName}
                </button>
              </li>
            ))}
          </ul>
        </aside>

        <div className="min-w-0 space-y-4">
          <form
            noValidate
            onSubmit={(event) => { event.preventDefault(); void search() }}
            className="card-elevated space-y-3 rounded-xl border border-slate-200/80 bg-white p-4"
          >
            <ZujuanStandardFilterRows
              grade={filters.grade}
              semester={filters.semester}
              yearValue={filters.yearFilter ?? ''}
              region={filters.region ?? ''}
              disabled={busy}
              extraTopRows={
                <ZujuanFilterRow
                  label="学科"
                  value={filters.subject}
                  options={SUBJECT_OPTIONS}
                  allLabel="全部学科"
                  disabled={busy}
                  onChange={(subject) => applyImmediate({ subject })}
                />
              }
              onGradeChange={({ grade, semester }) => applyImmediate({ grade, semester })}
              onYearChange={(yearFilter) => applyImmediate({ yearFilter })}
              onRegionChange={(region) => applyImmediate({ region })}
            />

            <ZujuanSchoolRow
              inputId="paper-school-filter"
              value={filters.school ?? ''}
              disabled={busy}
              onChange={(school) => updateFilter('school', school)}
              onClear={() => applyImmediate({ school: '' })}
            />

            <div className="grid gap-3 border-t border-slate-100 pt-3 sm:grid-cols-2 lg:grid-cols-[minmax(0,1.5fr)_8rem_9.5rem_9.5rem_auto]">
              <label htmlFor="paper-search" className="relative min-w-0">
                <Search className="pointer-events-none absolute left-3 top-1/2 size-4 -translate-y-1/2 text-slate-400" />
                <input
                  id="paper-search"
                  value={filters.q}
                  disabled={busy}
                  onChange={(event) => updateFilter('q', event.target.value)}
                  placeholder="请输入学校名称或试卷标题关键词"
                  className={`${filterInputClass} pl-9 placeholder:text-slate-400`}
                />
              </label>
              <select
                aria-label="来源"
                value={filters.source}
                disabled={busy}
                onChange={(event) => updateFilter('source', event.target.value)}
                className={filterInputClass}
              >
                <option value="">全部来源</option>
                <option value="zjw">组卷网</option>
                <option value="local_upload">PDF 上传</option>
              </select>
              <input
                type="date"
                aria-label="入库开始日期"
                value={filters.createdFrom}
                disabled={busy}
                onChange={(event) => updateFilter('createdFrom', event.target.value)}
                className={filterInputClass}
              />
              <input
                type="date"
                aria-label="入库结束日期"
                value={filters.createdTo}
                disabled={busy}
                onChange={(event) => updateFilter('createdTo', event.target.value)}
                className={filterInputClass}
              />
              <div className="flex items-center justify-end gap-2">
                <button
                  type="button"
                  disabled={busy}
                  onClick={resetFilters}
                  className="rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-sm font-medium text-slate-600 hover:bg-slate-50 disabled:opacity-50"
                >
                  清空
                </button>
                <button
                  type="submit"
                  disabled={busy}
                  className="rounded-lg bg-blue-600 px-4 py-1.5 text-sm font-medium text-white hover:bg-blue-700 disabled:opacity-50"
                >
                  {searching ? '搜索中' : '搜索'}
                </button>
              </div>
            </div>
            {filterError ? <p id="paper-filter-error" role="alert" className="text-sm text-rose-700">{filterError}</p> : null}
          </form>

          <div className="flex flex-wrap items-center justify-between gap-3 border-b border-blue-600 pb-2 text-sm">
            <div className="flex items-center gap-4">
              <button
                type="button"
                disabled={busy}
                onClick={() => changeSort({ sort_by: 'created_at', sort_order: 'desc' })}
                className={sort.sort_by === 'created_at' ? 'font-semibold text-blue-600' : 'text-slate-600 hover:text-slate-900'}
              >
                最新
              </button>
              <button
                type="button"
                disabled={busy}
                onClick={() => changeSort({
                  sort_by: 'name',
                  sort_order: sort.sort_by === 'name' && sort.sort_order === 'asc' ? 'desc' : 'asc',
                })}
                className={sort.sort_by === 'name' ? 'font-semibold text-blue-600' : 'text-slate-600 hover:text-slate-900'}
              >
                名称排序
              </button>
            </div>
            <div className="text-xs text-slate-500">
              {hasLoaded ? (
                <>
                  {describePaperLibraryFilters(applied)} · 共 <span className="font-semibold text-rose-600">{pagination.total}</span> 份试卷
                </>
              ) : loading || searching ? '正在获取试卷列表' : '尚未加载试卷列表'}
            </div>
          </div>
          {hasDraftChanges ? <p className="text-xs text-amber-700">筛选输入框有未提交的修改，点击“搜索”后生效。</p> : null}

          {selecting ? (
            <section aria-label="批量删除操作" className="card-elevated flex flex-wrap items-center gap-3 rounded-xl border border-rose-200/80 bg-rose-50/70 p-4">
              <p role="status" className="text-sm font-medium text-rose-900">已选 {selectedPapers.length} / 本页 {papers.length} 张</p>
              <button type="button" onClick={toggleSelectAllOnPage} disabled={busy || !papers.length} className="rounded-lg border border-rose-300 bg-white px-3 py-1.5 text-sm font-medium text-rose-800 hover:bg-rose-50 disabled:opacity-50">{allOnPageSelected ? '取消全选' : '全选本页'}</button>
              <button type="button" onClick={clearSelection} disabled={busy || !selectedPapers.length} className="rounded-lg border border-rose-300 bg-white px-3 py-1.5 text-sm font-medium text-rose-800 hover:bg-rose-50 disabled:opacity-50">清空选择</button>
              <button type="button" onClick={requestDelete} disabled={busy || !selectedPapers.length} className="ml-auto inline-flex items-center gap-1.5 rounded-lg bg-rose-600 px-4 py-2 text-sm font-medium text-white hover:bg-rose-700 disabled:opacity-50"><Trash2 className="size-3.5" />{deleting ? '删除中' : `删除所选（${selectedPapers.length}）`}</button>
            </section>
          ) : null}

          {error ? <p role="alert" className="rounded-xl border border-rose-200 bg-rose-50/80 px-4 py-3 text-sm text-rose-700">{error}</p> : null}
          {listError ? (
            <div role="alert" className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-rose-200 bg-rose-50/80 px-4 py-3 text-sm text-rose-700">
              <p>列表未更新：{listError}。{hasLoaded ? '仍显示上次成功加载的结果。' : ''}</p>
              <button type="button" disabled={busy} onClick={() => { if (!busy) void load({ ...appliedFiltersRef.current, page: pagination.page }) }} className="rounded-lg border border-rose-300 px-3 py-1.5 font-medium disabled:opacity-50">重试当前列表</button>
            </div>
          ) : null}
          {outcome ? (
            <section role="status" aria-label="删除结果" className={`rounded-xl border px-4 py-3 text-sm ${outcome.failures.length ? 'border-amber-200 bg-amber-50/80 text-amber-900' : 'border-emerald-200 bg-emerald-50/80 text-emerald-800'}`}>
              <p className="font-medium">已删除 {outcome.deleted} 张试卷。</p>
              {outcome.failures.length ? <><p className="mt-2">{outcome.failures.length} 张未能删除：</p><ul className="mt-1 list-disc space-y-1 pl-5">{outcome.failures.map((failure, index) => <li key={index}>{failure.title}：{failure.reason}</li>)}</ul></> : null}
            </section>
          ) : null}

          <section aria-label="试卷列表" aria-busy={loading || searching || deleting} className="card-elevated min-w-0 overflow-hidden rounded-xl border border-slate-200/80 bg-white">
            {loading || searching ? (
              <div className="min-w-0 overflow-hidden" aria-busy="true"><TableSkeleton aria-label="正在加载试卷" rows={6} /></div>
            ) : !hasLoaded ? null : papers.length === 0 ? (
              <div className="px-6 py-14 text-center">
                <FileText className="mx-auto size-8 text-slate-400" />
                <h2 className="mt-3 text-lg font-semibold text-slate-900">{hasAppliedFilters ? '没有符合条件的试卷' : '还没有试卷'}</h2>
                <p className="mt-1 text-sm text-slate-500">{hasAppliedFilters ? '可切换年份、地区或考试类型，或清空筛选重试。' : '在导入中心提交解析任务后，完成的试卷会收录在这里。'}</p>
                <div className="mt-4 flex flex-wrap items-center justify-center gap-2">
                  {hasAppliedFilters ? (
                    <button type="button" disabled={busy} onClick={resetFilters} className="rounded-lg bg-blue-600 px-3.5 py-2 text-sm font-medium text-white hover:bg-blue-700 disabled:opacity-50">
                      重置当前筛选
                    </button>
                  ) : (
                    <Link href="/imports" className="rounded-lg bg-blue-600 px-3.5 py-2 text-sm font-medium text-white hover:bg-blue-700">
                      前往导入中心
                    </Link>
                  )}
                </div>
              </div>
            ) : (
              <div className="divide-y divide-slate-100">
                {papers.map((paper) => (
                  <PaperLibraryRow
                    key={paper.id}
                    paper={paper}
                    selecting={selecting}
                    selected={selected.has(paper.id)}
                    disabled={busy}
                    onToggle={() => toggleSelection(paper.id)}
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
        </div>
      </div>

      <ConfirmDialog
        open={confirming}
        title="删除所选试卷？"
        description={`将删除这 ${selectedPapers.length} 张试卷，以及只属于它们的题目和图片。别的试卷还在用的题目会留下来。删了不能恢复。`}
        confirmLabel="确认删除"
        busyLabel="删除中"
        busy={deleting}
        danger
        onCancel={() => { if (!deleting) setConfirming(false) }}
        onConfirm={removeSelected}
      />
      <FloatingBatchBar selectedCount={selectedPapers.length} itemLabel="张试卷" onClearSelection={clearSelection} disabled={busy}>
        <button type="button" aria-label="悬浮删除所选" disabled={busy || !selectedPapers.length} onClick={requestDelete} className="inline-flex items-center gap-1.5 rounded-xl bg-rose-600 px-3.5 py-1.5 text-xs font-semibold text-white hover:bg-rose-500 disabled:opacity-50"><Trash2 className="size-3.5" /><span>{deleting ? '删除中...' : '删除试卷'}</span></button>
      </FloatingBatchBar>
    </main>
  )
}
