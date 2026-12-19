// 模块职责：学习任务与复查结果新建/编辑表单（frontend/src/features/learning/EditorTaskForm.tsx）。

'use client'

import type { RefObject } from 'react'
import { CheckCircle2, ClipboardCheck, Clock, Info, X } from 'lucide-react'
import {
  COMMON_SUBJECTS,
  LIMITS,
  parseInteger,
  taskFieldId,
  type TaskDraft,
  type TaskErrors,
  type TaskFieldKey,
  type TaskStatus,
} from './EditorValidation'
import styles from './LearningEditor.module.css'

interface EditorTaskFormProps {
  draft: TaskDraft
  errors: TaskErrors
  disabled: boolean
  firstInputRef: RefObject<HTMLTextAreaElement | null>
  onChange: (field: TaskFieldKey, value: string) => void
  onChangeStatus: (status: TaskStatus) => void
}

const STATUS_OPTIONS: readonly {
  value: TaskStatus
  label: string
  description: string
  activeClass: string
}[] = [
  {
    value: 'pending',
    label: '待完成',
    description: '尚未完成，计划推进中',
    activeClass: styles.statusOptionPending,
  },
  {
    value: 'done',
    label: '已完成待复查',
    description: '已完成练习，待复查验证',
    activeClass: styles.statusOptionDone,
  },
  {
    value: 'verified',
    label: '已复查',
    description: '完成复查并记录正确题数',
    activeClass: styles.statusOptionVerified,
  },
]

function StatusIcon({ status }: { status: TaskStatus }) {
  if (status === 'pending') return <Clock size={15} aria-hidden="true" />
  if (status === 'done') return <ClipboardCheck size={15} aria-hidden="true" />
  return <CheckCircle2 size={15} aria-hidden="true" />
}

