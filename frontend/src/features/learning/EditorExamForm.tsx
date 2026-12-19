// 模块职责：考试成绩与排名新建/编辑表单（frontend/src/features/learning/EditorExamForm.tsx）。

'use client'

import type { RefObject } from 'react'
import { Check, ChevronDown, ChevronUp, Plus, Trash2 } from 'lucide-react'
import { EditorPaperPicker } from './EditorPaperPicker'
import {
  COMMON_EXAM_CATEGORIES,
  COMMON_SUBJECTS,
  LIMITS,
  examFieldId,
  parseDecimal,
  scoreFieldId,
  type ExamDraft,
  type ExamErrors,
  type ExamTopFieldKey,
  type ScoreFieldKey,
  type ScoreRowDraft,
  type SubjectPreset,
} from './EditorValidation'
import styles from './LearningEditor.module.css'

interface EditorExamFormProps {
  draft: ExamDraft
  errors: ExamErrors
  disabled: boolean
  firstInputRef: RefObject<HTMLInputElement | null>
  onPatchTop: (field: Exclude<ExamTopFieldKey, 'scores'>, value: string) => void
  onChangePaper: (paperId: string | null, paperTitle: string | null) => void
  onUpdateScore: (rowKey: string, field: ScoreFieldKey, value: string) => void
  onToggleScoreExtra: (rowKey: string) => void
  onAddScore: () => void
  onQuickAddSubject: (preset: SubjectPreset) => void
  onRemoveScore: (rowKey: string) => void
}

function summarizeScores(rows: ScoreRowDraft[]) {
  let scoredSum = 0
  let scoredFullSum = 0
  let scoredCount = 0
  let absentCount = 0

  for (const row of rows) {
    const scoreRes = parseDecimal(row.score, '得分')
    const fullRes = parseDecimal(row.full_score, '满分')
    if (scoreRes.kind === 'empty') {
      absentCount += 1
      continue
    }
    if (
      scoreRes.kind === 'ok'
      && fullRes.kind === 'ok'
      && fullRes.value > 0
      && scoreRes.value >= 0
      && scoreRes.value <= fullRes.value
    ) {
      scoredSum += scoreRes.value
      scoredFullSum += fullRes.value
      scoredCount += 1
    }
  }

  return { scoredSum, scoredFullSum, scoredCount, absentCount }
}

function formatCompactNumber(value: number): string {
  return Number.isInteger(value) ? String(value) : value.toFixed(2).replace(/\.?0+$/, '')
}

function rowRateDisplay(row: ScoreRowDraft): { kind: 'rate'; text: string } | { kind: 'absent' } | null {
  const scoreRes = parseDecimal(row.score, '得分')
  if (scoreRes.kind === 'empty') return { kind: 'absent' }
  const fullRes = parseDecimal(row.full_score, '满分')
  if (
    scoreRes.kind === 'ok'
    && fullRes.kind === 'ok'
    && fullRes.value > 0
    && scoreRes.value >= 0
    && scoreRes.value <= fullRes.value
  ) {
    const pct = (scoreRes.value / fullRes.value) * 100
    return { kind: 'rate', text: `得分率 ${pct.toFixed(1)}%` }
  }
  return null
}

function rowExtraSummary(row: ScoreRowDraft): string | null {
  const parts: string[] = []
  if (row.class_rank.trim()) parts.push(`班排 ${row.class_rank.trim()}`)
  if (row.grade_rank.trim()) parts.push(`年排 ${row.grade_rank.trim()}`)
  if (row.class_average.trim()) parts.push(`班均 ${row.class_average.trim()}`)
  return parts.length > 0 ? parts.join(' · ') : null
}

