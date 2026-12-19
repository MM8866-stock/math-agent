// 模块职责：可访问成绩趋势折线面积图，支持缺考断线、目标虚线、悬停/键盘查看与 PNG 导出。

'use client'

import { Download } from 'lucide-react'
import { useId, useRef, useState, type KeyboardEvent, type ReactNode } from 'react'

import type { Exam } from '@/lib/api/learning'

import { exportSvgToPng } from './chartExport'
import styles from './Dashboard.module.css'
import {
  clampPercent,
  formatDateCN,
  formatRankPercentile,
  formatRate,
  formatScore,
  formatShortDate,
  truncateLabel,
} from './formatters'
import { useChartWidth } from './useChartWidth'

export interface TrendPoint {
  exam: Exam
  score: number | null
  full: number
  rate: number | null
  classRank: number | null
  gradeRank: number | null
}

export interface TrendChartProps {
  points: TrendPoint[]
  subjectLabel: string
  category: string
  targetRate: number
  studentName: string
  subtitle?: string
  filters?: ReactNode
  headerAction?: ReactNode
  compact?: boolean
  showExport?: boolean
}

const CHART_FONT =
  '"PingFang SC", -apple-system, BlinkMacSystemFont, "Segoe UI", "Microsoft YaHei", "Noto Sans CJK SC", sans-serif'

const Y_TICKS = [0, 20, 40, 60, 80, 100]
const NARROW_CONTAINER_BREAKPOINT = 460

