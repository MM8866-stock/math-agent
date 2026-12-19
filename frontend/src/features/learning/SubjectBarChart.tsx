// 模块职责：单场考试各科得分率柱图与分科速览，支持目标菱形、班均圆点、缺考标识与 PNG 导出。

'use client'

import { Download } from 'lucide-react'
import { useRef, useState, type KeyboardEvent, type ReactNode } from 'react'

import type { Exam, Score } from '@/lib/api/learning'

import { scoreRate } from './analysis'
import { exportSvgToPng } from './chartExport'
import styles from './Dashboard.module.css'
import {
  clampPercent,
  formatDateCN,
  formatRate,
  formatScore,
  truncateLabel,
} from './formatters'
import { useChartWidth } from './useChartWidth'

export interface SubjectBarChartProps {
  exam: Exam | null
  targetRate: number
  studentName: string
  headerAction?: ReactNode
  onSelectSubject?: (subject: string) => void
  showList?: boolean
  showExport?: boolean
  compact?: boolean
}

const CHART_FONT =
  '"PingFang SC", -apple-system, BlinkMacSystemFont, "Segoe UI", "Microsoft YaHei", "Noto Sans CJK SC", sans-serif'

const Y_TICKS = [0, 25, 50, 75, 100]

export function SubjectBarChart({
  exam,
  targetRate,
  studentName,
  headerAction,
  onSelectSubject,
  showList = true,
  showExport = true,
  compact = false,
}: SubjectBarChartProps) {
  const svgRef = useRef<SVGSVGElement | null>(null)
  const barRefs = useRef<Array<SVGGElement | null>>([])
  const { containerRef, containerWidth } = useChartWidth()
  const [activeSubject, setActiveSubject] = useState<string | null>(null)
  const [exportStatus, setExportStatus] = useState<{ kind: 'idle' | 'ok' | 'err'; text: string }>({
    kind: 'idle',
    text: '',
  })

  const scores: Score[] = exam?.scores ?? []
  const hasScores = scores.length > 0

  const desktopBaseWidth = compact ? 380 : 420
  const isNarrow = containerWidth !== null && containerWidth < desktopBaseWidth
  const padTop = 38
  const padRight = isNarrow ? 10 : 18
  const padBottom = 38
  const padLeft = isNarrow ? 36 : 42
  const yTickOffset = isNarrow ? 6 : 8
  const yFontSize = isNarrow ? 10 : 10.5
  const scoreFontSize = isNarrow ? 10 : 10.5
  const rateFontSize = isNarrow ? 9.5 : 10
  const subjectFontSize = isNarrow ? 11 : 11.5
  const plotHeight = isNarrow ? (compact ? 156 : 178) : compact ? 156 : 186
  const slotWidth = isNarrow
    ? compact
      ? 50
      : 54
    : Math.max(66, Math.min(92, scores.length > 0 ? 440 / scores.length : 80))
  const baseWidth = isNarrow ? containerWidth : desktopBaseWidth
  const requiredWidth = padLeft + padRight + Math.max(scores.length, 1) * slotWidth
  const svgWidth = Math.max(baseWidth, requiredWidth)
  const svgMinWidth = isNarrow
    ? svgWidth > containerWidth
      ? svgWidth
      : undefined
    : svgWidth > 740
      ? svgWidth * 0.8
      : undefined
  const svgHeight = padTop + plotHeight + padBottom
  const plotWidth = svgWidth - padLeft - padRight

  const getY = (rateValue: number): number => {
    const clamped = clampPercent(rateValue)
    return padTop + plotHeight * (1 - clamped / 100)
  }

  const targetY = getY(targetRate)

  const handleBarKeyDown = (index: number, subject: string, event: KeyboardEvent<SVGGElement>) => {
    if (scores.length === 0) return
    if (event.key === 'ArrowRight') {
      event.preventDefault()
      const next = Math.min(scores.length - 1, index + 1)
      const nextScore = scores[next]
      if (nextScore) {
        setActiveSubject(nextScore.subject)
        barRefs.current[next]?.focus()
      }
    } else if (event.key === 'ArrowLeft') {
      event.preventDefault()
      const prev = Math.max(0, index - 1)
      const prevScore = scores[prev]
      if (prevScore) {
        setActiveSubject(prevScore.subject)
        barRefs.current[prev]?.focus()
      }
    } else if (event.key === 'Enter' || event.key === ' ') {
      event.preventDefault()
      if (onSelectSubject) {
        onSelectSubject(subject)
      } else {
        setActiveSubject((curr) => (curr === subject ? null : subject))
      }
    } else if (event.key === 'Escape') {
      setActiveSubject(null)
    }
  }

  const handleExport = async () => {
    if (!exam) return
    setExportStatus({ kind: 'idle', text: '' })
    const result = await exportSvgToPng(svgRef.current, {
      filename: `${studentName}-各科概览-${exam.name}`,
      title: `${studentName} · 各科得分率概览`,
      subtitle: `${exam.name}（${formatDateCN(exam.exam_date)} · ${exam.category}）· 目标 ${formatRate(targetRate)}`,
      footer: '条形为得分率，橙色菱形为目标线，深蓝圆点为班级均分得分率。',
    })
    if (result.ok) {
      setExportStatus({ kind: 'ok', text: '已导出 PNG' })
    } else {
      setExportStatus({ kind: 'err', text: result.message })
    }
  }

  const inspectedScore = activeSubject
    ? scores.find((item) => item.subject === activeSubject) ?? null
    : null

  return (
    <section className={styles.card} aria-label="各科得分率概览">
      <div className={styles.cardHeader}>
        <div className={styles.cardTitleGroup}>
          <div className={styles.cardTitleRow}>
            <span className={styles.accentDot} aria-hidden="true" />
            <h2 className={styles.cardTitle}>各科概览</h2>
            {exam && <span className={styles.cardTitleSub}>{exam.name}</span>}
          </div>
          <p className={styles.cardSubtitle}>
            {exam
              ? `${formatDateCN(exam.exam_date)} · ${exam.category} · 条形为得分率，菱形为目标，圆点为班级均分得分率`
              : '录入包含各科成绩的考试后，此处展示分科得分率、目标对比与班级均分。'}
          </p>
        </div>

        <div className={`${styles.cardActions} ${styles.noPrint}`}>
          {showExport && exam && hasScores && (
            <button
              type="button"
              className={styles.ghostButton}
              onClick={() => void handleExport()}
            >
              <Download size={14} aria-hidden="true" />
              导出 PNG
            </button>
          )}
          {headerAction}
        </div>
      </div>

      {exportStatus.kind !== 'idle' && (
        <p
          role={exportStatus.kind === 'err' ? 'alert' : 'status'}
          className={exportStatus.kind === 'err' ? styles.inlineAlert : styles.inlineStatus}
        >
          {exportStatus.text}
        </p>
      )}

      {!exam || !hasScores ? (
        <div className={styles.emptyChart}>
          <p className={styles.emptyChartTitle}>暂无可展示的学科成绩</p>
          <p className={styles.emptyChartDesc}>
            录入考试各科分数与满分后，系统将自动对比目标得分率与班级均分。
          </p>
        </div>
      ) : (
        <>
          {inspectedScore && (
            <div className={styles.metricPillRow} aria-live="polite">
              <span className={`${styles.metricPill} ${styles.metricPillOrange}`}>
                {inspectedScore.subject}{' '}
                {inspectedScore.score !== null
                  ? `${formatScore(inspectedScore.score)}/${formatScore(inspectedScore.full_score)}`
                  : '缺考或未出分'}
              </span>
              <span className={`${styles.metricPill} ${styles.metricPillGreen}`}>
                得分率 {formatRate(scoreRate(inspectedScore.score, inspectedScore.full_score))}
              </span>
              {inspectedScore.class_average !== null && (
                <span className={`${styles.metricPill} ${styles.metricPillBlue}`}>
                  班均 {formatScore(inspectedScore.class_average)}（
                  {formatRate(scoreRate(inspectedScore.class_average, inspectedScore.full_score))}）
                </span>
              )}
              {inspectedScore.class_rank !== null && (
                <span className={`${styles.metricPill} ${styles.metricPillNeutral}`}>
                  班排 {inspectedScore.class_rank}
                  {exam.class_size ? `/${exam.class_size}` : ''}
                </span>
              )}
              {inspectedScore.grade_rank !== null && (
                <span className={`${styles.metricPill} ${styles.metricPillNeutral}`}>
                  年排 {inspectedScore.grade_rank}
                  {exam.grade_size ? `/${exam.grade_size}` : ''}
                </span>
              )}
            </div>
          )}

          <div className={showList ? styles.subjectOverviewSplit : undefined}>
            <div ref={containerRef} className={styles.chartScroll}>
              <svg
                ref={svgRef}
                viewBox={`0 0 ${svgWidth} ${svgHeight}`}
                className={styles.chartSvg}
                style={svgMinWidth !== undefined ? { minWidth: svgMinWidth } : undefined}
                role="group"
                aria-label={`${exam.name}各科得分率柱状图`}
                onMouseLeave={() => setActiveSubject(null)}
              >
                {/* Y 轴网格线 */}
                {Y_TICKS.map((tick) => {
                  const y = getY(tick)
                  return (
                    <g key={tick}>
                      <line
                        x1={padLeft}
                        y1={y}
                        x2={svgWidth - padRight}
                        y2={y}
                        stroke={tick === 0 ? '#DFD8CC' : '#F1ECE4'}
                        strokeWidth={1}
                      />
                      <text
                        x={padLeft - yTickOffset}
                        y={y + 4}
                        textAnchor="end"
                        fill="#8A96A8"
                        fontSize={yFontSize}
                        fontFamily={CHART_FONT}
                      >
                        {tick}%
                      </text>
                    </g>
                  )
                })}

                {/* 目标得分率虚线 */}
                <line
                  x1={padLeft}
                  y1={targetY}
                  x2={svgWidth - padRight}
                  y2={targetY}
                  stroke="#94A3B8"
                  strokeWidth={1.2}
                  strokeDasharray="4 4"
                />

                {/* 每科柱子 */}
                {scores.map((item, index) => {
                  const cellWidth = plotWidth / scores.length
                  const centerX = padLeft + cellWidth * (index + 0.5)
                  const barWidth = Math.min(34, Math.max(isNarrow ? 18 : 20, cellWidth * (isNarrow ? 0.44 : 0.48)))
                  const barX = centerX - barWidth / 2
                  const rate = scoreRate(item.score, item.full_score)
                  const classAvgRate = scoreRate(item.class_average, item.full_score)
                  const isActive = activeSubject === item.subject
                  const reachedTarget = rate !== null && rate >= targetRate
                  const baselineY = getY(0)
                  const barTopY = rate !== null ? getY(rate) : baselineY - 26
                  const barHeight = Math.max(4, baselineY - barTopY)

                  const ariaLabel =
                    rate !== null
                      ? `${item.subject}：${formatScore(item.score)}/${formatScore(item.full_score)}分，得分率${formatRate(rate)}${item.class_average !== null ? `，班均${formatScore(item.class_average)}` : ''}`
                      : `${item.subject}：缺考或未出分`

                  return (
                    <g
                      key={item.subject}
                      ref={(node) => {
                        barRefs.current[index] = node
                      }}
                      role="button"
                      tabIndex={0}
                      aria-label={ariaLabel}
                      className={styles.chartPoint}
                      onMouseEnter={() => setActiveSubject(item.subject)}
                      onFocus={() => setActiveSubject(item.subject)}
                      onBlur={() =>
                        setActiveSubject((curr) => (curr === item.subject ? null : curr))
                      }
                      onClick={() => {
                        if (onSelectSubject) {
                          onSelectSubject(item.subject)
                        } else {
                          setActiveSubject((curr) => (curr === item.subject ? null : item.subject))
                        }
                      }}
                      onKeyDown={(e) => handleBarKeyDown(index, item.subject, e)}
                    >
                      <rect
                        x={centerX - cellWidth / 2}
                        y={padTop - 20}
                        width={cellWidth}
                        height={plotHeight + 48}
                        fill="transparent"
                      />

                      {rate !== null ? (
                        <>
                          <rect
                            x={barX}
                            y={barTopY}
                            width={barWidth}
                            height={barHeight}
                            rx={6}
                            fill={reachedTarget ? '#1E8E63' : '#E46B3C'}
                            fillOpacity={isActive ? 1 : 0.86}
                            stroke={isActive ? '#17253B' : 'none'}
                            strokeWidth={isActive ? 1.5 : 0}
                          />
                          <text
                            x={centerX}
                            y={Math.max(12, barTopY - 17)}
                            textAnchor="middle"
                            fill="#17253B"
                            fontSize={scoreFontSize}
                            fontWeight={600}
                            fontFamily={CHART_FONT}
                          >
                            {formatScore(item.score)}/{formatScore(item.full_score)}
                          </text>
                          <text
                            x={centerX}
                            y={Math.max(24, barTopY - 5)}
                            textAnchor="middle"
                            fill={reachedTarget ? '#1E8E63' : '#C95428'}
                            fontSize={rateFontSize}
                            fontWeight={600}
                            fontFamily={CHART_FONT}
                          >
                            {formatRate(rate)}
                          </text>
                        </>
                      ) : (
                        <>
                          <rect
                            x={barX}
                            y={barTopY}
                            width={barWidth}
                            height={barHeight}
                            rx={6}
                            fill="#F6F3EE"
                            stroke="#CBD5E1"
                            strokeWidth={1.2}
                            strokeDasharray="3 3"
                          />
                          <text
                            x={centerX}
                            y={barTopY - 6}
                            textAnchor="middle"
                            fill="#94A3B8"
                            fontSize={10}
                            fontFamily={CHART_FONT}
                          >
                            无成绩
                          </text>
                        </>
                      )}

                      {/* 目标得分率菱形标记 */}
                      <polygon
                        points={`${centerX},${targetY - 4.5} ${centerX + 4.5},${targetY} ${centerX},${targetY + 4.5} ${centerX - 4.5},${targetY}`}
                        fill="#FFFFFF"
                        stroke="#E46B3C"
                        strokeWidth={1.6}
                      />

                      {/* 班级均分得分率圆点标记 */}
                      {classAvgRate !== null && (
                        <circle
                          cx={centerX}
                          cy={getY(classAvgRate)}
                          r={3.8}
                          fill="#17253B"
                          stroke="#FFFFFF"
                          strokeWidth={1.4}
                        />
                      )}

                      {/* 学科名 */}
                      <text
                        x={centerX}
                        y={baselineY + 18}
                        textAnchor="middle"
                        fill={isActive ? '#E46B3C' : '#334155'}
                        fontSize={subjectFontSize}
                        fontWeight={isActive ? 600 : 500}
                        fontFamily={CHART_FONT}
                      >
                        {truncateLabel(item.subject, 4)}
                      </text>
                    </g>
                  )
                })}
              </svg>
            </div>

            {showList && (
              <div className={styles.subjectMiniList}>
                {scores.map((item) => {
                  const rate = scoreRate(item.score, item.full_score)
                  const classAvgRate = scoreRate(item.class_average, item.full_score)
                  const reachedTarget = rate !== null && rate >= targetRate
                  const isActive = activeSubject === item.subject
                  const rankText =
                    item.grade_rank !== null
                      ? `年级 ${item.grade_rank}${exam.grade_size ? `/${exam.grade_size}` : ''}`
                      : item.class_rank !== null
                        ? `班级 ${item.class_rank}${exam.class_size ? `/${exam.class_size}` : ''}`
                        : '排名未录'

                  const content = (
                    <>
                      <div className={styles.subjectMiniLeft}>
                        <span className={styles.subjectMiniName}>{item.subject}</span>
                        <span className={styles.subjectMiniScore}>
                          {item.score !== null
                            ? `${formatScore(item.score)}/${formatScore(item.full_score)}`
                            : '缺考或未出分'}
                        </span>
                      </div>

                      <div className={styles.subjectMiniTrackCol}>
                        <div className={styles.subjectMiniMeta}>
                          <span>得分率 {formatRate(rate)}</span>
                          {item.class_average !== null && (
                            <span>班均 {formatScore(item.class_average)}</span>
                          )}
                        </div>
                        <div className={styles.progressTrack}>
                          {rate !== null && (
                            <div
                              className={
                                reachedTarget ? styles.progressFillGreen : styles.progressFillOrange
                              }
                              style={{ width: `${clampPercent(rate)}%` }}
                            />
                          )}
                          <span
                            className={styles.progressTargetTick}
                            style={{ left: `${clampPercent(targetRate)}%` }}
                            aria-hidden="true"
                          />
                          {classAvgRate !== null && (
                            <span
                              className={styles.progressAvgDot}
                              style={{ left: `${clampPercent(classAvgRate)}%` }}
                              aria-hidden="true"
                            />
                          )}
                        </div>
                      </div>

                      <div className={styles.subjectMiniRight}>
                        <span
                          className={
                            reachedTarget
                              ? styles.subjectMiniRateGreen
                              : styles.subjectMiniRate
                          }
                        >
                          {rate !== null ? `${Math.round(rate)}%` : '—'}
                        </span>
                        <span className={styles.subjectMiniRank}>{rankText}</span>
                      </div>
                    </>
                  )

                  if (onSelectSubject) {
                    return (
                      <button
                        key={item.subject}
                        type="button"
                        className={`${styles.subjectMiniRow} ${styles.subjectMiniRowButton} ${
                          isActive ? styles.subjectMiniRowActive : ''
                        }`}
                        onMouseEnter={() => setActiveSubject(item.subject)}
                        onMouseLeave={() => setActiveSubject(null)}
                        onClick={() => onSelectSubject(item.subject)}
                        title={`查看${item.subject}详细趋势`}
                      >
                        {content}
                      </button>
                    )
                  }

                  return (
                    <div
                      key={item.subject}
                      className={`${styles.subjectMiniRow} ${
                        isActive ? styles.subjectMiniRowActive : ''
                      }`}
                      onMouseEnter={() => setActiveSubject(item.subject)}
                      onMouseLeave={() => setActiveSubject(null)}
                    >
                      {content}
                    </div>
                  )
                })}
              </div>
            )}
          </div>

          <div className={styles.chartFooter}>
            <span className={styles.legendItem}>
              <span className={styles.legendDotOrange} aria-hidden="true" />
              未达目标
            </span>
            <span className={styles.legendItem}>
              <span className={styles.legendDotGreen} aria-hidden="true" />
              达到目标（≥ {formatRate(targetRate)}）
            </span>
            <span className={styles.legendItem}>
              <span className={styles.legendDiamond} aria-hidden="true" />
              目标线
            </span>
            <span className={styles.legendItem}>
              <span className={styles.legendDotNavy} aria-hidden="true" />
              班级均分
            </span>
          </div>
        </>
      )}
    </section>
  )
}
