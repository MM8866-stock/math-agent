// 模块职责：批改核对面板的紧凑题号导航，支持状态分色与非颜色文字标识、键盘漫游、未存标记与下一待核/待补分定位。

'use client'

import { ChevronDown, ChevronUp, Compass, SkipForward } from 'lucide-react'
import { useEffect, useMemo, useRef, useState, type KeyboardEvent, type RefObject } from 'react'

import type { GradeItem } from '@/lib/api/learningGrading'

import navStyles from './GradingNavigator.module.css'
import { ITEM_STATUS_META, isItemNeedsReview } from './GradingTypes'

type NavTone = GradeItem['status']

const TONE_CLASS: Record<NavTone, string> = {
  correct: navStyles.toneCorrect,
  partial: navStyles.tonePartial,
  incorrect: navStyles.toneIncorrect,
  blank: navStyles.toneBlank,
  uncertain: navStyles.toneUncertain,
}

const TONE_SHORT: Record<NavTone, string> = {
  correct: '对',
  partial: '部',
  incorrect: '错',
  blank: '空',
  uncertain: '核',
}

const LEGEND_ORDER: readonly NavTone[] = ['correct', 'partial', 'incorrect', 'blank', 'uncertain']

export interface GradingNavigatorProps {
  items: GradeItem[]
  dirtyIndexes: ReadonlySet<number>
  visibleIndexes: ReadonlySet<number>
  filterActive: boolean
  activeIndex: number | null
  attentionCount: number
  collapsed: boolean
  onToggleCollapsed: () => void
  onJumpTo: (index: number) => void
  onJumpNextAttention: () => void
  containerRef?: RefObject<HTMLElement | null>
}