export function EditorTaskForm({
  draft,
  errors,
  disabled,
  firstInputRef,
  onChange,
  onChangeStatus,
}: EditorTaskFormProps) {
  const correctRes = parseInteger(draft.review_correct, '复查正确数')
  const totalRes = parseInteger(draft.review_total, '复查总题量')
  const accuracyPreview =
    draft.status === 'verified'
    && correctRes.kind === 'ok'
    && totalRes.kind === 'ok'
    && totalRes.value >= LIMITS.minReviewTotal
    && correctRes.value >= 0
    && correctRes.value <= totalRes.value
      ? {
        rate: ((correctRes.value / totalRes.value) * 100).toFixed(1),
        correct: correctRes.value,
        total: totalRes.value,
      }
      : null

  return (
    <>
      <section className={styles.card} aria-label="任务内容与时间">
        <div className={styles.cardHeader}>
          <div className={styles.cardHeadingWrap}>
            <h3 className={styles.cardTitle}>
              <span className={styles.cardTitleDot} aria-hidden="true" />
              任务信息
            </h3>
            <p className={styles.cardDescription}>
              明确练习内容与截止日期；勾选完成与知识复查分开追踪。
            </p>
          </div>
        </div>

        <div className={styles.field}>
          <div className={styles.labelRow}>
            <label className={styles.label} htmlFor={taskFieldId('title')}>
              任务内容
              <span className={styles.required} aria-hidden="true">*</span>
            </label>
            <span className={styles.labelHint}>
              {draft.title.trim().length}/{LIMITS.taskTitle}
            </span>
          </div>
          <textarea
            ref={firstInputRef}
            id={taskFieldId('title')}
            rows={3}
            maxLength={LIMITS.taskTitle}
            disabled={disabled}
            value={draft.title}
            onChange={(event) => onChange('title', event.target.value)}
            placeholder="例如：整理一次函数图象错题，完成 3 道图象与表达式对应练习"
            aria-invalid={Boolean(errors.title)}
            aria-describedby={errors.title ? `${taskFieldId('title')}-err` : undefined}
            className={`${styles.textarea} ${errors.title ? styles.inputError : ''}`}
          />
          {errors.title ? (
            <p id={`${taskFieldId('title')}-err`} className={styles.fieldError}>
              {errors.title}
            </p>
          ) : null}
        </div>

        <div className={styles.grid2}>
          <div className={styles.field}>
            <div className={styles.labelRow}>
              <label className={styles.label} htmlFor={taskFieldId('subject')}>
                所属科目
              </label>
              <span className={styles.labelHint}>选填 · 最多 {LIMITS.subject} 字</span>
            </div>
            <div className={styles.inputWithAction}>
              <input
                id={taskFieldId('subject')}
                type="text"
                maxLength={LIMITS.subject}
                disabled={disabled}
                value={draft.subject}
                onChange={(event) => onChange('subject', event.target.value)}
                placeholder="例如：数学"
                aria-invalid={Boolean(errors.subject)}
                aria-describedby={errors.subject ? `${taskFieldId('subject')}-err` : undefined}
                className={`${styles.input} ${errors.subject ? styles.inputError : ''}`}
              />
              {draft.subject.trim() ? (
                <button
                  type="button"
                  disabled={disabled}
                  className={styles.subtleButton}
                  onClick={() => onChange('subject', '')}
                  aria-label="清空所属科目"
                >
                  <X size={13} aria-hidden="true" />
                </button>
              ) : null}
            </div>
            {errors.subject ? (
              <p id={`${taskFieldId('subject')}-err`} className={styles.fieldError}>
                {errors.subject}
              </p>
            ) : null}
          </div>

          <div className={styles.field}>
            <div className={styles.labelRow}>
              <label className={styles.label} htmlFor={taskFieldId('due_date')}>
                截止日期
              </label>
              <span className={styles.labelHint}>选填 · YYYY-MM-DD</span>
            </div>
            <div className={styles.inputWithAction}>
              <input
                id={taskFieldId('due_date')}
                type="date"
                disabled={disabled}
                value={draft.due_date}
                onChange={(event) => onChange('due_date', event.target.value)}
                aria-invalid={Boolean(errors.due_date)}
                aria-describedby={errors.due_date ? `${taskFieldId('due_date')}-err` : undefined}
                className={`${styles.input} ${styles.inputNumeric} ${errors.due_date ? styles.inputError : ''}`}
              />
              {draft.due_date.trim() ? (
                <button
                  type="button"
                  disabled={disabled}
                  className={styles.subtleButton}
                  onClick={() => onChange('due_date', '')}
                  aria-label="清空截止日期"
                >
                  <X size={13} aria-hidden="true" />
                </button>
              ) : null}
            </div>
            {errors.due_date ? (
              <p id={`${taskFieldId('due_date')}-err`} className={styles.fieldError}>
                {errors.due_date}
              </p>
            ) : null}
          </div>
        </div>

        <div className={styles.chipRow} role="group" aria-label="快捷选择科目">
          {COMMON_SUBJECTS.map((preset) => {
            const active = draft.subject.trim() === preset.name
            return (
              <button
                key={preset.name}
                type="button"
                disabled={disabled}
                className={`${styles.chip} ${active ? styles.chipActive : ''}`}
                onClick={() => onChange('subject', active ? '' : preset.name)}
              >
                {preset.name}
              </button>
            )
          })}
        </div>
      </section>

      <section className={styles.card} aria-label="任务状态与复查结果">
        <div className={styles.cardHeader}>
          <div className={styles.cardHeadingWrap}>
            <h3 className={styles.cardTitle}>
              <span className={styles.cardTitleDot} aria-hidden="true" />
              状态与复查
            </h3>
            <p className={styles.cardDescription}>
              选择当前推进状态；仅「已复查」状态需要记录复查题量与正确数。
            </p>
          </div>
          {accuracyPreview ? (
            <span className={`${styles.summaryPill} ${styles.summaryPillGreen}`}>
              复查正确率 {accuracyPreview.rate}%（{accuracyPreview.correct}/{accuracyPreview.total} 题）
            </span>
          ) : null}
        </div>

        <div className={styles.statusGrid} role="radiogroup" aria-label="任务状态">
          {STATUS_OPTIONS.map((option) => {
            const selected = draft.status === option.value
            return (
              <button
                key={option.value}
                type="button"
                role="radio"
                aria-checked={selected}
                disabled={disabled}
                className={`${styles.statusOption} ${selected ? option.activeClass : ''}`}
                onClick={() => onChangeStatus(option.value)}
              >
                <span className={styles.statusHeader}>
                  <StatusIcon status={option.value} />
                  {option.label}
                </span>
                <span className={styles.statusDesc}>{option.description}</span>
              </button>
            )
          })}
        </div>

        {draft.status === 'verified' ? (
          <div className={styles.grid2}>
            <div className={styles.field}>
              <div className={styles.labelRow}>
                <label className={styles.label} htmlFor={taskFieldId('review_correct')}>
                  复查正确数
                  <span className={styles.required} aria-hidden="true">*</span>
                </label>
                <span className={styles.labelHint}>0–{LIMITS.maxReviewCount}（可为 0）</span>
              </div>
              <input
                id={taskFieldId('review_correct')}
                type="text"
                inputMode="numeric"
                disabled={disabled}
                value={draft.review_correct}
                onChange={(event) => onChange('review_correct', event.target.value)}
                placeholder="例如：6"
                aria-invalid={Boolean(errors.review_correct)}
                aria-describedby={errors.review_correct ? `${taskFieldId('review_correct')}-err` : undefined}
                className={`${styles.input} ${styles.inputNumeric} ${errors.review_correct ? styles.inputError : ''}`}
              />
              {errors.review_correct ? (
                <p id={`${taskFieldId('review_correct')}-err`} className={styles.fieldError}>
                  {errors.review_correct}
                </p>
              ) : null}
            </div>

            <div className={styles.field}>
              <div className={styles.labelRow}>
                <label className={styles.label} htmlFor={taskFieldId('review_total')}>
                  复查总题量
                  <span className={styles.required} aria-hidden="true">*</span>
                </label>
                <span className={styles.labelHint}>1–{LIMITS.maxReviewCount}</span>
              </div>
              <input
                id={taskFieldId('review_total')}
                type="text"
                inputMode="numeric"
                disabled={disabled}
                value={draft.review_total}
                onChange={(event) => onChange('review_total', event.target.value)}
                placeholder="例如：7"
                aria-invalid={Boolean(errors.review_total)}
                aria-describedby={errors.review_total ? `${taskFieldId('review_total')}-err` : undefined}
                className={`${styles.input} ${styles.inputNumeric} ${errors.review_total ? styles.inputError : ''}`}
              />
              {errors.review_total ? (
                <p id={`${taskFieldId('review_total')}-err`} className={styles.fieldError}>
                  {errors.review_total}
                </p>
              ) : null}
            </div>
          </div>
        ) : (
          <div className={styles.reviewNotice}>
            <Info size={15} aria-hidden="true" />
            <span>
              切换为「已复查」后需填写复查正确数和总题量；当前状态下保存不会写入复查数据。
            </span>
          </div>
        )}
      </section>
    </>
  )
}
