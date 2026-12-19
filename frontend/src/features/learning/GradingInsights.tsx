// 模块职责：考试报告中已确认答卷的失分分析区块（题型得分条、优先订正知识点与错题定位）。

'use client'

import { ChevronDown, ChevronUp } from 'lucide-react'
import { useState } from 'react'

import type { GradeItem } from '@/lib/api/learningGrading'

import { clampPercent, formatRate, formatScore } from './formatters'
import type { gradingInsights } from './gradeBreakdown'
import styles from './GradingInsights.module.css'
import { ITEM_KIND_LABEL } from './GradingTypes'

const DEFAULT_VISIBLE_TOPICS = 5

type InsightsResult = ReturnType<typeof gradingInsights>
type TopicSource = InsightsResult['topics'][number]['source']

const TOPIC_SOURCE_META: Record<TopicSource, { label: string; className: string }> = {
  paper: { label: '来自题库', className: styles.sourcePaper },
  model: { label: '模型推导', className: styles.sourceModel },
  mixed: { label: '混合来源', className: styles.sourceMixed },
}

export interface GradingInsightsProps {
  items: GradeItem[]
  onSelectItem: (index: number) => void
  insights: InsightsResult
}

function kindBarToneClass(rate: number, lost: number): string {
  if (lost <= 0) return styles.kindBarGreen
  if (rate >= 60) return styles.kindBarOrange
  return styles.kindBarRed
}

