// 模块职责：学情分析「学生档案 / 考试成绩 / 任务与复查」新建、编辑与删除弹窗（frontend/src/features/learning/LearningEditor.tsx）。

'use client'

import {
  useCallback,
  useEffect,
  useId,
  useRef,
  useState,
  type FormEvent,
  type KeyboardEvent as ReactKeyboardEvent,
  type RefObject,
} from 'react'
import {
  AlertCircle,
  AlertTriangle,
  BookOpen,
  ClipboardList,
  Loader2,
  Trash2,
  UserRound,
  X,
} from 'lucide-react'
import type {
  Exam,
  ExamInput,
  Student,
  StudentInput,
  Task,
  TaskInput,
} from '@/lib/api/learning'
import { EditorExamForm } from './EditorExamForm'
import { EditorStudentForm } from './EditorStudentForm'
import { EditorTaskForm } from './EditorTaskForm'
import {
  LIMITS,
  createExamDraft,
  createScoreRow,
  createStudentDraft,
  createTaskDraft,
  scoreFieldId,
  validateExamDraft,
  validateStudentDraft,
  validateTaskDraft,
  type ExamDraft,
  type ExamErrors,
  type ExamTopFieldKey,
  type ScoreFieldKey,
  type StudentDraft,
  type StudentErrors,
  type StudentFieldKey,
  type SubjectPreset,
  type TaskDraft,
  type TaskErrors,
  type TaskFieldKey,
  type TaskStatus,
} from './EditorValidation'
import styles from './LearningEditor.module.css'

export type EditorState =
  | { kind: 'student'; value?: Student }
  | { kind: 'exam'; value?: Exam }
  | { kind: 'task'; value?: Task; preset?: Partial<TaskInput> }

export interface LearningEditorProps {
  editor: EditorState
  busy: boolean
  error: string | null
  onClose: () => void
  onDelete: () => void
  onSave: (body: StudentInput | ExamInput | TaskInput) => void
}

const FOCUSABLE_SELECTOR =
  'button:not(:disabled), [href], input:not(:disabled), select:not(:disabled), textarea:not(:disabled), [tabindex]:not([tabindex="-1"])'

function getHeaderCopy(editor: EditorState): {
  badge: string
  title: string
  subtitle: string
  saveLabel: string
} {
  const editing = Boolean(editor.value)
  if (editor.kind === 'student') {
    return {
      badge: '学生档案',
      title: editing ? '编辑学生档案' : '新建学生档案',
      subtitle: editing
        ? `当前编辑：${editor.value?.name ?? ''}`
        : '创建新的学生成长档案，设置基本资料与目标得分率。',
      saveLabel: editing ? '保存修改' : '创建档案',
    }
  }
  if (editor.kind === 'exam') {
    return {
      badge: '考试成绩',
      title: editing ? '编辑考试成绩' : '录入考试成绩',
      subtitle: editing
        ? `当前编辑：${editor.value?.name ?? ''}`
        : '支持单科极简录入与多科综合考试（最多 30 科），可选填总排名与共享试卷。',
      saveLabel: editing ? '保存成绩' : '保存录入',
    }
  }
  return {
    badge: '任务与复查',
    title: editing ? '编辑任务与复查' : '新建学习任务',
    subtitle: editing
      ? '更新任务进度或补充复查结果。'
      : '安排巩固练习任务，后续可单独记录复查正确数与总题量。',
    saveLabel: editing ? '保存任务' : '创建任务',
  }
}

function getDeleteCopy(editor: EditorState): {
  title: string
  description: string
  cascadeWarning: string | null
  confirmLabel: string
} {
  if (editor.kind === 'student' && editor.value) {
    return {
      title: '确认删除该学生档案？',
      description: `即将删除学生「${editor.value.name}」的成长档案。`,
      cascadeWarning:
        '危险操作提示：删除学生将同时永久删除其名下的全部考试成绩、排名记录与任务复查数据，且无法恢复。',
      confirmLabel: '确认永久删除',
    }
  }
  if (editor.kind === 'exam' && editor.value) {
    return {
      title: '确认删除该次考试记录？',
      description: `即将删除考试「${editor.value.name}」（${editor.value.exam_date}）及其包含的 ${editor.value.scores.length} 个科目成绩记录，删除后无法恢复。`,
      cascadeWarning: null,
      confirmLabel: '确认删除考试',
    }
  }
  if (editor.kind === 'task' && editor.value) {
    return {
      title: '确认删除该项任务？',
      description: `即将删除任务「${editor.value.title}」及其复查记录，删除后无法恢复。`,
      cascadeWarning: null,
      confirmLabel: '确认删除任务',
    }
  }
  return {
    title: '确认删除？',
    description: '删除后无法恢复。',
    cascadeWarning: null,
    confirmLabel: '确认删除',
  }
}

