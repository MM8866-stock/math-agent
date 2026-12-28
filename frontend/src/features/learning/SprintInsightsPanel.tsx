// 模块职责：高三冲刺全口径洞察面板（失分双拆、高频易错点红榜、动态抢分优先级榜、上海高考题位作战图与组卷/任务联动）。

'use client'

import { ArrowRight, BarChart3, CheckSquare, ChevronDown, ChevronUp, FileText, Sparkles, Target } from 'lucide-react'
import { useRouter } from 'next/navigation'
import { useEffect, useState } from 'react'

import type { TaskInput } from '@/lib/api/learning'
import {
  getSprintInsights,
  type SlotStability,
  type SlotTier,
  type SprintInsights,
  type SummaryRange,
  type TopicHealth,
  type TopicHealthStatus,
} from '@/lib/api/learningGrading'

import { localDate } from './analysis'
import { ExamMatrixSection } from './ExamMatrixSection'
import { gradingErrorMessage } from './GradingTypes'
import { OriginalPhotoViewer } from './OriginalPhotoViewer'
import styles from './SprintInsightsPanel.module.css'

export interface SprintInsightsPanelProps {
  studentId: string
  studentName: string
  busy: boolean
  onOpenMistakes: (filter: { pitfall?: string; topicId?: string }) => void
  onAddTaskWithPreset: (preset: Partial<TaskInput>) => void
  onOpenBriefing?: () => void
  onOpenHandout?: () => void
}

const RANGES: readonly [SummaryRange, string][] = [
  ['30d', '近 30 天'],
  ['90d', '近 90 天'],
  ['all', '全部'],
]

const STATUS_META: Record<TopicHealthStatus, { label: string; className: string }> = {
  stubborn: { label: '顽固反复', className: styles.statusStubborn },
  emerging: { label: '近期新发', className: styles.statusEmerging },
  low_sample: { label: '样本偏少', className: styles.statusLowSample },
  improving: { label: '正在好转', className: styles.statusImproving },
  stable: { label: '已稳住', className: styles.statusStable },
}

const TIER_ADVICE: Record<SlotTier, { label: string; className: string }> = {
  base: { label: '保底止血', className: styles.adviceBase },
  sprint: { label: '核心抢分', className: styles.adviceSprint },
  stretch: { label: '战略暂缓', className: styles.adviceStretch },
}

const STABILITY_LABEL: Record<SlotStability, string> = {
  stable: '较稳定',
  volatile: '波动大',
  weak: '持续失分',
}

function defaultDueDate(): string {
  const due = new Date()
  due.setDate(due.getDate() + 7)
  return localDate(due)
}

function formatNum(value: number): string {
  return Number.isInteger(value) ? String(value) : value.toFixed(1)
}

