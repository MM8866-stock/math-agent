/** 题目库列表页：仿组卷网多维胶囊筛选、精细检索、分页与批量管理。 */

'use client'

import { CheckSquare, HelpCircle, Search, Trash2 } from 'lucide-react'
import Link from 'next/link'
import { useCallback, useEffect, useId, useMemo, useRef, useState } from 'react'

import { ConfirmDialog } from '@/components/ConfirmDialog'
import { Pagination } from '@/components/Pagination'
import { TableSkeleton } from '@/components/Skeleton'
import { ZujuanFilterRow, ZujuanSchoolRow, ZujuanStandardFilterRows } from '@/components/ZujuanFilterPills'
import { EnglishManualComposerPanel } from '@/features/paper-composer/EnglishManualComposerPanel'
import { useEnglishManualComposer } from '@/features/paper-composer/useEnglishManualComposer'
import { isEnglishGrade } from '@/features/paper-composer/validation'
import type { ProcessingStatus, QuestionDto, QuestionListParams, QuestionMetadataState, QuestionTextStatus } from '@/lib/api'
import { deleteQuestion, listQuestions } from '@/lib/api'
import { useCurrentUser } from '@/lib/auth/useCurrentUser'
import { replaceQueryParams } from '@/lib/browser-url'
import {
  ENGLISH_QUESTION_KIND_OPTIONS,
  ENGLISH_READING_PASSAGE_OPTIONS,
  isEnglishQuestionKind,
  isEnglishReadingPassage,
  isEnglishSubject,
  isPhysicsSubject,
  isShanghaiRolloutSubject,
  normalizeSubjectParam,
  questionTypeOptionsForSubject,
  shanghaiRolloutLabel,
  SUBJECT_OPTIONS,
  subjectLabel,
  subjectQuestionTypeLabel,
} from '@/lib/subjects'
import { toErrorView } from '@/lib/view-models/errors'
import { DEFAULT_LIBRARY_SORT, toLibrarySort, type LibrarySort } from '@/lib/view-models/library'
import { PROCESSING_LABELS } from '@/lib/view-models/question-processing'
import {
  ZUJUAN_EARLIER_YEAR_MAX,
  ZUJUAN_SECTIONS,
  type FilterChipOption,
} from '@/lib/view-models/zujuan-filters'
import { QuestionLibraryCard } from './QuestionLibraryCard'
import { GenerationBatchActions } from './GenerationBatchActions'
import { MetadataBatchActions } from './MetadataBatchActions'
import { TextbookFilter } from './TextbookFilter'

const DRAFT_FILTER_KEYS = [
  'subject', 'q', 'question_type', 'english_question_kind', 'english_reading_passage', 'grade', 'semester', 'exam_year', 'exam_year_max', 'region', 'school', 'exam_type',
  'quality_status', 'processing_status', 'search_mode', 'source_title',
  'answer_text_status', 'solution_text_status', 'knowledge_state', 'difficulty_state',
] as const

interface FineFilterOption<Value extends string> {
  value: Value
  label: string
}

const EXAM_TYPE_CHIP_OPTIONS: readonly FilterChipOption[] = ZUJUAN_SECTIONS[0].examTypes.map((name) => ({
  label: name,
  value: name,
}))

const TEXT_STATUS_OPTIONS: readonly FineFilterOption<QuestionTextStatus>[] = [
  { value: 'present', label: '有正文' },
  { value: 'missing', label: '无正文' },
]

const METADATA_STATE_OPTIONS: readonly FineFilterOption<QuestionMetadataState>[] = [
  { value: 'confirmed_current', label: '已确认（当前有效）' },
  { value: 'ai_current', label: 'AI 生成' },
  { value: 'stale', label: '已过期' },
  { value: 'unrecorded', label: '未记录' },
]

const FILTER_CONTROL_CLASS =
  'w-full min-w-0 rounded-lg border border-slate-300 bg-slate-50/50 px-3 py-1.5 text-sm text-slate-900 outline-none transition-colors focus:border-blue-500 focus:bg-white focus:ring-2 focus:ring-blue-500/20 disabled:opacity-50'

function draftFilterValue(filters: QuestionListParams, key: typeof DRAFT_FILTER_KEYS[number]) {
  if (key === 'source_title') return filters.source_title?.trim() ?? ''
  if (key === 'exam_year' || key === 'exam_year_max') {
    const num = filters[key]
    return num === undefined ? '' : String(num)
  }
  return filters[key] || (key === 'search_mode' ? 'keyword' : '')
}

