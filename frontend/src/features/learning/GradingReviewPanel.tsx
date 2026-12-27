// 模块职责：答卷自动批改的逐题核对、批量设分、改答重判与确认写入学情面板。

'use client'

import {
  AlertCircle,
  AlertTriangle,
  CheckCircle2,
  Compass,
  ExternalLink,
  FileText,
  Filter,
  Loader2,
  RotateCcw,
  Save,
  SkipForward,
  SlidersHorizontal,
  Trash2,
} from 'lucide-react'
import Link from 'next/link'
import { useEffect, useId, useMemo, useRef, useState, type FormEvent } from 'react'
import { toast } from 'sonner'

import {
  applyRedoReview,
  confirmGrading,
  getRedoSuggestions,
  reviseGrading,
  type GradeExamInput,
  type GradeItem,
  type GradingRun,
  type PaperMode,
  type RedoReviewSuggestions,
} from '@/lib/api/learningGrading'

import {
  COMMON_EXAM_CATEGORIES,
  COMMON_SUBJECTS,
  LIMITS,
  isValidIsoDate,
  parseDecimal,
  todayIsoDate,
} from './EditorValidation'
import { formatRate, formatScore } from './formatters'
import styles from './Grading.module.css'
import { GradingNavigator } from './GradingNavigator'
import navStyles from './GradingNavigator.module.css'
import {
  GradingMathText,
  ITEM_KIND_LABEL,
  ITEM_SOURCE_LABEL,
  ITEM_STATUS_META,
  RUN_STATUS_META,
  buildGradeEdits,
  canRuleRegrade,
  createRunDrafts,
  emptyAnswerText,
  formatGradingTime,
  getKnowledgeSourceMeta,
  getReferenceSourceMeta,
  gradingErrorMessage,
  isAnswerModified,
  isComplexKind,
  isItemDraftDirty,
  isItemNeedsReview,
  normalizeOptionalText,
  summarizeGradingItems,
  type ItemDraft,
  type ItemDraftErrors,
  gradingTitle,
  WORK_KIND_LABEL,
  ERROR_CAUSES,
  ERROR_CAUSE_LABEL,
} from './GradingTypes'
import { SheetPageButton } from './SheetPreview'

type ItemFilter = 'all' | 'uncertain' | 'wrong' | 'missing' | 'dirty'
type BatchScope = 'missing' | 'filtered' | 'choice' | 'fill_blank' | 'complex' | 'all'

function scrollBehavior(): ScrollBehavior {
  if (
    typeof window !== 'undefined'
    && typeof window.matchMedia === 'function'
    && window.matchMedia('(prefers-reduced-motion: reduce)').matches
  ) {
    return 'auto'
  }
  return 'smooth'
}

function scrollAndFocusElement(element: HTMLElement) {
  element.scrollIntoView({ behavior: scrollBehavior(), block: 'start' })
  element.focus({ preventScroll: true })
}

function isItemNeedsAttention(item: GradeItem): boolean {
  return isItemNeedsReview(item) || item.full_score === null || item.score === null
}

function formatSummaryScore(summary: ReturnType<typeof summarizeGradingItems>): {
  value: string
  sub: string
} {
  if (summary.count === 0) {
    return { value: '—', sub: '暂无题目' }
  }
  if (summary.allScored) {
    return {
      value: `${formatScore(summary.totalScore)} / ${formatScore(summary.totalFull)}`,
      sub: summary.rate !== null ? `得分率 ${formatRate(summary.rate)}` : '满分合计为 0',
    }
  }
  const hasAnyScore = summary.count > summary.missingScore
  const hasAnyFull = summary.count > summary.missingFull
  const missingParts = [
    summary.missingFull > 0 ? `缺满分 ${summary.missingFull} 题` : null,
    summary.missingScore > 0 ? `缺得分 ${summary.missingScore} 题` : null,
  ].filter((part): part is string => part !== null)

  if (!hasAnyScore && !hasAnyFull) {
    return {
      value: '待补分',
      sub: missingParts.join(' · '),
    }
  }
  return {
    value: `${hasAnyScore ? formatScore(summary.totalScore) : '待补'} / ${
      hasAnyFull ? formatScore(summary.totalFull) : '待设'
    }`,
    sub: missingParts.join(' · '),
  }
}

export interface GradingReviewPanelProps {
  studentId: string
  run: GradingRun
  busyGlobal: boolean
  onRunUpdated: (run: GradingRun, studentId: string) => void
  onConfirmed: (run: GradingRun, studentId: string) => void
  onRequestDiscard: () => void
  onDirtyChange: (dirty: boolean) => void
  onBusyChange: (busy: boolean) => void
  onViewExamReport: (examId: string) => void
}

interface ConfirmFormDraft {
  name: string
  exam_date: string
  category: string
  subject: string
  paper_mode: '' | PaperMode
}

interface ConfirmFormErrors {
  name?: string
  exam_date?: string
  category?: string
  subject?: string
  paper_mode?: string
}

const PAPER_MODE_OPTIONS: readonly (readonly ['' | PaperMode, string])[] = [
  ['', '自动识别（满分 ≥ 100 计入整卷题位）'],
  ['full_shanghai', '上海标准整卷'],
  ['obj_drill', '选填专项练（仅计选填题位）'],
  ['subj_drill', '解答专项练（仅计解答题位）'],
  ['custom', '非常规卷（不计入题位统计）'],
]

function defaultConfirmForm(run: GradingRun): ConfirmFormDraft {
  return {
    name: run.work_kind ? gradingTitle(run) : run.exam_name || run.paper_title || '',
    exam_date: run.work_date ?? todayIsoDate(),
    category: run.work_kind ? WORK_KIND_LABEL[run.work_kind] : '单元测试',
    subject: '数学',
    paper_mode: run.paper_mode ?? '',
  }
}

function validateConfirmForm(draft: ConfirmFormDraft): {
  ok: true
  data: GradeExamInput
} | {
  ok: false
  errors: ConfirmFormErrors
} {
  const errors: ConfirmFormErrors = {}
  const name = draft.name.trim()
  const examDate = draft.exam_date.trim()
  const category = draft.category.trim()
  const subject = draft.subject.trim()

  if (!name) errors.name = '请填写考试名称'
  else if (name.length > LIMITS.examName) errors.name = `考试名称最多 ${LIMITS.examName} 个字符`

  if (!examDate) errors.exam_date = '请选择考试日期'
  else if (!isValidIsoDate(examDate)) errors.exam_date = '日期格式须为有效的 YYYY-MM-DD'

  if (!category) errors.category = '请填写考试类别'
  else if (category.length > LIMITS.category) errors.category = `考试类别最多 ${LIMITS.category} 个字符`

  if (!subject) errors.subject = '请填写学科名称'
  else if (subject.length > LIMITS.subject) errors.subject = `学科名称最多 ${LIMITS.subject} 个字符`

  if (Object.keys(errors).length > 0) {
    return { ok: false, errors }
  }
  return {
    ok: true,
    data: {
      name,
      exam_date: examDate,
      category,
      subject,
      paper_mode: draft.paper_mode || null,
    },
  }
}