export function GradingInsights({
  items,
  onSelectItem,
  insights,
}: GradingInsightsProps) {
  const [topicsExpanded, setTopicsExpanded] = useState(false)

  const hasScoredItems = insights.byKind.length > 0
  const allScored = insights.byKind.reduce((count, row) => count + row.count, 0) === items.length
  const isPerfectPaper = allScored && insights.missed === 0
  const hasOverflowTopics = insights.topics.length > DEFAULT_VISIBLE_TOPICS
  const hiddenTopicCount = insights.topics.length - DEFAULT_VISIBLE_TOPICS

  return (
    <section className={styles.insightsPanel} aria-label="失分分析">
      <div className={styles.insightsHeader}>
        <div className={styles.insightsTitleWrap}>
          <span
            className={`${styles.titleAccent} ${isPerfectPaper ? styles.titleAccentGreen : ''}`}
            aria-hidden="true"
          />
          <h4 className={styles.insightsTitle}>失分分析与优先订正</h4>
        </div>
        {hasScoredItems && (
          <span
            className={`${styles.summaryPill} ${isPerfectPaper ? styles.summaryPillPerfect : ''}`}
          >
            {isPerfectPaper
              ? '全卷满分 · 失分 0 分'
              : `${allScored ? '整卷' : '已评分题'}失分 ${formatScore(insights.lost)} 分 · 涉及 ${insights.missed} 题`}
          </span>
        )}
      </div>

      <div className={styles.insightsGrid}>
        {/* 左栏：题型得分条 */}
        <div className={styles.block}>
          <div className={styles.blockHeader}>
            <h5 className={styles.blockTitle}>题型得分</h5>
            <span className={styles.blockSub}>按题型汇总实得 / 满分</span>
          </div>

          {insights.byKind.length === 0 ? (
            <p className={styles.mutedNote}>暂无可汇总的题型分值数据。</p>
          ) : (
            <ul className={styles.kindList}>
              {insights.byKind.map((row) => {
                const isKindFull = row.lost <= 0
                const pct = clampPercent(row.rate)
                return (
                  <li key={row.kind} className={styles.kindRow}>
                    <div className={styles.kindRowHead}>
                      <span className={styles.kindLabelGroup}>
                        <span className={styles.kindName}>{ITEM_KIND_LABEL[row.kind]}</span>
                        <span className={styles.kindCount}>{row.count} 题</span>
                      </span>
                      <span className={styles.kindMetrics}>
                        <span>
                          {formatScore(row.score)} / {formatScore(row.full)} 分
                        </span>
                        <span className={isKindFull ? styles.kindRateFull : styles.kindRate}>
                          {formatRate(row.rate)}
                        </span>
                        {isKindFull ? (
                          <span className={styles.kindFullTag}>满分</span>
                        ) : (
                          <span className={styles.kindLost}>失 {formatScore(row.lost)} 分</span>
                        )}
                      </span>
                    </div>
                    <div className={styles.kindBarTrack} aria-hidden="true">
                      <div
                        className={`${styles.kindBarFill} ${kindBarToneClass(row.rate, row.lost)}`}
                        style={{ width: `${pct}%` }}
                      />
                    </div>
                  </li>
                )
              })}
            </ul>
          )}
        </div>

        {/* 右栏：优先订正知识点及对应错题号 */}
        <div className={styles.block}>
          <div className={styles.blockHeader}>
            <h5 className={styles.blockTitle}>优先订正知识点</h5>
            {insights.topics.length > 0 && (
              <span className={styles.blockSub}>
                按关联失分降序
                <span className={styles.noPrint}> · 点击题号定位</span>
              </span>
            )}
          </div>

          {!hasScoredItems ? (
            <p className={styles.mutedNote}>暂无已评分题目，暂不生成失分知识点汇总。</p>
          ) : isPerfectPaper ? (
            <p className={styles.fullScoreNotice}>
              本卷各题均得满分（失分 0 分），暂无需要优先订正的失分知识点。
            </p>
          ) : insights.topics.length === 0 ? (
            insights.missingKnowledge > 0 ? (
              <p className={styles.missingNotice}>
                本次共有 {insights.missingKnowledge}{' '}
                道失分题未标注知识点，暂不生成知识点排序结论，请结合下方逐题诊断核对。
              </p>
            ) : (
              <p className={styles.mutedNote}>暂无可归类的失分知识点明细，请参考下方逐题诊断。</p>
            )
          ) : (
            <>
              <ol className={styles.topicList}>
                {insights.topics.map((topic, idx) => {
                  const sourceMeta = TOPIC_SOURCE_META[topic.source]
                  const isCollapsedOverflow = !topicsExpanded && idx >= DEFAULT_VISIBLE_TOPICS
                  const validIndexes = topic.indexes.filter(
                    (itemIndex) => itemIndex >= 0 && itemIndex < items.length,
                  )
                  return (
                    <li
                      key={topic.name}
                      style={isCollapsedOverflow ? { display: 'none' } : undefined}
                      className={`${styles.topicRow} ${
                        isCollapsedOverflow ? styles.screenOnlyHidden : ''
                      }`}
                    >
                      <div className={styles.topicRowTop}>
                        <div className={styles.topicTitleGroup}>
                          <span className={styles.rankBadge} aria-hidden="true">
                            {idx + 1}
                          </span>
                          <span className={styles.topicName}>{topic.name}</span>
                          <span className={`${styles.sourceBadge} ${sourceMeta.className}`}>
                            {sourceMeta.label}
                          </span>
                        </div>
                        <div className={styles.topicStats}>
                          <span className={styles.topicLost}>
                            关联失分 {formatScore(topic.lost)} 分
                          </span>
                          <span className={styles.topicMissed}>
                            失分 {topic.missed}/{topic.count} 题
                          </span>
                        </div>
                      </div>

                      {validIndexes.length > 0 && (
                        <div
                          className={styles.topicQuestionRow}
                          role="group"
                          aria-label={`${topic.name}涉及失分题`}
                        >
                          <span className={styles.topicQuestionLabel}>对应错题</span>
                          {validIndexes.map((itemIndex) => {
                            const targetItem = items[itemIndex]
                            if (!targetItem) return null
                            return (
                              <button
                                key={itemIndex}
                                type="button"
                                className={styles.questionChip}
                                onClick={() => onSelectItem(itemIndex)}
                                title={`滚动并聚焦到第 ${targetItem.number} 题`}
                              >
                                第 {targetItem.number} 题
                              </button>
                            )
                          })}
                        </div>
                      )}
                    </li>
                  )
                })}
              </ol>

              {hasOverflowTopics && (
                <button
                  type="button"
                  className={`${styles.expandBtn} ${styles.noPrint}`}
                  aria-expanded={topicsExpanded}
                  onClick={() => setTopicsExpanded((prev) => !prev)}
                >
                  {topicsExpanded ? (
                    <>
                      <ChevronUp size={13} aria-hidden="true" />
                      收起知识点列表
                    </>
                  ) : (
                    <>
                      <ChevronDown size={13} aria-hidden="true" />
                      展开全部 {insights.topics.length} 个知识点（还有 {hiddenTopicCount} 个）
                    </>
                  )}
                </button>
              )}

              {insights.missingKnowledge > 0 && (
                <p className={styles.missingNotice}>
                  另有 {insights.missingKnowledge}{' '}
                  道失分题未标注知识点，未纳入以上知识点排序，请结合逐题诊断核对。
                </p>
              )}
            </>
          )}
        </div>
      </div>

      <p className={styles.insightsFootnote}>
        一道题可能涉及多个知识点，各知识点的关联失分不能相加。整卷失分按题计算，每题只计一次。
      </p>
    </section>
  )
}
