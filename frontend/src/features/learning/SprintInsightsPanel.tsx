// 模块职责：高三一对一数学老师的课前 10 分钟决策单（一页三区：态势与唯一题位诊断、优先突破与备料、上次教学闭环）。

'use client'

import {
  AlertCircle,
  ArrowRight,
  BookOpen,
  CheckSquare,
  ChevronDown,
  ChevronUp,
  FilePlus2,
  FileText,
  Plus,
  Sparkles,
} from 'lucide-react'
import { useRouter } from 'next/navigation'
import { useEffect, useState, type ReactNode } from 'react'

import type { TaskInput } from '@/lib/api/learning'
import {
  getSprintInsights,
  type BandKey,
  type BandMatrixRow,
  type HandoutBand,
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

export interface LatestExamBrief {
  score: number | null
  full: number
  rate: number | null
  targetRate: number
  validExamCount: number
  bestScore: number | null
  bestFull: number | null
  bestName: string | null
  latestName: string | null
}

export interface TaskLoopBrief {
  pendingCount: number
  overdueCount: number
  awaitingCount: number
  verifiedCount: number
  content: ReactNode
}

export interface HandoutPreset {
  bands: HandoutBand[]
  days?: number
  reason?: string
}

export interface SprintInsightsPanelProps {
  studentId: string
  studentName: string
  busy: boolean
  range?: SummaryRange
  onRangeChange?: (next: SummaryRange) => void
  latestSummary?: LatestExamBrief
  trendChart?: ReactNode
  taskLoop?: TaskLoopBrief
  onOpenMistakes: (filter: { pitfall?: string; topicId?: string }) => void
  onAddTaskWithPreset: (preset: Partial<TaskInput>) => void
  onAddTask?: () => void
  onOpenTasks?: () => void
  onOpenBriefing?: () => void
  onOpenHandout?: (preset?: HandoutPreset) => void
  onOpenGrading?: () => void
  onOpenExams?: () => void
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
  base: { label: '保底止血', className: styles.tagDanger },
  sprint: { label: '核心抢分', className: styles.tagWarn },
  stretch: { label: '战略暂缓', className: styles.tagMuted },
}

function bandActionMeta(row: BandMatrixRow): { label: string; className: string; fillClass: string } {
  if (row.highlight === 'progress') {
    return { label: '已稳 · 少重复', className: styles.tagGood, fillClass: styles.barGood }
  }
  if (row.highlight === 'cliff' && (row.band === 'subj_20' || row.band === 'subj_21')) {
    return { label: '主攻前两问', className: styles.tagWarn, fillClass: styles.barWarn }
  }
  if (row.highlight === 'cliff') {
    return { label: '断崖 · 优先抢分', className: styles.tagDanger, fillClass: styles.barDanger }
  }
  return { label: '守稳细节', className: styles.tagNeutral, fillClass: styles.barNeutral }
}

function defaultDueDate(): string {
  const due = new Date()
  due.setDate(due.getDate() + 7)
  return localDate(due)
}

function formatNum(value: number): string {
  return Number.isInteger(value) ? String(value) : value.toFixed(1)
}

function signedNum(value: number): string {
  return value > 0 ? `+${formatNum(value)}` : formatNum(value)
}

const BAND_TO_HANDOUT: Record<BandKey, HandoutBand> = {
  fill_1_8: 'fill_1_8',
  fill_9_12: 'fill_9_12',
  choice_13_16: 'choice_13_16',
  subj_17_19: 'subj_17_19',
  subj_20: 'subj_20_early',
  subj_21: 'subj_21_early',
}

const HANDOUT_BAND_LABEL: Record<HandoutBand, string> = {
  fill_1_8: '填空 1–8',
  fill_9_12: '填空 9–12',
  choice_13_16: '选择 13–16',
  subj_17_19: '解答 17–19',
  subj_20_early: '解答 20（前两问）',
  subj_21_early: '解答 21（前两问）',
}

const RANGE_LABEL: Record<SummaryRange, string> = {
  '30d': '近 30 天',
  '90d': '近 90 天',
  all: '全部周期',
}

export function SprintInsightsPanel({
  studentId,
  studentName,
  busy,
  range: controlledRange,
  onRangeChange,
  latestSummary,
  trendChart,
  taskLoop,
  onOpenMistakes,
  onAddTaskWithPreset,
  onAddTask,
  onOpenTasks,
  onOpenBriefing,
  onOpenHandout,
  onOpenGrading,
  onOpenExams,
}: SprintInsightsPanelProps) {
  const router = useRouter()
  const [internalRange, setInternalRange] = useState<SummaryRange>('90d')
  const range = controlledRange ?? internalRange
  const changeRange = (next: SummaryRange) => {
    if (onRangeChange) onRangeChange(next)
    else setInternalRange(next)
  }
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
          setState({ range, error: gradingErrorMessage(error, '课前学情加载失败，请刷新重试。') })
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
  const bandRows = data?.exam_matrix?.band_matrix ?? []
  const hasMatrixDetail = Boolean(data?.exam_matrix && data.exam_matrix.complete_exams.length > 0)
  const slotZones = data?.exam_slots.zones ?? []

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
    ? (showAllTopics ? data.topics : data.topics.slice(0, 4))
    : []

  const mistakeTotals = data?.mistake_totals ?? { todo: 0, corrected: 0, mastered: 0 }
  const pendingArchives = (data?.archive_index ?? []).filter(
    (row) => row.status === 'submitted' || (row.status === 'ready' && !row.published),
  )
  const reviewPlan = data?.review_plan ?? []

  const cliffBands = bandRows.filter((row) => row.highlight === 'cliff')
  const recommendedBands: HandoutBand[] = cliffBands.length > 0
    ? cliffBands.map((row) => BAND_TO_HANDOUT[row.band])
    : bandRows.length > 0
      ? [...bandRows]
          .sort((a, b) => a.aggregate_rate - b.aggregate_rate)
          .slice(0, 2)
          .map((row) => BAND_TO_HANDOUT[row.band])
      : ['fill_9_12', 'subj_20_early']
  const recommendedBandLabels = recommendedBands.map((band) => HANDOUT_BAND_LABEL[band])
  const recommendedDays = reviewPlan.length >= 4 ? 14 : 7

  return (
    <section className={styles.brief} aria-label="高三冲刺全口径分析">
      {/* ==================== 待处理原卷提醒条 ==================== */}
      {pendingArchives.length > 0 && (
        <div className={styles.pendingBanner} role="region" aria-label="待处理原卷提醒">
          <div className={styles.pendingInfo}>
            <AlertCircle size={16} aria-hidden className={styles.pendingIcon} />
            <span>
              有 <strong>{pendingArchives.length}</strong> 份原卷待处理：
              {pendingArchives.slice(0, 3).map((row) => (
                <span key={row.run_id} className={styles.pendingChip}>
                  {row.title}（{row.status === 'submitted' ? '待批改' : '待核对'}）
                </span>
              ))}
              {pendingArchives.length > 3 && ` 等 ${pendingArchives.length} 份`}
            </span>
          </div>
          {onOpenGrading && (
            <button type="button" className={styles.pendingBtn} onClick={onOpenGrading}>
              立即处理
              <ArrowRight size={13} aria-hidden />
            </button>
          )}
        </div>
      )}

      {/* ==================== 第一区：态势一眼看清 ==================== */}
      <div className={styles.zone1Grid}>
        {/* 左卡：总分走势与目标 */}
        <article className={styles.card}>
          <div className={styles.cardHead}>
            <div>
              <h2 className={styles.cardTitle}>总分走势与目标</h2>
              {latestSummary && latestSummary.score !== null ? (
                <div className={styles.scoreLine}>
                  <span className={styles.bigScore}>{formatNum(latestSummary.score)}</span>
                  <span className={styles.scoreUnit}>/ {formatNum(latestSummary.full)} 分</span>
                  <span className={styles.scoreMeta}>
                    目标 {formatNum(latestSummary.targetRate)}% · {RANGE_LABEL[range]}
                  </span>
                </div>
              ) : (
                <p className={styles.mutedText}>
                  {latestSummary && latestSummary.validExamCount === 0
                    ? '录入有效完整试卷后显示总分走势'
                    : '最近考试暂未出分'}
                </p>
              )}
            </div>
            {deltaSummary ? (
              <span className={styles.deltaPill}>
                本周期完整卷 · 较首场 {deltaSummary.first_name}{' '}
                <strong>{signedNum(deltaSummary.total_delta)}</strong> 分
                （客观 {signedNum(deltaSummary.objective_delta)} / 解答 {signedNum(deltaSummary.subjective_delta)}）
              </span>
            ) : onOpenExams ? (
              <button type="button" className={styles.textLink} onClick={onOpenExams}>
                考试记录
                <ArrowRight size={13} aria-hidden />
              </button>
            ) : null}
          </div>

          {trendChart ? (
            <div className={styles.embeddedChart}>{trendChart}</div>
          ) : (
            <p className={styles.notice}>暂无可绘制的考试成绩走势。</p>
          )}
        </article>

        {/* 右卡：唯一一套题位诊断与失分结构 */}
        <article className={styles.card}>
          <div className={styles.cardHead}>
            <div className={styles.titleStack}>
              <h2 className={styles.cardTitle}>题位诊断与失分结构</h2>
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
                  onClick={() => changeRange(value)}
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
            <p className={styles.notice} role="status">正在加载题位诊断…</p>
          ) : !data || data.judged === 0 ? (
            <p className={styles.notice}>
              当前周期还没有已发布的作业或已确认入档的正式考试逐题批改结果。
            </p>
          ) : (
            <>
              {bandRows.length > 0 ? (
                <div className={styles.bandList}>
                  {bandRows.map((row) => {
                    const meta = bandActionMeta(row)
                    const pct = Math.max(0, Math.min(100, row.aggregate_rate))
                    return (
                      <div key={row.band} className={styles.bandRow}>
                        <span className={styles.bandLabel}>{row.label}</span>
                        <div className={styles.bandTrack} aria-hidden>
                          <div className={`${styles.bandFill} ${meta.fillClass}`} style={{ width: `${pct}%` }} />
                        </div>
                        <span className={styles.bandRate}>{formatNum(row.aggregate_rate)}%</span>
                        <span className={`${styles.bandTag} ${meta.className}`}>{meta.label}</span>
                      </div>
                    )
                  })}
                </div>
              ) : slotZones.length > 0 ? (
                <div className={styles.bandList}>
                  {slotZones.map((zone) => {
                    const advice = TIER_ADVICE[zone.tier]
                    const pct = Math.max(0, Math.min(100, zone.score_rate))
                    const fillClass = zone.tier === 'base'
                      ? styles.barDanger
                      : zone.tier === 'sprint'
                        ? styles.barWarn
                        : styles.barMuted
                    return (
                      <div
                        key={zone.zone}
                        className={`${styles.bandRow} ${zone.tier === 'stretch' ? styles.bandRowMuted : ''}`}
                      >
                        <span className={styles.bandLabelWide}>{zone.label}</span>
                        <div className={styles.bandTrack} aria-hidden>
                          <div className={`${styles.bandFill} ${fillClass}`} style={{ width: `${pct}%` }} />
                        </div>
                        <span className={styles.bandRate}>
                          {formatNum(zone.score_rate)}%
                          {zone.rate_delta !== null && zone.rate_delta !== undefined && (
                            <span className={styles.inlineDelta}>
                              较此前 {zone.rate_delta > 0 ? `+${formatNum(zone.rate_delta)}` : formatNum(zone.rate_delta)}%
                            </span>
                          )}
                        </span>
                        <span className={`${styles.bandTag} ${advice.className}`}>{advice.label}</span>
                      </div>
                    )
                  })}
                </div>
              ) : (
                <p className={styles.notice}>
                  确认一场满分 ≥ 100 分的整卷模考后，自动生成上海六题段诊断条。
                </p>
              )}

              {/* 底部合并：失分性质双拆 + 明细折叠入口 */}
              <div className={styles.splitBox}>
                <div className={styles.splitLegend}>
                  <span>
                    <i className={`${styles.legendDot} ${styles.dotRecoverable}`} aria-hidden />
                    可快速抢回 <strong>{data.loss_split.recoverable_count}</strong> 题
                    {data.loss_split.recoverable_lost > 0 ? `（失 ${formatNum(data.loss_split.recoverable_lost)} 分）` : ''}
                  </span>
                  <span>
                    <i className={`${styles.legendDot} ${styles.dotCapability}`} aria-hidden />
                    能力卡点 <strong>{data.loss_split.capability_count}</strong> 题
                    {data.loss_split.capability_lost > 0 ? `（失 ${formatNum(data.loss_split.capability_lost)} 分）` : ''}
                  </span>
                </div>
                <div className={styles.stackedTrack} aria-hidden>
                  <div className={styles.stackedRec} style={{ width: `${recPct}%` }} />
                  <div className={styles.stackedCap} style={{ width: `${capPct}%` }} />
                </div>
                <div className={styles.zone1Foot}>
                  <span className={styles.mutedText}>
                    共判 {data.judged} 题 · 全对率 {Math.round((data.correct / data.judged) * 100)}%
                  </span>
                  <div className={styles.footActions}>
                    {hasMatrixDetail && (
                      <button
                        type="button"
                        className={styles.subtleBtn}
                        aria-expanded={showMatrixDetail}
                        onClick={() => setShowMatrixDetail((prev) => !prev)}
                      >
                        {showMatrixDetail ? <ChevronUp size={13} aria-hidden /> : <ChevronDown size={13} aria-hidden />}
                        {showMatrixDetail ? '收起历次 6 题段明细' : '展开历次 6 题段明细'}
                      </button>
                    )}
                    {onOpenBriefing && (
                      <button type="button" className={styles.textLink} onClick={onOpenBriefing}>
                        完整简报
                        <ArrowRight size={13} aria-hidden />
                      </button>
                    )}
                  </div>
                </div>
              </div>
            </>
          )}
        </article>
      </div>

      {/* 按需展开的历次 6 题段明细表 */}
      {showMatrixDetail && data?.exam_matrix && (
        <div className={styles.card}>
          <ExamMatrixSection
            matrix={data.exam_matrix}
            effectiveStrengths={data.effective_strengths}
            onOpenPhoto={(runId, title, page) => setViewer({ runId, title, page: page ?? 1 })}
          />
        </div>
      )}

      {/* ==================== 第二区：本节优先抓什么与课前备料 ==================== */}
      {data && data.judged > 0 && (
        <div className={styles.zone2Grid}>
          {/* 左卡：优先突破知识点 Top 4 */}
          <article className={styles.card}>
            <div className={styles.cardHead}>
              <h2 className={styles.cardTitle}>本节优先突破（选 1–3 个联动出题）</h2>
              <div className={styles.actionBar}>
                <span className={styles.mutedText}>已选 {selectedTopics.length} / 3</span>
                <button
                  type="button"
                  className={styles.primaryAction}
                  disabled={busy || selectedTopics.length === 0}
                  onClick={handleJumpToComposer}
                >
                  <Sparkles size={13} aria-hidden />
                  去智能组卷
                </button>
                <button
                  type="button"
                  className={styles.secondaryAction}
                  disabled={busy || selectedTopics.length === 0}
                  onClick={handleCreatePresetTask}
                >
                  <CheckSquare size={13} aria-hidden />
                  建跟进任务
                </button>
              </div>
            </div>

            {data.topics.length === 0 ? (
              <p className={styles.mutedText}>暂无可归类的薄弱知识点。</p>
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
                            {topic.chapter && <span className={styles.chapterText}>{topic.chapter.name}</span>}
                          </div>
                        </div>
                        <div className={styles.topicRight}>
                          <span>错 {topic.wrong}/{topic.total}</span>
                          {topic.lost_points > 0 && (
                            <span className={styles.lostBadge}>失 {formatNum(topic.lost_points)} 分</span>
                          )}
                        </div>
                      </div>
                    )
                  })}
                </div>
                {data.topics.length > 4 && (
                  <button
                    type="button"
                    className={styles.subtleBtn}
                    onClick={() => setShowAllTopics((prev) => !prev)}
                  >
                    {showAllTopics ? '收起知识点列表' : `展开全部 ${data.topics.length} 个知识点`}
                  </button>
                )}
              </>
            )}
          </article>

          {/* 右卡：高频白丢分红线 + 课前快捷备料 */}
          <article className={styles.card}>
            <div className={styles.cardHead}>
              <h2 className={styles.cardTitle}>高频易错红线</h2>
              <span className={styles.mutedText}>点击直接看原题</span>
            </div>

            {data.pitfalls.length === 0 ? (
              <p className={styles.mutedText}>暂无高频易错点记录。</p>
            ) : (
              <ul className={styles.pitfallList}>
                {data.pitfalls.slice(0, 3).map((pitfall) => (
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
                        <span>{pitfall.count} 次</span>
                      </span>
                    </button>
                  </li>
                ))}
              </ul>
            )}

            <div className={styles.prepSection}>
              <h3 className={styles.prepTitle}>课前快捷备料</h3>
              <p className={styles.mutedText}>
                讲义将自动预选：{recommendedBandLabels.join('、')}（{recommendedDays} 天）
              </p>
              <div className={styles.prepGrid}>
                {onOpenHandout && (
                  <button
                    type="button"
                    className={styles.prepBtnPrimary}
                    onClick={() => onOpenHandout({
                      bands: recommendedBands,
                      days: recommendedDays,
                      reason: `已按课前诊断自动预选：${recommendedBandLabels.join('、')}`,
                    })}
                  >
                    <FilePlus2 size={14} aria-hidden />
                    按当前短板生成专项讲义
                  </button>
                )}
                <button type="button" className={styles.prepBtn} onClick={() => onOpenMistakes({})}>
                  <BookOpen size={14} aria-hidden />
                  去错题本出重做卷
                </button>
              </div>
            </div>
          </article>
        </div>
      )}

      {/* ==================== 第三区：上次教学闭环与复测验收 ==================== */}
      {taskLoop && (
        <article className={styles.card}>
          <div className={styles.cardHead}>
            <div className={styles.loopHead}>
              <h2 className={styles.cardTitle}>上次教学闭环与复测验收</h2>
              <div className={styles.pillRow}>
                <span className={`${styles.loopPill} ${mistakeTotals.todo > 0 ? styles.tagDanger : styles.tagNeutral}`}>
                  累计待重做 {mistakeTotals.todo}
                </span>
                <span className={`${styles.loopPill} ${mistakeTotals.corrected > 0 ? styles.tagWarn : styles.tagNeutral}`}>
                  累计待复验 {mistakeTotals.corrected}
                </span>
                <span className={`${styles.loopPill} ${styles.tagGood}`}>
                  累计已攻克 {mistakeTotals.mastered}
                </span>
                <span className={`${styles.loopPill} ${taskLoop.overdueCount > 0 ? styles.tagDanger : styles.tagNeutral}`}>
                  逾期任务 {taskLoop.overdueCount}
                </span>
                <span className={`${styles.loopPill} ${styles.tagNeutral}`}>
                  待办 {taskLoop.pendingCount}
                </span>
              </div>
            </div>
            <div className={styles.footActions}>
              {onAddTask && (
                <button type="button" className={styles.subtleBtn} disabled={busy} onClick={onAddTask}>
                  <Plus size={13} aria-hidden />
                  新建任务
                </button>
              )}
              <button type="button" className={styles.textLink} onClick={() => onOpenMistakes({})}>
                错题销账
                <ArrowRight size={13} aria-hidden />
              </button>
              {onOpenTasks && (
                <button type="button" className={styles.textLink} onClick={onOpenTasks}>
                  全部任务
                  <ArrowRight size={13} aria-hidden />
                </button>
              )}
            </div>
          </div>

          {reviewPlan.length > 0 && (
            <div className={styles.planBox} aria-label="两周复测过关标准">
              <div className={styles.planHead}>
                <span className={styles.planTitle}>两周复测过关标准</span>
                {onOpenBriefing && (
                  <button type="button" className={styles.textLink} onClick={onOpenBriefing}>
                    去编辑复测表
                    <ArrowRight size={12} aria-hidden />
                  </button>
                )}
              </div>
              <ul className={styles.planList}>
                {reviewPlan.map((row, idx) => (
                  <li key={`${row.period}-${idx}`} className={styles.planRow}>
                    <span className={styles.planPeriod}>{row.period}</span>
                    <span className={styles.planTasks}>{row.tasks}</span>
                    <span className={styles.planTarget}>过关：{row.target}</span>
                  </li>
                ))}
              </ul>
            </div>
          )}

          {taskLoop.content}
        </article>
      )}

      {data && data.exam_slots.excluded_runs > 0 && (
        <p className={styles.footnote}>
          <FileText size={12} aria-hidden style={{ display: 'inline', verticalAlign: '-2px', marginRight: 4 }} />
          统计已自动隔离 {data.exam_slots.excluded_runs} 份局部参考卷或平时小练，避免拉偏总分与题位判断。
        </p>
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