function RedoReviewBanner({ studentId, run }: { studentId: string; run: GradingRun }) {
  const active = Boolean(run.task_id) && (Boolean(run.published_at) || run.status === 'confirmed')
  const [state, setState] = useState<{ data?: RedoReviewSuggestions; applied?: boolean }>({})
  const [applying, setApplying] = useState(false)

  useEffect(() => {
    if (!active) return
    const controller = new AbortController()
    getRedoSuggestions(studentId, run.id, controller.signal)
      .then((data) => {
        if (!controller.signal.aborted) setState({ data })
      })
      .catch(() => {
        // 静默忽略非关键提示加载失败，避免阻塞主审核流。
      })
    return () => controller.abort()
  }, [active, studentId, run.id, run.version])

  const data = state.data
  if (!active || !data || (data.suggested_mastered.length === 0 && data.repeated_failed.length === 0)) {
    return null
  }

  async function handleApply() {
    if (!data || applying || state.applied) return
    setApplying(true)
    try {
      await applyRedoReview(studentId, run.id, {
        mastered: data.suggested_mastered.map((item) => ({ work_id: item.work_id, index: item.index })),
        failed: data.repeated_failed.map((item) => ({ work_id: item.work_id, index: item.index })),
      })
      setState({ data, applied: true })
      toast.success('已完成重做卷复验销账与二刷仍错标记')
    } catch (error) {
      toast.error(gradingErrorMessage(error, '应用重做复验结果失败，请重试'))
    } finally {
      setApplying(false)
    }
  }

  return (
    <div className={`${styles.callout} ${state.applied ? styles.calloutGreen : styles.calloutAmber}`} role="status">
      <CheckCircle2 size={18} className={styles.calloutIcon} aria-hidden="true" />
      <div className={styles.calloutBody}>
        <p className={styles.calloutTitle}>
          重做巩固卷回传复验建议{data.task_title ? `（${data.task_title}）` : ''}
        </p>
        <span>
          {data.suggested_mastered.length > 0
            ? `本次独立答对、建议销账为「已攻克」：原第 ${data.suggested_mastered.map((i) => i.original_number).join('、')} 题。`
            : ''}
          {data.repeated_failed.length > 0
            ? ` 二刷仍未做对、建议标高危：原第 ${data.repeated_failed.map((i) => i.original_number).join('、')} 题。`
            : ''}
        </span>
      </div>
      <button
        type="button"
        className={styles.secondaryBtn}
        disabled={applying || Boolean(state.applied)}
        onClick={() => void handleApply()}
      >
        {state.applied ? '已确认销账' : applying ? '正在更新…' : '一键确认销账与记错'}
      </button>
    </div>
  )
}

export function GradingReviewPanel({
  studentId,
  run,
  busyGlobal,
  onRunUpdated,
  onConfirmed,
  onRequestDiscard,
  onDirtyChange,
  onBusyChange,
  onViewExamReport,
}: GradingReviewPanelProps) {
  const [confirmForm, setConfirmForm] = useState<ConfirmFormDraft>(() => defaultConfirmForm(run))
  const [confirmErrors, setConfirmErrors] = useState<ConfirmFormErrors>({})
  const [confirmErrorBanner, setConfirmErrorBanner] = useState<string | null>(null)
  const [confirming, setConfirming] = useState(false)
  const [saving, setSaving] = useState(false)

  const mountedRef = useRef(true)
  const confirmingRef = useRef(false)
  const activeTargetRef = useRef({ studentId, runId: run.id, version: run.version })

  useEffect(() => {
    activeTargetRef.current = { studentId, runId: run.id, version: run.version }
  }, [run.id, run.version, studentId])

  useEffect(() => {
    mountedRef.current = true
    return () => {
      mountedRef.current = false
      onBusyChange(false)
    }
  }, [onBusyChange])

  useEffect(() => {
    onBusyChange(saving || confirming)
  }, [confirming, onBusyChange, saving])

  return (
    <GradingReviewInner
      key={`${run.id}:${run.version}`}
      studentId={studentId}
      run={run}
      busyGlobal={busyGlobal}
      confirmForm={confirmForm}
      confirmErrors={confirmErrors}
      confirmErrorBanner={confirmErrorBanner}
      confirming={confirming}
      saving={saving}
      onSavingChange={setSaving}
      onChangeConfirmForm={(field, value) => {
        setConfirmForm((prev) => ({ ...prev, [field]: value }))
        setConfirmErrors((prev) => {
          if (!prev[field]) return prev
          const next = { ...prev }
          delete next[field]
          return next
        })
        setConfirmErrorBanner(null)
      }}
      onSubmitConfirm={async () => {
        if (confirmingRef.current || saving || busyGlobal) return
        const validated = validateConfirmForm(confirmForm)
        if (!validated.ok) {
          setConfirmErrors(validated.errors)
          return
        }
        const reqStudentId = studentId
        const reqRunId = run.id
        const reqVersion = run.version
        confirmingRef.current = true
        setConfirmErrors({})
        setConfirmErrorBanner(null)
        setConfirming(true)
        try {
          const confirmed = await confirmGrading(reqStudentId, reqRunId, reqVersion, validated.data)
          confirmingRef.current = false
          if (!mountedRef.current) return
          const cur = activeTargetRef.current
          if (cur.studentId !== reqStudentId || cur.runId !== reqRunId || cur.version !== reqVersion) {
            setConfirming(false)
            return
          }
          setConfirming(false)
          onDirtyChange(false)
          onConfirmed(confirmed, reqStudentId)
        } catch (error) {
          confirmingRef.current = false
          if (!mountedRef.current) return
          setConfirming(false)
          const cur = activeTargetRef.current
          if (cur.studentId !== reqStudentId || cur.runId !== reqRunId || cur.version !== reqVersion) {
            return
          }
          setConfirmErrorBanner(
            gradingErrorMessage(error, '确认写入学情失败，请刷新记录核对后重试。'),
          )
        }
      }}
      onRunUpdated={onRunUpdated}
      onRequestDiscard={onRequestDiscard}
      onDirtyChange={onDirtyChange}
      onViewExamReport={onViewExamReport}
    />
  )
}

interface GradingReviewInnerProps {
  studentId: string
  run: GradingRun
  busyGlobal: boolean
  confirmForm: ConfirmFormDraft
  confirmErrors: ConfirmFormErrors
  confirmErrorBanner: string | null
  confirming: boolean
  saving: boolean
  onSavingChange: (saving: boolean) => void
  onChangeConfirmForm: (field: keyof ConfirmFormDraft, value: string) => void
  onSubmitConfirm: () => Promise<void>
  onRunUpdated: (run: GradingRun, studentId: string) => void
  onRequestDiscard: () => void
  onDirtyChange: (dirty: boolean) => void
  onViewExamReport: (examId: string) => void
}

