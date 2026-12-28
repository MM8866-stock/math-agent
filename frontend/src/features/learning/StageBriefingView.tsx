// 模块职责：对标多页报告的高三阶段学情复盘简报（分项结构、上海六题段矩阵、有效方法、两周复测过关表与原卷索引）。

'use client'

import { ArrowLeft, Plus, Printer, Save, Sparkles, Trash2 } from 'lucide-react'
import { useEffect, useState } from 'react'
import { toast } from 'sonner'

import type { Student, Task } from '@/lib/api/learning'
import {
  getSprintInsights,
  saveReviewPlan,
  type ReviewPlanRow,
  type SprintInsights,
  type SummaryRange,
} from '@/lib/api/learningGrading'

import { localDate } from './analysis'
import { ExamMatrixSection } from './ExamMatrixSection'
import { gradingErrorMessage } from './GradingTypes'
import { OriginalPhotoViewer } from './OriginalPhotoViewer'
import styles from './StageBriefingView.module.css'

export interface StageBriefingViewProps {
  student: Student
  tasks: Task[]
  reviewCorrect: number
  reviewTotal: number
  verifiedCount: number
  onBack: () => void
}

const RANGES: readonly [SummaryRange, string][] = [
  ['30d', '近 30 天'],
  ['90d', '近 90 天'],
  ['all', '全部'],
]

function buildDefaultReviewPlan(data: SprintInsights): ReviewPlanRow[] {
  const weakBands = [...(data.exam_matrix?.band_matrix ?? [])]
    .sort((a, b) => a.aggregate_rate - b.aggregate_rate)
    .slice(0, 2)
    .map((b) => b.label)
  const focusLabel = weakBands.length > 0 ? weakBands.join('、') : '近期高频错题'
  return [
    { period: '第 1–4 天', tasks: `重做 ${focusLabel} 对应顽固错题（换数变式 4–6 题）`, target: '遮答案独立做对，4 题至少对 3 题' },
    { period: '第 5–7 天', tasks: '完成 1 次专项限时小测并复查错因与步骤', target: '明确端点取舍与关键条件转化' },
    { period: '第 8–12 天', tasks: '轮换解答题前两问隔日重做', target: '独立写出约束、代回与结论' },
    { period: '第 13–14 天', tasks: '未见过的同类综合题限时演练与复盘', target: '基础题零失误，重点题段稳步得分' },
  ]
}