export function SprintInsightsPanel({
  studentId,
  studentName,
  busy,
  onOpenMistakes,
  onAddTaskWithPreset,
  onOpenBriefing,
  onOpenHandout,
}: SprintInsightsPanelProps) {
  const router = useRouter()
  const [range, setRange] = useState<SummaryRange>('30d')
  const [state, setState] = useState<{ range?: SummaryRange; data?: SprintInsights; error?: string }>({})
  const [selectedKeys, setSelectedKeys] = useState<string[]>([])
  const [showAllTopics, setShowAllTopics] = useState(false)
  const [showMatrixDetail, setShowMatrixDetail] = useState(false)
  const [viewer, setViewer] = useState<{ runId: string; title: string; page?: number } | null>(null)

  useEffect(() => {
    const controller = new AbortController()
    getSprintInsights(studentId, range, controller.signal)
      .then((data) => {
        if (!controller.signal.aborted) {
          setState({ range, data })
          setSelectedKeys([])
        }
      })
      .catch((error) => {
        if (!controller.signal.aborted) {
          setState({ range, error: gradingErrorMessage(error, '冲刺洞察加载失败，请刷新重试。') })
        }
      })
    return () => controller.abort()
  }, [studentId, range])

  const data = state.data
  const loading = !data && !state.error

  const splitTotal = data
    ? Math.max(1, data.loss_split.recoverable_count + data.loss_split.capability_count)
    : 1
  const recPct = data ? Math.round((data.loss_split.recoverable_count / splitTotal) * 100) : 0
  const capPct = data ? Math.round((data.loss_split.capability_count / splitTotal) * 100) : 0

  const deltaSummary = data?.exam_matrix?.delta_summary ?? null
  const cliffBands = data?.exam_matrix?.band_matrix.filter((row) => row.highlight === 'cliff') ?? []
  const priorityFocusZones = data && cliffBands.length === 0
    ? [...data.exam_slots.zones]
        .filter((zone) => zone.tier !== 'stretch')
        .sort((a, b) => a.score_rate - b.score_rate)
        .slice(0, 2)
    : []
  const hasMatrixDetail = Boolean(data?.exam_matrix && data.exam_matrix.complete_exams.length > 0)
  const signedNum = (val: number) => (val > 0 ? `+${formatNum(val)}` : formatNum(val))

  const selectedTopics: TopicHealth[] = data
    ? data.topics.filter((topic) => topic.id !== null && selectedKeys.includes(topic.id))
    : []

  function toggleTopic(id: string) {
    setSelectedKeys((prev) => {
      if (prev.includes(id)) return prev.filter((item) => item !== id)
      if (prev.length >= 3) return prev
      return [...prev, id]
    })
  }

  function handleJumpToComposer() {
    if (selectedTopics.length === 0) return
    const knowledgeIds = selectedTopics.map((topic) => topic.id).filter((id): id is string => id !== null)
    const taxVersionId = selectedTopics.find((topic) => topic.taxonomy_version_id)?.taxonomy_version_id
    const topicNames = selectedTopics.map((topic) => topic.name).join('、')
    const primary = selectedTopics[0]
    const counts = primary.recommended_counts ?? { choice: 1, fill_blank: 3, subjective: 2, proof: 0 }
    const difficulty = primary.recommended_difficulty ?? 'estimated_medium'
    const params = new URLSearchParams({
      prefill: '1',
      knowledge_ids: knowledgeIds.join(','),
      difficulty,
      choice: String(counts.choice),
      fill_blank: String(counts.fill_blank),
      subjective: String(counts.subjective),
      proof: String(counts.proof),
      student_id: studentId,
      student_name: studentName,
      exclude_student_id: studentId,
      prefill_title: `${studentName} · ${topicNames}靶向巩固`,
    })
    if (taxVersionId) params.set('taxonomy_version_id', taxVersionId)
    router.push(`/paper-composer?${params.toString()}`)
  }

  function handleCreatePresetTask() {
    if (selectedTopics.length === 0) return
    const topicNames = selectedTopics.map((topic) => topic.name).join('、')
    onAddTaskWithPreset({
      title: `专项突破：${topicNames}（完成 6 道变式题并核对错因）`,
      subject: '数学',
      due_date: defaultDueDate(),
      status: 'pending',
    })
  }

  const visibleTopics = data
    ? (showAllTopics ? data.topics : data.topics.slice(0, 5))
    : []

  return (
    <section className={styles.panel} aria-label="高三冲刺全口径分析">
      <div className={styles.header}>
        <div className={styles.titleGroup}>
          <h2 className={styles.title}>
            <BarChart3 size={16} aria-hidden />
            高三冲刺全口径分析
          </h2>
          {data && data.sources.total_runs > 0 && (
            <span className={styles.sourcePill}>
              已融合 {data.sources.exam_runs} 场正式考试 + {data.sources.work_runs} 份学生作业
            </span>
          )}
        </div>
        <div className={styles.rangeGroup} role="group" aria-label="冲刺分析时间范围">
          {RANGES.map(([value, label]) => (
            <button
              key={value}
              type="button"
              aria-pressed={range === value}
              onClick={() => setRange(value)}
              className={`${styles.rangeBtn} ${range === value ? styles.rangeBtnActive : ''}`}
            >
              {label}
            </button>
          ))}
        </div>
      </div>

      {state.error ? (
        <p className={styles.error} role="alert">{state.error}</p>
      ) : loading ? (
        <p className={styles.notice} role="status">正在加载冲刺洞察…</p>
      ) : !data || data.judged === 0 ? (
        <p className={styles.notice}>
          这段时间还没有已发布的学生作业或已确认入档的正式考试逐题批改结果。
        </p>
      ) : (
        <>
          {(deltaSummary || cliffBands.length > 0 || priorityFocusZones.length > 0 || onOpenBriefing || onOpenHandout) && (
            <div className={styles.headlineBanner}>
              <div className={styles.headlineText}>
                {deltaSummary && (
                  <p className={styles.headlineLine}>
                    <strong>{deltaSummary.first_name} → {deltaSummary.latest_name}：</strong>
                    总分 <strong>{signedNum(deltaSummary.total_delta)}</strong> 分
                    （客观 <strong>{signedNum(deltaSummary.objective_delta)}</strong> / 解答{' '}
                    <strong>{signedNum(deltaSummary.subjective_delta)}</strong>）
                  </p>
                )}
                {cliffBands.length > 0 ? (
                  <p className={styles.headlineLine}>
                    <strong>当前最急抢分区：</strong>
                    {cliffBands.map((row) => `${row.label}（${formatNum(row.aggregate_rate)}%）`).join('、')}
                  </p>
                ) : priorityFocusZones.length > 0 ? (
                  <p className={styles.headlineLine}>
                    <strong>当前优先抢分区：</strong>
                    {priorityFocusZones.map((zone) => `${zone.label}（${formatNum(zone.score_rate)}%）`).join('、')}
                  </p>
                ) : !deltaSummary && data.topics[0] ? (
                  <p className={styles.headlineLine}>
                    <strong>当前首要突破点：</strong>
                    {data.topics[0].name}（累计错 {data.topics[0].wrong}/{data.topics[0].total} 题）
                  </p>
                ) : null}
              </div>
              {(onOpenBriefing || onOpenHandout) && (
                <div className={styles.headlineActions}>
                  {onOpenBriefing && (
                    <button type="button" className={styles.secondaryAction} onClick={onOpenBriefing}>
                      完整复盘简报
                      <ArrowRight size={13} aria-hidden />
                    </button>
                  )}
                  {onOpenHandout && (
                    <button type="button" className={styles.primaryAction} onClick={onOpenHandout}>
                      去出专项讲义
                      <ArrowRight size={13} aria-hidden />
                    </button>
                  )}
                </div>
              )}
            </div>
          )}

          <div className={styles.topGrid}>
            <div className={styles.subCard}>
              <h3 className={styles.subCardTitle}>
                <span>答题表现与失分双拆</span>
                <span>{data.sources.total_runs} 份记录 · 共判 {data.judged} 题</span>
              </h3>
              <div className={styles.bigMetric}>
                <span className={styles.bigValue}>{Math.round((data.correct / data.judged) * 100)}%</span>
                <span className={styles.metricMeta}>
                  全对率 · 全对 {data.correct} / 部分对 {data.partial} / 错 {data.incorrect} / 未作答 {data.blank}
                </span>
              </div>
              <div className={styles.splitRow}>
                <div className={styles.splitHead}>
                  <span>可快速抢回（计算/审题/步骤）</span>
                  <span>
                    {data.loss_split.recoverable_count} 题
                    {data.loss_split.recoverable_lost > 0 ? ` · 失 ${formatNum(data.loss_split.recoverable_lost)} 分` : ''}
                  </span>
                </div>
                <div className={styles.barTrack} aria-hidden>
                  <div className={styles.barRecoverable} style={{ width: `${recPct}%` }} />
                </div>
              </div>
              <div className={styles.splitRow}>
                <div className={styles.splitHead}>
                  <span>能力卡点（概念/方法/未作答）</span>
                  <span>
                    {data.loss_split.capability_count} 题
                    {data.loss_split.capability_lost > 0 ? ` · 失 ${formatNum(data.loss_split.capability_lost)} 分` : ''}
                  </span>
                </div>
                <div className={styles.barTrack} aria-hidden>
                  <div className={styles.barCapability} style={{ width: `${capPct}%` }} />
                </div>
              </div>
              {data.loss_split.unclassified_count > 0 && (
                <p className={styles.mutedEmpty}>
                  另有 {data.loss_split.unclassified_count} 道历史错题未标注错因，不计入双拆比例。
                </p>
              )}
            </div>

            <div className={styles.subCard}>
              <h3 className={styles.subCardTitle}>
                <span>高频易错点红榜</span>
                <span>点击筛错题</span>
              </h3>
              {data.pitfalls.length === 0 ? (
                <p className={styles.mutedEmpty}>暂无高频易错点记录。</p>
              ) : (
                <ul className={styles.pitfallList}>
                  {data.pitfalls.slice(0, 4).map((pitfall) => (
                    <li key={pitfall.id ?? pitfall.name}>
                      <button
                        type="button"
                        className={styles.pitfallBtn}
                        onClick={() => onOpenMistakes({ pitfall: pitfall.name })}
                      >
                        <span className={styles.pitfallName}>{pitfall.name}</span>
                        <span className={styles.pitfallMeta}>
                          {pitfall.recent_count > 0 && (
                            <span className={styles.recentBadge}>近14天 {pitfall.recent_count}</span>
                          )}
                          <span>共 {pitfall.count} 次</span>
                        </span>
                      </button>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          </div>

          <div className={styles.sectionBlock}>
            <div className={styles.sectionHeader}>
              <h3 className={styles.sectionTitle}>动态抢分优先级榜（勾选 1–3 个薄弱知识点联动出题或建任务）</h3>
              <div className={styles.actionBar}>
                <span className={styles.actionHint}>已选 {selectedTopics.length} / 3</span>
                <button
                  type="button"
                  className={styles.primaryAction}
                  disabled={busy || selectedTopics.length === 0}
                  onClick={handleJumpToComposer}
                >
                  <Sparkles size={14} aria-hidden />
                  去智能组卷（靶向小练）
                </button>
                <button
                  type="button"
                  className={styles.secondaryAction}
                  disabled={busy || selectedTopics.length === 0}
                  onClick={handleCreatePresetTask}
                >
                  <CheckSquare size={14} aria-hidden />
                  直接建跟进任务
                </button>
              </div>
            </div>

            {data.topics.length === 0 ? (
              <p className={styles.mutedEmpty}>暂无可归类的知识点数据。</p>
            ) : (
              <>
                <div className={styles.topicList}>
                  {visibleTopics.map((topic) => {
                    const meta = STATUS_META[topic.status]
                    const topicId = topic.id
                    const selectable = topicId !== null
                    const isChecked = topicId !== null && selectedKeys.includes(topicId)
                    const disableCheck = !selectable || (!isChecked && selectedKeys.length >= 3)
                    return (
                      <div
                        key={topicId ?? `name:${topic.name}`}
                        className={`${styles.topicRow} ${isChecked ? styles.topicRowSelected : ''}`}
                      >
                        <div className={styles.topicLeft}>
                          <input
                            type="checkbox"
                            className={styles.topicCheckbox}
                            checked={isChecked}
                            disabled={disableCheck}
                            aria-label={`选择知识点 ${topic.name}`}
                            onChange={() => { if (topicId !== null) toggleTopic(topicId) }}
                            title={selectable ? '最多选择 3 个知识点联动出题' : '该条无标准目录编号，暂不支持一键组卷'}
                          />
                          <span className={`${styles.statusBadge} ${meta.className}`}>{meta.label}</span>
                          <div className={styles.topicInfo}>
                            <button
                              type="button"
                              className={styles.topicNameBtn}
                              onClick={() => onOpenMistakes({ topicId: topic.id ?? `name:${topic.name}` })}
                            >
                              {topic.name}
                            </button>
                            {topic.chapter && (
                              <span className={styles.chapterText}>{topic.chapter.name}</span>
                            )}
                          </div>
                        </div>
                        <div className={styles.topicRight}>
                          <span>总错 {topic.wrong}/{topic.total}</span>
                          <span>近14天 {topic.recent_wrong}/{topic.recent_total}</span>
                          {topic.lost_points > 0 && (
                            <span className={styles.lostBadge}>失 {formatNum(topic.lost_points)} 分</span>
                          )}
                        </div>
                      </div>
                    )
                  })}
                </div>
                {data.topics.length > 5 && (
                  <button
                    type="button"
                    className={styles.toggleMoreBtn}
                    onClick={() => setShowAllTopics((prev) => !prev)}
                  >
                    {showAllTopics ? '收起知识点列表' : `展开全部 ${data.topics.length} 个知识点`}
                  </button>
                )}
              </>
            )}
          </div>

          <div className={styles.sectionBlock}>
            <div className={styles.sectionHeader}>
              <h3 className={styles.sectionTitle}>
                <Target size={15} aria-hidden style={{ display: 'inline', verticalAlign: '-2px', marginRight: 5 }} />
                上海高考题位拆解与目标分缺口作战图
              </h3>
              {hasMatrixDetail && (
                <button
                  type="button"
                  className={styles.toggleMoreBtn}
                  aria-expanded={showMatrixDetail}
                  onClick={() => setShowMatrixDetail((prev) => !prev)}
                >
                  {showMatrixDetail ? <ChevronUp size={13} aria-hidden /> : <ChevronDown size={13} aria-hidden />}
                  {showMatrixDetail ? '收起历次 6 题段明细' : '展开历次 6 题段明细'}
                </button>
              )}
            </div>
            {data.exam_slots.included_exams === 0 && (data.exam_slots.drill_runs ?? 0) === 0 ? (
              <p className={styles.notice}>
                录入并确认一场满分 ≥ 100 分的整卷模考批改（或在确认入档时标为选填/解答专项练）后，自动生成上海高考题位拆解与目标分缺口作战图。
                {data.exam_slots.excluded_runs > 0
                  ? `（当前有 ${data.exam_slots.excluded_runs} 份小卷或日常作业未计入整卷题位）`
                  : ''}
              </p>
            ) : (
              <>
                <div className={styles.slotSummaryBar}>
                  <span>纳入整卷 <strong>{data.exam_slots.included_exams}</strong> 场</span>
                  {(data.exam_slots.drill_runs ?? 0) > 0 && (
                    <span>专项练 <strong>{data.exam_slots.drill_runs}</strong> 份</span>
                  )}
                  {data.exam_slots.target_score !== null && (
                    <span>目标分 <strong>{formatNum(data.exam_slots.target_score)}</strong> 分</span>
                  )}
                  {data.exam_slots.recent_avg_score !== null && (
                    <span>近期均分 <strong>{formatNum(data.exam_slots.recent_avg_score)}</strong> 分</span>
                  )}
                  {data.exam_slots.gap_score !== null && (
                    <span>距目标差 <strong>{formatNum(data.exam_slots.gap_score)}</strong> 分</span>
                  )}
                  {data.exam_slots.included_exams > 0 && (
                    <span>场均非能力白丢 <strong>{formatNum(data.exam_slots.avg_recoverable_lost)}</strong> 分</span>
                  )}
                </div>
                <div className={styles.slotGrid}>
                  {data.exam_slots.zones.map((zone) => {
                    const advice = TIER_ADVICE[zone.tier]
                    const delta = zone.rate_delta
                    return (
                      <article
                        key={zone.zone}
                        className={`${styles.slotCard} ${zone.tier === 'stretch' ? styles.slotCardMuted : ''}`}
                      >
                        <div className={styles.slotHead}>
                          <span className={styles.slotLabel}>{zone.label}</span>
                          <span className={`${styles.slotAdvice} ${advice.className}`}>{advice.label}</span>
                        </div>
                        <div className={styles.slotScoreLine}>
                          <span className={styles.slotRate}>{formatNum(zone.score_rate)}%</span>
                          {delta !== null && delta !== undefined ? (
                            <span
                              className={
                                delta > 0 ? styles.deltaUp : delta < 0 ? styles.deltaDown : styles.deltaFlat
                              }
                            >
                              较此前 {delta > 0 ? `+${formatNum(delta)}` : formatNum(delta)}%
                            </span>
                          ) : (
                            <span>均失 {formatNum(zone.avg_lost)} / {formatNum(zone.avg_full)} 分</span>
                          )}
                        </div>
                        <div className={styles.slotMetaLine}>
                          <span>可抢 {formatNum(zone.recoverable_lost)} · 能力 {formatNum(zone.capability_lost)}</span>
                          <span>{STABILITY_LABEL[zone.stability]}</span>
                        </div>
                      </article>
                    )
                  })}
                </div>
                {showMatrixDetail && data.exam_matrix && (
                  <div className={styles.matrixCollapse}>
                    <ExamMatrixSection
                      matrix={data.exam_matrix}
                      effectiveStrengths={data.effective_strengths}
                      onOpenPhoto={(runId, title, page) => setViewer({ runId, title, page: page ?? 1 })}
                    />
                  </div>
                )}
                {(data.exam_slots.excluded_runs > 0 || data.exam_slots.unmatched_items > 0) && (
                  <p className={styles.mutedEmpty}>
                    <FileText size={12} aria-hidden style={{ display: 'inline', verticalAlign: '-2px', marginRight: 4 }} />
                    已自动隔离 {data.exam_slots.excluded_runs} 份日常作业/小卷
                    {data.exam_slots.unmatched_items > 0
                      ? `；另有 ${data.exam_slots.unmatched_items} 道非常规题号未归入题位`
                      : ''}
                    ，避免失真。
                  </p>
                )}
              </>
            )}
          </div>
        </>
      )}
      {viewer && (
        <OriginalPhotoViewer
          studentId={studentId}
          runId={viewer.runId}
          title={viewer.title}
          initialPage={viewer.page}
          onClose={() => setViewer(null)}
        />
      )}
    </section>
  )
}