function GradingReviewInner({
  studentId,
  run,
  busyGlobal,
  confirmForm,
  confirmErrors,
  confirmErrorBanner,
  confirming,
  saving,
  onSavingChange,
  onChangeConfirmForm,
  onSubmitConfirm,
  onRunUpdated,
  onRequestDiscard,
  onDirtyChange,
  onViewExamReport,
}: GradingReviewInnerProps) {
  const idPrefix = useId()
  const editable = run.status === 'ready'
  const baselines = useMemo(() => createRunDrafts(run.items), [run.items])
  const [drafts, setDrafts] = useState<ItemDraft[]>(() => createRunDrafts(run.items))
  const [rowErrors, setRowErrors] = useState<Record<number, ItemDraftErrors>>({})
  const [filter, setFilter] = useState<ItemFilter>('all')
  const [saveError, setSaveError] = useState<string | null>(null)
  const [batchOpen, setBatchOpen] = useState(false)
  const [batchScope, setBatchScope] = useState<BatchScope>('missing')
  const [batchValue, setBatchValue] = useState('')
  const [batchError, setBatchError] = useState<string | null>(null)
  const [activeItemIndex, setActiveItemIndex] = useState<number | null>(null)
  const [navCollapsed, setNavCollapsed] = useState(false)
  const [jumpNotice, setJumpNotice] = useState<string | null>(null)

  const mountedRef = useRef(true)
  const savingRef = useRef(false)
  const activeTargetRef = useRef({ studentId, runId: run.id, version: run.version })
  const navigatorRef = useRef<HTMLElement | null>(null)
  const cardRefs = useRef<Map<number, HTMLElement>>(new Map())
  const pendingJumpIndexRef = useRef<number | null>(null)

  useEffect(() => {
    activeTargetRef.current = { studentId, runId: run.id, version: run.version }
  }, [run.id, run.version, studentId])

  useEffect(() => {
    mountedRef.current = true
    return () => {
      mountedRef.current = false
      onSavingChange(false)
    }
  }, [onSavingChange])

  const summary = useMemo(() => summarizeGradingItems(run.items), [run.items])

  const dirtyIndexes = useMemo(() => {
    if (!editable) return new Set<number>()
    const dirty = new Set<number>()
    for (let i = 0; i < drafts.length; i += 1) {
      const draft = drafts[i]
      const base = baselines[i]
      if (draft && base && isItemDraftDirty(draft, base)) {
        dirty.add(i)
      }
    }
    return dirty
  }, [baselines, drafts, editable])

  const dirtyCount = dirtyIndexes.size
  const locked = saving || confirming || busyGlobal

  useEffect(() => {
    onDirtyChange(editable && dirtyCount > 0)
  }, [dirtyCount, editable, onDirtyChange])

  const visibleEntries = useMemo(() => {
    return run.items
      .map((item, index) => ({ item, index }))
      .filter(({ item, index }) => {
        if (filter === 'uncertain') return isItemNeedsReview(item)
        if (filter === 'wrong') {
          return item.status === 'incorrect' || item.status === 'partial' || item.status === 'blank'
        }
        if (filter === 'missing') return item.full_score === null || item.score === null
        if (filter === 'dirty') return dirtyIndexes.has(index)
        return true
      })
  }, [dirtyIndexes, filter, run.items])

  const visibleIndexSet = useMemo(
    () => new Set(visibleEntries.map((entry) => entry.index)),
    [visibleEntries],
  )

  const attentionIndexes = useMemo(() => {
    const indexes: number[] = []
    for (let index = 0; index < run.items.length; index += 1) {
      const item = run.items[index]
      if (item && isItemNeedsAttention(item)) {
        indexes.push(index)
      }
    }
    return indexes
  }, [run.items])

  useEffect(() => {
    const targetIndex = pendingJumpIndexRef.current
    if (targetIndex === null) return
    const targetEl = cardRefs.current.get(targetIndex)
    if (!targetEl) return
    pendingJumpIndexRef.current = null
    scrollAndFocusElement(targetEl)
  }, [filter, visibleEntries])

  const handleSelectFilter = (nextFilter: ItemFilter) => {
    pendingJumpIndexRef.current = null
    setJumpNotice(null)
    setFilter(nextFilter)
  }

  const handleJumpToItem = (index: number) => {
    const targetItem = run.items[index]
    if (!targetItem) return
    setActiveItemIndex(index)

    if (visibleIndexSet.has(index)) {
      pendingJumpIndexRef.current = null
      setJumpNotice(null)
      const targetEl = cardRefs.current.get(index)
      if (targetEl) {
        scrollAndFocusElement(targetEl)
      }
      return
    }

    const label = targetItem.number.trim() || String(index + 1)
    pendingJumpIndexRef.current = index
    setFilter('all')
    setJumpNotice(`第 ${label} 题不在当前筛选内，已切回「全部」并定位（未保存修改已保留）。`)
  }

  const handleJumpNextAttention = () => {
    if (attentionIndexes.length === 0) return
    const nextIndex =
      activeItemIndex === null
        ? attentionIndexes[0]
        : (attentionIndexes.find((idx) => idx > activeItemIndex) ?? attentionIndexes[0])
    if (nextIndex !== undefined) {
      handleJumpToItem(nextIndex)
    }
  }

  const handleBackToNavigator = () => {
    setNavCollapsed(false)
    const navEl = navigatorRef.current
    if (navEl) {
      scrollAndFocusElement(navEl)
    }
  }

  const setCardRef = (index: number, el: HTMLElement | null) => {
    if (el) cardRefs.current.set(index, el)
    else cardRefs.current.delete(index)
  }

  const clearRowError = (index: number, field?: keyof ItemDraftErrors) => {
    setRowErrors((prev) => {
      const current = prev[index]
      if (!current) return prev
      if (!field) {
        const next = { ...prev }
        delete next[index]
        return next
      }
      if (!current[field]) return prev
      const copy = { ...current }
      delete copy[field]
      const next = { ...prev }
      if (Object.keys(copy).length === 0) delete next[index]
      else next[index] = copy
      return next
    })
  }

  const handleAnswerChange = (index: number, nextAnswer: string) => {
    if (!editable || locked) return
    const base = baselines[index]
    setDrafts((prev) =>
      prev.map((row, idx) => {
        if (idx !== index) return row
        const wasBaselineAnswer = base
          ? normalizeOptionalText(row.answer) === normalizeOptionalText(base.answer)
          : false
        const divergesFromBaseline = base
          ? normalizeOptionalText(nextAnswer) !== normalizeOptionalText(base.answer)
          : true
        // 改答案时清空原先的人工给分与备注，除非用户之后重新输入。
        const shouldClearManual = row.manualFromServer || (wasBaselineAnswer && divergesFromBaseline)
        if (shouldClearManual) {
          return {
            ...row,
            answer: nextAnswer,
            manualScore: '',
            note: '',
            manualFromServer: false,
            noteFromServer: false,
          }
        }
        return { ...row, answer: nextAnswer }
      }),
    )
    clearRowError(index, 'manualScore')
    setSaveError(null)
  }

  const handleFullScoreChange = (index: number, nextValue: string) => {
    if (!editable || locked) return
    setDrafts((prev) =>
      prev.map((row, idx) => (idx === index ? { ...row, fullScore: nextValue } : row)),
    )
    clearRowError(index, 'fullScore')
    clearRowError(index, 'manualScore')
    setSaveError(null)
  }

  const handleManualScoreChange = (index: number, nextValue: string) => {
    if (!editable || locked) return
    setDrafts((prev) =>
      prev.map((row, idx) => {
        if (idx !== index) return row
        const clearedManual = nextValue.trim() === ''
        // 清空原有人工分时同步清空对应旧诊断；改动原有人工分且旧诊断为自动给分文字时也清空，避免旧分值文案重新提交。
        const clearOldNote =
          row.noteFromServer && (clearedManual || /^教师核对后给分\s/.test(row.note.trim()))
        return {
          ...row,
          manualScore: nextValue,
          manualFromServer: false,
          note: clearOldNote ? '' : row.note,
          noteFromServer: clearOldNote ? false : row.noteFromServer,
        }
      }),
    )
    clearRowError(index, 'manualScore')
    setSaveError(null)
  }

  const handleNoteChange = (index: number, nextValue: string) => {
    if (!editable || locked) return
    setDrafts((prev) =>
      prev.map((row, idx) =>
        idx === index ? { ...row, note: nextValue, noteFromServer: false } : row,
      ),
    )
    setSaveError(null)
  }

  const handleErrorCauseChange = (index: number, nextValue: ItemDraft['errorCause']) => {
    if (!editable || locked) return
    setDrafts((prev) => prev.map((row, idx) => (idx === index ? { ...row, errorCause: nextValue } : row)))
    clearRowError(index, 'errorCause')
    setSaveError(null)
  }

  const handleResetRow = (index: number) => {
    const base = baselines[index]
    if (!base || locked) return
    setDrafts((prev) => prev.map((row, idx) => (idx === index ? { ...base } : row)))
    clearRowError(index)
    setSaveError(null)
  }

  const handleResetAll = () => {
    if (locked) return
    setDrafts(baselines.map((item) => ({ ...item })))
    setRowErrors({})
    setSaveError(null)
    if (filter === 'dirty') handleSelectFilter('all')
  }

  const handleApplyBatchFullScore = () => {
    if (!editable || locked) return
    const parsed = parseDecimal(batchValue, '统一满分')
    if (parsed.kind === 'empty') {
      setBatchError('请输入要批量设置的满分分值')
      return
    }
    if (parsed.kind === 'error') {
      setBatchError(parsed.message)
      return
    }
    if (parsed.value <= 0 || parsed.value > 10000) {
      setBatchError('满分须大于 0 且不超过 10000')
      return
    }

    const visibleIndexSet = new Set(visibleEntries.map((entry) => entry.index))
    const formatted = String(parsed.value)
    let matchedCount = 0

    const updated = drafts.map((row, index) => {
      const item = run.items[index]
      if (!item) return row
      const match =
        batchScope === 'all'
          ? true
          : batchScope === 'filtered'
            ? visibleIndexSet.has(index)
            : batchScope === 'missing'
              ? row.fullScore.trim() === ''
              : batchScope === 'choice'
                ? item.kind === 'choice'
                : batchScope === 'fill_blank'
                  ? item.kind === 'fill_blank'
                  : isComplexKind(item.kind)
      if (!match) return row
      matchedCount += 1
      return { ...row, fullScore: formatted }
    })

    if (matchedCount === 0) {
      setBatchError('当前批量范围内没有匹配的题目')
      return
    }
    setDrafts(updated)
    setBatchError(null)
    setRowErrors({})
    setSaveError(null)
    toast.success(`已为 ${matchedCount} 道题填入满分 ${formatted} 分，请点击「保存并重判」生效`)
  }

  const handleSave = async () => {
    if (!editable || locked || dirtyCount === 0 || savingRef.current) return
    const built = buildGradeEdits(run.items, drafts, baselines)
    if (!built.ok) {
      setRowErrors(built.errors)
      setSaveError(`有 ${built.count} 处分数填写有误，请修正标红题目后再保存。`)
      return
    }
    if (built.edits.length === 0) return

    const reqStudentId = studentId
    const reqRunId = run.id
    const reqVersion = run.version
    savingRef.current = true
    setRowErrors({})
    setSaveError(null)
    onSavingChange(true)
    try {
      const updated = await reviseGrading(reqStudentId, reqRunId, reqVersion, built.edits)
      savingRef.current = false
      if (!mountedRef.current) return
      const cur = activeTargetRef.current
      if (cur.studentId !== reqStudentId || cur.runId !== reqRunId || cur.version !== reqVersion) {
        onSavingChange(false)
        return
      }
      onSavingChange(false)
      onDirtyChange(false)
      toast.success(`已保存 ${built.edits.length} 题修改并更新判分结果`)
      onRunUpdated(updated, reqStudentId)
    } catch (error) {
      savingRef.current = false
      if (!mountedRef.current) return
      onSavingChange(false)
      const cur = activeTargetRef.current
      if (cur.studentId !== reqStudentId || cur.runId !== reqRunId || cur.version !== reqVersion) {
        return
      }
      setSaveError(gradingErrorMessage(error, '保存修改失败，请检查网络或刷新记录后重试。'))
    }
  }

  const handleConfirmSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    if (!canConfirmNow || locked) return
    void onSubmitConfirm()
  }

  const canConfirmNow = editable && dirtyCount === 0 && summary.canConfirmServerState
  const statusMeta = RUN_STATUS_META[run.status]
  const confirmedExamId = run.status === 'confirmed' ? run.exam_id : null
  const scoreDisplay = formatSummaryScore(summary)

  return (
    <div className={styles.mainStage}>
      {/* 顶部记录概览卡 */}
      <section className={styles.card} aria-label="批改记录汇总">
        <div className={styles.cardHeader}>
          <div className={styles.cardHeading}>
            <div className={styles.cardTitleRow}>
              <span
                className={run.status === 'confirmed' ? styles.accentDotGreen : styles.accentDot}
                aria-hidden="true"
              />
              <h2 className={styles.cardTitle}>
                {gradingTitle(run)}
              </h2>
              <span className={`${styles.badge} ${statusMeta.badgeClass}`}>{statusMeta.label}</span>
              <span className={`${styles.badge} ${styles.badgeNeutral}`}>
                {run.page_count > 0 ? `共 ${run.page_count} 页` : '标准卷手填'}
              </span>
            </div>
            <p className={styles.cardSubtitle}>
              创建于 {formatGradingTime(run.created_at)}
              {run.paper_id && (
                <>
                  {' · 关联标准卷：'}
                  <Link
                    href={`/papers/${encodeURIComponent(run.paper_id)}`}
                    className={styles.inlineLink}
                  >
                    {run.paper_title || '查看标准卷'}
                    <ExternalLink size={12} aria-hidden="true" />
                  </Link>
                </>
              )}
            </p>
          </div>

          <div className={styles.topBarActions}>
            {confirmedExamId && (
              <button
                type="button"
                className={styles.primaryBtn}
                disabled={locked}
                onClick={() => onViewExamReport(confirmedExamId)}
              >
                <FileText size={14} aria-hidden="true" />
                查看本次考试报告
              </button>
            )}
            {editable && (
              <button
                type="button"
                className={styles.dangerBtn}
                disabled={locked}
                onClick={onRequestDiscard}
              >
                <Trash2 size={14} aria-hidden="true" />
                删除草稿
              </button>
            )}
          </div>
        </div>

        {run.status === 'confirmed' && (
          <div className={`${styles.callout} ${styles.calloutGreen}`} role="status">
            <CheckCircle2 size={18} className={styles.calloutIcon} aria-hidden="true" />
            <div className={styles.calloutBody}>
              <p className={styles.calloutTitle}>已写入正式学情成绩（只读归档）</p>
              <span>
                考试「{run.exam_name || '已生成考试'}」已生成报告；名称、日期、类别或排名可在考试记录中修改。
              </span>
            </div>
          </div>
        )}

        <RedoReviewBanner studentId={studentId} run={run} />

        {/* 核心汇总 KPI */}
        <div className={styles.kpiStrip}>
          <div className={styles.kpiBox}>
            <span className={styles.kpiLabel}>已保存总分 / 满分</span>
            <span className={styles.kpiValue}>{scoreDisplay.value}</span>
            <span className={styles.kpiSub}>{scoreDisplay.sub}</span>
          </div>

          <div className={styles.kpiBox}>
            <span className={styles.kpiLabel}>题目分布（共 {summary.count} 题）</span>
            <span className={styles.kpiValue}>{summary.correct} 题全对</span>
            <span className={styles.kpiSub}>
              部分 {summary.partial} · 错 {summary.incorrect} · 未答 {summary.blank}
            </span>
          </div>

          <div className={styles.kpiBox}>
            <span className={styles.kpiLabel}>待核对题目</span>
            <span className={styles.kpiValue}>{summary.uncertain} 题</span>
            <span className={styles.kpiSub}>
              {summary.uncertain > 0 ? '核对清零后可写入学情' : '已全部核对'}
            </span>
          </div>

          <div className={styles.kpiBox}>
            <span className={styles.kpiLabel}>{editable ? '未保存修改' : '记录状态'}</span>
            <span className={styles.kpiValue}>
              {editable ? `${dirtyCount} 题` : '已锁定'}
            </span>
            <span className={styles.kpiSub}>
              {editable
                ? dirtyCount > 0
                  ? '保存并重判后生效'
                  : '与已保存记录一致'
                : `版本号 v${run.version}`}
            </span>
          </div>
        </div>

        <p className={navStyles.kpiFootnote}>
          当前统计基于已保存结果
          {editable && dirtyCount > 0
            ? `，另有 ${dirtyCount} 题草稿改动将在「保存并重判」后更新。`
            : editable
              ? '，草稿改动需点击「保存并重判」后计入。'
              : '（只读归档）。'}
        </p>
      </section>

      {/* 紧凑题号导航 */}
      <GradingNavigator
        items={run.items}
        dirtyIndexes={dirtyIndexes}
        visibleIndexes={visibleIndexSet}
        filterActive={filter !== 'all'}
        activeIndex={activeItemIndex}
        attentionCount={attentionIndexes.length}
        collapsed={navCollapsed}
        onToggleCollapsed={() => setNavCollapsed((prev) => !prev)}
        onJumpTo={handleJumpToItem}
        onJumpNextAttention={handleJumpNextAttention}
        containerRef={navigatorRef}
      />

      {/* 吸顶筛选 + 返回导航 + 批量设分 + 保存操作条 */}
      <div className={styles.toolbarBar} role="region" aria-label="题目筛选与保存工具栏">
        <div className={styles.filterGroup} role="group" aria-label="筛选题目">
          <Filter size={14} color="#7b889b" aria-hidden="true" />
          <button
            type="button"
            className={`${styles.chipBtn} ${filter === 'all' ? styles.chipBtnActive : ''}`}
            aria-pressed={filter === 'all'}
            onClick={() => handleSelectFilter('all')}
          >
            全部 ({summary.count})
          </button>
          <button
            type="button"
            className={`${styles.chipBtn} ${filter === 'uncertain' ? styles.chipBtnActive : ''}`}
            aria-pressed={filter === 'uncertain'}
            onClick={() => handleSelectFilter('uncertain')}
          >
            待核对 ({summary.uncertain})
          </button>
          <button
            type="button"
            className={`${styles.chipBtn} ${filter === 'wrong' ? styles.chipBtnActive : ''}`}
            aria-pressed={filter === 'wrong'}
            onClick={() => handleSelectFilter('wrong')}
          >
            错题/失分 ({summary.wrongOrLost})
          </button>
          {summary.missingAnyScore > 0 && (
            <button
              type="button"
              className={`${styles.chipBtn} ${filter === 'missing' ? styles.chipBtnActive : ''}`}
              aria-pressed={filter === 'missing'}
              onClick={() => handleSelectFilter('missing')}
            >
              待补分 ({summary.missingAnyScore})
            </button>
          )}
          {editable && dirtyCount > 0 && (
            <button
              type="button"
              className={`${styles.chipBtn} ${filter === 'dirty' ? styles.chipBtnActive : ''}`}
              aria-pressed={filter === 'dirty'}
              onClick={() => handleSelectFilter('dirty')}
            >
              已改未存 ({dirtyCount})
            </button>
          )}
        </div>

        {(editable || run.items.length > 0) && (
          <div className={styles.toolbarActions}>
            {run.items.length > 0 && (
              <button
                type="button"
                className={styles.ghostBtn}
                onClick={handleBackToNavigator}
              >
                <Compass size={13} aria-hidden="true" />
                题号导航
              </button>
            )}
            {attentionIndexes.length > 0 && (
              <button
                type="button"
                className={styles.ghostBtn}
                onClick={handleJumpNextAttention}
              >
                <SkipForward size={13} aria-hidden="true" />
                下一待核/补分
              </button>
            )}
            {editable && (
              <>
                <button
                  type="button"
                  className={styles.ghostBtn}
                  disabled={locked || run.items.length === 0}
                  aria-expanded={batchOpen}
                  onClick={() => {
                    setBatchOpen((prev) => !prev)
                    setBatchError(null)
                  }}
                >
                  <SlidersHorizontal size={13} aria-hidden="true" />
                  批量设满分
                </button>
                {dirtyCount > 0 && (
                  <button
                    type="button"
                    className={styles.ghostBtn}
                    disabled={locked}
                    onClick={handleResetAll}
                  >
                    <RotateCcw size={13} aria-hidden="true" />
                    放弃修改
                  </button>
                )}
                <button
                  type="button"
                  className={styles.primaryBtn}
                  disabled={locked || dirtyCount === 0}
                  onClick={() => void handleSave()}
                >
                  {saving ? (
                    <Loader2 size={14} className={styles.spin} aria-hidden="true" />
                  ) : (
                    <Save size={14} aria-hidden="true" />
                  )}
                  {saving
                    ? '保存并重判中…'
                    : dirtyCount > 0
                      ? `保存并重判 (${dirtyCount} 题)`
                      : '保存并重判'}
                </button>
              </>
            )}
          </div>
        )}
      </div>

      {jumpNotice && (
        <p className={navStyles.jumpNotice} role="status" aria-live="polite">
          {jumpNotice}
        </p>
      )}

      {/* 批量设置满分展开条 */}
      {editable && batchOpen && (
        <div className={styles.batchBar} role="region" aria-label="批量设置多题满分">
          <div className={styles.batchField}>
            <label htmlFor={`${idPrefix}-batch-scope`} className={styles.fieldLabel}>
              适用范围
            </label>
            <select
              id={`${idPrefix}-batch-scope`}
              className={styles.select}
              disabled={locked}
              value={batchScope}
              onChange={(event) => {
                setBatchScope(event.target.value as BatchScope)
                setBatchError(null)
              }}
            >
              <option value="missing">仅未填满分的题目</option>
              <option value="filtered">当前筛选出的题目</option>
              <option value="choice">全部选择题</option>
              <option value="fill_blank">全部填空题</option>
              <option value="complex">全部解答 / 证明题</option>
              <option value="all">全部题目</option>
            </select>
          </div>

          <div className={styles.batchField}>
            <label htmlFor={`${idPrefix}-batch-score`} className={styles.fieldLabel}>
              统一满分（分）
            </label>
            <input
              id={`${idPrefix}-batch-score`}
              type="text"
              inputMode="decimal"
              disabled={locked}
              value={batchValue}
              placeholder="例如 5"
              className={`${styles.input} ${styles.inputNumeric} ${batchError ? styles.inputError : ''}`}
              onChange={(event) => {
                setBatchValue(event.target.value)
                setBatchError(null)
              }}
              onKeyDown={(event) => {
                if (event.key === 'Enter') {
                  event.preventDefault()
                  handleApplyBatchFullScore()
                }
              }}
            />
          </div>

          <button
            type="button"
            className={styles.secondaryBtn}
            disabled={locked}
            onClick={handleApplyBatchFullScore}
          >
            应用到草稿
          </button>

          {batchError && <p className={styles.fieldError}>{batchError}</p>}
        </div>
      )}

      {saveError && (
        <div className={`${styles.callout} ${styles.calloutRed}`} role="alert">
          <AlertCircle size={17} className={styles.calloutIcon} aria-hidden="true" />
          <div className={styles.calloutBody}>
            <span>{saveError}</span>
          </div>
        </div>
      )}

      {/* 逐题卡片列表 */}
      {run.items.length === 0 ? (
        <section className={styles.statePanel} aria-label="无题目空态">
          <h3 className={styles.stateTitle}>本次批改记录未包含任何题目</h3>
          <p className={styles.stateDesc}>
            可能因答卷图像过于模糊或所选标准卷尚无题目。您可删除此草稿后重新上传清晰答卷或更换标准卷。
          </p>
        </section>
      ) : visibleEntries.length === 0 ? (
        <section className={styles.statePanel} aria-label="筛选无匹配题目">
          <h3 className={styles.stateTitle}>当前筛选条件下没有匹配的题目</h3>
          <button
            type="button"
            className={styles.secondaryBtn}
            onClick={() => handleSelectFilter('all')}
          >
            查看全部 {run.items.length} 道题
          </button>
        </section>
      ) : (
        <div className={styles.itemList} aria-label="逐题批改与诊断明细">
          {visibleEntries.map(({ item, index }) => {
            const draft = drafts[index]
            const base = baselines[index]
            if (!draft || !base) return null
            return (
              <GradingItemCard
                key={`${index}-${item.key ?? item.number}`}
                idPrefix={`${idPrefix}-item-${index}`}
                index={index}
                item={item}
                draft={draft}
                baseline={base}
                errors={rowErrors[index]}
                editable={editable}
                disabled={locked}
                active={activeItemIndex === index}
                cardRef={(el) => setCardRef(index, el)}
                onCardFocus={() => setActiveItemIndex(index)}
                onAnswerChange={(val) => handleAnswerChange(index, val)}
                onFullScoreChange={(val) => handleFullScoreChange(index, val)}
                onManualScoreChange={(val) => handleManualScoreChange(index, val)}
                onNoteChange={(val) => handleNoteChange(index, val)}
                onErrorCauseChange={(val) => handleErrorCauseChange(index, val)}
                onReset={() => handleResetRow(index)}
              />
            )
          })}
        </div>
      )}

      {/* 底部：确认写入学情表单（仅 ready 草稿可见） */}
      {editable && (
        <section className={styles.card} aria-label="确认批改并写入学情">
          <div className={styles.cardHeader}>
            <div className={styles.cardHeading}>
              <div className={styles.cardTitleRow}>
                <span className={styles.accentDotGreen} aria-hidden="true" />
                <h3 className={styles.cardTitle}>确认并写入学情成绩</h3>
              </div>
            </div>
          </div>

          {!canConfirmNow ? (
            <div className={`${styles.callout} ${styles.calloutAmber}`} role="status">
              <AlertTriangle size={18} className={styles.calloutIcon} aria-hidden="true" />
              <div className={styles.calloutBody}>
                <p className={styles.calloutTitle}>满足以下条件后可写入学情</p>
                <ul className={styles.calloutList}>
                  {run.items.length === 0 && <li>当前记录没有可写入的题目。</li>}
                  {dirtyCount > 0 && (
                    <li>
                      <strong>{dirtyCount}</strong> 题修改未保存，请先点击「保存并重判」。
                    </li>
                  )}
                  {summary.uncertain > 0 && (
                    <li>
                      <strong>{summary.uncertain}</strong> 题待核对，请核对给分并保存。
                    </li>
                  )}
                  {(summary.missingFull > 0 || summary.missingScore > 0) && (
                    <li>
                      <strong>{summary.missingAnyScore}</strong> 题待补分（缺满分{' '}
                      {summary.missingFull} 题，缺得分 {summary.missingScore} 题），请补齐并保存。
                    </li>
                  )}
                </ul>
                <div className={styles.quickScoreRow}>
                  {summary.uncertain > 0 && (
                    <button
                      type="button"
                      className={styles.quickBtn}
                      onClick={() => {
                        handleSelectFilter('uncertain')
                        handleBackToNavigator()
                      }}
                    >
                      筛选待核对 ({summary.uncertain})
                    </button>
                  )}
                  {summary.missingAnyScore > 0 && (
                    <button
                      type="button"
                      className={styles.quickBtn}
                      onClick={() => {
                        handleSelectFilter('missing')
                        handleBackToNavigator()
                      }}
                    >
                      筛选待补分 ({summary.missingAnyScore})
                    </button>
                  )}
                  {dirtyCount > 0 && (
                    <button
                      type="button"
                      className={styles.quickBtn}
                      onClick={() => {
                        handleSelectFilter('dirty')
                        handleBackToNavigator()
                      }}
                    >
                      筛选已改未存 ({dirtyCount})
                    </button>
                  )}
                </div>
              </div>
            </div>
          ) : (
            <div className={`${styles.callout} ${styles.calloutGreen}`} role="status">
              <CheckCircle2 size={18} className={styles.calloutIcon} aria-hidden="true" />
              <div className={styles.calloutBody}>
                <p className={styles.calloutTitle}>全部题目已核对完成</p>
                <span>
                  总分 <strong>{formatScore(summary.totalScore)}</strong> /{' '}
                  {formatScore(summary.totalFull)} 分（{formatRate(summary.rate)}），填写下方信息即可写入学生档案。
                </span>
              </div>
            </div>
          )}

          <form className={styles.confirmForm} onSubmit={handleConfirmSubmit} noValidate>
            <div className={styles.confirmGrid}>
              <div className={styles.field}>
                <label htmlFor={`${idPrefix}-exam-name`} className={styles.fieldLabel}>
                  <span>
                    考试名称<span className={styles.requiredMark} aria-hidden="true">*</span>
                  </span>
                </label>
                <input
                  id={`${idPrefix}-exam-name`}
                  type="text"
                  maxLength={LIMITS.examName}
                  disabled={locked}
                  value={confirmForm.name}
                  placeholder="例如：第 3 单元数学测验"
                  aria-invalid={Boolean(confirmErrors.name)}
                  className={`${styles.input} ${confirmErrors.name ? styles.inputError : ''}`}
                  onChange={(event) => onChangeConfirmForm('name', event.target.value)}
                />
                {confirmErrors.name && <p className={styles.fieldError}>{confirmErrors.name}</p>}
              </div>

              <div className={styles.field}>
                <label htmlFor={`${idPrefix}-exam-date`} className={styles.fieldLabel}>
                  <span>
                    考试日期<span className={styles.requiredMark} aria-hidden="true">*</span>
                  </span>
                  <span className={styles.mutedText}>YYYY-MM-DD</span>
                </label>
                <input
                  id={`${idPrefix}-exam-date`}
                  type="date"
                  disabled={locked}
                  value={confirmForm.exam_date}
                  aria-invalid={Boolean(confirmErrors.exam_date)}
                  className={`${styles.input} ${styles.inputNumeric} ${confirmErrors.exam_date ? styles.inputError : ''}`}
                  onChange={(event) => onChangeConfirmForm('exam_date', event.target.value)}
                />
                {confirmErrors.exam_date && (
                  <p className={styles.fieldError}>{confirmErrors.exam_date}</p>
                )}
              </div>

              <div className={styles.field}>
                <label htmlFor={`${idPrefix}-exam-category`} className={styles.fieldLabel}>
                  <span>
                    考试类别<span className={styles.requiredMark} aria-hidden="true">*</span>
                  </span>
                </label>
                <input
                  id={`${idPrefix}-exam-category`}
                  type="text"
                  maxLength={LIMITS.category}
                  disabled={locked}
                  value={confirmForm.category}
                  placeholder="例如：单元测试、月考、期中"
                  aria-invalid={Boolean(confirmErrors.category)}
                  className={`${styles.input} ${confirmErrors.category ? styles.inputError : ''}`}
                  onChange={(event) => onChangeConfirmForm('category', event.target.value)}
                />
                <div className={styles.presetRow} role="group" aria-label="常用考试类别">
                  {COMMON_EXAM_CATEGORIES.map((category) => (
                    <button
                      key={category}
                      type="button"
                      disabled={locked}
                      className={styles.quickBtn}
                      onClick={() => onChangeConfirmForm('category', category)}
                    >
                      {category}
                    </button>
                  ))}
                </div>
                {confirmErrors.category && (
                  <p className={styles.fieldError}>{confirmErrors.category}</p>
                )}
              </div>

              <div className={styles.field}>
                <label htmlFor={`${idPrefix}-exam-subject`} className={styles.fieldLabel}>
                  <span>
                    学科<span className={styles.requiredMark} aria-hidden="true">*</span>
                  </span>
                </label>
                <input
                  id={`${idPrefix}-exam-subject`}
                  type="text"
                  maxLength={LIMITS.subject}
                  disabled={locked}
                  value={confirmForm.subject}
                  placeholder="例如：数学"
                  aria-invalid={Boolean(confirmErrors.subject)}
                  className={`${styles.input} ${confirmErrors.subject ? styles.inputError : ''}`}
                  onChange={(event) => onChangeConfirmForm('subject', event.target.value)}
                />
                <div className={styles.presetRow} role="group" aria-label="常用学科">
                  {COMMON_SUBJECTS.slice(0, 6).map((preset) => (
                    <button
                      key={preset.name}
                      type="button"
                      disabled={locked}
                      className={styles.quickBtn}
                      onClick={() => onChangeConfirmForm('subject', preset.name)}
                    >
                      {preset.name}
                    </button>
                  ))}
                </div>
                {confirmErrors.subject && (
                  <p className={styles.fieldError}>{confirmErrors.subject}</p>
                )}
              </div>

              <div className={styles.field}>
                <label htmlFor={`${idPrefix}-paper-mode`} className={styles.fieldLabel}>
                  <span>题位统计归类</span>
                </label>
                <select
                  id={`${idPrefix}-paper-mode`}
                  disabled={locked}
                  value={confirmForm.paper_mode}
                  className={styles.input}
                  onChange={(event) => onChangeConfirmForm('paper_mode', event.target.value as ConfirmFormDraft['paper_mode'])}
                >
                  {PAPER_MODE_OPTIONS.map(([value, label]) => (
                    <option key={value || 'auto'} value={value}>{label}</option>
                  ))}
                </select>
              </div>
            </div>

            {confirmErrorBanner && (
              <div className={`${styles.callout} ${styles.calloutRed}`} role="alert">
                <AlertCircle size={17} className={styles.calloutIcon} aria-hidden="true" />
                <div className={styles.calloutBody}>
                  <span>{confirmErrorBanner}</span>
                </div>
              </div>
            )}

            <div className={styles.confirmFooter}>
              <span className={styles.mutedText}>
                确认后将新建考试记录并锁定本次成绩，不覆盖历史记录。
              </span>
              <button
                type="submit"
                className={styles.primaryBtn}
                disabled={!canConfirmNow || locked}
              >
                {confirming ? (
                  <Loader2 size={15} className={styles.spin} aria-hidden="true" />
                ) : (
                  <CheckCircle2 size={15} aria-hidden="true" />
                )}
                {confirming ? '正在写入学情…' : '确认并写入学情'}
              </button>
            </div>
          </form>
        </section>
      )}

      {run.items.length > 0 && (
        <button
          type="button"
          className={navStyles.mobileBackBtn}
          onClick={handleBackToNavigator}
        >
          <Compass size={14} aria-hidden="true" />
          题号导航
        </button>
      )}
    </div>
  )
}