function KindIcon({ kind }: { kind: EditorState['kind'] }) {
  if (kind === 'student') return <UserRound size={13} aria-hidden="true" />
  if (kind === 'exam') return <BookOpen size={13} aria-hidden="true" />
  return <ClipboardList size={13} aria-hidden="true" />
}

function focusFieldById(fieldId: string | null) {
  if (!fieldId) return
  window.requestAnimationFrame(() => {
    const element = document.getElementById(fieldId)
    if (!element) return
    if (typeof element.scrollIntoView === 'function') {
      element.scrollIntoView({ behavior: 'smooth', block: 'center' })
    }
    if (element instanceof HTMLElement) {
      element.focus()
    }
  })
}

function trapTabKey(event: ReactKeyboardEvent, container: HTMLElement | null) {
  if (event.key !== 'Tab' || !container) return
  const focusables = Array.from(container.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR))
    .filter((node) => node.offsetParent !== null || node.getClientRects().length > 0)
  if (focusables.length === 0) {
    event.preventDefault()
    return
  }
  const first = focusables[0]
  const last = focusables[focusables.length - 1]
  const active = document.activeElement
  if (event.shiftKey) {
    if (active === first || !container.contains(active)) {
      event.preventDefault()
      last.focus()
    }
  } else if (active === last || !container.contains(active)) {
    event.preventDefault()
    first.focus()
  }
}

interface EditorBodyProps {
  editor: EditorState
  busy: boolean
  error: string | null
  titleId: string
  subtitleId: string
  confirmDeleteOpen: boolean
  setConfirmDeleteOpen: (open: boolean) => void
  confirmCardRef: RefObject<HTMLDivElement | null>
  deleteButtonRef: RefObject<HTMLButtonElement | null>
  onClose: () => void
  onDelete: () => void
  onSave: (body: StudentInput | ExamInput | TaskInput) => void
}