export function EditorExamForm({
  draft,
  errors,
  disabled,
  firstInputRef,
  onPatchTop,
  onChangePaper,
  onUpdateScore,
  onToggleScoreExtra,
  onAddScore,
  onQuickAddSubject,
  onRemoveScore,
}: EditorExamFormProps) {
  const summary = summarizeScores(draft.scores)
  const existingSubjects = new Set(
    draft.scores.map((row) => row.subject.trim()).filter((item) => item !== ''),
  )
  const canAddMore = draft.scores.length < LIMITS.maxSubjects
  const canRemove = draft.scores.length > LIMITS.minSubjects

  return (
    <>
      <section className={styles.card} aria-label="考试基本信息">
        <div className={styles.cardHeader}>
          <div className={styles.cardHeadingWrap}>
            <h3 className={styles.cardTitle}>
              <span className={styles.cardTitleDot} aria-hidden="true" />
              考试信息
            </h3>
            <p className={styles.cardDescription}>
              填写考试名称、日期与类别；同类别考试将自动归组对比趋势。
            </p>
          </div>
        </div>

        <div className={styles.gridExamTop}>
          <div className={styles.field}>
            <div className={styles.labelRow}>
              <label className={styles.label} htmlFor={examFieldId('name')}>
                考试名称
                <span className={styles.required} aria-hidden="true">*</span>
              </label>
              <span className={styles.labelHint}>
                {draft.name.trim().length}/{LIMITS.examName}
              </span>
            </div>
            <input
              ref={firstInputRef}
              id={examFieldId('name')}
              type="text"
              maxLength={LIMITS.examName}
              disabled={disabled}
              value={draft.name}
              onChange={(event) => onPatchTop('name', event.target.value)}
              placeholder="例如：期中考试 / 第3单元数学测验"
              aria-invalid={Boolean(errors.top.name)}
              aria-describedby={errors.top.name ? `${examFieldId('name')}-err` : undefined}
              className={`${styles.input} ${errors.top.name ? styles.inputError : ''}`}
            />
            {errors.top.name ? (
              <p id={`${examFieldId('name')}-err`} className={styles.fieldError}>
                {errors.top.name}
              </p>
            ) : null}
          </div>

          <div className={styles.field}>
            <div className={styles.labelRow}>
              <label className={styles.label} htmlFor={examFieldId('exam_date')}>
                考试日期
                <span className={styles.required} aria-hidden="true">*</span>
              </label>
              <span className={styles.labelHint}>YYYY-MM-DD</span>
            </div>
            <input
              id={examFieldId('exam_date')}
              type="date"
              disabled={disabled}
              value={draft.exam_date}
              onChange={(event) => onPatchTop('exam_date', event.target.value)}
              aria-invalid={Boolean(errors.top.exam_date)}
              aria-describedby={errors.top.exam_date ? `${examFieldId('exam_date')}-err` : undefined}
              className={`${styles.input} ${styles.inputNumeric} ${errors.top.exam_date ? styles.inputError : ''}`}
            />
            {errors.top.exam_date ? (
              <p id={`${examFieldId('exam_date')}-err`} className={styles.fieldError}>
                {errors.top.exam_date}
              </p>
            ) : null}
          </div>
        </div>

        <div className={styles.field}>
          <div className={styles.labelRow}>
            <label className={styles.label} htmlFor={examFieldId('category')}>
              考试类别
              <span className={styles.required} aria-hidden="true">*</span>
            </label>
            <span className={styles.labelHint}>可快捷选择或自定义（最多 {LIMITS.category} 字）</span>
          </div>
          <input
            id={examFieldId('category')}
            type="text"
            maxLength={LIMITS.category}
            disabled={disabled}
            value={draft.category}
            onChange={(event) => onPatchTop('category', event.target.value)}
            placeholder="例如：月考、期中、单元测试"
            aria-invalid={Boolean(errors.top.category)}
            aria-describedby={errors.top.category ? `${examFieldId('category')}-err` : undefined}
            className={`${styles.input} ${errors.top.category ? styles.inputError : ''}`}
          />
          <div className={styles.chipRow} role="group" aria-label="常用考试类别">
            {COMMON_EXAM_CATEGORIES.map((category) => {
              const active = draft.category.trim() === category
              return (
                <button
                  key={category}
                  type="button"
                  disabled={disabled}
                  className={`${styles.chip} ${active ? styles.chipActive : ''}`}
                  onClick={() => onPatchTop('category', category)}
                >
                  {category}
                </button>
              )
            })}
          </div>
          {errors.top.category ? (
            <p id={`${examFieldId('category')}-err`} className={styles.fieldError}>
              {errors.top.category}
            </p>
          ) : null}
        </div>
      </section>

      <section className={styles.card} aria-label="各科成绩录入">
        <div className={styles.cardHeader}>
          <div className={styles.cardHeadingWrap}>
            <h3 className={styles.cardTitle}>
              <span className={styles.cardTitleDot} aria-hidden="true" />
              各科成绩
            </h3>
            <p className={styles.cardDescription}>
              单科录入只需填写科目、得分与满分；得分留空代表缺考或未出分，0 分为有效成绩。
            </p>
          </div>
          <span className={`${styles.summaryPill} ${summary.scoredCount > 0 ? styles.summaryPillAccent : ''}`}>
            <span>{draft.scores.length} 科</span>
            {summary.scoredCount > 0 && summary.scoredFullSum > 0 ? (
              <span>
                · 实考 {formatCompactNumber(summary.scoredSum)} / {formatCompactNumber(summary.scoredFullSum)}
                （{((summary.scoredSum / summary.scoredFullSum) * 100).toFixed(1)}%）
              </span>
            ) : null}
            {summary.absentCount > 0 ? (
              <span>· {summary.absentCount} 科未出/缺考</span>
            ) : null}
          </span>
        </div>

        {errors.top.scores ? (
          <p id={examFieldId('scores')} className={styles.fieldError} role="alert">
            {errors.top.scores}
          </p>
        ) : null}

        <div className={styles.scoreList}>
          {draft.scores.map((row, index) => {
            const rowErr = errors.scores[row.key] ?? {}
            const hasExtraError = Boolean(
              rowErr.class_rank || rowErr.grade_rank || rowErr.class_average,
            )
            const hasRowError = Object.keys(rowErr).length > 0
            const showExtra = row.expanded || hasExtraError
            const rate = rowRateDisplay(row)
            const extraSummary = rowExtraSummary(row)

            return (
              <div
                key={row.key}
                className={`${styles.scoreCard} ${hasRowError ? styles.scoreCardError : ''}`}
              >
                <div className={styles.scoreCardTop}>
                  <div className={styles.scoreCardMeta}>
                    <span className={styles.scoreIndex}>{index + 1}</span>
                    {rate?.kind === 'rate' ? (
                      <span className={styles.scoreRateTag}>{rate.text}</span>
                    ) : rate?.kind === 'absent' ? (
                      <span className={styles.scoreAbsentTag}>缺考 / 未出分</span>
                    ) : null}
                    {!showExtra && extraSummary ? (
                      <span className={styles.helperText}>{extraSummary}</span>
                    ) : null}
                  </div>
                  <div className={styles.scoreCardActions}>
                    <button
                      type="button"
                      disabled={disabled}
                      aria-expanded={showExtra}
                      className={`${styles.subtleButton} ${showExtra || extraSummary ? styles.subtleButtonActive : ''}`}
                      onClick={() => onToggleScoreExtra(row.key)}
                    >
                      {showExtra ? (
                        <ChevronUp size={13} aria-hidden="true" />
                      ) : (
                        <ChevronDown size={13} aria-hidden="true" />
                      )}
                      单科排名与班均
                    </button>
                    <button
                      type="button"
                      disabled={disabled || !canRemove}
                      className={styles.removeIconButton}
                      onClick={() => onRemoveScore(row.key)}
                      aria-label={canRemove ? `移除第 ${index + 1} 科` : '至少保留 1 个科目'}
                      title={canRemove ? '移除该科目' : '至少保留 1 个科目'}
                    >
                      <Trash2 size={14} aria-hidden="true" />
                    </button>
                  </div>
                </div>

                <div className={styles.scorePrimaryGrid}>
                  <div className={styles.field}>
                    <label className={styles.label} htmlFor={scoreFieldId(row.key, 'subject')}>
                      科目
                      <span className={styles.required} aria-hidden="true">*</span>
                    </label>
                    <input
                      id={scoreFieldId(row.key, 'subject')}
                      type="text"
                      maxLength={LIMITS.subject}
                      disabled={disabled}
                      value={row.subject}
                      onChange={(event) => onUpdateScore(row.key, 'subject', event.target.value)}
                      placeholder="如：数学"
                      aria-invalid={Boolean(rowErr.subject)}
                      aria-describedby={rowErr.subject ? `${scoreFieldId(row.key, 'subject')}-err` : undefined}
                      className={`${styles.input} ${rowErr.subject ? styles.inputError : ''}`}
                    />
                    {rowErr.subject ? (
                      <p id={`${scoreFieldId(row.key, 'subject')}-err`} className={styles.fieldError}>
                        {rowErr.subject}
                      </p>
                    ) : null}
                  </div>

                  <div className={styles.field}>
                    <label className={styles.label} htmlFor={scoreFieldId(row.key, 'score')}>
                      得分
                    </label>
                    <input
                      id={scoreFieldId(row.key, 'score')}
                      type="text"
                      inputMode="decimal"
                      disabled={disabled}
                      value={row.score}
                      onChange={(event) => onUpdateScore(row.key, 'score', event.target.value)}
                      placeholder="留空=缺考/未出"
                      aria-invalid={Boolean(rowErr.score)}
                      aria-describedby={rowErr.score ? `${scoreFieldId(row.key, 'score')}-err` : undefined}
                      className={`${styles.input} ${styles.inputNumeric} ${rowErr.score ? styles.inputError : ''}`}
                    />
                    {rowErr.score ? (
                      <p id={`${scoreFieldId(row.key, 'score')}-err`} className={styles.fieldError}>
                        {rowErr.score}
                      </p>
                    ) : null}
                  </div>

                  <div className={styles.field}>
                    <label className={styles.label} htmlFor={scoreFieldId(row.key, 'full_score')}>
                      满分
                      <span className={styles.required} aria-hidden="true">*</span>
                    </label>
                    <input
                      id={scoreFieldId(row.key, 'full_score')}
                      type="text"
                      inputMode="decimal"
                      disabled={disabled}
                      value={row.full_score}
                      onChange={(event) => onUpdateScore(row.key, 'full_score', event.target.value)}
                      placeholder="如：120"
                      aria-invalid={Boolean(rowErr.full_score)}
                      aria-describedby={rowErr.full_score ? `${scoreFieldId(row.key, 'full_score')}-err` : undefined}
                      className={`${styles.input} ${styles.inputNumeric} ${rowErr.full_score ? styles.inputError : ''}`}
                    />
                    {rowErr.full_score ? (
                      <p id={`${scoreFieldId(row.key, 'full_score')}-err`} className={styles.fieldError}>
                        {rowErr.full_score}
                      </p>
                    ) : null}
                  </div>
                </div>

                {showExtra ? (
                  <div className={styles.scoreExtraPanel}>
                    <p className={styles.scoreExtraCaption}>
                      本学科单科排名与班级均分（选填，与下方「考试总排名」独立）
                    </p>
                    <div className={styles.grid3}>
                      <div className={styles.field}>
                        <label className={styles.label} htmlFor={scoreFieldId(row.key, 'class_rank')}>
                          单科班排
                        </label>
                        <input
                          id={scoreFieldId(row.key, 'class_rank')}
                          type="text"
                          inputMode="numeric"
                          disabled={disabled}
                          value={row.class_rank}
                          onChange={(event) => onUpdateScore(row.key, 'class_rank', event.target.value)}
                          placeholder="如：8"
                          aria-invalid={Boolean(rowErr.class_rank)}
                          aria-describedby={rowErr.class_rank ? `${scoreFieldId(row.key, 'class_rank')}-err` : undefined}
                          className={`${styles.input} ${styles.inputNumeric} ${rowErr.class_rank ? styles.inputError : ''}`}
                        />
                        {rowErr.class_rank ? (
                          <p id={`${scoreFieldId(row.key, 'class_rank')}-err`} className={styles.fieldError}>
                            {rowErr.class_rank}
                          </p>
                        ) : null}
                      </div>

                      <div className={styles.field}>
                        <label className={styles.label} htmlFor={scoreFieldId(row.key, 'grade_rank')}>
                          单科年排
                        </label>
                        <input
                          id={scoreFieldId(row.key, 'grade_rank')}
                          type="text"
                          inputMode="numeric"
                          disabled={disabled}
                          value={row.grade_rank}
                          onChange={(event) => onUpdateScore(row.key, 'grade_rank', event.target.value)}
                          placeholder="如：72"
                          aria-invalid={Boolean(rowErr.grade_rank)}
                          aria-describedby={rowErr.grade_rank ? `${scoreFieldId(row.key, 'grade_rank')}-err` : undefined}
                          className={`${styles.input} ${styles.inputNumeric} ${rowErr.grade_rank ? styles.inputError : ''}`}
                        />
                        {rowErr.grade_rank ? (
                          <p id={`${scoreFieldId(row.key, 'grade_rank')}-err`} className={styles.fieldError}>
                            {rowErr.grade_rank}
                          </p>
                        ) : null}
                      </div>

                      <div className={styles.field}>
                        <label className={styles.label} htmlFor={scoreFieldId(row.key, 'class_average')}>
                          班级均分
                        </label>
                        <input
                          id={scoreFieldId(row.key, 'class_average')}
                          type="text"
                          inputMode="decimal"
                          disabled={disabled}
                          value={row.class_average}
                          onChange={(event) => onUpdateScore(row.key, 'class_average', event.target.value)}
                          placeholder="如：96.5"
                          aria-invalid={Boolean(rowErr.class_average)}
                          aria-describedby={rowErr.class_average ? `${scoreFieldId(row.key, 'class_average')}-err` : undefined}
                          className={`${styles.input} ${styles.inputNumeric} ${rowErr.class_average ? styles.inputError : ''}`}
                        />
                        {rowErr.class_average ? (
                          <p id={`${scoreFieldId(row.key, 'class_average')}-err`} className={styles.fieldError}>
                            {rowErr.class_average}
                          </p>
                        ) : null}
                      </div>
                    </div>
                  </div>
                ) : null}
              </div>
            )
          })}
        </div>

        <div className={styles.field}>
          <span className={styles.helperText}>快捷添加常用科目：</span>
          <div className={styles.chipRow} role="group" aria-label="快捷添加常用科目">
            {COMMON_SUBJECTS.map((preset) => {
              const added = existingSubjects.has(preset.name)
              return (
                <button
                  key={preset.name}
                  type="button"
                  disabled={disabled || added || !canAddMore}
                  className={`${styles.chip} ${added ? styles.chipAdded : ''}`}
                  onClick={() => onQuickAddSubject(preset)}
                >
                  {added ? <Check size={12} aria-hidden="true" /> : <Plus size={12} aria-hidden="true" />}
                  {preset.name}
                </button>
              )
            })}
          </div>
        </div>

        <div className={styles.scoreToolbar}>
          <button
            type="button"
            disabled={disabled || !canAddMore}
            className={styles.addSubjectButton}
            onClick={onAddScore}
          >
            <Plus size={15} aria-hidden="true" />
            添加自定义科目
          </button>
          <span className={styles.labelHint}>
            已添加 {draft.scores.length} / {LIMITS.maxSubjects} 科
          </span>
        </div>
      </section>

      <section className={styles.card} aria-label="考试总排名">
        <div className={styles.cardHeader}>
          <div className={styles.cardHeadingWrap}>
            <h3 className={styles.cardTitle}>
              <span className={styles.cardTitleDot} aria-hidden="true" />
              考试总排名（选填）
            </h3>
            <p className={styles.cardDescription}>
              记录本次考试的综合总排名与参考人数，区别于上方单科排名；可只填名次，若填写人数则名次不能超过人数。
            </p>
          </div>
        </div>

        <div className={styles.rankPairGroup}>
          <div className={styles.rankBox}>
            <p className={styles.rankBoxTitle}>班级总排名</p>
            <div className={styles.rankInputsRow}>
              <div className={styles.field}>
                <label className={styles.label} htmlFor={examFieldId('class_rank')}>
                  班级名次
                </label>
                <input
                  id={examFieldId('class_rank')}
                  type="text"
                  inputMode="numeric"
                  disabled={disabled}
                  value={draft.class_rank}
                  onChange={(event) => onPatchTop('class_rank', event.target.value)}
                  placeholder="如：9"
                  aria-invalid={Boolean(errors.top.class_rank)}
                  aria-describedby={errors.top.class_rank ? `${examFieldId('class_rank')}-err` : undefined}
                  className={`${styles.input} ${styles.inputNumeric} ${errors.top.class_rank ? styles.inputError : ''}`}
                />
                {errors.top.class_rank ? (
                  <p id={`${examFieldId('class_rank')}-err`} className={styles.fieldError}>
                    {errors.top.class_rank}
                  </p>
                ) : null}
              </div>

              <div className={styles.field}>
                <label className={styles.label} htmlFor={examFieldId('class_size')}>
                  班级人数
                </label>
                <input
                  id={examFieldId('class_size')}
                  type="text"
                  inputMode="numeric"
                  disabled={disabled}
                  value={draft.class_size}
                  onChange={(event) => onPatchTop('class_size', event.target.value)}
                  placeholder="如：45"
                  aria-invalid={Boolean(errors.top.class_size)}
                  aria-describedby={errors.top.class_size ? `${examFieldId('class_size')}-err` : undefined}
                  className={`${styles.input} ${styles.inputNumeric} ${errors.top.class_size ? styles.inputError : ''}`}
                />
                {errors.top.class_size ? (
                  <p id={`${examFieldId('class_size')}-err`} className={styles.fieldError}>
                    {errors.top.class_size}
                  </p>
                ) : null}
              </div>
            </div>
          </div>

          <div className={styles.rankBox}>
            <p className={styles.rankBoxTitle}>年级总排名</p>
            <div className={styles.rankInputsRow}>
              <div className={styles.field}>
                <label className={styles.label} htmlFor={examFieldId('grade_rank')}>
                  年级名次
                </label>
                <input
                  id={examFieldId('grade_rank')}
                  type="text"
                  inputMode="numeric"
                  disabled={disabled}
                  value={draft.grade_rank}
                  onChange={(event) => onPatchTop('grade_rank', event.target.value)}
                  placeholder="如：78"
                  aria-invalid={Boolean(errors.top.grade_rank)}
                  aria-describedby={errors.top.grade_rank ? `${examFieldId('grade_rank')}-err` : undefined}
                  className={`${styles.input} ${styles.inputNumeric} ${errors.top.grade_rank ? styles.inputError : ''}`}
                />
                {errors.top.grade_rank ? (
                  <p id={`${examFieldId('grade_rank')}-err`} className={styles.fieldError}>
                    {errors.top.grade_rank}
                  </p>
                ) : null}
              </div>

              <div className={styles.field}>
                <label className={styles.label} htmlFor={examFieldId('grade_size')}>
                  年级人数
                </label>
                <input
                  id={examFieldId('grade_size')}
                  type="text"
                  inputMode="numeric"
                  disabled={disabled}
                  value={draft.grade_size}
                  onChange={(event) => onPatchTop('grade_size', event.target.value)}
                  placeholder="如：450"
                  aria-invalid={Boolean(errors.top.grade_size)}
                  aria-describedby={errors.top.grade_size ? `${examFieldId('grade_size')}-err` : undefined}
                  className={`${styles.input} ${styles.inputNumeric} ${errors.top.grade_size ? styles.inputError : ''}`}
                />
                {errors.top.grade_size ? (
                  <p id={`${examFieldId('grade_size')}-err`} className={styles.fieldError}>
                    {errors.top.grade_size}
                  </p>
                ) : null}
              </div>
            </div>
          </div>
        </div>
      </section>

      <section className={styles.card} aria-label="关联共享试卷">
        <div className={styles.cardHeader}>
          <div className={styles.cardHeadingWrap}>
            <h3 className={styles.cardTitle}>
              <span className={styles.cardTitleDot} aria-hidden="true" />
              关联共享试卷（选填）
            </h3>
            <p className={styles.cardDescription}>
              可从试卷库中搜索并关联本次考试对应的共享试卷，便于复盘原题。
            </p>
          </div>
        </div>

        <EditorPaperPicker
          paperId={draft.paper_id}
          paperTitle={draft.paper_title}
          disabled={disabled}
          onChange={onChangePaper}
        />
      </section>
    </>
  )
}
