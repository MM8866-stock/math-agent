// 模块职责：由答卷批改确认生成的考试信息编辑弹窗（锁定各科成绩与关联卷，允许改其他信息与删除考试）。

'use client'

import {
  AlertCircle,
  AlertTriangle,
  BookOpen,
  FileText,
  Info,
  Loader2,
  Lock,
  Trash2,
  X,
} from 'lucide-react'
import {
  useCallback,
  useEffect,
  useId,
  useRef,
  useState,
  type FormEvent,
  type KeyboardEvent as ReactKeyboardEvent,
} from 'react'

import type { Exam, ExamInput } from '@/lib/api/learning'

import {
  COMMON_EXAM_CATEGORIES,
  LIMITS,
  isValidIsoDate,
  parseInteger,
} from './EditorValidation'
import { formatScore } from './formatters'
import styles from './Grading.module.css'

export interface GradingExamEditorProps {
  exam: Exam
  busy: boolean
  error: string | null
  onClose: () => void
  onSave: (body: ExamInput) => void
  onDelete: () => void
  onViewReport: (examId: string) => void
}

interface LockedExamFormDraft {
  name: string
  exam_date: string
  category: string
  class_rank: string
  class_size: string
  grade_rank: string
  grade_size: string
}

type LockedExamField = keyof LockedExamFormDraft
type LockedExamErrors = Partial<Record<LockedExamField, string>>

const FOCUSABLE_SELECTOR =
  'button:not(:disabled), [href], input:not(:disabled), select:not(:disabled), textarea:not(:disabled), [tabindex]:not([tabindex="-1"])'

function createInitialDraft(exam: Exam): LockedExamFormDraft {
  return {
    name: exam.name,
    exam_date: exam.exam_date,
    category: exam.category,
    class_rank: exam.class_rank === null ? '' : String(exam.class_rank),
    class_size: exam.class_size === null ? '' : String(exam.class_size),
    grade_rank: exam.grade_rank === null ? '' : String(exam.grade_rank),
    grade_size: exam.grade_size === null ? '' : String(exam.grade_size),
  }
}

function validateLockedExam(
  draft: LockedExamFormDraft,
  exam: Exam,
): { ok: true; data: ExamInput } | { ok: false; errors: LockedExamErrors } {
  const errors: LockedExamErrors = {}
  const name = draft.name.trim()
  const examDate = draft.exam_date.trim()
  const category = draft.category.trim()

  if (!name) errors.name = '请填写考试名称'
  else if (name.length > LIMITS.examName) errors.name = `考试名称最多 ${LIMITS.examName} 个字符`

  if (!examDate) errors.exam_date = '请选择考试日期'
  else if (!isValidIsoDate(examDate)) errors.exam_date = '请输入有效的 YYYY-MM-DD 日期'

  if (!category) errors.category = '请填写考试类别'
  else if (category.length > LIMITS.category) errors.category = `考试类别最多 ${LIMITS.category} 个字符`

  const parseRankField = (
    raw: string,
    label: string,
    field: 'class_rank' | 'class_size' | 'grade_rank' | 'grade_size',
  ): number | null => {
    const res = parseInteger(raw, label)
    if (res.kind === 'empty') return null
    if (res.kind === 'error') {
      errors[field] = res.message
      return null
    }
    if (res.value < LIMITS.minRank || res.value > LIMITS.maxRank) {
      errors[field] = `${label}须在 ${LIMITS.minRank} 到 ${LIMITS.maxRank} 之间`
      return null
    }
    return res.value
  }

  const classRank = parseRankField(draft.class_rank, '班级总排名', 'class_rank')
  const classSize = parseRankField(draft.class_size, '班级总人数', 'class_size')
  const gradeRank = parseRankField(draft.grade_rank, '年级总排名', 'grade_rank')
  const gradeSize = parseRankField(draft.grade_size, '年级总人数', 'grade_size')

  if (classRank !== null && classSize !== null && classRank > classSize) {
    errors.class_rank = '班级排名不能大于班级总人数'
  }
  if (gradeRank !== null && gradeSize !== null && gradeRank > gradeSize) {
    errors.grade_rank = '年级排名不能大于年级总人数'
  }

  if (Object.keys(errors).length > 0) {
    return { ok: false, errors }
  }

  // 严格保持批改确认写入的 scores 与 paper_id 不变，避免普通编辑路径改动受锁定的成绩与关联卷。
  return {
    ok: true,
    data: {
      name,
      exam_date: examDate,
      category,
      class_rank: classRank,
      class_size: classSize,
      grade_rank: gradeRank,
      grade_size: gradeSize,
      scores: exam.scores,
      paper_id: exam.paper_id,
    },
  }
}