function EditorBody({
  editor,
  busy,
  error,
  titleId,
  subtitleId,
  confirmDeleteOpen,
  setConfirmDeleteOpen,
  confirmCardRef,
  deleteButtonRef,
  onClose,
  onDelete,
  onSave,
}: EditorBodyProps) {
  const confirmTitleId = useId()
  const confirmDescId = useId()
  const confirmCancelRef = useRef<HTMLButtonElement>(null)
  const firstInputRef = useRef<HTMLInputElement>(null)
  const firstTextareaRef = useRef<HTMLTextAreaElement>(null)
  const nextScoreSeqRef = useRef(
    editor.kind === 'exam' && editor.value ? editor.value.scores.length + 1 : 1,
  )

  const [studentDraft, setStudentDraft] = useState<StudentDraft>(() =>
    createStudentDraft(editor.kind === 'student' ? editor.value : undefined),
  )
  const [studentErrors, setStudentErrors] = useState<StudentErrors>({})

  const [examDraft, setExamDraft] = useState<ExamDraft>(() =>
    createExamDraft(editor.kind === 'exam' ? editor.value : undefined),
  )
  const [examErrors, setExamErrors] = useState<ExamErrors>({ top: {}, scores: {} })

  const [taskDraft, setTaskDraft] = useState<TaskDraft>(() =>
    createTaskDraft(
      editor.kind === 'task' ? editor.value : undefined,
      editor.kind === 'task' ? editor.preset : undefined,
    ),
  )
  const [taskErrors, setTaskErrors] = useState<TaskErrors>({})

  const [validationCount, setValidationCount] = useState(0)
  const [lastAction, setLastAction] = useState<'save' | 'delete' | null>(null)

  useEffect(() => {
    const target = editor.kind === 'task' ? firstTextareaRef.current : firstInputRef.current
    target?.focus()
  }, [editor.kind])

  useEffect(() => {
    if (confirmDeleteOpen) {
      confirmCancelRef.current?.focus()
    }
  }, [confirmDeleteOpen])

  const editing = Boolean(editor.value)
  const copy = getHeaderCopy(editor)
  const deleteCopy = getDeleteCopy(editor)

  const handleStudentChange = (field: StudentFieldKey, value: string) => {
    setStudentDraft((prev) => ({ ...prev, [field]: value }))
    setStudentErrors((prev) => {
      if (!prev[field]) return prev
      const next = { ...prev }
      delete next[field]
      return next
    })
    setValidationCount(0)
  }

  const handleExamTopPatch = (field: Exclude<ExamTopFieldKey, 'scores'>, value: string) => {
    setExamDraft((prev) => ({ ...prev, [field]: value }))
    setExamErrors((prev) => {
      const nextTop = { ...prev.top }
      delete nextTop[field]
      let nextScores = prev.scores
      if (field === 'class_size') {
        delete nextTop.class_rank
        nextScores = Object.fromEntries(
          Object.entries(prev.scores).map(([rowKey, rowErr]) => {
            const copyErr = { ...rowErr }
            delete copyErr.class_rank
            return [rowKey, copyErr]
          }),
        )
      }
      if (field === 'grade_size') {
        delete nextTop.grade_rank
        nextScores = Object.fromEntries(
          Object.entries(prev.scores).map(([rowKey, rowErr]) => {
            const copyErr = { ...rowErr }
            delete copyErr.grade_rank
            return [rowKey, copyErr]
          }),
        )
      }
      return { top: nextTop, scores: nextScores }
    })
    setValidationCount(0)
  }

  const handleExamPaperChange = (paperId: string | null, paperTitle: string | null) => {
    setExamDraft((prev) => ({ ...prev, paper_id: paperId, paper_title: paperTitle }))
  }

  const handleScoreUpdate = (rowKey: string, field: ScoreFieldKey, value: string) => {
    setExamDraft((prev) => ({
      ...prev,
      scores: prev.scores.map((row) =>
        row.key === rowKey ? { ...row, [field]: value } : row,
      ),
    }))
    setExamErrors((prev) => {
      const nextScores = { ...prev.scores }
      if (field === 'subject') {
        // 科目名变动可能同时解除其他行的重名提示。
        for (const [k, rowErr] of Object.entries(nextScores)) {
          if (rowErr.subject) {
            const copyErr = { ...rowErr }
            delete copyErr.subject
            nextScores[k] = copyErr
          }
        }
      } else if (nextScores[rowKey]) {
        const copyErr = { ...nextScores[rowKey] }
        delete copyErr[field]
        if (field === 'full_score') {
          delete copyErr.score
          delete copyErr.class_average
        }
        nextScores[rowKey] = copyErr
      }
      return { top: prev.top, scores: nextScores }
    })
    setValidationCount(0)
  }

  const handleScoreToggleExtra = (rowKey: string) => {
    setExamDraft((prev) => ({
      ...prev,
      scores: prev.scores.map((row) =>
        row.key === rowKey ? { ...row, expanded: !row.expanded } : row,
      ),
    }))
  }

  const handleAddScore = () => {
    if (examDraft.scores.length >= LIMITS.maxSubjects) return
    const nextKey = `row-${nextScoreSeqRef.current++}`
    setExamDraft((prev) => ({
      ...prev,
      scores: [...prev.scores, createScoreRow(nextKey)],
    }))
    setExamErrors((prev) => {
      const nextTop = { ...prev.top }
      delete nextTop.scores
      return { top: nextTop, scores: prev.scores }
    })
    focusFieldById(scoreFieldId(nextKey, 'subject'))
  }

  const handleQuickAddSubject = (preset: SubjectPreset) => {
    if (examDraft.scores.some((row) => row.subject.trim() === preset.name)) return

    if (
      examDraft.scores.length === 1
      && examDraft.scores[0].subject.trim() === ''
    ) {
      const firstKey = examDraft.scores[0].key
      setExamDraft((prev) => ({
        ...prev,
        scores: prev.scores.map((row, idx) =>
          idx === 0
            ? {
              ...row,
              subject: preset.name,
              full_score: row.score.trim() === '' ? String(preset.defaultFullScore) : row.full_score,
            }
            : row,
        ),
      }))
      setExamErrors((prev) => {
        const nextScores = { ...prev.scores }
        if (nextScores[firstKey]) {
          const copyErr = { ...nextScores[firstKey] }
          delete copyErr.subject
          nextScores[firstKey] = copyErr
        }
        return { top: prev.top, scores: nextScores }
      })
      focusFieldById(scoreFieldId(firstKey, 'score'))
      return
    }

    if (examDraft.scores.length >= LIMITS.maxSubjects) return
    const nextKey = `row-${nextScoreSeqRef.current++}`
    setExamDraft((prev) => ({
      ...prev,
      scores: [
        ...prev.scores,
        createScoreRow(nextKey, { subject: preset.name, fullScore: preset.defaultFullScore }),
      ],
    }))
    setExamErrors((prev) => {
      const nextTop = { ...prev.top }
      delete nextTop.scores
      return { top: nextTop, scores: prev.scores }
    })
    focusFieldById(scoreFieldId(nextKey, 'score'))
  }

  const handleRemoveScore = (rowKey: string) => {
    if (examDraft.scores.length <= LIMITS.minSubjects) return
    setExamDraft((prev) => ({
      ...prev,
      scores: prev.scores.filter((row) => row.key !== rowKey),
    }))
    setExamErrors((prev) => {
      const nextScores = { ...prev.scores }
      delete nextScores[rowKey]
      for (const [k, rowErr] of Object.entries(nextScores)) {
        if (rowErr.subject) {
          const copyErr = { ...rowErr }
          delete copyErr.subject
          nextScores[k] = copyErr
        }
      }
      return { top: prev.top, scores: nextScores }
    })
    setValidationCount(0)
  }

  const handleTaskChange = (field: TaskFieldKey, value: string) => {
    setTaskDraft((prev) => ({ ...prev, [field]: value }))
    setTaskErrors((prev) => {
      const next = { ...prev }
      delete next[field]
      if (field === 'review_total') delete next.review_correct
      return next
    })
    setValidationCount(0)
  }

  const handleTaskStatusChange = (status: TaskStatus) => {
    setTaskDraft((prev) => ({ ...prev, status }))
    setTaskErrors((prev) => {
      const next = { ...prev }
      delete next.review_correct
      delete next.review_total
      return next
    })
    setValidationCount(0)
  }

  const handleSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    if (busy || confirmDeleteOpen) return

    if (editor.kind === 'student') {
      const result = validateStudentDraft(studentDraft)
      if (!result.ok) {
        setStudentErrors(result.errors)
        setValidationCount(result.count)
        focusFieldById(result.firstErrorId)
        return
      }
      setStudentErrors({})
      setValidationCount(0)
      setLastAction('save')
      onSave(result.data)
      return
    }

    if (editor.kind === 'exam') {
      const result = validateExamDraft(examDraft)
      if (!result.ok) {
        setExamErrors(result.errors)
        setValidationCount(result.count)
        focusFieldById(result.firstErrorId)
        return
      }
      setExamErrors({ top: {}, scores: {} })
      setValidationCount(0)
      setLastAction('save')
      onSave(result.data)
      return
    }

    const result = validateTaskDraft(taskDraft)
    if (!result.ok) {
      setTaskErrors(result.errors)
      setValidationCount(result.count)
      focusFieldById(result.firstErrorId)
      return
    }
    setTaskErrors({})
    setValidationCount(0)
    setLastAction('save')
    onSave(result.data)
  }

  const closeDeleteConfirm = () => {
    if (busy) return
    setConfirmDeleteOpen(false)
    window.requestAnimationFrame(() => {
      deleteButtonRef.current?.focus()
    })
  }

  const showFooterServerError = Boolean(error && !(confirmDeleteOpen && lastAction === 'delete'))
  const showFooterAlert = showFooterServerError || validationCount > 0

  return (
    <>
      <form className={styles.form} onSubmit={handleSubmit} noValidate>
        <header className={styles.header}>
          <div className={styles.headerTitleGroup}>
            <div className={styles.headerMetaRow}>
              <span className={styles.kindBadge}>
                <KindIcon kind={editor.kind} />
                {copy.badge}
              </span>
              <span className={styles.modeHint}>
                {editing ? '修改已有记录' : '新建记录'}
              </span>
            </div>
            <h2 id={titleId} className={styles.title}>
              {copy.title}
            </h2>
            <p id={subtitleId} className={styles.subtitle}>
              {copy.subtitle}
            </p>
          </div>
          <button
            type="button"
            disabled={busy}
            className={styles.closeButton}
            onClick={onClose}
            aria-label="关闭弹窗"
          >
            <X size={18} aria-hidden="true" />
          </button>
        </header>

        <div className={styles.body}>
          <fieldset className={styles.fieldset} disabled={busy}>
            {editor.kind === 'student' ? (
              <EditorStudentForm
                draft={studentDraft}
                errors={studentErrors}
                disabled={busy}
                firstInputRef={firstInputRef}
                onChange={handleStudentChange}
              />
            ) : editor.kind === 'exam' ? (
              <EditorExamForm
                draft={examDraft}
                errors={examErrors}
                disabled={busy}
                firstInputRef={firstInputRef}
                onPatchTop={handleExamTopPatch}
                onChangePaper={handleExamPaperChange}
                onUpdateScore={handleScoreUpdate}
                onToggleScoreExtra={handleScoreToggleExtra}
                onAddScore={handleAddScore}
                onQuickAddSubject={handleQuickAddSubject}
                onRemoveScore={handleRemoveScore}
              />
            ) : (
              <EditorTaskForm
                draft={taskDraft}
                errors={taskErrors}
                disabled={busy}
                firstInputRef={firstTextareaRef}
                onChange={handleTaskChange}
                onChangeStatus={handleTaskStatusChange}
              />
            )}
          </fieldset>
        </div>

        {showFooterAlert ? (
          <div className={styles.alertStack}>
            {showFooterServerError ? (
              <div className={styles.alert} role="alert">
                <AlertCircle size={16} className={styles.alertIcon} aria-hidden="true" />
                <span>{error}</span>
              </div>
            ) : null}
            {validationCount > 0 ? (
              <div className={styles.alert} role="alert">
                <AlertCircle size={16} className={styles.alertIcon} aria-hidden="true" />
                <span>请修正上方 {validationCount} 处标红填写项后再保存。</span>
              </div>
            ) : null}
          </div>
        ) : null}

        <footer className={`${styles.footer} ${showFooterAlert ? styles.footerWithAlert : ''}`}>
          <div className={styles.footerLeft}>
            {editing ? (
              <button
                ref={deleteButtonRef}
                type="button"
                disabled={busy}
                className={`${styles.button} ${styles.buttonDangerOutline}`}
                onClick={() => {
                  setLastAction(null)
                  setConfirmDeleteOpen(true)
                }}
              >
                <Trash2 size={15} aria-hidden="true" />
                删除
              </button>
            ) : null}
          </div>

          <div className={styles.footerRight}>
            <button
              type="button"
              disabled={busy}
              className={`${styles.button} ${styles.buttonSecondary}`}
              onClick={onClose}
            >
              取消
            </button>
            <button
              type="submit"
              disabled={busy}
              className={`${styles.button} ${styles.buttonPrimary}`}
            >
              {busy && lastAction !== 'delete' ? (
                <>
                  <Loader2 size={15} className={styles.spin} aria-hidden="true" />
                  保存中…
                </>
              ) : (
                copy.saveLabel
              )}
            </button>
          </div>
        </footer>
      </form>

      {confirmDeleteOpen && editing ? (
        <div
          className={styles.confirmOverlay}
          onMouseDown={(event) => {
            if (event.target === event.currentTarget && !busy) {
              closeDeleteConfirm()
            }
          }}
        >
          <div
            ref={confirmCardRef}
            role="alertdialog"
            aria-modal="true"
            aria-labelledby={confirmTitleId}
            aria-describedby={confirmDescId}
            className={styles.confirmCard}
          >
            <div className={styles.confirmHead}>
              <span className={styles.confirmIconWrap} aria-hidden="true">
                <AlertTriangle size={19} />
              </span>
              <div className={styles.headerTitleGroup}>
                <h3 id={confirmTitleId} className={styles.confirmTitle}>
                  {deleteCopy.title}
                </h3>
                <p id={confirmDescId} className={styles.confirmDesc}>
                  {deleteCopy.description}
                </p>
              </div>
            </div>

            {deleteCopy.cascadeWarning ? (
              <div className={styles.confirmCascadeBox} role="note">
                {deleteCopy.cascadeWarning}
              </div>
            ) : null}

            {error && lastAction === 'delete' ? (
              <div className={styles.alert} role="alert">
                <AlertCircle size={16} className={styles.alertIcon} aria-hidden="true" />
                <span>{error}</span>
              </div>
            ) : null}

            <div className={styles.confirmActions}>
              <button
                ref={confirmCancelRef}
                type="button"
                disabled={busy}
                className={`${styles.button} ${styles.buttonSecondary}`}
                onClick={closeDeleteConfirm}
              >
                取消
              </button>
              <button
                type="button"
                disabled={busy}
                className={`${styles.button} ${styles.buttonDangerSolid}`}
                onClick={() => {
                  if (busy) return
                  setLastAction('delete')
                  onDelete()
                }}
              >
                {busy && lastAction === 'delete' ? (
                  <>
                    <Loader2 size={15} className={styles.spin} aria-hidden="true" />
                    删除中…
                  </>
                ) : (
                  deleteCopy.confirmLabel
                )}
              </button>
            </div>
          </div>
        </div>
      ) : null}
    </>
  )
}