interface DeleteOutcome {
  deleted: number
  paperCount: number
  failures: { id: string; number: number; reason: string }[]
}

function hasUnsupportedEnglishFilters(filters: QuestionListParams) {
  return Boolean(
    filters.question_type === 'proof'
    || filters.processing_status
    || filters.knowledge_state
    || filters.difficulty_state
    || filters.textbook_node?.length
    || (filters.textbook_scope && filters.textbook_scope !== 'primary')
    || filters.textbook_state
    || filters.search_mode === 'semantic',
  )
}

function sanitizeFiltersForSubject(filters: QuestionListParams): QuestionListParams {
  const hasEnglishKind = Boolean(filters.english_question_kind)
  const hasReadingPassage = Boolean(filters.english_reading_passage)
  const english = isEnglishSubject(filters.subject)
  const rollout = isShanghaiRolloutSubject(filters.subject)
  if (!rollout && !hasEnglishKind && !hasReadingPassage) return filters
  const next: QuestionListParams = { ...filters }
  if (!english || !isEnglishQuestionKind(next.english_question_kind)) {
    delete next.english_question_kind
  }
  if (
    !english
    || next.english_question_kind !== 'reading_comprehension'
    || !isEnglishReadingPassage(next.english_reading_passage)
  ) {
    delete next.english_reading_passage
  }
  if (!rollout) return next
  if (next.question_type === 'proof') delete next.question_type
  delete next.processing_status
  delete next.knowledge_state
  delete next.difficulty_state
  delete next.textbook_node
  delete next.textbook_scope
  delete next.textbook_state
  delete next.include_textbook_counts
  if (next.search_mode === 'semantic') delete next.search_mode
  return next
}

function parseQuestionLibraryInitial(query?: string): { filters: QuestionListParams; params: QuestionListParams; sort: LibrarySort } {
  if (query === undefined && typeof window === 'undefined') {
    return { filters: {}, params: { ...DEFAULT_LIBRARY_SORT, page: 1 }, sort: DEFAULT_LIBRARY_SORT }
  }
  const sp = new URLSearchParams(query ?? window.location.search)
  const filters: QuestionListParams = {}
  const subject = normalizeSubjectParam(sp.get('subject'))
  if (subject) filters.subject = subject
  const q = sp.get('q')?.trim()
  if (q) filters.q = q
  const sourceTitle = sp.get('source_title')?.trim()
  if (sourceTitle) filters.source_title = sourceTitle
  const questionType = sp.get('question_type')
  if (questionType) filters.question_type = questionType
  const englishQuestionKind = sp.get('english_question_kind')
  if (isEnglishQuestionKind(englishQuestionKind)) filters.english_question_kind = englishQuestionKind
  const englishReadingPassage = sp.get('english_reading_passage')
  if (isEnglishReadingPassage(englishReadingPassage)) filters.english_reading_passage = englishReadingPassage
  const grade = sp.get('grade')
  if (grade) filters.grade = grade
  const semester = sp.get('semester')
  if (semester) filters.semester = semester
  const rawYear = sp.get('exam_year')
  if (rawYear && /^\d{4}$/.test(rawYear)) filters.exam_year = Number(rawYear)
  const rawYearMax = sp.get('exam_year_max')
  if (rawYearMax && /^\d{4}$/.test(rawYearMax)) filters.exam_year_max = Number(rawYearMax)
  const region = sp.get('region')
  if (region) filters.region = region
  const school = sp.get('school')?.trim()
  if (school) filters.school = school
  const examType = sp.get('exam_type')
  if (examType) filters.exam_type = examType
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
  const textbookNodes = [...new Set(sp.getAll('textbook_node'))].slice(0, 134)
  if (textbookNodes.length) filters.textbook_node = textbookNodes
  const textbookScope = sp.get('textbook_scope')
  if (textbookScope === 'supporting' || textbookScope === 'all') filters.textbook_scope = textbookScope
  const textbookState = sp.get('textbook_state')
  if (textbookState === 'linked' || textbookState === 'unlinked' || textbookState === 'skipped') {
    filters.textbook_state = textbookState
    if (textbookState !== 'linked') {
      delete filters.textbook_node
      delete filters.textbook_scope
    }
  }
  const sort = toLibrarySort({
    sort_by: sp.get('sort_by') === 'name' ? 'name' : 'created_at',
    sort_order: sp.get('sort_order') === 'asc' ? 'asc' : 'desc',
  })
  const rawPage = Number(sp.get('page'))
  const page = Number.isInteger(rawPage) && rawPage > 1 ? rawPage : 1
  const cleaned = sanitizeFiltersForSubject(filters)
  return {
    filters: cleaned,
    params: { ...cleaned, ...sort, page },
    sort,
  }
}