export function GradingExamEditor({
  exam,
  busy,
  error,
  onClose,
  onSave,
  onDelete,
  onViewReport,
}: GradingExamEditorProps) {
  const idPrefix = useId()
  const titleId = useId()
  const confirmTitleId = useId()
  const dialogRef = useRef<HTMLDialogElement>(null)
  const confirmBoxRef = useRef<HTMLDivElement>(null)
  const firstInputRef = useRef<HTMLInputElement>(null)
  const deleteBtnRef = useRef<HTMLButtonElement>(null)
  const confirmCancelRef = useRef<HTMLButtonElement>(null)
  const backdropDownRef = useRef(false)

  const [draft, setDraft] = useState<LockedExamFormDraft>(() => createInitialDraft(exam))
  const [errors, setErrors] = useState<LockedExamErrors>({})
  const [confirmDeleteOpen, setConfirmDeleteOpen] = useState(false)
  const [lastAction, setLastAction] = useState<'save' | 'delete' | null>(null)

  useEffect(() => {
    const previous = document.activeElement instanceof HTMLElement ? document.activeElement : null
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
    firstInputRef.current?.focus()
    return () => {
      if (element) {
        if (typeof element.close === 'function') {
          if (element.open) element.close()
        } else {
          element.removeAttribute('open')
        }
      }
      document.body.style.overflow = previousOverflow
      if (previous && previous.isConnected) previous.focus()
    }
  }, [])

  useEffect(() => {
    if (confirmDeleteOpen) {
      confirmCancelRef.current?.focus()
    }
  }, [confirmDeleteOpen])

  const closeConfirm = useCallback(() => {
    if (busy) return
    setConfirmDeleteOpen(false)
    window.requestAnimationFrame(() => deleteBtnRef.current?.focus())
  }, [busy])

  const handleFieldChange = (field: LockedExamField, value: string) => {
    setDraft((prev) => ({ ...prev, [field]: value }))
    setErrors((prev) => {
      if (!prev[field]) return prev
      const next = { ...prev }
      delete next[field]
      if (field === 'class_size') delete next.class_rank
      if (field === 'grade_size') delete next.grade_rank
      return next
    })
  }

  const handleSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    if (busy || confirmDeleteOpen) return
    const result = validateLockedExam(draft, exam)
    if (!result.ok) {
      setErrors(result.errors)
      return
    }
    setErrors({})
    setLastAction('save')
    onSave(result.data)
  }

  const handleKeyDown = (event: ReactKeyboardEvent<HTMLDialogElement>) => {
    if (event.key === 'Escape') {
      event.preventDefault()
      if (busy) return
      if (confirmDeleteOpen) closeConfirm()
      else onClose()
      return
    }
    if (event.key === 'Tab' && dialogRef.current) {
      const container = (confirmDeleteOpen ? confirmBoxRef.current : null) ?? dialogRef.current
      const focusables = Array.from(container.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR))
        .filter((node) => node.offsetParent !== null || node.getClientRects().length > 0)
      if (focusables.length === 0) return
      const first = focusables[0]
      const last = focusables[focusables.length - 1]
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault()
        last.focus()
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault()
        first.focus()
      }
    }
  }

  return (
    <dialog
      ref={dialogRef}
      className={styles.dialog}
      aria-labelledby={titleId}
      onCancel={(event) => {
        event.preventDefault()
        if (busy) return
        if (confirmDeleteOpen) closeConfirm()
        else onClose()
      }}
      onKeyDown={handleKeyDown}
      onMouseDown={(event) => {
        backdropDownRef.current = event.target === event.currentTarget
      }}
      onClick={(event) => {
        if (backdropDownRef.current && event.target === event.currentTarget && !busy && !confirmDeleteOpen) {
          onClose()
        }
        backdropDownRef.current = false
      }}
    >
      <form className={styles.dialogForm} onSubmit={handleSubmit} noValidate>
        <header className={styles.dialogHeader}>
          <div className={styles.cardHeading}>
            <div className={styles.cardTitleRow}>
              <span className={`${styles.badge} ${styles.badgeBlue}`}>
                <Lock size={12} aria-hidden="true" />
                答卷批改锁定考试
              </span>
            </div>
            <h2 id={titleId} className={styles.cardTitle}>
              编辑考试信息（{exam.name}）
            </h2>
            <p className={styles.cardSubtitle}>
              可修改名称、日期、类别与总排名，或删除本次考试；成绩与关联试卷已锁定。
            </p>
          </div>
          <button
            type="button"
            className={styles.ghostBtn}
            disabled={busy}
            aria-label="关闭编辑窗口"
            onClick={onClose}
          >
            <X size={16} aria-hidden="true" />
          </button>
        </header>

        <div className={styles.dialogBody}>
          <div className={`${styles.callout} ${styles.calloutBlue}`} role="note">
            <Info size={17} className={styles.calloutIcon} aria-hidden="true" />
            <div className={styles.calloutBody}>
              <p className={styles.calloutTitle}>成绩与关联试卷由答卷批改记录锁定</p>
              <span>
                为保证学情总分与逐题批改诊断一致，确认后的各科得分、满分与关联试卷不支持通过普通成绩编辑修改。您仍可修改其他信息、查看逐题报告，或删除本次考试。
              </span>
            </div>
            <button
              type="button"
              className={styles.secondaryBtn}
              disabled={busy}
              onClick={() => {
                onClose()
                onViewReport(exam.id)
              }}
            >
              <FileText size={13} aria-hidden="true" />
              查看报告
            </button>
          </div>

          {/* 只读展示已锁定的成绩与关联卷 */}
          <section className={styles.card} aria-label="已锁定的成绩与关联试卷">
            <div className={styles.cardTitleRow}>
              <BookOpen size={14} color="#4e5f77" aria-hidden="true" />
              <h3 className={styles.cardTitle}>已锁定成绩与关联卷（只读）</h3>
            </div>
            <div className={styles.lockedScoreList}>
              {exam.scores.map((row) => (
                <span key={row.subject} className={styles.lockedScorePill}>
                  <strong>{row.subject}</strong>
                  <span>
                    {row.score !== null ? formatScore(row.score) : '无成绩'} /{' '}
                    {formatScore(row.full_score)} 分
                  </span>
                </span>
              ))}
            </div>
            <p className={styles.mutedText}>
              关联共享试卷：{exam.paper_title || (exam.paper_id ? `试卷 ${exam.paper_id}` : '未关联共享标准卷')}
            </p>
          </section>

          {/* 可编辑基本信息 */}
          <section className={styles.card} aria-label="可修改的考试信息">
            <div className={styles.confirmGrid}>
              <div className={styles.field}>
                <label htmlFor={`${idPrefix}-name`} className={styles.fieldLabel}>
                  <span>
                    考试名称<span className={styles.requiredMark} aria-hidden="true">*</span>
                  </span>
                </label>
                <input
                  ref={firstInputRef}
                  id={`${idPrefix}-name`}
                  type="text"
                  maxLength={LIMITS.examName}
                  disabled={busy}
                  value={draft.name}
                  aria-invalid={Boolean(errors.name)}
                  className={`${styles.input} ${errors.name ? styles.inputError : ''}`}
                  onChange={(event) => handleFieldChange('name', event.target.value)}
                />
                {errors.name && <p className={styles.fieldError}>{errors.name}</p>}
              </div>

              <div className={styles.field}>
                <label htmlFor={`${idPrefix}-date`} className={styles.fieldLabel}>
                  <span>
                    考试日期<span className={styles.requiredMark} aria-hidden="true">*</span>
                  </span>
                </label>
                <input
                  id={`${idPrefix}-date`}
                  type="date"
                  disabled={busy}
                  value={draft.exam_date}
                  aria-invalid={Boolean(errors.exam_date)}
                  className={`${styles.input} ${styles.inputNumeric} ${errors.exam_date ? styles.inputError : ''}`}
                  onChange={(event) => handleFieldChange('exam_date', event.target.value)}
                />
                {errors.exam_date && <p className={styles.fieldError}>{errors.exam_date}</p>}
              </div>
            </div>

            <div className={styles.field}>
              <label htmlFor={`${idPrefix}-category`} className={styles.fieldLabel}>
                <span>
                  考试类别<span className={styles.requiredMark} aria-hidden="true">*</span>
                </span>
              </label>
              <input
                id={`${idPrefix}-category`}
                type="text"
                maxLength={LIMITS.category}
                disabled={busy}
                value={draft.category}
                aria-invalid={Boolean(errors.category)}
                className={`${styles.input} ${errors.category ? styles.inputError : ''}`}
                onChange={(event) => handleFieldChange('category', event.target.value)}
              />
              <div className={styles.presetRow}>
                {COMMON_EXAM_CATEGORIES.map((category) => (
                  <button
                    key={category}
                    type="button"
                    disabled={busy}
                    className={styles.quickBtn}
                    onClick={() => handleFieldChange('category', category)}
                  >
                    {category}
                  </button>
                ))}
              </div>
              {errors.category && <p className={styles.fieldError}>{errors.category}</p>}
            </div>

            <div className={styles.rankGrid}>
              <div className={styles.field}>
                <label htmlFor={`${idPrefix}-crank`} className={styles.fieldLabel}>
                  班级总排名（选填）
                </label>
                <input
                  id={`${idPrefix}-crank`}
                  type="text"
                  inputMode="numeric"
                  disabled={busy}
                  value={draft.class_rank}
                  placeholder="如 8"
                  aria-invalid={Boolean(errors.class_rank)}
                  className={`${styles.input} ${styles.inputNumeric} ${errors.class_rank ? styles.inputError : ''}`}
                  onChange={(event) => handleFieldChange('class_rank', event.target.value)}
                />
                {errors.class_rank && <p className={styles.fieldError}>{errors.class_rank}</p>}
              </div>

              <div className={styles.field}>
                <label htmlFor={`${idPrefix}-csize`} className={styles.fieldLabel}>
                  班级总人数（选填）
                </label>
                <input
                  id={`${idPrefix}-csize`}
                  type="text"
                  inputMode="numeric"
                  disabled={busy}
                  value={draft.class_size}
                  placeholder="如 45"
                  aria-invalid={Boolean(errors.class_size)}
                  className={`${styles.input} ${styles.inputNumeric} ${errors.class_size ? styles.inputError : ''}`}
                  onChange={(event) => handleFieldChange('class_size', event.target.value)}
                />
                {errors.class_size && <p className={styles.fieldError}>{errors.class_size}</p>}
              </div>

              <div className={styles.field}>
                <label htmlFor={`${idPrefix}-grank`} className={styles.fieldLabel}>
                  年级总排名（选填）
                </label>
                <input
                  id={`${idPrefix}-grank`}
                  type="text"
                  inputMode="numeric"
                  disabled={busy}
                  value={draft.grade_rank}
                  placeholder="如 65"
                  aria-invalid={Boolean(errors.grade_rank)}
                  className={`${styles.input} ${styles.inputNumeric} ${errors.grade_rank ? styles.inputError : ''}`}
                  onChange={(event) => handleFieldChange('grade_rank', event.target.value)}
                />
                {errors.grade_rank && <p className={styles.fieldError}>{errors.grade_rank}</p>}
              </div>

              <div className={styles.field}>
                <label htmlFor={`${idPrefix}-gsize`} className={styles.fieldLabel}>
                  年级总人数（选填）
                </label>
                <input
                  id={`${idPrefix}-gsize`}
                  type="text"
                  inputMode="numeric"
                  disabled={busy}
                  value={draft.grade_size}
                  placeholder="如 420"
                  aria-invalid={Boolean(errors.grade_size)}
                  className={`${styles.input} ${styles.inputNumeric} ${errors.grade_size ? styles.inputError : ''}`}
                  onChange={(event) => handleFieldChange('grade_size', event.target.value)}
                />
                {errors.grade_size && <p className={styles.fieldError}>{errors.grade_size}</p>}
              </div>
            </div>
          </section>

          {error && !(confirmDeleteOpen && lastAction === 'delete') && (
            <div className={`${styles.callout} ${styles.calloutRed}`} role="alert">
              <AlertCircle size={17} className={styles.calloutIcon} aria-hidden="true" />
              <span>{error}</span>
            </div>
          )}
        </div>

        <footer className={styles.dialogFooter}>
          <button
            ref={deleteBtnRef}
            type="button"
            className={styles.dangerBtn}
            disabled={busy}
            onClick={() => {
              setLastAction(null)
              setConfirmDeleteOpen(true)
            }}
          >
            <Trash2 size={14} aria-hidden="true" />
            删除考试
          </button>

          <div className={styles.topBarActions}>
            <button type="button" className={styles.secondaryBtn} disabled={busy} onClick={onClose}>
              取消
            </button>
            <button type="submit" className={styles.primaryBtn} disabled={busy}>
              {busy && lastAction !== 'delete' ? (
                <>
                  <Loader2 size={14} className={styles.spin} aria-hidden="true" />
                  保存中…
                </>
              ) : (
                '保存信息'
              )}
            </button>
          </div>
        </footer>
      </form>

      {confirmDeleteOpen && (
        <div
          className={styles.confirmOverlay}
          onMouseDown={(event) => {
            if (event.target === event.currentTarget && !busy) closeConfirm()
          }}
        >
          <div
            ref={confirmBoxRef}
            role="alertdialog"
            aria-modal="true"
            aria-labelledby={confirmTitleId}
            className={styles.confirmBox}
          >
            <div className={styles.cardTitleRow}>
              <AlertTriangle size={18} color="#c94736" aria-hidden="true" />
              <h3 id={confirmTitleId} className={styles.cardTitle}>
                确认删除该次考试记录？
              </h3>
            </div>
            <p className={styles.cardSubtitle}>
              即将删除考试「{exam.name}」（{exam.exam_date}）及其成绩记录，删除后无法恢复。
            </p>
            {error && lastAction === 'delete' && (
              <div className={`${styles.callout} ${styles.calloutRed}`} role="alert">
                <AlertCircle size={16} className={styles.calloutIcon} aria-hidden="true" />
                <span>{error}</span>
              </div>
            )}
            <div className={styles.startActionButtons}>
              <button
                ref={confirmCancelRef}
                type="button"
                className={styles.secondaryBtn}
                disabled={busy}
                onClick={closeConfirm}
              >
                取消
              </button>
              <button
                type="button"
                className={styles.dangerSolidBtn}
                disabled={busy}
                onClick={() => {
                  if (busy) return
                  setLastAction('delete')
                  onDelete()
                }}
              >
                {busy && lastAction === 'delete' ? (
                  <>
                    <Loader2 size={14} className={styles.spin} aria-hidden="true" />
                    删除中…
                  </>
                ) : (
                  '确认删除考试'
                )}
              </button>
            </div>
          </div>
        </div>
      )}
    </dialog>
  )
}
