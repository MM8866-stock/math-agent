// 模块职责：周期性家校复盘简报（1–2 页 A4 可打印 PDF），汇总成绩目标、已攻克成果、Top 3 重点与下阶段安排。

'use client'

import { ArrowLeft, Printer } from 'lucide-react'
import { useEffect, useState } from 'react'

import type { Student, Task } from '@/lib/api/learning'
import {
  getSprintInsights,
  type SprintInsights,
  type SummaryRange,
} from '@/lib/api/learningGrading'

import { localDate } from './analysis'
import { gradingErrorMessage } from './GradingTypes'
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

export function StageBriefingView({
  student,
  tasks,
  reviewCorrect,
  reviewTotal,
  verifiedCount,
  onBack,
}: StageBriefingViewProps) {
  const [range, setRange] = useState<SummaryRange>('30d')
  const [state, setState] = useState<{ data?: SprintInsights; error?: string }>({})
  const [comment, setComment] = useState('')

  useEffect(() => {
    const controller = new AbortController()
    getSprintInsights(student.id, range, controller.signal)
      .then((data) => {
        if (!controller.signal.aborted) setState({ data })
      })
      .catch((error) => {
        if (!controller.signal.aborted) {
          setState({ error: gradingErrorMessage(error, '加载阶段复盘简报失败，请稍后重试。') })
        }
      })
    return () => controller.abort()
  }, [student.id, range])

  const data = state.data
  const positiveTopics = data ? data.topics.filter((t) => t.status === 'improving' || t.status === 'stable').slice(0, 6) : []
  const topFocusTopics = data ? data.topics.filter((t) => t.status === 'stubborn' || t.status === 'emerging').slice(0, 3) : []
  const pendingTasks = tasks.filter((t) => t.status !== 'verified').slice(0, 5)
  const masteredCount = data?.mistake_totals?.mastered ?? 0
  const openMistakes = (data?.mistake_totals?.todo ?? 0) + (data?.mistake_totals?.corrected ?? 0)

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
            <h3 className={styles.sectionTitle}>一、目标分与阶段整体表现</h3>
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
            <h3 className={`${styles.sectionTitle} ${styles.sectionTitleBlue}`}>四、下阶段安排与老师评语</h3>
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
        </article>
      )}
    </div>
  )
}
