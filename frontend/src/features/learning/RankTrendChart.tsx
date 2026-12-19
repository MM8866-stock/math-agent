// 模块职责：可访问排名趋势折线图（纵轴倒置，名次越靠前越靠上），支持缺位断线与 PNG 导出。

'use client'

import { Download } from 'lucide-react'
import { useId, useRef, useState, type KeyboardEvent, type ReactNode } from 'react'

import { exportSvgToPng } from './chartExport'
import styles from './Dashboard.module.css'
import {
  formatDateCN,
  formatRankPercentile,
  formatRate,
  formatScore,
  formatShortDate,
  truncateLabel,
} from './formatters'
import type { TrendPoint } from './TrendChart'
import { useChartWidth } from './useChartWidth'

export type RankScope = 'grade' | 'class'

export interface RankTrendChartProps {
  points: TrendPoint[]
  scope: RankScope
  onScopeChange: (scope: RankScope) => void
  subjectLabel: string
  category: string
  studentName: string
  filters?: ReactNode
}

const CHART_FONT =
  '"PingFang SC", -apple-system, BlinkMacSystemFont, "Segoe UI", "Microsoft YaHei", "Noto Sans CJK SC", sans-serif'

const NARROW_CONTAINER_BREAKPOINT = 460

export function RankTrendChart({
  points,
  scope,
  onScopeChange,
  subjectLabel,
  category,
  studentName,
  filters,
}: RankTrendChartProps) {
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

  const scopeLabel = scope === 'grade' ? '年级排名' : '班级排名'

  const getRank = (pt: TrendPoint): number | null =>
    scope === 'grade' ? pt.gradeRank : pt.classRank
  const getSize = (pt: TrendPoint): number | null =>
    scope === 'grade' ? pt.exam.grade_size : pt.exam.class_size

  const validRanks = points
    .map((pt) => getRank(pt))
    .filter((r): r is number => r !== null && Number.isFinite(r) && r > 0)

  const hasValidRank = validRanks.length > 0
  const maxObserved = hasValidRank ? Math.max(...validRanks) : 10
  const minObserved = hasValidRank ? Math.min(...validRanks) : 1
  const maxSize = points.reduce((acc, pt) => {
    const s = getSize(pt)
    return s !== null && s > acc ? s : acc
  }, 0)

  // 合理的倒置纵轴范围：顶部为 1（或略优于最好名次），底部留出余量
  const domainTop = 1
  const paddedBottom = Math.max(maxObserved + Math.max(3, Math.ceil((maxObserved - minObserved) * 0.25)), 5)
  const domainBottom = maxSize > 0 ? Math.min(maxSize, paddedBottom) : paddedBottom
  const effectiveBottom = Math.max(domainBottom, maxObserved + 1, 2)

  const activeExamId = hoveredExamId ?? focusedExamId
  const activeIndex = activeExamId ? points.findIndex((p) => p.exam.id === activeExamId) : -1
  const activePoint = activeIndex >= 0 ? points[activeIndex] : null

  const isNarrow = containerWidth !== null && containerWidth < NARROW_CONTAINER_BREAKPOINT
  const plotHeight = isNarrow ? 195 : 220
  const padTop = 28
  const padRight = isNarrow ? 34 : 50
  const padBottom = isNarrow ? 54 : 56
  const digits = String(effectiveBottom).length
  const yTickOffset = Math.max(28, 14 + digits * 4)
  const padLeft = Math.max(isNarrow ? 72 : 84, yTickOffset + 25 + digits * 7)
  const axisFontSize = isNarrow ? 10.5 : 11
  const valueFontSize = isNarrow ? 11 : 11.5
  const examNameMaxChars = isNarrow
    ? points.length <= 3
      ? 6
      : 5
    : points.length > 6
      ? 5
      : 8
  const minStep = isNarrow ? 78 : 92
  const baseWidth = isNarrow ? containerWidth : 680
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

  // 纵轴倒置：第 1 名在最上方，数字越大越靠下
  const getY = (rankValue: number): number => {
    const ratio = (rankValue - domainTop) / Math.max(1, effectiveBottom - domainTop)
    const clamped = Math.max(0, Math.min(1, ratio))
    return padTop + plotHeight * clamped
  }

  const yTicks = Array.from(
    new Set([
      1,
      Math.round(domainTop + (effectiveBottom - domainTop) * 0.25),
      Math.round(domainTop + (effectiveBottom - domainTop) * 0.5),
      Math.round(domainTop + (effectiveBottom - domainTop) * 0.75),
      effectiveBottom,
    ]),
  ).sort((a, b) => a - b)

  const segments: Array<Array<{ x: number; y: number }>> = []
  let currentSeg: Array<{ x: number; y: number }> = []
  points.forEach((pt, idx) => {
    const r = getRank(pt)
    if (r !== null && Number.isFinite(r) && r > 0) {
      currentSeg.push({ x: getX(idx), y: getY(r) })
    } else if (currentSeg.length > 0) {
      segments.push(currentSeg)
      currentSeg = []
    }
  })
  if (currentSeg.length > 0) segments.push(currentSeg)

  const handlePointKeyDown = (index: number, event: KeyboardEvent<SVGGElement>) => {
    if (points.length === 0) return
    let nextIndex: number | null = null
    if (event.key === 'ArrowRight') nextIndex = Math.min(points.length - 1, index + 1)
    else if (event.key === 'ArrowLeft') nextIndex = Math.max(0, index - 1)
    else if (event.key === 'Home') nextIndex = 0
    else if (event.key === 'End') nextIndex = points.length - 1
    else if (event.key === 'Escape') {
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
      filename: `${studentName}-${scopeLabel}趋势-${subjectLabel}-${category}`,
      title: `${studentName} · ${scopeLabel}趋势（${subjectLabel}）`,
      subtitle: `${category} · 纵轴越靠上代表名次越靠前`,
      footer: '未公布排名的考试以断线表示，不以 0 代替。',
    })
    if (result.ok) {
      setExportStatus({ kind: 'ok', text: '已导出 PNG' })
    } else {
      setExportStatus({ kind: 'err', text: result.message })
    }
  }

  return (
    <section className={styles.card} aria-label={`${scopeLabel}趋势图`}>
      <div className={styles.cardHeader}>
        <div className={styles.cardTitleGroup}>
          <div className={styles.cardTitleRow}>
            <span className={styles.accentDot} aria-hidden="true" />
            <h2 className={styles.cardTitle}>{scopeLabel}趋势</h2>
            <span className={styles.cardTitleSub}>{subjectLabel}</span>
          </div>
          <p className={styles.cardSubtitle}>
            {category ? `${category} · ` : ''}纵轴倒置展示，曲线越靠上代表名次越靠前
          </p>
        </div>

        <div className={`${styles.cardActions} ${styles.noPrint}`}>
          <div className={styles.segmentedGroup} role="group" aria-label="排名维度切换">
            <button
              type="button"
              className={`${styles.segmentedBtn} ${scope === 'grade' ? styles.segmentedBtnActive : ''}`}
              aria-pressed={scope === 'grade'}
              onClick={() => onScopeChange('grade')}
            >
              年级排名
            </button>
            <button
              type="button"
              className={`${styles.segmentedBtn} ${scope === 'class' ? styles.segmentedBtnActive : ''}`}
              aria-pressed={scope === 'class'}
              onClick={() => onScopeChange('class')}
            >
              班级排名
            </button>
          </div>
          {hasValidRank && (
            <button
              type="button"
              className={styles.ghostButton}
              onClick={() => void handleExport()}
            >
              <Download size={14} aria-hidden="true" />
              导出 PNG
            </button>
          )}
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

      {activePoint && (
        <div className={styles.metricPillRow} aria-live="polite">
          <span className={`${styles.metricPill} ${styles.metricPillOrange}`}>
            {activePoint.exam.name}（{formatDateCN(activePoint.exam.exam_date)}）
          </span>
          <span className={`${styles.metricPill} ${styles.metricPillBlue}`}>
            {scopeLabel}{' '}
            {getRank(activePoint) !== null
              ? `第 ${getRank(activePoint)} 名${getSize(activePoint) ? ` / ${getSize(activePoint)} 人` : ''}`
              : '未公布'}
          </span>
          {formatRankPercentile(getRank(activePoint), getSize(activePoint)) && (
            <span className={`${styles.metricPill} ${styles.metricPillGreen}`}>
              {formatRankPercentile(getRank(activePoint), getSize(activePoint))}
            </span>
          )}
          <span className={`${styles.metricPill} ${styles.metricPillNeutral}`}>
            {activePoint.score !== null
              ? `${formatScore(activePoint.score)}/${formatScore(activePoint.full)}（${formatRate(activePoint.rate)}）`
              : '未出分/缺考'}
          </span>
        </div>
      )}

      {!hasValidRank ? (
        <div className={styles.emptyChart}>
          <p className={styles.emptyChartTitle}>当前筛选条件下暂无{scopeLabel}记录</p>
          <p className={styles.emptyChartDesc}>
            可切换“{scope === 'grade' ? '班级排名' : '年级排名'}”或其他考试类别，或在考试记录中补充名次信息。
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
            aria-label={`${studentName}${subjectLabel}${scopeLabel}趋势图`}
            onMouseLeave={() => setHoveredExamId(null)}
          >
            <defs>
              <linearGradient id={gradientId} x1="0" y1="0" x2="0" y2="1">
                <stop offset="0%" stopColor="#2F5D8A" stopOpacity="0.2" />
                <stop offset="100%" stopColor="#2F5D8A" stopOpacity="0.02" />
              </linearGradient>
            </defs>

            {yTicks.map((tick) => {
              const y = getY(tick)
              return (
                <g key={tick}>
                  <line
                    x1={padLeft}
                    y1={y}
                    x2={svgWidth - padRight}
                    y2={y}
                    stroke={tick === effectiveBottom ? '#DFD8CC' : '#F0EBE3'}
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
                    第{tick}名
                  </text>
                </g>
              )
            })}

            {segments.map((seg, idx) => {
              const first = seg[0]
              const last = seg[seg.length - 1]
              if (!first || !last) return null
              const linePath = seg
                .map((p, i) => `${i === 0 ? 'M' : 'L'} ${p.x.toFixed(1)} ${p.y.toFixed(1)}`)
                .join(' ')
              const bottomY = padTop + plotHeight
              const areaPath =
                seg.length >= 2
                  ? `${linePath} L ${last.x.toFixed(1)} ${bottomY.toFixed(1)} L ${first.x.toFixed(1)} ${bottomY.toFixed(1)} Z`
                  : null
              return (
                <g key={`rank-seg-${idx}`}>
                  {areaPath && <path d={areaPath} fill={`url(#${gradientId})`} />}
                  {seg.length >= 2 && (
                    <path
                      d={linePath}
                      fill="none"
                      stroke="#2F5D8A"
                      strokeWidth={2.5}
                      strokeLinecap="round"
                      strokeLinejoin="round"
                    />
                  )}
                </g>
              )
            })}

            {points.map((pt, index) => {
              const x = getX(index)
              const rank = getRank(pt)
              const size = getSize(pt)
              const isValid = rank !== null && Number.isFinite(rank) && rank > 0
              const y = isValid && rank !== null ? getY(rank) : padTop + plotHeight - 10
              const isActive = activeIndex === index
              const pct = formatRankPercentile(rank, size)
              const ariaLabel = isValid
                ? `${pt.exam.name}（${pt.exam.exam_date}）：${scopeLabel}第${rank}名${size ? `/${size}人` : ''}${pct ? `，${pct}` : ''}`
                : `${pt.exam.name}（${pt.exam.exam_date}）：${scopeLabel}未公布`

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
                  <rect
                    x={x - 22}
                    y={padTop}
                    width={44}
                    height={plotHeight + 40}
                    fill="transparent"
                  />

                  {isActive && (
                    <line
                      x1={x}
                      y1={padTop}
                      x2={x}
                      y2={padTop + plotHeight}
                      stroke="#2F5D8A"
                      strokeOpacity={0.3}
                      strokeDasharray="3 3"
                    />
                  )}

                  {isValid ? (
                    <>
                      {isActive && (
                        <circle cx={x} cy={y} r={9} fill="#2F5D8A" fillOpacity={0.16} />
                      )}
                      <circle
                        cx={x}
                        cy={y}
                        r={isActive ? 5.5 : 4.2}
                        fill="#FFFFFF"
                        stroke="#2F5D8A"
                        strokeWidth={2.5}
                      />
                      <text
                        x={x}
                        y={Math.max(15, y - 10)}
                        textAnchor="middle"
                        fill="#17253B"
                        fontSize={valueFontSize}
                        fontWeight={600}
                        fontFamily={CHART_FONT}
                      >
                        第{rank}名
                      </text>
                    </>
                  ) : (
                    <>
                      <circle
                        cx={x}
                        cy={y}
                        r={4}
                        fill="#FFFFFF"
                        stroke="#94A3B8"
                        strokeWidth={1.5}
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
                        未公布
                      </text>
                    </>
                  )}

                  <text
                    x={x}
                    y={padTop + plotHeight + 18}
                    textAnchor="middle"
                    fill={isActive ? '#17253B' : '#64748B'}
                    fontSize={axisFontSize}
                    fontFamily={CHART_FONT}
                  >
                    {formatShortDate(pt.exam.exam_date)}
                  </text>
                  <text
                    x={x}
                    y={padTop + plotHeight + 35}
                    textAnchor="middle"
                    fill={isActive ? '#2F5D8A' : '#7B889B'}
                    fontSize={axisFontSize}
                    fontFamily={CHART_FONT}
                  >
                    {truncateLabel(pt.exam.name, examNameMaxChars)}
                  </text>
                </g>
              )
            })}
          </svg>
        </div>
      )}

      <div className={styles.chartFooter}>
        <span className={styles.legendItem}>
          <span className={styles.legendDotNavy} aria-hidden="true" />
          {scopeLabel}（名次越小越靠上）
        </span>
        <span className={styles.chartHint}>
          悬停、点击或用方向键查看具体位次与得分；未公布名次的考试断线处理。
        </span>
      </div>
    </section>
  )
}
