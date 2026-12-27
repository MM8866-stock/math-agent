// 模块职责：1 页纸个人考前避坑清单视图（Top 5 易错红线、正向得分点与老师定稿的考场时间取舍备忘）。

'use client'

import { ArrowLeft, Printer, Save, Sparkles } from 'lucide-react'
import { useEffect, useMemo, useState } from 'react'
import { toast } from 'sonner'

import {
  getSprintInsights,
  saveSprintNote,
  type SprintInsights,
  type SummaryRange,
} from '@/lib/api/learningGrading'

import { localDate } from './analysis'
import { ERROR_CAUSES, ERROR_CAUSE_LABEL, GradingMathText, gradingErrorMessage } from './GradingTypes'
import styles from './PreExamCheatSheetView.module.css'

export interface PreExamCheatSheetViewProps {
  studentId: string
  studentName: string
  targetRate: number
  onBack: () => void
}

const RANGES: readonly [SummaryRange, string][] = [
  ['30d', '近 30 天'],
  ['90d', '近 90 天'],
  ['all', '全部'],
]

function buildDraftNote(data: SprintInsights, targetRate: number): string {
  const lines: string[] = [
    `目标得分率 ${targetRate}%${data.exam_slots.target_score !== null ? `（折合整卷约 ${data.exam_slots.target_score} 分）` : ''}。`,
    '1. 基础选填（1–8、13–14）控制在 22 分钟内，落笔前复查定义域、符号与端点取等。',
    '2. 中档选填（9–10、15）与核心解答（17–19）稳拿步骤分，单题卡壳超 5 分钟先标记跳过。',
  ]
  if (data.exam_slots.avg_recoverable_lost > 0) {
    lines.push(`3. 近期整卷场均非能力白丢约 ${data.exam_slots.avg_recoverable_lost} 分，交卷前务必留出 8 分钟回查计算与抄写。`)
  } else {
    lines.push('3. 交卷前留出 8 分钟回查选择题涂卡、填空题化简与解答题关键步骤。')
  }
  return lines.join('\n')
}