function questionLibraryQuery(params: QuestionListParams) {
  return {
    subject: params.subject,
    textbook_node: params.textbook_node,
    textbook_scope: params.textbook_scope !== 'primary' ? params.textbook_scope : undefined,
    textbook_state: params.textbook_state,
    q: params.q?.trim(),
    source_title: params.source_title?.trim(),
    question_type: params.question_type,
    english_question_kind: params.english_question_kind,
    english_reading_passage: params.english_reading_passage,
    grade: params.grade,
    semester: params.semester,
    exam_year: params.exam_year !== undefined ? String(params.exam_year) : undefined,
    exam_year_max: params.exam_year_max !== undefined ? String(params.exam_year_max) : undefined,
    region: params.region,
    school: params.school?.trim(),
    exam_type: params.exam_type,
    quality_status: params.quality_status,
    processing_status: params.processing_status,
    search_mode: params.search_mode !== 'keyword' ? params.search_mode : undefined,
    answer_text_status: params.answer_text_status,
    solution_text_status: params.solution_text_status,
    knowledge_state: params.knowledge_state,
    difficulty_state: params.difficulty_state,
    sort_by: params.sort_by !== DEFAULT_LIBRARY_SORT.sort_by ? params.sort_by : undefined,
    sort_order: params.sort_order !== DEFAULT_LIBRARY_SORT.sort_order ? params.sort_order : undefined,
    page: params.page && params.page > 1 ? String(params.page) : undefined,
  }
}

function asQueryString(params: QuestionListParams) {
  const query = new URLSearchParams()
  for (const [key, value] of Object.entries(questionLibraryQuery(params))) {
    if (typeof value === 'string' && value) query.set(key, value)
    else if (value) for (const item of value) query.append(key, item)
  }
  return query.toString()
}

function textbookFiltersKey(params: QuestionListParams) {
  return JSON.stringify([...(params.textbook_node ?? [])].sort()) + ':' +
    (params.textbook_scope ?? 'primary') + ':' + (params.textbook_state ?? '')
}