export function TrendChart({
  points,
  subjectLabel,
  category,
  targetRate,
  studentName,
  subtitle,
  filters,
  headerAction,
  compact = false,
  showExport = true,
}: TrendChartProps) {
  const gradientId = useId()
  const svgRef = useRef<SVGSVGElement | null>(null)
  const pointRefs = useRef<Array<SVGGElement | null>>([])
  const { containerRef, containerWidth } = useChartWidth()
  const [hoveredExamId, setHoveredExamId] = useState<string | null>(null)
  const [focusedExamId, setFocusedExamId] = useState<string | null>(null)
  const [exportStatus, setExportStatus] = useState<{ kind: 'idle' | 'ok' | 'err'; text: string }>({
    kind: 'idle',
    text: '',
  })

  const activeExamId = hoveredExamId ?? focusedExamId
  const activeIndex = activeExamId ? points.findIndex((p) => p.exam.id === activeExamId) : -1
  const activePoint = activeIndex >= 0 ? points[activeIndex] : null

  // 找最新一个有有效得分率的点，用于顶部速览胶囊
  let latestValidPoint: TrendPoint | null = null
  for (let i = points.length - 1; i >= 0; i -= 1) {
    const candidate = points[i]
    if (candidate && candidate.rate !== null) {
      latestValidPoint = candidate
      break
    }
  }

  const summaryPoint = activePoint ?? latestValidPoint
  const hasAnyValidPoint = latestValidPoint !== null

  // SVG 坐标系计算：窄屏按容器可用宽度建模保证字号 1:1 可读，桌面沿用原有比例
  const isNarrow = containerWidth !== null && containerWidth < NARROW_CONTAINER_BREAKPOINT
  const plotHeight = isNarrow ? (compact ? 175 : 195) : compact ? 185 : 225
  const padTop = 26
  const padRight = isNarrow ? 34 : 50
  const padBottom = isNarrow ? 54 : 56
  // 给首个数据点的百分比预留半个标签宽度，避免与纵轴刻度重叠。
  const padLeft = isNarrow ? 60 : 65
  const yTickOffset = isNarrow ? 25 : 28
  const targetBadgeOffset = 25
  const targetBadgeWidth = isNarrow ? 82 : 84
  const axisFontSize = isNarrow ? 10.5 : 11
  const valueFontSize = isNarrow ? 11 : 11.5
  const examNameMaxChars = isNarrow
    ? points.length <= 3
      ? 6
      : 5
    : points.length > 6
      ? 5
      : 8
  const minStep = isNarrow ? (compact ? 72 : 78) : compact ? 74 : 92
  const baseWidth = isNarrow ? containerWidth : compact ? 640 : 700
  const requiredWidth = padLeft + padRight + Math.max(points.length - 1, 1) * minStep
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

  const getX = (index: number): number => {
    if (points.length <= 1) return padLeft + plotWidth / 2
    return padLeft + (plotWidth * index) / (points.length - 1)
  }

  const getY = (rateValue: number): number => {
    const clamped = clampPercent(rateValue)
    return padTop + plotHeight * (1 - clamped / 100)
  }

  const targetY = getY(targetRate)

  // 按缺考（rate === null）切分连续有效折线段，确保缺考断线不以 0 代替
  const segments: Array<Array<{ x: number; y: number; index: number }>> = []
  let currentSegment: Array<{ x: number; y: number; index: number }> = []
  points.forEach((pt, index) => {
    if (pt.rate !== null && Number.isFinite(pt.rate)) {
      currentSegment.push({ x: getX(index), y: getY(pt.rate), index })
    } else if (currentSegment.length > 0) {
      segments.push(currentSegment)
      currentSegment = []
    }
  })
  if (currentSegment.length > 0) {
    segments.push(currentSegment)
  }

  const handlePointKeyDown = (index: number, event: KeyboardEvent<SVGGElement>) => {
    if (points.length === 0) return
    let nextIndex: number | null = null
    if (event.key === 'ArrowRight') {
      nextIndex = Math.min(points.length - 1, index + 1)
    } else if (event.key === 'ArrowLeft') {
      nextIndex = Math.max(0, index - 1)
    } else if (event.key === 'Home') {
      nextIndex = 0
    } else if (event.key === 'End') {
      nextIndex = points.length - 1
    } else if (event.key === 'Escape') {
      setFocusedExamId(null)
      setHoveredExamId(null)
      return
    } else if (event.key === 'Enter' || event.key === ' ') {
      event.preventDefault()
      const clicked = points[index]
      if (clicked) {
        setFocusedExamId((prev) => (prev === clicked.exam.id ? null : clicked.exam.id))
      }
      return
    }

    if (nextIndex !== null) {
      event.preventDefault()
      const target = points[nextIndex]
      if (target) {
        setFocusedExamId(target.exam.id)
        pointRefs.current[nextIndex]?.focus()
      }
    }
  }

  const handleExport = async () => {
    setExportStatus({ kind: 'idle', text: '' })
    const result = await exportSvgToPng(svgRef.current, {
      filename: `${studentName}-成绩趋势-${subjectLabel}-${category}`,
      title: `${studentName} · 成绩趋势（${subjectLabel}）`,
      subtitle: `${category} · 目标得分率 ${formatRate(targetRate)} · 得分率 0–100%`,
      footer: '缺考或未出分考试以断线表示，不以 0 分代替。',
    })
    if (result.ok) {
      setExportStatus({ kind: 'ok', text: '已导出 PNG' })
    } else {
      setExportStatus({ kind: 'err', text: result.message })
    }
  }

  // 计算浮层提示框位置（确保不溢出左右边缘）
  const tooltipWidth = isNarrow ? Math.min(228, Math.max(140, svgWidth - 16)) : 228
  const tooltipHeight = 104
  const getTooltipPosition = (index: number, point: TrendPoint) => {
    const px = getX(index)
    const py = point.rate !== null ? getY(point.rate) : padTop + plotHeight - 28
    const half = tooltipWidth / 2
    const minLeft = padLeft + tooltipWidth <= svgWidth - 8 ? padLeft : 8
    let x = px - half
    if (x < minLeft) x = minLeft
    if (x + tooltipWidth > svgWidth - 8) x = Math.max(8, svgWidth - tooltipWidth - 8)
    const showBelow = py - tooltipHeight - 14 < 6
    const y = showBelow ? Math.min(py + 16, svgHeight - tooltipHeight - 8) : py - tooltipHeight - 14
    return { x, y }
  }

  return (
    <section className={styles.card} aria-label={`成绩趋势：${subjectLabel}`}>
      <div className={styles.cardHeader}>
        <div className={styles.cardTitleGroup}>
          <div className={styles.cardTitleRow}>
            <span className={styles.accentDot} aria-hidden="true" />
            <h2 className={styles.cardTitle}>成绩趋势</h2>
            <span className={styles.cardTitleSub}>{subjectLabel}</span>
          </div>
          <p className={styles.cardSubtitle}>
            {subtitle ??
              `${category ? `${category} · ` : ''}得分率 0–100%；同组考试可比，不同类别单独分组`}
          </p>
        </div>

        <div className={`${styles.cardActions} ${styles.noPrint}`}>
          {showExport && points.length > 0 && (
            <button
              type="button"
              className={styles.ghostButton}
              onClick={() => void handleExport()}
              disabled={!hasAnyValidPoint}
              title={hasAnyValidPoint ? '将当前趋势图导出为高清 PNG' : '暂无有效得分数据可导出'}
            >
              <Download size={14} aria-hidden="true" />
              导出 PNG
            </button>
          )}
          {headerAction}
        </div>
      </div>

      {filters && <div className={`${styles.filterBar} ${styles.noPrint}`}>{filters}</div>}

      {exportStatus.kind !== 'idle' && (
        <p
          role={exportStatus.kind === 'err' ? 'alert' : 'status'}
          className={exportStatus.kind === 'err' ? styles.inlineAlert : styles.inlineStatus}
        >
          {exportStatus.text}
        </p>
      )}

      {/* 顶部速览胶囊：默认展示最新有效考试，悬停/键盘选中时同步展示当前点 */}
      {summaryPoint && (
        <div className={styles.metricPillRow} aria-live="polite">
          <span className={`${styles.metricPill} ${styles.metricPillOrange}`}>
            {activePoint ? `${summaryPoint.exam.name}` : '最新'}{' '}
            {summaryPoint.score !== null
              ? `${formatScore(summaryPoint.score)}/${formatScore(summaryPoint.full)}`
              : '缺考 / 未计分'}
          </span>
          <span className={`${styles.metricPill} ${styles.metricPillGreen}`}>
            得分率 {formatRate(summaryPoint.rate)}
          </span>
          {summaryPoint.gradeRank !== null && (
            <span className={`${styles.metricPill} ${styles.metricPillBlue}`}>
              年级 {summaryPoint.gradeRank}
              {summaryPoint.exam.grade_size ? `/${summaryPoint.exam.grade_size}` : ''}
              {formatRankPercentile(summaryPoint.gradeRank, summaryPoint.exam.grade_size)
                ? ` · ${formatRankPercentile(summaryPoint.gradeRank, summaryPoint.exam.grade_size)}`
                : ''}
            </span>
          )}
          {summaryPoint.classRank !== null && (
            <span className={`${styles.metricPill} ${styles.metricPillNeutral}`}>
              班级 {summaryPoint.classRank}
              {summaryPoint.exam.class_size ? `/${summaryPoint.exam.class_size}` : ''}
            </span>
          )}
        </div>
      )}

      {points.length === 0 ? (
        <div className={styles.emptyChart}>
          <p className={styles.emptyChartTitle}>当前分组下暂无考试数据</p>
          <p className={styles.emptyChartDesc}>
            切换其他考试类别或科目，或录入同类别考试成绩后即可生成趋势曲线。
          </p>
        </div>
      ) : !hasAnyValidPoint ? (
        <div className={styles.emptyChart}>
          <p className={styles.emptyChartTitle}>
            当前“{subjectLabel}”在“{category}”下尚无有效得分
          </p>
          <p className={styles.emptyChartDesc}>
            这 {points.length} 场考试均缺考或未出分，补录后可查看趋势。
          </p>
        </div>
      ) : (
        <div ref={containerRef} className={styles.chartScroll}>
          <svg
            ref={svgRef}
            viewBox={`0 0 ${svgWidth} ${svgHeight}`}
            className={styles.chartSvg}
            style={svgMinWidth !== undefined ? { minWidth: svgMinWidth } : undefined}
            role="group"
            aria-label={`${studentName}${subjectLabel}成绩趋势折线图，共${points.length}次考试，目标得分率${formatRate(targetRate)}`}
            onMouseLeave={() => setHoveredExamId(null)}
          >
            <defs>
              <linearGradient id={gradientId} x1="0" y1="0" x2="0" y2="1">
                <stop offset="0%" stopColor="#E46B3C" stopOpacity="0.24" />
                <stop offset="100%" stopColor="#E46B3C" stopOpacity="0.02" />
              </linearGradient>
            </defs>

            {/* 水平网格线与 Y 轴刻度 */}
            {Y_TICKS.map((tick) => {
              const y = getY(tick)
              return (
                <g key={tick}>
                  <line
                    x1={padLeft}
                    y1={y}
                    x2={svgWidth - padRight}
                    y2={y}
                    stroke={tick === 0 ? '#DFD8CC' : '#F0EBE3'}
                    strokeWidth={1}
                  />
                  <text
                    x={padLeft - yTickOffset}
                    y={y + 4}
                    textAnchor="end"
                    fill="#8A96A8"
                    fontSize={axisFontSize}
                    fontFamily={CHART_FONT}
                  >
                    {tick}%
                  </text>
                </g>
              )
            })}

            {/* 目标得分率虚线 */}
            <g>
              <line
                x1={padLeft}
                y1={targetY}
                x2={svgWidth - padRight}
                y2={targetY}
                stroke="#8592A6"
                strokeWidth={1.35}
                strokeDasharray="5 4"
              />
              <rect
                x={padLeft + targetBadgeOffset}
                y={Math.max(4, targetY - 21)}
                width={targetBadgeWidth}
                height={18}
                rx={9}
                fill="#FFFFFF"
                fillOpacity={0.92}
              />
              <text
                x={padLeft + targetBadgeOffset + 6}
                y={Math.max(16, targetY - 8)}
                fill="#64748B"
                fontSize={axisFontSize}
                fontWeight={500}
                fontFamily={CHART_FONT}
              >
                目标 {formatRate(targetRate)}
              </text>
            </g>

            {/* 连续有效分段的面积与折线 */}
            {segments.map((seg, segIdx) => {
              const first = seg[0]
              const last = seg[seg.length - 1]
              if (!first || !last) return null
              const linePath = seg
                .map((pt, i) => `${i === 0 ? 'M' : 'L'} ${pt.x.toFixed(1)} ${pt.y.toFixed(1)}`)
                .join(' ')
              const baselineY = getY(0)
              const areaPath =
                seg.length >= 2
                  ? `${linePath} L ${last.x.toFixed(1)} ${baselineY.toFixed(1)} L ${first.x.toFixed(1)} ${baselineY.toFixed(1)} Z`
                  : null

              return (
                <g key={`seg-${segIdx}`}>
                  {areaPath && <path d={areaPath} fill={`url(#${gradientId})`} />}
                  {seg.length >= 2 ? (
                    <path
                      d={linePath}
                      fill="none"
                      stroke="#E46B3C"
                      strokeWidth={2.5}
                      strokeLinecap="round"
                      strokeLinejoin="round"
                    />
                  ) : (
                    <line
                      x1={first.x}
                      y1={first.y}
                      x2={first.x}
                      y2={baselineY}
                      stroke="#FAD7C7"
                      strokeWidth={1.5}
                      strokeDasharray="3 3"
                    />
                  )}
                </g>
              )
            })}

            {/* 交互数据点与 X 轴标签 */}
            {points.map((pt, index) => {
              const x = getX(index)
              const isValid = pt.rate !== null && Number.isFinite(pt.rate)
              const y = isValid && pt.rate !== null ? getY(pt.rate) : getY(0) - 10
              const isActive = activeIndex === index
              const rankText = [
                pt.classRank !== null ? `班级第${pt.classRank}名` : null,
                pt.gradeRank !== null ? `年级第${pt.gradeRank}名` : null,
              ]
                .filter(Boolean)
                .join('，')
              const ariaLabel = isValid
                ? `${pt.exam.name}（${pt.exam.exam_date}）：${formatScore(pt.score)}/${formatScore(pt.full)}分，得分率${formatRate(pt.rate)}${rankText ? `，${rankText}` : ''}`
                : `${pt.exam.name}（${pt.exam.exam_date}）：缺考或未计分`

              // 避免点过多时标签重叠：仅在 <= 9 个点或首尾/激活点展示数值标签
              const showValueLabel =
                isValid && (points.length <= 9 || isActive || index === 0 || index === points.length - 1)

              return (
                <g
                  key={pt.exam.id}
                  ref={(node) => {
                    pointRefs.current[index] = node
                  }}
                  role="button"
                  tabIndex={0}
                  aria-label={ariaLabel}
                  className={styles.chartPoint}
                  onMouseEnter={() => setHoveredExamId(pt.exam.id)}
                  onFocus={() => setFocusedExamId(pt.exam.id)}
                  onBlur={() => setFocusedExamId((prev) => (prev === pt.exam.id ? null : prev))}
                  onClick={() =>
                    setFocusedExamId((prev) => (prev === pt.exam.id ? null : pt.exam.id))
                  }
                  onKeyDown={(e) => handlePointKeyDown(index, e)}
                >
                  {/* 扩大点击与悬停热区 */}
                  <rect
                    x={x - 22}
                    y={padTop}
                    width={44}
                    height={plotHeight + 40}
                    fill="transparent"
                  />

                  {/* 激活辅助竖线 */}
                  {isActive && (
                    <line
                      x1={x}
                      y1={padTop}
                      x2={x}
                      y2={getY(0)}
                      stroke="#E46B3C"
                      strokeOpacity={0.35}
                      strokeWidth={1.25}
                      strokeDasharray="3 3"
                    />
                  )}

                  {isValid ? (
                    <>
                      {isActive && (
                        <circle
                          cx={x}
                          cy={y}
                          r={9}
                          fill="#E46B3C"
                          fillOpacity={0.16}
                        />
                      )}
                      <circle
                        cx={x}
                        cy={y}
                        r={isActive ? 5.5 : 4.2}
                        fill="#FFFFFF"
                        stroke="#E46B3C"
                        strokeWidth={2.5}
                      />
                      {showValueLabel && (
                        <text
                          x={x}
                          y={Math.max(14, y - 10)}
                          textAnchor="middle"
                          fill="#17253B"
                          fontSize={valueFontSize}
                          fontWeight={600}
                          fontFamily={CHART_FONT}
                        >
                          {formatRate(pt.rate)}
                        </text>
                      )}
                    </>
                  ) : (
                    <>
                      <circle
                        cx={x}
                        cy={y}
                        r={4.2}
                        fill="#FFFFFF"
                        stroke="#94A3B8"
                        strokeWidth={1.6}
                        strokeDasharray="2 2"
                      />
                      <text
                        x={x}
                        y={y - 9}
                        textAnchor="middle"
                        fill="#94A3B8"
                        fontSize={10}
                        fontFamily={CHART_FONT}
                      >
                        无成绩
                      </text>
                    </>
                  )}

                  {/* X 轴日期与考试简称 */}
                  <text
                    x={x}
                    y={padTop + plotHeight + 18}
                    textAnchor="middle"
                    fill={isActive ? '#17253B' : '#64748B'}
                    fontSize={axisFontSize}
                    fontWeight={isActive ? 600 : 400}
                    fontFamily={CHART_FONT}
                  >
                    {formatShortDate(pt.exam.exam_date)}
                  </text>
                  <text
                    x={x}
                    y={padTop + plotHeight + 35}
                    textAnchor="middle"
                    fill={isActive ? '#E46B3C' : '#7B889B'}
                    fontSize={axisFontSize}
                    fontFamily={CHART_FONT}
                  >
                    {truncateLabel(pt.exam.name, examNameMaxChars)}
                  </text>
                </g>
              )
            })}

            {/* SVG 浮层提示框：悬停或键盘聚焦时展示完整分数与排名 */}
            {activePoint && activeIndex >= 0 && (() => {
              const pos = getTooltipPosition(activeIndex, activePoint)
              const deltaTarget =
                activePoint.rate !== null ? activePoint.rate - targetRate : null
              const rankSummary = [
                activePoint.classRank !== null
                  ? `班排 ${activePoint.classRank}${activePoint.exam.class_size ? `/${activePoint.exam.class_size}` : ''}`
                  : '班排 未公布',
                activePoint.gradeRank !== null
                  ? `年排 ${activePoint.gradeRank}${activePoint.exam.grade_size ? `/${activePoint.exam.grade_size}` : ''}`
                  : '年排 未公布',
              ].join(' · ')
              return (
                <g pointerEvents="none">
                  <rect
                    x={pos.x}
                    y={pos.y}
                    width={tooltipWidth}
                    height={tooltipHeight}
                    rx={12}
                    fill="#17253B"
                    fillOpacity={0.96}
                  />
                  <text
                    x={pos.x + 12}
                    y={pos.y + 21}
                    fill="#FFFFFF"
                    fontSize={12}
                    fontWeight={600}
                    fontFamily={CHART_FONT}
                  >
                    {truncateLabel(activePoint.exam.name, 14)}
                  </text>
                  <text
                    x={pos.x + tooltipWidth - 12}
                    y={pos.y + 21}
                    textAnchor="end"
                    fill="#CBD5E1"
                    fontSize={10.5}
                    fontFamily={CHART_FONT}
                  >
                    {formatDateCN(activePoint.exam.exam_date)}
                  </text>
                  <text
                    x={pos.x + 12}
                    y={pos.y + 45}
                    fill="#FDBA9B"
                    fontSize={12}
                    fontWeight={600}
                    fontFamily={CHART_FONT}
                  >
                    {activePoint.score !== null && activePoint.rate !== null
                      ? `${formatScore(activePoint.score)} / ${formatScore(activePoint.full)} 分（${formatRate(activePoint.rate)}）`
                      : '缺考、未出分或总分不完整'}
                  </text>
                  <text
                    x={pos.x + 12}
                    y={pos.y + 66}
                    fill="#E2E8F0"
                    fontSize={11}
                    fontFamily={CHART_FONT}
                  >
                    {rankSummary}
                  </text>
                  <text
                    x={pos.x + 12}
                    y={pos.y + 87}
                    fill="#94A3B8"
                    fontSize={10.5}
                    fontFamily={CHART_FONT}
                  >
                    {deltaTarget !== null
                      ? deltaTarget >= 0
                        ? `高于目标 +${deltaTarget.toFixed(1)} 个百分点`
                        : `距目标 ${deltaTarget.toFixed(1)} 个百分点`
                      : '系统不以 0 分替代缺考记录'}
                  </text>
                </g>
              )
            })()}
          </svg>
        </div>
      )}

      <div className={styles.chartFooter}>
        <span className={styles.legendItem}>
          <span className={styles.legendDotOrange} aria-hidden="true" />
          得分率
        </span>
        <span className={styles.legendItem}>
          <span className={styles.legendDash} aria-hidden="true" />
          目标得分率（虚线）
        </span>
        <span className={styles.chartHint}>
          悬停、点击或用方向键查看原始分 / 满分 / 排名；缺考、未出分断线，不以 0 代替。
        </span>
      </div>
    </section>
  )
}