export function StageBriefingView({
  student,
  tasks,
  reviewCorrect,
  reviewTotal,
  verifiedCount,
  onBack,
}: StageBriefingViewProps) {
  const [range, setRange] = useState<SummaryRange>('90d')
  const [state, setState] = useState<{ data?: SprintInsights; error?: string }>({})
  const [comment, setComment] = useState('')
  const [planRows, setPlanRows] = useState<ReviewPlanRow[]>([])
  const [planInit, setPlanInit] = useState(false)
  const [savingPlan, setSavingPlan] = useState(false)
  const [viewer, setViewer] = useState<{ runId: string; title: string; page?: number; pageRoles?: string[] | null } | null>(null)

  useEffect(() => {
    const controller = new AbortController()
    getSprintInsights(student.id, range, controller.signal)
      .then((data) => {
        if (controller.signal.aborted) return
        setState({ data })
        if (!planInit) {
          setPlanRows(data.review_plan ?? [])
          setPlanInit(true)
        }
      })
      .catch((error) => {
        if (!controller.signal.aborted) {
          setState({ error: gradingErrorMessage(error, '加载阶段复盘简报失败，请稍后重试。') })
        }
      })
    return () => controller.abort()
  }, [student.id, range, planInit])

  async function handleSavePlan() {
    if (savingPlan) return
    const cleaned = planRows.filter((row) => row.period.trim() && row.tasks.trim() && row.target.trim())
    setSavingPlan(true)
    try {
      const saved = await saveReviewPlan(student.id, cleaned)
      setPlanRows(saved)
      toast.success('两周复测过关标准表已保存')
    } catch (error) {
      toast.error(gradingErrorMessage(error, '保存复测过关表失败，请重试'))
    } finally {
      setSavingPlan(false)
    }
  }

  const data = state.data
  const positiveTopics = data ? data.topics.filter((t) => t.status === 'improving' || t.status === 'stable').slice(0, 6) : []
  const topFocusTopics = data ? data.topics.filter((t) => t.status === 'stubborn' || t.status === 'emerging').slice(0, 3) : []
  const pendingTasks = tasks.filter((t) => t.status !== 'verified').slice(0, 5)
  const masteredCount = data?.mistake_totals?.mastered ?? 0
  const openMistakes = (data?.mistake_totals?.todo ?? 0) + (data?.mistake_totals?.corrected ?? 0)
  const archiveIndex = data?.archive_index ?? []

  return (
    <div className={styles.stack}>
      <div className={`${styles.toolbar} ${styles.noPrint}`}>
        <button type="button" className={styles.secondaryBtn} onClick={onBack}>
          <ArrowLeft size={14} aria-hidden />
          返回学情总览
        </button>
        <div className={styles.controls}>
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
          <button
            type="button"
            className={styles.primaryBtn}
            disabled={!data}
            onClick={() => window.print()}
          >
            <Printer size={14} aria-hidden />
            打印 / 另存为 PDF
          </button>
        </div>
      </div>

      {state.error ? (
        <p role="alert" className={styles.muted}>{state.error}</p>
      ) : !data ? (
        <p role="status" className={styles.muted}>正在生成阶段复盘简报…</p>
      ) : (
        <article className={styles.sheet} aria-label={`${student.name}阶段家校复盘简报`}>
          <header className={styles.header}>
            <div>
              <h2 className={styles.title}>{student.name} · 阶段学情复盘简报</h2>
              <p className={styles.meta}>
                {[student.school, student.class_name, student.term].filter(Boolean).join(' · ')}
                {` · 统计周期：${RANGES.find(([v]) => v === range)?.[1]}（融合 ${data.sources.exam_runs} 场考试 + ${data.sources.work_runs} 份作业）`}
              </p>
            </div>
            <p className={styles.meta}>生成日期：{localDate()}</p>
          </header>

          <section className={styles.section}>
            <h3 className={styles.sectionTitle}>一、目标分、分项结构与上海六题段矩阵</h3>
            <div className={styles.kpiGrid}>
              <div className={styles.kpiBox}>
                <span className={styles.kpiLabel}>目标得分率</span>
                <strong className={styles.kpiValue}>{student.target_rate}%</strong>
              </div>
              <div className={styles.kpiBox}>
                <span className={styles.kpiLabel}>周期全对率</span>
                <strong className={styles.kpiValue}>
                  {data.judged > 0 ? `${Math.round((data.correct / data.judged) * 100)}%` : '暂无'}
                </strong>
              </div>
              <div className={styles.kpiBox}>
                <span className={styles.kpiLabel}>整卷近期均分 / 目标</span>
                <strong className={styles.kpiValue}>
                  {data.exam_slots.recent_avg_score !== null && data.exam_slots.target_score !== null
                    ? `${data.exam_slots.recent_avg_score} / ${data.exam_slots.target_score}`
                    : '待录整卷'}
                </strong>
              </div>
              <div className={styles.kpiBox}>
                <span className={styles.kpiLabel}>距离目标缺口</span>
                <strong className={styles.kpiValue}>
                  {data.exam_slots.gap_score !== null ? `${data.exam_slots.gap_score} 分` : '—'}
                </strong>
              </div>
            </div>
            {data.exam_matrix && (
              <ExamMatrixSection
                matrix={data.exam_matrix}
                effectiveStrengths={data.effective_strengths}
                onOpenPhoto={(runId, title, page) => setViewer({ runId, title, page: page ?? 1 })}
              />
            )}
          </section>

          <section className={styles.section}>
            <h3 className={`${styles.sectionTitle} ${styles.sectionTitleGreen}`}>二、本阶段已攻克与正向进展</h3>
            <div className={styles.kpiGrid}>
              <div className={styles.kpiBox}>
                <span className={styles.kpiLabel}>已复验攻克错题</span>
                <strong className={styles.kpiValue}>{masteredCount} 题</strong>
              </div>
              <div className={styles.kpiBox}>
                <span className={styles.kpiLabel}>已完成任务复查</span>
                <strong className={styles.kpiValue}>{verifiedCount} 项</strong>
              </div>
              <div className={styles.kpiBox}>
                <span className={styles.kpiLabel}>任务复查正确率</span>
                <strong className={styles.kpiValue}>
                  {reviewTotal > 0 ? `${Math.round((reviewCorrect / reviewTotal) * 100)}%` : '暂无'}
                </strong>
              </div>
            </div>
            {positiveTopics.length > 0 ? (
              <div className={styles.chipRow}>
                {positiveTopics.map((topic) => (
                  <span key={topic.id ?? `pos:${topic.name}`} className={styles.chipGreen}>
                    {topic.name}（{topic.status === 'improving' ? '正在好转' : '已稳住'}）
                  </span>
                ))}
              </div>
            ) : (
              <p className={styles.muted}>继续保持每周重做与复验，系统会自动记录转好与稳住的板块。</p>
            )}
          </section>

          <section className={styles.section}>
            <h3 className={styles.sectionTitle}>三、当前仅剩的 Top 3 提分重点</h3>
            <p className={styles.meta}>
              可快速抢回（计算 / 审题 / 步骤）{data.loss_split.recoverable_count} 题
              {data.loss_split.recoverable_lost > 0 ? `（失 ${data.loss_split.recoverable_lost} 分）` : ''}
              {' · '}能力卡点（概念 / 方法 / 未作答）{data.loss_split.capability_count} 题
              {' · '}尚待消化错题 {openMistakes} 题
            </p>
            {topFocusTopics.length > 0 ? (
              <ul className={styles.bulletList}>
                {topFocusTopics.map((topic) => (
                  <li key={topic.id ?? `focus:${topic.name}`}>
                    <strong>{topic.name}</strong>
                    {topic.chapter ? `（${topic.chapter.name}）` : ''}：累计错 {topic.wrong}/{topic.total} 题，近 14 天错 {topic.recent_wrong} 题
                    {topic.lost_points > 0 ? `，关联失分 ${topic.lost_points} 分` : ''}。
                  </li>
                ))}
              </ul>
            ) : (
              <p className={styles.muted}>当前没有顽固反复或近期新发的薄弱知识点。</p>
            )}
            {data.pitfalls.length > 0 && (
              <div className={styles.chipRow}>
                {data.pitfalls.slice(0, 4).map((p) => (
                  <span key={p.id ?? p.name} className={styles.chipWarn}>
                    高频易错：{p.name}（{p.count} 次）
                  </span>
                ))}
              </div>
            )}
          </section>

          <section className={styles.section}>
            <h3 className={`${styles.sectionTitle} ${styles.sectionTitleBlue}`}>四、两周复测过关标准表</h3>
            <div className={styles.noPrint} style={{ display: 'flex', flexWrap: 'wrap', gap: 8 }}>
              <button
                type="button"
                className={styles.secondaryBtn}
                onClick={() => setPlanRows(buildDefaultReviewPlan(data))}
              >
                <Sparkles size={13} aria-hidden />一键填入短板复测初稿
              </button>
              <button
                type="button"
                className={styles.secondaryBtn}
                onClick={() => setPlanRows((prev) => [...prev, { period: '新增阶段', tasks: '', target: '' }])}
              >
                <Plus size={13} aria-hidden />新增一行
              </button>
              <button
                type="button"
                className={styles.primaryBtn}
                disabled={savingPlan}
                onClick={() => void handleSavePlan()}
              >
                <Save size={13} aria-hidden />{savingPlan ? '正在保存…' : '保存复测表'}
              </button>
            </div>
            {planRows.length === 0 ? (
              <p className={styles.muted}>尚未设置两周复测过关标准表，可点击上方“一键填入短板复测初稿”。</p>
            ) : (
              <div style={{ overflowX: 'auto' }}>
                <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 12.5 }}>
                  <thead>
                    <tr style={{ background: '#faf8f4' }}>
                      <th style={{ padding: '7px 9px', border: '1px solid #ebe5dc', textAlign: 'left', width: 110 }}>时间</th>
                      <th style={{ padding: '7px 9px', border: '1px solid #ebe5dc', textAlign: 'left' }}>训练任务</th>
                      <th style={{ padding: '7px 9px', border: '1px solid #ebe5dc', textAlign: 'left' }}>过关标准</th>
                      <th className={styles.noPrint} style={{ padding: '7px 9px', border: '1px solid #ebe5dc', width: 52 }}>操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    {planRows.map((row, idx) => (
                      <tr key={idx}>
                        <td style={{ padding: '6px 8px', border: '1px solid #ebe5dc' }}>
                          <span className={styles.noPrint}>
                            <input
                              aria-label={`第 ${idx + 1} 行时间`}
                              value={row.period}
                              onChange={(e) => setPlanRows((prev) => prev.map((r, i) => (i === idx ? { ...r, period: e.target.value } : r)))}
                              style={{ width: '100%', border: '1px solid #ded6c9', borderRadius: 6, padding: '4px 6px', fontSize: 12 }}
                            />
                          </span>
                          <span className={styles.printOnlyNote} style={{ background: 'none', border: 'none', padding: 0 }}>{row.period}</span>
                        </td>
                        <td style={{ padding: '6px 8px', border: '1px solid #ebe5dc' }}>
                          <span className={styles.noPrint}>
                            <input
                              aria-label={`第 ${idx + 1} 行任务`}
                              value={row.tasks}
                              onChange={(e) => setPlanRows((prev) => prev.map((r, i) => (i === idx ? { ...r, tasks: e.target.value } : r)))}
                              style={{ width: '100%', border: '1px solid #ded6c9', borderRadius: 6, padding: '4px 6px', fontSize: 12 }}
                            />
                          </span>
                          <span className={styles.printOnlyNote} style={{ background: 'none', border: 'none', padding: 0 }}>{row.tasks}</span>
                        </td>
                        <td style={{ padding: '6px 8px', border: '1px solid #ebe5dc' }}>
                          <span className={styles.noPrint}>
                            <input
                              aria-label={`第 ${idx + 1} 行标准`}
                              value={row.target}
                              onChange={(e) => setPlanRows((prev) => prev.map((r, i) => (i === idx ? { ...r, target: e.target.value } : r)))}
                              style={{ width: '100%', border: '1px solid #ded6c9', borderRadius: 6, padding: '4px 6px', fontSize: 12 }}
                            />
                          </span>
                          <span className={styles.printOnlyNote} style={{ background: 'none', border: 'none', padding: 0 }}>{row.target}</span>
                        </td>
                        <td className={styles.noPrint} style={{ padding: '6px 8px', border: '1px solid #ebe5dc', textAlign: 'center' }}>
                          <button
                            type="button"
                            aria-label={`删除第 ${idx + 1} 行`}
                            onClick={() => setPlanRows((prev) => prev.filter((_, i) => i !== idx))}
                            style={{ border: 'none', background: 'none', cursor: 'pointer', color: '#c94736' }}
                          >
                            <Trash2 size={13} aria-hidden />
                          </button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>

          <section className={styles.section}>
            <h3 className={`${styles.sectionTitle} ${styles.sectionTitleBlue}`}>五、下阶段安排与老师评语</h3>
            {pendingTasks.length > 0 ? (
              <ul className={styles.bulletList}>
                {pendingTasks.map((task) => (
                  <li key={task.id}>
                    {task.title}{task.due_date ? `（截止 ${task.due_date}）` : ''}
                  </li>
                ))}
              </ul>
            ) : (
              <p className={styles.muted}>暂无待办任务，可在学情总览勾选薄弱知识点快速安排下周练习。</p>
            )}
            <div className={styles.noPrint}>
              <textarea
                className={styles.textarea}
                value={comment}
                onChange={(e) => setComment(e.target.value)}
                placeholder="可选：补充一句老师给学生与家长的阶段鼓励或配合提醒（打印时自动排版进正文）…"
                aria-label="老师阶段评语"
              />
            </div>
            {comment.trim() && <p className={styles.printOnlyNote}>{comment.trim()}</p>}
          </section>

          {archiveIndex.length > 0 && (
            <section className={styles.section}>
              <h3 className={`${styles.sectionTitle} ${styles.sectionTitleGreen}`}>六、历次原卷档案索引</h3>
              <div style={{ overflowX: 'auto' }}>
                <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 12 }}>
                  <thead>
                    <tr style={{ background: '#faf8f4' }}>
                      <th style={{ padding: '6px 8px', border: '1px solid #ebe5dc', textAlign: 'left' }}>日期</th>
                      <th style={{ padding: '6px 8px', border: '1px solid #ebe5dc', textAlign: 'left' }}>试卷 / 材料</th>
                      <th style={{ padding: '6px 8px', border: '1px solid #ebe5dc', textAlign: 'left' }}>类型 / 完整度</th>
                      <th style={{ padding: '6px 8px', border: '1px solid #ebe5dc', textAlign: 'right' }}>页数</th>
                      <th className={styles.noPrint} style={{ padding: '6px 8px', border: '1px solid #ebe5dc', textAlign: 'center' }}>原图</th>
                    </tr>
                  </thead>
                  <tbody>
                    {archiveIndex.map((row) => (
                      <tr key={row.run_id}>
                        <td style={{ padding: '6px 8px', border: '1px solid #ebe5dc', whiteSpace: 'nowrap' }}>
                          {row.date}{row.date_estimated ? '（推定）' : ''}
                        </td>
                        <td style={{ padding: '6px 8px', border: '1px solid #ebe5dc' }}>{row.title}</td>
                        <td style={{ padding: '6px 8px', border: '1px solid #ebe5dc', whiteSpace: 'nowrap' }}>
                          {row.kind_label} · {row.completeness === 'partial_reference' ? '局部参考' : '完整卷'}
                        </td>
                        <td style={{ padding: '6px 8px', border: '1px solid #ebe5dc', textAlign: 'right' }}>{row.page_count}</td>
                        <td className={styles.noPrint} style={{ padding: '6px 8px', border: '1px solid #ebe5dc', textAlign: 'center' }}>
                          {row.has_photos ? (
                            <button
                              type="button"
                              className={styles.secondaryBtn}
                              style={{ padding: '3px 8px', fontSize: 11.5 }}
                              onClick={() => setViewer({
                                runId: row.run_id, title: row.title, page: 1, pageRoles: row.page_roles,
                              })}
                            >
                              查看原图
                            </button>
                          ) : (
                            <span className={styles.muted}>无原图</span>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>
          )}
        </article>
      )}
      {viewer && (
        <OriginalPhotoViewer
          studentId={student.id}
          runId={viewer.runId}
          title={viewer.title}
          initialPage={viewer.page}
          pageRoles={viewer.pageRoles}
          onClose={() => setViewer(null)}
        />
      )}
    </div>
  )
}