export function PreExamCheatSheetView({
  studentId,
  studentName,
  targetRate,
  onBack,
}: PreExamCheatSheetViewProps) {
  const [range, setRange] = useState<SummaryRange>('90d')
  const [state, setState] = useState<{ data?: SprintInsights; error?: string }>({})
  const [hiddenKeys, setHiddenKeys] = useState<string[]>([])
  const [noteDraft, setNoteDraft] = useState('')
  const [noteShared, setNoteShared] = useState(false)
  const [noteInitialized, setNoteInitialized] = useState(false)
  const [savingNote, setSavingNote] = useState(false)

  useEffect(() => {
    const controller = new AbortController()
    getSprintInsights(studentId, range, controller.signal)
      .then((data) => {
        if (controller.signal.aborted) return
        setState({ data })
        if (!noteInitialized) {
          setNoteDraft(data.sprint_note ?? '')
          setNoteShared(Boolean(data.sprint_note_shared))
          setNoteInitialized(true)
        }
      })
      .catch((error) => {
        if (!controller.signal.aborted) {
          setState({ error: gradingErrorMessage(error, '加载考前避坑清单失败，请稍后重试。') })
        }
      })
    return () => controller.abort()
  }, [studentId, range, noteInitialized])

  const data = state.data

  const topRecoverableCause = useMemo(() => {
    if (!data) return null
    const entries = (['calculation', 'reading', 'incomplete'] as const)
      .map((cause) => ({ cause, count: data.causes[cause] ?? 0 }))
      .filter((item) => item.count > 0)
      .sort((a, b) => b.count - a.count)
    return entries[0] ?? null
  }, [data])

  const positiveTopics = useMemo(() => {
    if (!data) return []
    return data.topics
      .filter((t) => t.status === 'improving' || t.status === 'stable')
      .slice(0, 6)
  }, [data])

  const topCauseSummary = useMemo(() => {
    if (!data) return []
    return ERROR_CAUSES
      .map((cause) => ({ cause, count: data.causes[cause] ?? 0 }))
      .filter((item) => item.count > 0)
      .sort((a, b) => b.count - a.count)
      .slice(0, 3)
  }, [data])

  function toggleHidden(key: string) {
    setHiddenKeys((prev) => (prev.includes(key) ? prev.filter((item) => item !== key) : [...prev, key]))
  }

  async function handleSaveNote() {
    if (savingNote) return
    setSavingNote(true)
    try {
      const result = await saveSprintNote(studentId, noteDraft.trim() || null, noteShared)
      setNoteDraft(result.sprint_note ?? '')
      setNoteShared(result.sprint_note_shared)
      setState((prev) => (prev.data
        ? { ...prev, data: { ...prev.data, sprint_note: result.sprint_note, sprint_note_shared: result.sprint_note_shared } }
        : prev))
      toast.success(result.sprint_note_shared ? '考前备忘已保存并同步到学生手机端' : '考前备忘已保存')
    } catch (error) {
      toast.error(gradingErrorMessage(error, '保存考前备忘失败，请重试'))
    } finally {
      setSavingNote(false)
    }
  }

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
            打印 / 另存为 1 页 A4 PDF
          </button>
        </div>
      </div>

      {state.error ? (
        <p role="alert" className={styles.muted}>{state.error}</p>
      ) : !data ? (
        <p role="status" className={styles.muted}>正在生成个人考前避坑清单…</p>
      ) : (
        <article className={styles.sheet} aria-label={`${studentName}个人考前避坑清单`}>
          <header className={styles.sheetHeader}>
            <div>
              <h2 className={styles.sheetTitle}>{studentName} · 个人考前避坑清单（1 页速览）</h2>
              <p className={styles.sheetMeta}>
                统计口径：{RANGES.find(([v]) => v === range)?.[1]} · {data.sources.exam_runs} 场考试 + {data.sources.work_runs} 份作业 · 共 {data.judged} 题
              </p>
            </div>
            <p className={styles.sheetMeta}>生成日期：{localDate()}</p>
          </header>

          <section className={styles.block}>
            <h3 className={styles.blockTitle}>一、我的考场防丢分红线（考前 15 分钟必看）</h3>
            {topRecoverableCause && (
              <p className={styles.redlineTip}>
                最需盯紧的非能力丢分习惯：<strong>{ERROR_CAUSE_LABEL[topRecoverableCause.cause]}</strong>（累计 {topRecoverableCause.count} 次）
                {topCauseSummary.length > 0 && ` · 主要错因分布：${topCauseSummary.map((item) => `${ERROR_CAUSE_LABEL[item.cause]} ${item.count} 次`).join('，')}`}
              </p>
            )}
            {data.pitfalls.length === 0 ? (
              <p className={styles.muted}>当前时间范围内暂无高频易错点标签，可结合下方考场备忘补充提醒。</p>
            ) : (
              <ul className={styles.redlineList}>
                {data.pitfalls.slice(0, 5).map((pitfall) => {
                  const key = pitfall.id ?? pitfall.name
                  const hidden = hiddenKeys.includes(key)
                  return (
                    <li
                      key={key}
                      className={`${styles.redlineItem} ${hidden ? styles.redlineItemHiddenPrint : ''}`}
                    >
                      <div className={styles.redlineTop}>
                        <span className={styles.redlineName}>
                          <input
                            type="checkbox"
                            className={styles.noPrint}
                            checked={!hidden}
                            onChange={() => toggleHidden(key)}
                            aria-label={`打印包含易错点 ${pitfall.name}`}
                          />
                          {pitfall.name}
                        </span>
                        <span className={styles.redlineCount}>
                          累计 {pitfall.count} 次{pitfall.recent_count > 0 ? `（近 14 天 ${pitfall.recent_count} 次）` : ''}
                        </span>
                      </div>
                      {pitfall.sample_stem && (
                        <div className={styles.redlineSample}>
                          本人典型原题{pitfall.sample_date ? `（${pitfall.sample_date} 第 ${pitfall.sample_number ?? '?'} 题）` : ''}：
                          <GradingMathText text={pitfall.sample_stem} emptyText="" />
                        </div>
                      )}
                    </li>
                  )
                })}
              </ul>
            )}
          </section>

          <section className={styles.block}>
            <h3 className={`${styles.blockTitle} ${styles.blockTitleGreen}`}>二、本阶段已稳住 / 正在好转的得分点</h3>
            {positiveTopics.length === 0 ? (
              <p className={styles.muted}>持续提交批改与重做复验后，这里会自动沉淀你已经攻克和稳住的板块。</p>
            ) : (
              <div className={styles.positiveList}>
                {positiveTopics.map((topic) => (
                  <span key={topic.id ?? `pos:${topic.name}`} className={styles.positiveChip}>
                    {topic.name}（{topic.status === 'improving' ? '正在好转' : '已稳住'}）
                  </span>
                ))}
              </div>
            )}
          </section>

          <section className={styles.block}>
            <h3 className={`${styles.blockTitle} ${styles.blockTitleBlue}`}>三、考场时间与题位取舍备忘（老师定稿）</h3>
            <div className={styles.noteEditor}>
              <textarea
                className={styles.textarea}
                maxLength={1000}
                value={noteDraft}
                onChange={(e) => setNoteDraft(e.target.value)}
                placeholder="填写本场考试的时间分配、先做后做顺序与战略取舍提醒…"
                aria-label="考场时间与题位取舍备忘"
              />
              <div className={styles.noteActions}>
                <button
                  type="button"
                  className={styles.primaryBtn}
                  disabled={savingNote}
                  onClick={() => void handleSaveNote()}
                >
                  <Save size={14} aria-hidden />
                  {savingNote ? '正在保存…' : '保存备忘'}
                </button>
                <label style={{ display: 'inline-flex', alignItems: 'center', gap: 6, fontSize: 12.5, fontWeight: 600, cursor: 'pointer' }}>
                  <input
                    type="checkbox"
                    checked={noteShared}
                    onChange={(e) => setNoteShared(e.target.checked)}
                  />
                  同步展示到学生手机端
                </label>
                {!noteDraft.trim() && (
                  <button
                    type="button"
                    className={styles.secondaryBtn}
                    onClick={() => setNoteDraft(buildDraftNote(data, targetRate))}
                  >
                    <Sparkles size={14} aria-hidden />
                    一键填入题位建议初稿
                  </button>
                )}
              </div>
            </div>
            <p className={styles.printOnlyNote}>
              {noteDraft.trim() || buildDraftNote(data, targetRate)}
            </p>
          </section>
        </article>
      )}
    </div>
  )
}