export function GradingNavigator({
  items,
  dirtyIndexes,
  visibleIndexes,
  filterActive,
  activeIndex,
  attentionCount,
  collapsed,
  onToggleCollapsed,
  onJumpTo,
  onJumpNextAttention,
  containerRef,
}: GradingNavigatorProps) {
  const [focusedIndex, setFocusedIndex] = useState<number | null>(null)
  const gridRef = useRef<HTMLDivElement | null>(null)
  const tileRefs = useRef<Map<number, HTMLButtonElement>>(new Map())

  const { numberCounts, counts } = useMemo(() => {
    const numCounts = new Map<string, number>()
    const toneCounts: Record<NavTone, number> = {
      correct: 0,
      partial: 0,
      incorrect: 0,
      blank: 0,
      uncertain: 0,
    }
    let missing = 0

    for (let index = 0; index < items.length; index += 1) {
      const item = items[index]
      if (!item) continue
      const label = item.number.trim() || String(index + 1)
      numCounts.set(label, (numCounts.get(label) ?? 0) + 1)
      const tone: NavTone = isItemNeedsReview(item) ? 'uncertain' : item.status
      toneCounts[tone] += 1
      if (item.full_score === null || item.score === null) {
        missing += 1
      }
    }

    return {
      numberCounts: numCounts,
      counts: { ...toneCounts, missing },
    }
  }, [items])

  // 仅在题号网格容器内部保持当前题可见，避免干扰外部页面滚动。
  useEffect(() => {
    if (collapsed || activeIndex === null) return
    const grid = gridRef.current
    const tile = tileRefs.current.get(activeIndex)
    if (!grid || !tile) return
    const tileTop = tile.offsetTop
    const tileBottom = tileTop + tile.offsetHeight
    if (tileTop < grid.scrollTop) {
      grid.scrollTop = Math.max(0, tileTop - 6)
    } else if (tileBottom > grid.scrollTop + grid.clientHeight) {
      grid.scrollTop = tileBottom - grid.clientHeight + 6
    }
  }, [activeIndex, collapsed])

  if (items.length === 0) return null

  const rawRoving = focusedIndex ?? activeIndex ?? 0
  const rovingIndex = Math.max(0, Math.min(items.length - 1, rawRoving))

  const computeGridColumns = (): number => {
    const first = tileRefs.current.get(0)
    if (!first) return 1
    const firstTop = first.offsetTop
    for (let idx = 1; idx < items.length; idx += 1) {
      const tile = tileRefs.current.get(idx)
      if (tile && tile.offsetTop > firstTop + 2) {
        return idx
      }
    }
    return items.length
  }

  const handleTileKeyDown = (event: KeyboardEvent<HTMLButtonElement>, index: number) => {
    let next = index
    if (event.key === 'ArrowRight') {
      next = Math.min(items.length - 1, index + 1)
    } else if (event.key === 'ArrowLeft') {
      next = Math.max(0, index - 1)
    } else if (event.key === 'Home') {
      next = 0
    } else if (event.key === 'End') {
      next = items.length - 1
    } else if (event.key === 'ArrowDown') {
      next = Math.min(items.length - 1, index + computeGridColumns())
    } else if (event.key === 'ArrowUp') {
      next = Math.max(0, index - computeGridColumns())
    } else {
      return
    }

    if (next !== index) {
      event.preventDefault()
      setFocusedIndex(next)
      tileRefs.current.get(next)?.focus()
    }
  }

  return (
    <nav
      ref={containerRef}
      tabIndex={-1}
      className={navStyles.navCard}
      aria-label="题号导航"
    >
      <div className={navStyles.navHeader}>
        <div className={navStyles.navHeading}>
          <h3 className={navStyles.navTitle}>
            <Compass size={15} aria-hidden="true" />
            题号导航
          </h3>
          <span className={navStyles.navCount}>共 {items.length} 题</span>
          {filterActive && (
            <span className={navStyles.navHint}>点击筛选外题目将切回全部并定位</span>
          )}
        </div>

        <div className={navStyles.navActions}>
          <button
            type="button"
            className={navStyles.nextAttentionBtn}
            disabled={attentionCount === 0}
            onClick={onJumpNextAttention}
          >
            <SkipForward size={13} aria-hidden="true" />
            {attentionCount > 0 ? `下一待核/待补分 (${attentionCount})` : '无待核/待补分'}
          </button>
          <button
            type="button"
            className={navStyles.toggleBtn}
            aria-expanded={!collapsed}
            onClick={onToggleCollapsed}
          >
            {collapsed ? (
              <>
                <ChevronDown size={13} aria-hidden="true" />
                展开题号
              </>
            ) : (
              <>
                <ChevronUp size={13} aria-hidden="true" />
                收起
              </>
            )}
          </button>
        </div>
      </div>

      <div className={navStyles.legendRow} aria-label="题号状态图例">
        {LEGEND_ORDER.map((tone) => (
          <span key={tone} className={navStyles.legendItem}>
            <span className={`${navStyles.legendTag} ${TONE_CLASS[tone]}`} aria-hidden="true">
              {TONE_SHORT[tone]}
            </span>
            <span>
              {ITEM_STATUS_META[tone].label} {counts[tone]}
            </span>
          </span>
        ))}
        {counts.missing > 0 && (
          <span className={navStyles.legendItem}>
            <span className={`${navStyles.legendTag} ${navStyles.legendMissing}`} aria-hidden="true">
              补
            </span>
            <span>待补分 {counts.missing}</span>
          </span>
        )}
        {dirtyIndexes.size > 0 && (
          <span className={navStyles.legendItem}>
            <span className={`${navStyles.legendTag} ${navStyles.legendDirty}`} aria-hidden="true">
              改
            </span>
            <span>未存 {dirtyIndexes.size}</span>
          </span>
        )}
      </div>

      {!collapsed && (
        <div ref={gridRef} className={navStyles.grid} role="group" aria-label="按题序跳转（支持方向键）">
          {items.map((item, index) => {
            const rawLabel = item.number.trim() || String(index + 1)
            const duplicate = (numberCounts.get(rawLabel) ?? 0) > 1
            const tileLabel = duplicate ? `${rawLabel}#${index + 1}` : rawLabel
            const tone: NavTone = isItemNeedsReview(item) ? 'uncertain' : item.status
            const missingFull = item.full_score === null
            const missingScore = item.score === null
            const missingAny = missingFull || missingScore
            const dirty = dirtyIndexes.has(index)
            const hiddenByFilter = filterActive && !visibleIndexes.has(index)
            const active = activeIndex === index

            const ariaParts: string[] = [
              rawLabel === String(index + 1)
                ? `第 ${rawLabel} 题`
                : `第 ${rawLabel} 题（第 ${index + 1} 项）`,
              ITEM_STATUS_META[tone].label,
            ]
            if (missingFull && missingScore) ariaParts.push('缺满分与得分')
            else if (missingFull) ariaParts.push('缺满分')
            else if (missingScore) ariaParts.push('缺得分')
            if (dirty) ariaParts.push('已改未存')
            if (hiddenByFilter) ariaParts.push('当前筛选已隐藏，点击将切回全部定位')
            const accessibleLabel = ariaParts.join('，')

            return (
              <button
                key={index}
                ref={(el) => {
                  if (el) tileRefs.current.set(index, el)
                  else tileRefs.current.delete(index)
                }}
                type="button"
                tabIndex={index === rovingIndex ? 0 : -1}
                aria-label={accessibleLabel}
                aria-current={active ? 'location' : undefined}
                title={accessibleLabel}
                data-item-index={index}
                data-status={tone}
                data-missing={missingAny ? 'true' : undefined}
                data-dirty={dirty ? 'true' : undefined}
                data-hidden={hiddenByFilter ? 'true' : undefined}
                className={`${navStyles.tile} ${TONE_CLASS[tone]} ${
                  missingAny ? navStyles.tileMissing : ''
                } ${dirty ? navStyles.tileDirty : ''} ${
                  hiddenByFilter ? navStyles.tileHidden : ''
                } ${active ? navStyles.tileActive : ''}`}
                onFocus={() => setFocusedIndex(index)}
                onKeyDown={(event) => handleTileKeyDown(event, index)}
                onClick={() => onJumpTo(index)}
              >
                <span className={navStyles.tileNum}>{tileLabel}</span>
                <span className={navStyles.tileStatus}>
                  {TONE_SHORT[tone]}
                  {missingAny ? '·补' : ''}
                </span>
                {dirty && (
                  <span className={navStyles.dirtyTag} aria-hidden="true">
                    改
                  </span>
                )}
              </button>
            )
          })}
        </div>
      )}
    </nav>
  )
}