/** 渲染题目库：仿组卷网及教材筛选、分页、批量删除与删除结果反馈。 */
export function QuestionLibrary({ initialQuery }: { initialQuery?: string } = {}) {
  const [initialState] = useState(() => parseQuestionLibraryInitial(initialQuery))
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
  const [textbookOpen, setTextbookOpen] = useState(false)
  const [textbookCounts, setTextbookCounts] = useState<Record<string, number>>()
  const [subjectSwitchNotice, setSubjectSwitchNotice] = useState<string | null>(null)
  const textbookOpenRef = useRef(false)

  const load = useCallback(async (params: QuestionListParams, mode: 'initial' | 'search' | 'refresh' = 'search') => {
    const request = ++requestRef.current
    if (mode === 'search') setSearching(true)
    setError(null)
    setListError(null)
    if (mode !== 'refresh') setSelectedIds([])
    try {
      const cleaned = sanitizeFiltersForSubject(params)
      const includeTextbookCounts = textbookOpenRef.current && !isShanghaiRolloutSubject(cleaned.subject)
      const result = await listQuestions({ ...cleaned, ...(includeTextbookCounts ? { include_textbook_counts: true } : {}) })
      if (request !== requestRef.current) return
      const nextApplied = { ...cleaned, page: result.page, page_size: result.page_size }
      appliedFiltersRef.current = nextApplied
      setAppliedFilters(nextApplied)
      setSort(toLibrarySort(params))
      setQuestions(result.items)
      setTextbookCounts(result.textbook_counts)
      if (mode === 'refresh') {
        setSelectedIds((ids) => ids.filter((id) => result.items.some((item) => item.id === id)))
      }
      setPagination({ page: result.page, pageSize: result.page_size, total: result.total })
      setHasLoaded(true)
      if (mode === 'search') replaceQueryParams(questionLibraryQuery(nextApplied))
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
    const timer = window.setTimeout(() => void load(appliedFiltersRef.current, 'initial'), 0)
    return () => {
      window.clearTimeout(timer)
      requestRef.current += 1
    }
  }, [load])

  const busy = loading || searching || deleting || pendingDelete.length > 0
  const bankQuery = asQueryString(appliedFilters)
  const countsMatch = (filters.textbook_scope ?? 'primary') === (appliedFilters.textbook_scope ?? 'primary')
    && filters.textbook_state === appliedFilters.textbook_state
  const selected = new Set(selectedIds)
  const selectedQuestions = questions.filter((question) => selected.has(question.id))
  const orderedSelectedQuestions = useMemo(() => {
    const byId = new Map(questions.map((question) => [question.id, question]))
    return selectedIds
      .map((id) => byId.get(id))
      .filter((question): question is QuestionDto => question !== undefined)
  }, [questions, selectedIds])
  const allOnPageSelected = questions.length > 0 && selectedQuestions.length === questions.length
  const appliedRolloutSubject = isEnglishSubject(appliedFilters.subject)
    ? 'english'
    : isPhysicsSubject(appliedFilters.subject)
      ? 'physics'
      : null
  const appliedRollout = appliedRolloutSubject !== null
  const appliedRolloutGrade = appliedRollout && isEnglishGrade(appliedFilters.grade) ? appliedFilters.grade : null
  const manualComposer = useEnglishManualComposer({
    userId: user.id ?? (user.name ? `${user.role}:${user.name}` : user.role),
    appliedSubject: appliedRolloutSubject,
    grade: appliedRolloutGrade,
    selectedQuestions: orderedSelectedQuestions,
  })

  const hasDraftChanges = textbookFiltersKey(filters) !== textbookFiltersKey(appliedFilters) || DRAFT_FILTER_KEYS.some(
    (key) => draftFilterValue(filters, key) !== draftFilterValue(appliedFilters, key),
  )
  const hasAppliedFilters = textbookFiltersKey(appliedFilters) !== textbookFiltersKey({}) || DRAFT_FILTER_KEYS.some(
    (key) => draftFilterValue(appliedFilters, key) !== draftFilterValue({}, key),
  )

  const applyImmediate = (patch: Partial<QuestionListParams>) => {
    if (busy) return
    const nextFilters = sanitizeFiltersForSubject({ ...filters, ...patch })
    setFilters(nextFilters)
    setSubjectSwitchNotice(null)
    setOutcome(null)
    void load({
      ...nextFilters,
      school: nextFilters.school?.trim() || undefined,
      source_title: nextFilters.source_title?.trim() || undefined,
      ...toLibrarySort(appliedFiltersRef.current),
      page: 1,
    })
  }

  const handleSubjectChange = (nextSubject: string) => {
    if (busy) return
    const normalized = nextSubject || undefined
    const clearedUnsupported = isShanghaiRolloutSubject(normalized) && hasUnsupportedEnglishFilters(filters)
    const clearedEnglishKind = !isEnglishSubject(normalized) && Boolean(filters.english_question_kind || filters.english_reading_passage)
    const nextFilters = sanitizeFiltersForSubject({ ...filters, subject: normalized })
    if (isShanghaiRolloutSubject(normalized)) {
      textbookOpenRef.current = false
      setTextbookOpen(false)
      setTextbookCounts(undefined)
    }
    setFilters(nextFilters)
    const targetName = subjectLabel(normalized, '全部学科')
    setSubjectSwitchNotice(
      clearedUnsupported && clearedEnglishKind
        ? `已切换至${targetName}，并清除英语细题型及${targetName}暂不支持的证明题、数学教材、知识/难度及初加工/语义筛选条件。`
        : clearedUnsupported
          ? `已切换至${targetName}，并清除${targetName}暂不支持的证明题、数学教材、知识/难度及初加工/语义筛选条件。`
          : clearedEnglishKind
            ? `已切换至${targetName}，并清除英语细题型筛选条件。`
            : null,
    )
    setOutcome(null)
    void load({
      ...nextFilters,
      school: nextFilters.school?.trim() || undefined,
      source_title: nextFilters.source_title?.trim() || undefined,
      ...toLibrarySort(appliedFiltersRef.current),
      page: 1,
    })
  }

  const search = async () => {
    if (busy) return
    const cleaned = sanitizeFiltersForSubject(filters)
    setFilters(cleaned)
    setSubjectSwitchNotice(null)
    setOutcome(null)
    await load({
      ...cleaned,
      school: cleaned.school?.trim() || undefined,
      source_title: cleaned.source_title?.trim() || undefined,
      ...toLibrarySort(appliedFiltersRef.current),
      page: 1,
    })
  }

  const resetFilters = () => {
    if (busy) return
    setFilters({})
    setSubjectSwitchNotice(null)
    if (!hasAppliedFilters && pagination.page === 1) return
    setOutcome(null)
    void load({ ...toLibrarySort(appliedFiltersRef.current), page: 1 })
  }

  const changeSort = (nextSort: LibrarySort) => {
    if (busy) return
    setSort(nextSort)
    setOutcome(null)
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
    setSelectedIds((current) => (current.includes(questionId)
      ? current.filter((id) => id !== questionId)
      : [...current, questionId]))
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
      for (const question of targets) {
        try {
          const result = await deleteQuestion(question.id)
          deletedIds.add(question.id)
          result.paper_ids.forEach((paperId) => paperIds.add(paperId))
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
      await load({ ...appliedFiltersRef.current, page: nextPage })
    } finally {
      setDeleting(false)
    }
  }

  const yearChipValue = filters.exam_year_max === ZUJUAN_EARLIER_YEAR_MAX
    ? 'earlier'
    : (filters.exam_year !== undefined ? String(filters.exam_year) : '')
  const englishFilter = isEnglishSubject(filters.subject)
  const rolloutFilter = isShanghaiRolloutSubject(filters.subject)
  const physicsFilter = isPhysicsSubject(filters.subject)

  return (
    <main className="mx-auto max-w-7xl space-y-5 p-4 sm:p-6 lg:p-8">
      <header className="flex flex-wrap items-end justify-between gap-4 border-b border-slate-200 pb-3">
        <div>
          <div className="flex items-center gap-2">
            <span className="inline-flex items-center rounded-md bg-blue-50 px-2 py-0.5 text-xs font-medium text-blue-700 ring-1 ring-inset ring-blue-700/10">
              组卷中心 · 题目库
            </span>
          </div>
          <h1 className="mt-1 text-2xl font-bold tracking-tight text-slate-900 sm:text-3xl">题目库</h1>
        </div>
        <button
          type="button"
          aria-pressed={selecting}
          disabled={busy}
          onClick={toggleSelectionMode}
          className={`inline-flex items-center gap-1.5 rounded-xl border px-3.5 py-2 text-sm font-medium transition-all disabled:opacity-50 ${
            selecting
              ? 'border-blue-300 bg-blue-50 text-blue-700'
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
        className="card-elevated grid min-w-0 gap-3.5 rounded-xl border border-slate-200/80 bg-white p-4"
      >
        <ZujuanStandardFilterRows
          grade={filters.grade}
          semester={filters.semester}
          yearValue={yearChipValue}
          region={filters.region ?? ''}
          disabled={busy}
          extraTopRows={
            <>
              <ZujuanFilterRow
                label="学科"
                value={filters.subject || ''}
                options={SUBJECT_OPTIONS}
                allLabel="全部学科"
                disabled={busy}
                onChange={handleSubjectChange}
              />
              {englishFilter ? (
                <>
                  <ZujuanFilterRow
                    label="题型"
                    value={filters.english_question_kind || ''}
                    options={ENGLISH_QUESTION_KIND_OPTIONS}
                    disabled={busy}
                    onChange={(englishQuestionKind) =>
                      applyImmediate({
                        english_question_kind: englishQuestionKind || undefined,
                        ...(englishQuestionKind ? { question_type: undefined } : {}),
                        ...(englishQuestionKind !== 'reading_comprehension' ? { english_reading_passage: undefined } : {}),
                      })
                    }
                  />
                  {filters.english_question_kind === 'reading_comprehension' ? (
                    <ZujuanFilterRow
                      label="篇别"
                      value={filters.english_reading_passage || ''}
                      options={ENGLISH_READING_PASSAGE_OPTIONS}
                      disabled={busy}
                      onChange={(passage) =>
                        applyImmediate({
                          english_reading_passage: isEnglishReadingPassage(passage) ? passage : undefined,
                        })
                      }
                    />
                  ) : null}
                  <ZujuanFilterRow
                    label="通用类"
                    value={filters.question_type || ''}
                    options={questionTypeOptionsForSubject(filters.subject)}
                    disabled={busy}
                    onChange={(questionType) =>
                      applyImmediate({
                        question_type: questionType || undefined,
                        ...(questionType ? { english_question_kind: undefined, english_reading_passage: undefined } : {}),
                      })
                    }
                  />
                </>
              ) : (
                <ZujuanFilterRow
                  label="题型"
                  value={filters.question_type || ''}
                  options={questionTypeOptionsForSubject(filters.subject)}
                  disabled={busy}
                  onChange={(questionType) => applyImmediate({ question_type: questionType || undefined })}
                />
              )}
            </>
          }
          extraBottomRows={
            <ZujuanFilterRow
              label="类型"
              value={filters.exam_type || ''}
              options={EXAM_TYPE_CHIP_OPTIONS}
              disabled={busy}
              onChange={(examType) => applyImmediate({ exam_type: examType || undefined })}
            />
          }
          onGradeChange={({ grade, semester }) =>
            applyImmediate({ grade: grade || undefined, semester: semester || undefined })
          }
          onYearChange={(nextYear) =>
            applyImmediate({
              exam_year: /^\d{4}$/.test(nextYear) ? Number(nextYear) : undefined,
              exam_year_max: nextYear === 'earlier' ? ZUJUAN_EARLIER_YEAR_MAX : undefined,
            })
          }
          onRegionChange={(nextRegion) => applyImmediate({ region: nextRegion || undefined })}
        />

        <ZujuanSchoolRow
          inputId="question-school-filter"
          value={filters.school || ''}
          disabled={busy}
          onChange={(school) => setFilters({ ...filters, school })}
          onClear={() => applyImmediate({ school: undefined })}
        />

        <div
          className={`grid min-w-0 gap-3 border-t border-slate-100 pt-3 sm:grid-cols-2 ${
            rolloutFilter ? 'xl:grid-cols-[minmax(0,2fr)_8rem]' : 'xl:grid-cols-[minmax(0,2fr)_8rem_8.5rem_8rem]'
          }`}
        >
          <label className="grid min-w-0 gap-1 text-xs font-medium text-slate-600">
            {rolloutFilter ? '题干关键词' : '题干、知识与方法'}
            <div className="relative min-w-0">
              <Search aria-hidden="true" className="pointer-events-none absolute left-3 top-1/2 size-4 -translate-y-1/2 text-slate-400" />
              <input
                value={filters.q || ''}
                disabled={busy}
                onChange={(event) => setFilters({ ...filters, q: event.target.value })}
                className="w-full rounded-lg border border-slate-300 bg-slate-50/50 py-1.5 pl-9 pr-3 text-sm text-slate-900 outline-none transition-colors placeholder:text-slate-400 focus:border-blue-500 focus:bg-white focus:ring-2 focus:ring-blue-500/20"
                placeholder={physicsFilter
                  ? '输入题干、实验背景或物理符号关键词'
                  : rolloutFilter
                    ? '输入题干、语篇或选项关键词'
                    : filters.search_mode === 'semantic' ? '描述要找的题意或解题方法' : '输入题干、知识点或方法关键词'}
              />
            </div>
          </label>
          {!rolloutFilter ? (
            <>
              <label className="grid min-w-0 gap-1 text-xs font-medium text-slate-600">
                检索模式
                <select aria-label="检索模式" value={filters.search_mode || 'keyword'} disabled={busy} onChange={(event) => setFilters({ ...filters, search_mode: event.target.value as 'keyword' | 'semantic' })} className={FILTER_CONTROL_CLASS}>
                  <option value="keyword">关键词</option><option value="semantic">语义（独立向量）</option>
                </select>
              </label>
              <label className="grid min-w-0 gap-1 text-xs font-medium text-slate-600">
                初加工状态
                <select aria-label="初加工状态" value={filters.processing_status || ''} disabled={busy} onChange={(event) => setFilters({ ...filters, processing_status: event.target.value as ProcessingStatus | '' })} className={FILTER_CONTROL_CLASS}>
                  <option value="">全部加工状态</option>{Object.entries(PROCESSING_LABELS).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
                </select>
              </label>
            </>
          ) : null}
          <label className="grid min-w-0 gap-1 text-xs font-medium text-slate-600">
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

        <fieldset className="min-w-0 border-t border-slate-100 pt-2.5" aria-describedby={fineFilterHintId} disabled={busy}>
          <legend className="pr-2 text-xs font-semibold text-slate-700">细筛选</legend>
          <p id={fineFilterHintId} className="mt-1 text-xs leading-5 text-slate-500">答案与解析仅检查库内正文是否有非空白文字，不检查配图，也不判断原卷是否提供答案或解析。</p>
          <div
            className={`mt-2 grid min-w-0 gap-3 sm:grid-cols-2 ${
              rolloutFilter ? 'xl:grid-cols-[minmax(0,2fr)_repeat(2,minmax(0,1fr))]' : 'xl:grid-cols-[minmax(0,2fr)_repeat(4,minmax(0,1fr))]'
            }`}
          >
            <label className="grid min-w-0 gap-1 text-xs font-medium text-slate-600">
              来源标题
              <input
                value={filters.source_title ?? ''}
                maxLength={120}
                onChange={(event) => setFilters({ ...filters, source_title: event.target.value })}
                className={`${FILTER_CONTROL_CLASS} placeholder:text-slate-400`}
                placeholder="输入试卷标题或学校名片段"
              />
            </label>
            <FineFilterSelect label="答案正文" options={TEXT_STATUS_OPTIONS} value={filters.answer_text_status} onChange={(answer_text_status) => setFilters({ ...filters, answer_text_status })} />
            <FineFilterSelect label="解析正文" options={TEXT_STATUS_OPTIONS} value={filters.solution_text_status} onChange={(solution_text_status) => setFilters({ ...filters, solution_text_status })} />
            {!rolloutFilter ? (
              <>
                <FineFilterSelect label="知识点状态" options={METADATA_STATE_OPTIONS} value={filters.knowledge_state} onChange={(knowledge_state) => setFilters({ ...filters, knowledge_state })} />
                <FineFilterSelect label="难度状态" options={METADATA_STATE_OPTIONS} value={filters.difficulty_state} onChange={(difficulty_state) => setFilters({ ...filters, difficulty_state })} />
              </>
            ) : null}
          </div>
        </fieldset>
        {!rolloutFilter ? (
          <TextbookFilter value={filters} onChange={(next) => setFilters({ ...filters, ...next })} open={textbookOpen}
            onOpenChange={(open) => {
              textbookOpenRef.current = open
              setTextbookOpen(open)
              // 展开目录不能再次触发收费的向量检索。语义模式只随显式搜索更新题数。
              if (open && !busy && !textbookCounts && appliedFiltersRef.current.search_mode !== 'semantic') {
                void load(appliedFiltersRef.current, 'refresh')
              }
            }} counts={countsMatch ? textbookCounts : undefined}
            needsSearch={!countsMatch || (!textbookCounts && appliedFilters.search_mode === 'semantic')} disabled={busy} />
        ) : null}
        {subjectSwitchNotice ? <p role="status" className="text-xs text-blue-700">{subjectSwitchNotice}</p> : null}

        <div className="flex flex-wrap items-center justify-end gap-2">
          <button
            type="button"
            onClick={resetFilters}
            disabled={busy || (!hasAppliedFilters && !hasDraftChanges && !filters.source_title && pagination.page === 1)}
            className="rounded-lg border border-slate-300 bg-white px-4 py-1.5 text-sm font-medium text-slate-700 shadow-2xs hover:bg-slate-50 disabled:opacity-50"
          >
            重置筛选
          </button>
          <button
            type="submit"
            disabled={busy}
            className="inline-flex items-center gap-1.5 rounded-lg bg-blue-600 px-4 py-1.5 text-sm font-medium text-white shadow-xs transition-all hover:bg-blue-700 active:scale-95 disabled:opacity-50"
          >
            {searching ? '搜索中' : '搜索'}
          </button>
        </div>
      </form>

      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-blue-600 pb-2 text-sm">
        <div className="flex items-center gap-4">
          <button
            type="button"
            disabled={busy || appliedFilters.search_mode === 'semantic'}
            onClick={() => changeSort({ sort_by: 'created_at', sort_order: 'desc' })}
            className={sort.sort_by === 'created_at' && appliedFilters.search_mode !== 'semantic' ? 'font-semibold text-blue-600' : 'text-slate-600 hover:text-slate-900 disabled:opacity-50'}
          >
            最新
          </button>
          <button
            type="button"
            disabled={busy || appliedFilters.search_mode === 'semantic'}
            onClick={() => changeSort({
              sort_by: 'name',
              sort_order: sort.sort_by === 'name' && sort.sort_order === 'asc' ? 'desc' : 'asc',
            })}
            className={sort.sort_by === 'name' && appliedFilters.search_mode !== 'semantic' ? 'font-semibold text-blue-600' : 'text-slate-600 hover:text-slate-900 disabled:opacity-50'}
          >
            题干排序
          </button>
        </div>
        <div className="text-xs text-slate-500">
          {hasLoaded ? (
            <>
              共 <span className="font-semibold text-rose-600">{pagination.total}</span> 道题目 ·{' '}
              {appliedFilters.search_mode === 'semantic' ? '语义检索（按相似度排序）' : '关键词检索'}
            </>
          ) : loading || searching ? '正在获取题目列表' : '尚未加载题目列表'}
        </div>
      </div>

      {hasDraftChanges ? <p className="text-xs text-amber-700">筛选有未应用的修改，点击“搜索”后生效；翻页和排序仅使用已应用条件。</p> : null}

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
          {appliedRollout ? (
            <>
              {appliedRolloutGrade !== null ? (
                <span className="rounded-full bg-sky-50 px-2.5 py-1 text-xs font-medium text-sky-800">
                  {shanghaiRolloutLabel(appliedRolloutSubject)} · {appliedRolloutGrade} · 可组卷 {manualComposer.selection.eligible.length} 题
                </span>
              ) : null}
              <button
                type="button"
                disabled={busy || !manualComposer.canTriggerCompose}
                onClick={manualComposer.compose}
                className="rounded-lg bg-indigo-600 px-4 py-2 text-sm font-medium text-white shadow-xs transition-all hover:bg-indigo-700 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-indigo-600 disabled:cursor-not-allowed disabled:bg-slate-300"
              >
                {manualComposer.state.generation !== null ? '正在组卷…' : '用所选题组卷'}
              </button>
            </>
          ) : null}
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
          {appliedRollout && appliedRolloutGrade === null ? (
            <p role="status" className="basis-full text-xs text-amber-800">
              请先在上方选择并应用高一、高二或高三年级，再用所选题组卷。
            </p>
          ) : appliedRollout && manualComposer.selection.eligible.length > 200 ? (
            <p role="status" className="basis-full text-xs text-amber-800">
              单卷最多手选 200 道题目，请减少勾选数量。
            </p>
          ) : appliedRollout && manualComposer.selection.excluded.length > 0 ? (
            <p role="status" className="basis-full text-xs text-amber-800">
              已排除 {manualComposer.selection.excluded.length} 道不符合条件的题目（仅支持{subjectLabel(appliedRolloutSubject)}正式主记录的选择题、填空题、{subjectQuestionTypeLabel(appliedRolloutSubject, 'subjective', '综合题')}，不含非{subjectLabel(appliedRolloutSubject)}、证明题、非正式或合并题）。
            </p>
          ) : null}
        </section>
      ) : null}

      <EnglishManualComposerPanel composer={manualComposer} />

      <GenerationBatchActions
        questions={selectedQuestions}
        disabled={busy}
        hideAiGeneration={appliedRollout}
        onClearSelection={clearSelection}
        onComplete={() => {
          if (appliedFiltersRef.current.search_mode !== 'semantic') void load(appliedFiltersRef.current, 'refresh')
        }}
      >
        {admin ? (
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
        ) : null}
      </GenerationBatchActions>
      {selecting && !appliedRollout ? <MetadataBatchActions questions={selectedQuestions} disabled={busy} /> : null}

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
        {loading || searching ? (
          <div className="min-w-0 overflow-hidden" aria-busy="true"><TableSkeleton aria-label="正在加载题目" rows={6} /></div>
        ) : !hasLoaded ? null : questions.length === 0 ? (
          <div className="px-6 py-16 text-center">
            <div className="mx-auto flex size-12 items-center justify-center rounded-xl bg-slate-100 text-slate-400">
              <HelpCircle className="size-6" />
            </div>
            <h2 className="mt-3 text-lg font-semibold text-slate-900">没有符合条件的题目</h2>
            <p className="mt-1 text-sm text-slate-500">
              {hasAppliedFilters ? '可调整搜索词或年份、区属筛选条件，或一键重置筛选重试。' : '在导入中心完成解析与审核后，正式题目会收录在这里。'}
            </p>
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
            {questions.map((question) => (
              <QuestionLibraryCard
                key={question.id}
                question={question}
                bankQuery={bankQuery}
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
    <label className="grid min-w-0 gap-1 text-xs font-medium text-slate-600">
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