export function LearningEditor({
  editor,
  busy,
  error,
  onClose,
  onDelete,
  onSave,
}: LearningEditorProps) {
  const titleId = useId()
  const subtitleId = useId()
  const dialogRef = useRef<HTMLDialogElement>(null)
  const confirmCardRef = useRef<HTMLDivElement>(null)
  const deleteButtonRef = useRef<HTMLButtonElement>(null)
  const backdropPointerDownRef = useRef(false)

  const recordKey = `${editor.kind}:${editor.value?.id ?? 'new'}:${editor.value?.version ?? 0}`
  const [confirmState, setConfirmState] = useState<{ key: string; open: boolean }>({
    key: recordKey,
    open: false,
  })
  const confirmDeleteOpen = confirmState.key === recordKey && confirmState.open

  const setConfirmDeleteOpen = useCallback((open: boolean) => {
    setConfirmState({ key: recordKey, open })
  }, [recordKey])

  useEffect(() => {
    const previous =
      document.activeElement instanceof HTMLElement ? document.activeElement : null
    const element = dialogRef.current
    if (element) {
      if (typeof element.showModal === 'function') {
        if (!element.open) element.showModal()
      } else {
        element.setAttribute('open', '')
      }
    }
    const previousOverflow = document.body.style.overflow
    document.body.style.overflow = 'hidden'
    return () => {
      if (element) {
        if (typeof element.close === 'function') {
          if (element.open) element.close()
        } else {
          element.removeAttribute('open')
        }
      }
      document.body.style.overflow = previousOverflow
      if (previous && previous.isConnected) {
        previous.focus()
      }
    }
  }, [])

  const handleEscape = useCallback(() => {
    if (busy) return
    if (confirmDeleteOpen) {
      setConfirmDeleteOpen(false)
      window.requestAnimationFrame(() => {
        deleteButtonRef.current?.focus()
      })
      return
    }
    onClose()
  }, [busy, confirmDeleteOpen, onClose, setConfirmDeleteOpen])

  return (
    <dialog
      ref={dialogRef}
      aria-modal="true"
      aria-labelledby={titleId}
      aria-describedby={subtitleId}
      className={`${styles.dialog} ${editor.kind === 'exam' ? styles.dialogWide : ''}`}
      onCancel={(event) => {
        event.preventDefault()
        handleEscape()
      }}
      onKeyDown={(event) => {
        if (event.key === 'Escape') {
          if (event.defaultPrevented) return
          event.preventDefault()
          handleEscape()
          return
        }
        trapTabKey(event, confirmDeleteOpen ? confirmCardRef.current : dialogRef.current)
      }}
      onMouseDown={(event) => {
        backdropPointerDownRef.current = event.target === event.currentTarget
      }}
      onClick={(event) => {
        const clickedBackdrop = backdropPointerDownRef.current && event.target === event.currentTarget
        backdropPointerDownRef.current = false
        if (!clickedBackdrop || busy || confirmDeleteOpen) return
        onClose()
      }}
    >
      <div className={styles.shell}>
        <EditorBody
          key={recordKey}
          editor={editor}
          busy={busy}
          error={error}
          titleId={titleId}
          subtitleId={subtitleId}
          confirmDeleteOpen={confirmDeleteOpen}
          setConfirmDeleteOpen={setConfirmDeleteOpen}
          confirmCardRef={confirmCardRef}
          deleteButtonRef={deleteButtonRef}
          onClose={onClose}
          onDelete={onDelete}
          onSave={onSave}
        />
      </div>
    </dialog>
  )
}
