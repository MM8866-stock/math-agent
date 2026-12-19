// 模块职责：考试报告中按 grading_id 附带的可打印逐题批改与诊断明细区块。

'use client'

import { AlertCircle, Loader2, RefreshCw } from 'lucide-react'
import { useCallback, useEffect, useId, useMemo, useRef, useState } from 'react'

import { getGrading, type GradingRun } from '@/lib/api/learningGrading'

import { formatRate, formatScore } from './formatters'
import styles from './Grading.module.css'
import { gradingInsights } from './gradeBreakdown'
import { GradingInsights } from './GradingInsights'
import insightStyles from './GradingInsights.module.css'
import {
  GradingMathText,
  ITEM_KIND_LABEL,
  ITEM_SOURCE_LABEL,
  ITEM_STATUS_META,
  emptyAnswerText,
  getKnowledgeSourceMeta,
  getReferenceSourceMeta,
  gradingErrorMessage,
  summarizeGradingItems,
} from './GradingTypes'

export interface GradingReportSectionProps {
  studentId: string
  gradingId: string
  onLoaded: (id: string) => void
}

export function GradingReportSection({ studentId, gradingId, onLoaded }: GradingReportSectionProps) {
  const sectionId = useId()
  const [run, setRun] = useState<GradingRun | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [reloadNonce, setReloadNonce] = useState(0)
  const [onlyLost, setOnlyLost] = useState(false)
  const [highlightedIndex, setHighlightedIndex] = useState<number | null>(null)
  const itemRefs = useRef<Array<HTMLElement | null>>([])
  const highlightTimerRef = useRef<number | null>(null)

  useEffect(() => {
    const controller = new AbortController()
    async function fetchDetail() {
      try {
        const data = await getGrading(studentId, gradingId, controller.signal)
        if (!controller.signal.aborted && data.id === gradingId) {
          setRun(data)
          setOnlyLost(false)
          setHighlightedIndex(null)
          if (data.status === 'confirmed' && data.items.length) onLoaded(data.id)
          setError(null)
        }
      } catch (cause) {
        if (!controller.signal.aborted) {
          setError(gradingErrorMessage(cause, '加载本次考试的逐题诊断明细失败，请稍后重试。'))
        }
      } finally {
        if (!controller.signal.aborted) {
          setLoading(false)
        }
      }
    }
    void fetchDetail()
    return () => controller.abort()
  }, [gradingId, onLoaded, reloadNonce, studentId])

  useEffect(() => {
    return () => {
      if (highlightTimerRef.current !== null) {
        window.clearTimeout(highlightTimerRef.current)
      }
    }
  }, [])

  const handleRetry = () => {
    setLoading(true)
    setError(null)
    setReloadNonce((prev) => prev + 1)
  }

  const summary = useMemo(
    () => (run ? summarizeGradingItems(run.items) : null),
    [run],
  )

  const insights = useMemo(
    () =>
      run && run.status === 'confirmed' && run.items.length > 0
        ? gradingInsights(run.items)
        : null,
    [run],
  )

  const effectiveOnlyLost = onlyLost && Boolean(insights?.missed)

  const handleSelectItem = useCallback(
    (index: number) => {
      setHighlightedIndex(index)
      if (highlightTimerRef.current !== null) {
        window.clearTimeout(highlightTimerRef.current)
      }
      highlightTimerRef.current = window.setTimeout(() => {
        setHighlightedIndex((prev) => (prev === index ? null : prev))
        highlightTimerRef.current = null
      }, 2400)

      const target = itemRefs.current[index]
      if (!target) return
      const reduced = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches
      target.scrollIntoView?.({ behavior: reduced ? 'auto' : 'smooth', block: 'center' })
      target.focus({ preventScroll: true })
    },
    [],
  )

  return (
    <section className={styles.reportDiagnosisSection} aria-label="答卷逐题批改与诊断">
      <div className={styles.reportDiagnosisHeadingRow}>
        <h3 className={styles.reportDiagnosisTitle}>四、答卷逐题批改与诊断</h3>
        {summary && summary.count > 0 && (
          <p className={styles.reportDiagnosisSummary}>
            共 {summary.count} 题 · 正确 {summary.correct} · 部分 {summary.partial} · 错{' '}
            {summary.incorrect} · 未答 {summary.blank}
            {summary.uncertain > 0 ? ` · 待核 ${summary.uncertain}` : ''} · 总计{' '}
            {formatScore(summary.totalScore)} / {formatScore(summary.totalFull)} 分
            {summary.rate !== null ? `（${formatRate(summary.rate)}）` : ''}
          </p>
        )}
      </div>

      {loading ? (
        <div className={`${styles.callout} ${styles.noPrint}`} role="status">
          <Loader2 size={16} className={`${styles.calloutIcon} ${styles.spin}`} aria-hidden="true" />
          <span>正在加载本次考试的逐题批改与诊断明细…</span>
        </div>
      ) : error ? (
        <div className={`${styles.callout} ${styles.calloutRed} ${styles.noPrint}`} role="alert">
          <AlertCircle size={16} className={styles.calloutIcon} aria-hidden="true" />
          <div className={styles.calloutBody}>
            <span>{error}</span>
          </div>
          <button type="button" className={styles.secondaryBtn} onClick={handleRetry}>
            <RefreshCw size={13} aria-hidden="true" />
            重试加载
          </button>
        </div>
      ) : !run || run.items.length === 0 ? (
        <p className={styles.mutedText}>本场考试关联的批改记录暂无逐题明细。</p>
      ) : (
        <>
          {insights && (
            <>
              <GradingInsights
                key={run.id}
                items={run.items}
                insights={insights}
                onSelectItem={handleSelectItem}
              />

              <div className={`${insightStyles.filterBar} ${insightStyles.noPrint}`}>
                <p className={insightStyles.filterHint}>
                  {effectiveOnlyLost
                    ? `当前仅看 ${insights.missed} 道失分题（打印时将包含全部 ${run.items.length} 题）`
                    : `逐题明细 · 共 ${run.items.length} 题`}
                </p>
                <div className={insightStyles.filterGroup} role="group" aria-label="逐题筛选">
                  <button
                    type="button"
                    aria-pressed={!effectiveOnlyLost}
                    className={`${insightStyles.filterBtn} ${
                      !effectiveOnlyLost ? insightStyles.filterBtnActive : ''
                    }`}
                    onClick={() => setOnlyLost(false)}
                  >
                    显示全部（{run.items.length}）
                  </button>
                  <button
                    type="button"
                    aria-pressed={effectiveOnlyLost}
                    disabled={insights.missed === 0}
                    className={`${insightStyles.filterBtn} ${
                      effectiveOnlyLost ? insightStyles.filterBtnActive : ''
                    }`}
                    onClick={() => setOnlyLost(true)}
                  >
                    只看失分题（{insights.missed}）
                  </button>
                </div>
              </div>
            </>
          )}

          <div className={styles.reportItemList}>
            {run.items.map((item, index) => {
              const statusMeta = ITEM_STATUS_META[item.status]
              const referenceSourceMeta = getReferenceSourceMeta(item)
              const knowledgeSourceMeta = getKnowledgeSourceMeta(item)
              const showSourceBadge = !(item.status === 'uncertain' && item.source === 'review')
              const isFilteredOut = effectiveOnlyLost && !insights?.lostIndexes.has(index)
              const isHighlighted = highlightedIndex === index
              return (
                <article
                  key={item.key || `${index}-${item.number}`}
                  id={`${sectionId}-item-${index}`}
                  ref={(el) => {
                    itemRefs.current[index] = el
                  }}
                  tabIndex={-1}
                  style={isFilteredOut ? { display: 'none' } : undefined}
                  aria-label={`第 ${item.number} 题`}
                  className={[
                    styles.reportItemCard,
                    insightStyles.reportItemCardTarget,
                    isFilteredOut ? insightStyles.screenOnlyHidden : '',
                    isHighlighted ? insightStyles.itemCardHighlighted : '',
                  ]
                    .filter(Boolean)
                    .join(' ')}
                >
                <div className={styles.reportItemHead}>
                  <div className={styles.reportItemMeta}>
                    <strong>第 {item.number} 题</strong>
                    <span className={`${styles.badge} ${statusMeta.badgeClass}`}>
                      {statusMeta.label}
                    </span>
                    <span className={`${styles.badge} ${styles.badgeNeutral}`}>
                      {ITEM_KIND_LABEL[item.kind]}
                    </span>
                    <span className={`${styles.badge} ${styles.badgeNeutral}`}>
                      {item.page !== null ? `第 ${item.page} 页` : '手填/标准卷'}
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
                  </div>
                  <strong className={styles.itemScoreDisplay}>
                    {item.score !== null ? formatScore(item.score) : '—'} /{' '}
                    {item.full_score !== null ? `${formatScore(item.full_score)} 分` : '—'}
                  </strong>
                </div>

                <div className={styles.reportItemStem}>
                  <GradingMathText text={item.stem} emptyText="（无题干文本）" />
                </div>

                {item.knowledge.length > 0 && (
                  <div className={styles.knowledgeRow}>
                    <span className={styles.reportItemFieldLabel}>知识点</span>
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

                <div className={styles.reportItemGrid}>
                  <div className={styles.reportItemField}>
                    <span className={styles.reportItemFieldLabel}>学生答案</span>
                    <GradingMathText text={item.answer} emptyText={emptyAnswerText(item)} />
                  </div>
                  <div className={styles.reportItemField}>
                    <div className={styles.reportItemFieldHeader}>
                      <span className={styles.reportItemFieldLabel}>参考答案</span>
                      {referenceSourceMeta && (
                        <span className={`${styles.badge} ${referenceSourceMeta.badgeClass}`}>
                          {referenceSourceMeta.label}
                        </span>
                      )}
                    </div>
                    <GradingMathText text={item.reference} emptyText="暂无参考答案" />
                  </div>
                  <div className={styles.reportItemField}>
                    <span className={styles.reportItemFieldLabel}>逐题诊断</span>
                    <GradingMathText text={item.diagnosis} emptyText="—" />
                  </div>
                  <div className={styles.reportItemField}>
                    <span className={styles.reportItemFieldLabel}>改进建议</span>
                    <GradingMathText text={item.advice} emptyText="—" />
                  </div>
                </div>
              </article>
              )
            })}
          </div>
        </>
      )}
    </section>
  )
}