interface GradingItemCardProps {
  idPrefix: string
  index: number
  item: GradeItem
  draft: ItemDraft
  baseline: ItemDraft
  errors?: ItemDraftErrors
  editable: boolean
  disabled: boolean
  active: boolean
  cardRef: (el: HTMLElement | null) => void
  onCardFocus: () => void
  onAnswerChange: (value: string) => void
  onFullScoreChange: (value: string) => void
  onManualScoreChange: (value: string) => void
  onNoteChange: (value: string) => void
  onErrorCauseChange: (value: ItemDraft['errorCause']) => void
  onReset: () => void
}

function GradingItemCard({
  idPrefix,
  index,
  item,
  draft,
  baseline,
  errors,
  editable,
  disabled,
  active,
  cardRef,
  onCardFocus,
  onAnswerChange,
  onFullScoreChange,
  onManualScoreChange,
  onNoteChange,
  onErrorCauseChange,
  onReset,
}: GradingItemCardProps) {
  const dirty = editable && isItemDraftDirty(draft, baseline)
  const answerModified = editable && isAnswerModified(draft, baseline)
  const needsReview = isItemNeedsReview(item)
  const statusMeta = ITEM_STATUS_META[item.status]
  const referenceSourceMeta = getReferenceSourceMeta(item)
  const knowledgeSourceMeta = getKnowledgeSourceMeta(item)
  const showSourceBadge = !(item.status === 'uncertain' && item.source === 'review')
  const parsedFull = parseDecimal(draft.fullScore, '满分')
  const effectiveFullScore =
    parsedFull.kind === 'ok' && parsedFull.value > 0 ? parsedFull.value : item.full_score

  return (
    <article
      ref={cardRef}
      id={`${idPrefix}-card`}
      data-item-index={index}
      tabIndex={-1}
      onFocusCapture={onCardFocus}
      className={`${styles.itemCard} ${navStyles.cardTarget} ${
        needsReview ? styles.itemCardUncertain : ''
      } ${dirty ? styles.itemCardDirty : ''} ${active ? navStyles.cardTargetActive : ''}`}
      aria-label={`第 ${item.number} 题`}
    >
      {/* 头部：题号、页码、题型、来源、状态、得分/满分 */}
      <header className={styles.itemHeader}>
        <div className={styles.itemHeaderLeft}>
          <span className={styles.itemNumber}>第 {item.number} 题</span>
          <span className={`${styles.badge} ${statusMeta.badgeClass}`}>{statusMeta.label}</span>
          <span className={`${styles.badge} ${styles.badgeNeutral}`}>
            {ITEM_KIND_LABEL[item.kind]}
          </span>
          <span className={navStyles.pageCluster}>
            <span className={`${styles.badge} ${styles.badgeNeutral}`}>
              {item.page !== null ? `第 ${item.page} 页` : '手填/标准卷'}
            </span>
            <SheetPageButton page={item.page} />
          </span>
          {showSourceBadge && (
            <span
              className={`${styles.badge} ${
                item.source === 'review' ? styles.badgeAmber : styles.badgeNeutral
              }`}
            >
              {ITEM_SOURCE_LABEL[item.source]}
            </span>
          )}
          {dirty && <span className={`${styles.badge} ${styles.badgeOrange}`}>未保存</span>}
        </div>

        <div className={styles.itemScoreDisplay}>
          <span className={styles.itemScoreStrong}>
            {item.score !== null ? formatScore(item.score) : '待判'}
          </span>
          <span className={styles.mutedText}>
            / {item.full_score !== null ? `${formatScore(item.full_score)} 分` : '未设满分'}
          </span>
        </div>
      </header>

      {/* 题干 */}
      <div className={styles.itemStemBox}>
        <GradingMathText text={item.stem} emptyText="（未提取到题干内容）" />
      </div>

      {/* 知识点 */}
      {item.knowledge.length > 0 && (
        <div className={styles.knowledgeRow} aria-label="考查知识点">
          <span className={styles.itemSubLabel}>知识点：</span>
          {knowledgeSourceMeta && (
            <span className={`${styles.badge} ${knowledgeSourceMeta.badgeClass}`}>
              {knowledgeSourceMeta.label}
            </span>
          )}
          {item.knowledge.map((tag) => (
            <span key={tag} className={`${styles.badge} ${styles.badgeBlue}`}>
              {tag}
            </span>
          ))}
        </div>
      )}

      {/* 错因与易错点：历史结果没有错因时显示未分类 */}
      {(item.status === 'incorrect' || item.status === 'partial' || item.error_cause || item.pitfalls.length > 0) && (
        <div className={styles.knowledgeRow} aria-label="错因与易错点">
          <span className={styles.itemSubLabel}>错因：</span>
          <span className={`${styles.badge} ${item.error_cause ? styles.badgeRed : styles.badgeNeutral}`}>
            {item.error_cause ? ERROR_CAUSE_LABEL[item.error_cause] : '未分类'}
          </span>
          {item.pitfalls.map((tag) => (
            <span key={tag} className={`${styles.badge} ${styles.badgeAmber}`}>易错点 · {tag}</span>
          ))}
        </div>
      )}

      {/* 学生答案 vs 参考答案 */}
      <div className={styles.itemCompareGrid}>
        <div className={styles.itemSubBox}>
          <span className={styles.itemSubLabel}>当前学生答案</span>
          <GradingMathText text={item.answer} emptyText={emptyAnswerText(item)} />
        </div>
        <div className={styles.itemSubBox}>
          <div className={styles.itemSubHeader}>
            <span className={styles.itemSubLabel}>参考答案</span>
            {referenceSourceMeta && (
              <span className={`${styles.badge} ${referenceSourceMeta.badgeClass}`}>
                {referenceSourceMeta.label}
              </span>
            )}
          </div>
          <GradingMathText text={item.reference} emptyText="暂无参考答案" />
        </div>
      </div>

      {/* 改答案后的显式提醒 */}
      {answerModified && (
        <div className={`${styles.callout} ${styles.calloutAmber}`} role="status">
          <AlertTriangle size={16} className={styles.calloutIcon} aria-hidden="true" />
          <div className={styles.calloutBody}>
            <span>
              {canRuleRegrade(item)
                ? '已改学生答案：原人工给分与备注已清空，保存后将按题库标准答案重判。'
                : '已改学生答案：原人工给分与备注已清空，本题无题库标准答案，保存后需人工给分。'}
            </span>
          </div>
        </div>
      )}

      {/* 诊断与改进建议 */}
      <div className={styles.diagnosisBox}>
        <div className={styles.diagnosisPane}>
          <span className={styles.itemSubLabel}>
            批改诊断{answerModified ? '（修改答案前）' : ''}
          </span>
          <GradingMathText text={item.diagnosis} emptyText="暂无诊断说明" />
        </div>
        <div className={styles.diagnosisPane}>
          <span className={styles.itemSubLabel}>改进建议</span>
          <GradingMathText text={item.advice} emptyText="暂无改进建议" />
        </div>
      </div>

      {/* 编辑区（仅 ready 草稿） */}
      {editable && (
        <div className={styles.editPanel}>
          <div className={styles.editGrid}>
            <div className={styles.field}>
              <label htmlFor={`${idPrefix}-full`} className={styles.fieldLabel}>
                满分
              </label>
              <input
                id={`${idPrefix}-full`}
                type="text"
                inputMode="decimal"
                disabled={disabled}
                value={draft.fullScore}
                placeholder="如 5"
                aria-invalid={Boolean(errors?.fullScore)}
                className={`${styles.input} ${styles.inputNumeric} ${errors?.fullScore ? styles.inputError : ''}`}
                onChange={(event) => onFullScoreChange(event.target.value)}
              />
              {errors?.fullScore && <p className={styles.fieldError}>{errors.fullScore}</p>}
            </div>

            <div className={styles.field}>
              <label htmlFor={`${idPrefix}-manual`} className={styles.fieldLabel}>
                人工给分（支持 0）
              </label>
              <input
                id={`${idPrefix}-manual`}
                type="text"
                inputMode="decimal"
                disabled={disabled}
                value={draft.manualScore}
                placeholder="留空走自动判分"
                aria-invalid={Boolean(errors?.manualScore)}
                className={`${styles.input} ${styles.inputNumeric} ${errors?.manualScore ? styles.inputError : ''}`}
                onChange={(event) => onManualScoreChange(event.target.value)}
              />
              <div className={styles.quickScoreRow}>
                {effectiveFullScore !== null && (
                  <button
                    type="button"
                    className={styles.quickBtn}
                    disabled={disabled}
                    onClick={() => onManualScoreChange(String(effectiveFullScore))}
                  >
                    满分
                  </button>
                )}
                <button
                  type="button"
                  className={styles.quickBtn}
                  disabled={disabled}
                  onClick={() => onManualScoreChange('0')}
                >
                  0 分
                </button>
                {item.score !== null && draft.manualScore === '' && !answerModified && (
                  <button
                    type="button"
                    className={styles.quickBtn}
                    disabled={disabled}
                    onClick={() => onManualScoreChange(String(item.score))}
                  >
                    采纳 {formatScore(item.score)}
                  </button>
                )}
                {draft.manualScore !== '' && (
                  <button
                    type="button"
                    className={styles.quickBtn}
                    disabled={disabled}
                    onClick={() => onManualScoreChange('')}
                  >
                    清除
                  </button>
                )}
              </div>
              {errors?.manualScore && <p className={styles.fieldError}>{errors.manualScore}</p>}
            </div>

            <div className={styles.field}>
              <label htmlFor={`${idPrefix}-answer`} className={styles.fieldLabel}>
                <span>修正 / 手填学生答案</span>
                {dirty && (
                  <button
                    type="button"
                    className={styles.quickBtn}
                    disabled={disabled}
                    onClick={onReset}
                  >
                    撤销本题修改
                  </button>
                )}
              </label>
              <textarea
                id={`${idPrefix}-answer`}
                rows={2}
                maxLength={12000}
                disabled={disabled}
                value={draft.answer}
                placeholder="输入或修正学生作答（确认空白请留空并给 0 分）"
                className={styles.textarea}
                onChange={(event) => onAnswerChange(event.target.value)}
              />
            </div>
          </div>

          <div className={styles.field}>
            <label htmlFor={`${idPrefix}-cause`} className={styles.fieldLabel}>
              错因（判为错或部分对时必选）
            </label>
            <select
              id={`${idPrefix}-cause`}
              disabled={disabled}
              value={draft.errorCause}
              aria-invalid={Boolean(errors?.errorCause)}
              className={`${styles.select} ${errors?.errorCause ? styles.inputError : ''}`}
              onChange={(event) => onErrorCauseChange(event.target.value as ItemDraft['errorCause'])}
            >
              <option value="">未选择</option>
              {ERROR_CAUSES.map((cause) => (
                <option key={cause} value={cause}>{ERROR_CAUSE_LABEL[cause]}</option>
              ))}
            </select>
            {errors?.errorCause && <p className={styles.fieldError}>{errors.errorCause}</p>}
          </div>

          <div className={styles.field}>
            <label htmlFor={`${idPrefix}-note`} className={styles.fieldLabel}>
              人工诊断备注（选填）
            </label>
            <input
              id={`${idPrefix}-note`}
              type="text"
              maxLength={4000}
              disabled={disabled}
              value={draft.note}
              placeholder="例如：步骤思路正确，最后一步符号抄错扣 1 分"
              className={styles.input}
              onChange={(event) => onNoteChange(event.target.value)}
            />
          </div>
        </div>
      )}
    </article>
  )
}
