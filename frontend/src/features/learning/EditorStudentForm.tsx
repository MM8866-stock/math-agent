// 模块职责：学生档案新建/编辑表单（frontend/src/features/learning/EditorStudentForm.tsx）。

'use client'

import type { RefObject } from 'react'
import {
  LIMITS,
  TARGET_RATE_PRESETS,
  parseDecimal,
  studentFieldId,
  type StudentDraft,
  type StudentErrors,
  type StudentFieldKey,
} from './EditorValidation'
import styles from './LearningEditor.module.css'

interface EditorStudentFormProps {
  draft: StudentDraft
  errors: StudentErrors
  disabled: boolean
  firstInputRef: RefObject<HTMLInputElement | null>
  onChange: (field: StudentFieldKey, value: string) => void
}

export function EditorStudentForm({
  draft,
  errors,
  disabled,
  firstInputRef,
  onChange,
}: EditorStudentFormProps) {
  const parsedRate = parseDecimal(draft.target_rate, '目标得分率')
  const validRate =
    parsedRate.kind === 'ok' && parsedRate.value >= 0 && parsedRate.value <= LIMITS.maxRate
      ? parsedRate.value
      : null

  return (
    <>
      <section className={styles.card} aria-label="学生基本信息">
        <div className={styles.cardHeader}>
          <div className={styles.cardHeadingWrap}>
            <h3 className={styles.cardTitle}>
              <span className={styles.cardTitleDot} aria-hidden="true" />
              基本信息
            </h3>
            <p className={styles.cardDescription}>
              用于区分不同学生的成长档案、成绩趋势与任务清单。
            </p>
          </div>
        </div>

        <div className={styles.field}>
          <div className={styles.labelRow}>
            <label className={styles.label} htmlFor={studentFieldId('name')}>
              学生姓名
              <span className={styles.required} aria-hidden="true">*</span>
            </label>
            <span className={styles.labelHint}>
              {draft.name.trim().length}/{LIMITS.studentName}
            </span>
          </div>
          <input
            ref={firstInputRef}
            id={studentFieldId('name')}
            type="text"
            maxLength={LIMITS.studentName}
            disabled={disabled}
            value={draft.name}
            onChange={(event) => onChange('name', event.target.value)}
            placeholder="例如：林知行"
            aria-invalid={Boolean(errors.name)}
            aria-describedby={errors.name ? `${studentFieldId('name')}-err` : undefined}
            className={`${styles.input} ${errors.name ? styles.inputError : ''}`}
          />
          {errors.name ? (
            <p id={`${studentFieldId('name')}-err`} className={styles.fieldError}>
              {errors.name}
            </p>
          ) : null}
        </div>

        <div className={styles.field}>
          <div className={styles.labelRow}>
            <label className={styles.label} htmlFor={studentFieldId('school')}>
              就读学校
            </label>
            <span className={styles.labelHint}>
              选填 · {draft.school.trim().length}/{LIMITS.school}
            </span>
          </div>
          <input
            id={studentFieldId('school')}
            type="text"
            maxLength={LIMITS.school}
            disabled={disabled}
            value={draft.school}
            onChange={(event) => onChange('school', event.target.value)}
            placeholder="例如：示例中学"
            aria-invalid={Boolean(errors.school)}
            aria-describedby={errors.school ? `${studentFieldId('school')}-err` : undefined}
            className={`${styles.input} ${errors.school ? styles.inputError : ''}`}
          />
          {errors.school ? (
            <p id={`${studentFieldId('school')}-err`} className={styles.fieldError}>
              {errors.school}
            </p>
          ) : null}
        </div>

        <div className={styles.grid2}>
          <div className={styles.field}>
            <div className={styles.labelRow}>
              <label className={styles.label} htmlFor={studentFieldId('class_name')}>
                班级
              </label>
              <span className={styles.labelHint}>选填</span>
            </div>
            <input
              id={studentFieldId('class_name')}
              type="text"
              maxLength={LIMITS.className}
              disabled={disabled}
              value={draft.class_name}
              onChange={(event) => onChange('class_name', event.target.value)}
              placeholder="例如：初二二班"
              aria-invalid={Boolean(errors.class_name)}
              aria-describedby={errors.class_name ? `${studentFieldId('class_name')}-err` : undefined}
              className={`${styles.input} ${errors.class_name ? styles.inputError : ''}`}
            />
            {errors.class_name ? (
              <p id={`${studentFieldId('class_name')}-err`} className={styles.fieldError}>
                {errors.class_name}
              </p>
            ) : null}
          </div>

          <div className={styles.field}>
            <div className={styles.labelRow}>
              <label className={styles.label} htmlFor={studentFieldId('term')}>
                当前学期
              </label>
              <span className={styles.labelHint}>选填</span>
            </div>
            <input
              id={studentFieldId('term')}
              type="text"
              maxLength={LIMITS.term}
              disabled={disabled}
              value={draft.term}
              onChange={(event) => onChange('term', event.target.value)}
              placeholder="例如：2026—2027 第一学期"
              aria-invalid={Boolean(errors.term)}
              aria-describedby={errors.term ? `${studentFieldId('term')}-err` : undefined}
              className={`${styles.input} ${errors.term ? styles.inputError : ''}`}
            />
            {errors.term ? (
              <p id={`${studentFieldId('term')}-err`} className={styles.fieldError}>
                {errors.term}
              </p>
            ) : null}
          </div>
        </div>
      </section>

      <section className={styles.card} aria-label="目标得分率设置">
        <div className={styles.cardHeader}>
          <div className={styles.cardHeadingWrap}>
            <h3 className={styles.cardTitle}>
              <span className={styles.cardTitleDot} aria-hidden="true" />
              目标得分率
            </h3>
            <p className={styles.cardDescription}>
              将在成绩趋势与各科概览中作为目标参考线展示。
            </p>
          </div>
          {validRate !== null ? (
            <span className={`${styles.summaryPill} ${styles.summaryPillAccent}`}>
              目标 {validRate}%
            </span>
          ) : null}
        </div>

        <div className={styles.field}>
          <div className={styles.labelRow}>
            <label className={styles.label} htmlFor={studentFieldId('target_rate')}>
              目标得分率
              <span className={styles.required} aria-hidden="true">*</span>
            </label>
            <span className={styles.labelHint}>0–100，最多两位小数</span>
          </div>
          <div className={styles.inputWithSuffix}>
            <input
              id={studentFieldId('target_rate')}
              type="text"
              inputMode="decimal"
              disabled={disabled}
              value={draft.target_rate}
              onChange={(event) => onChange('target_rate', event.target.value)}
              placeholder="例如：90"
              aria-invalid={Boolean(errors.target_rate)}
              aria-describedby={errors.target_rate ? `${studentFieldId('target_rate')}-err` : undefined}
              className={`${styles.input} ${styles.inputNumeric} ${errors.target_rate ? styles.inputError : ''}`}
            />
            <span className={styles.inputSuffix} aria-hidden="true">%</span>
          </div>
          <div className={styles.chipRow} role="group" aria-label="常用目标得分率">
            {TARGET_RATE_PRESETS.map((preset) => {
              const active = validRate === preset
              return (
                <button
                  key={preset}
                  type="button"
                  disabled={disabled}
                  className={`${styles.chip} ${active ? styles.chipActive : ''}`}
                  onClick={() => onChange('target_rate', String(preset))}
                >
                  {preset}%
                </button>
              )
            })}
          </div>
          {errors.target_rate ? (
            <p id={`${studentFieldId('target_rate')}-err`} className={styles.fieldError}>
              {errors.target_rate}
            </p>
          ) : null}
        </div>
      </section>
    </>
  )
}
