// 模块职责：上海高三题位多日专项提分讲义生成器（按题段选题、大题截选前两问、排除旧题、学生/教师双版排版打印）。

'use client'

import { ArrowLeft, Loader2, Printer, Sparkles, Trash2 } from 'lucide-react'
import { useState } from 'react'
import { toast } from 'sonner'

import { QuestionFigures } from '@/components/QuestionContent'
import { API_BASE_URL } from '@/lib/api/client'
import { saveTask } from '@/lib/api/learning'
import {
  generateHandoutPlan,
  type HandoutBand,
  type HandoutPlanResponse,
  type HandoutQuestionItem,
} from '@/lib/api/learningGrading'

import { localDate } from './analysis'
import { GradingMathText, gradingErrorMessage } from './GradingTypes'
import styles from './HandoutGeneratorView.module.css'

export interface HandoutGeneratorViewProps {
  studentId: string
  studentName: string
  initialBands?: HandoutBand[]
  initialDays?: number
  presetReason?: string
  onBack: () => void
}

const BAND_OPTIONS: readonly [HandoutBand, string][] = [
  ['fill_1_8', '填空 1–8'],
  ['fill_9_12', '填空 9–12'],
  ['choice_13_16', '选择 13–16'],
  ['subj_17_19', '解答 17–19'],
  ['subj_20_early', '解答 20（前两问）'],
  ['subj_21_early', '解答 21（前两问）'],
]

function renderFigures(item: HandoutQuestionItem) {
  if (!item.stem_figures || item.stem_figures.length === 0) return null
  const figures = item.stem_figures.map((fig) => ({
    artifact_id: fig.artifact_id,
    path: fig.path,
    role: fig.role ?? 'stem',
  }))
  return (
    <QuestionFigures
      value={figures}
      role="stem"
      label="题干配图"
      resolveUrl={(fig) => `${API_BASE_URL}/questions/${encodeURIComponent(item.question_id)}/figures/${encodeURIComponent(fig.artifactId)}`}
    />
  )
}

export function HandoutGeneratorView({
  studentId,
  studentName,
  initialBands,
  initialDays,
  presetReason,
  onBack,
}: HandoutGeneratorViewProps) {
  const [title, setTitle] = useState(`${studentName} · 高三数学专项提分讲义`)
  const [days, setDays] = useState<number>(initialDays ?? 7)
  const [selectedBands, setSelectedBands] = useState<HandoutBand[]>(
    initialBands && initialBands.length > 0 ? initialBands : ['fill_9_12', 'subj_20_early'],
  )
  const [truncateThird, setTruncateThird] = useState(true)
  const [excludeDone, setExcludeDone] = useState(true)
  const [shanghaiOnly, setShanghaiOnly] = useState(true)
  const [generating, setGenerating] = useState(false)
  const [plan, setPlan] = useState<HandoutPlanResponse | null>(null)
  const [edition, setEdition] = useState<'student' | 'teacher'>('student')
  const [taskSynced, setTaskSynced] = useState(false)

  function toggleBand(band: HandoutBand) {
    setSelectedBands((prev) => {
      if (prev.includes(band)) return prev.length > 1 ? prev.filter((item) => item !== band) : prev
      return [...prev, band]
    })
  }

  async function handleGenerate() {
    if (generating || selectedBands.length === 0) return
    setGenerating(true)
    setTaskSynced(false)
    try {
      const result = await generateHandoutPlan(studentId, {
        title: title.trim() || `${studentName} · 高三数学专项提分讲义`,
        days,
        target_bands: selectedBands,
        truncate_final_subquestion: truncateThird,
        exclude_done: excludeDone,
        region_filter: shanghaiOnly ? '上海' : null,
      })
      setPlan(result)
      toast.success(`已编排 ${result.days} 天训练计划，共 ${result.total_questions} 道题`)
    } catch (error) {
      toast.error(gradingErrorMessage(error, '生成专项提分讲义失败，请稍后重试'))
    } finally {
      setGenerating(false)
    }
  }

  function removeQuestion(dayNum: number, questionId: string) {
    setPlan((prev) => {
      if (!prev) return null
      const schedule = prev.schedule
        .map((day) => day.day === dayNum
          ? { ...day, items: day.items.filter((item) => item.question_id !== questionId) }
          : day)
        .filter((day) => day.items.length > 0)
      return {
        ...prev,
        schedule,
        total_questions: schedule.reduce((sum, d) => sum + d.items.length, 0),
        days: schedule.length,
      }
    })
  }

  async function handleSyncTask() {
    if (!plan || taskSynced) return
    const due = new Date()
    due.setDate(due.getDate() + Math.max(7, plan.days))
    try {
      await saveTask(studentId, {
        title: `完成《${plan.title}》（${plan.days} 天 · ${plan.total_questions} 题）`.slice(0, 300),
        subject: '数学',
        due_date: localDate(due),
        status: 'pending',
        review_correct: null,
        review_total: null,
      })
      setTaskSynced(true)
      toast.success('已同步创建专项讲义跟进任务')
    } catch (error) {
      toast.error(gradingErrorMessage(error, '创建跟进任务失败，请重试'))
    }
  }

  return (
    <div className={styles.stack}>
      <section className={`${styles.card} ${styles.noPrint}`}>
        <div className={styles.head}>
          <div>
            <h2 className={styles.title}>上海高三题位多日专项提分讲义</h2>
            <p className={styles.subtitle}>按原卷题号精确选题、支持第 20/21 题截选前两问，一键排版学生实战版与教师解析版 PDF。</p>
          </div>
          <button type="button" className={styles.secondaryBtn} onClick={onBack}>
            <ArrowLeft size={14} aria-hidden />返回学情总览
          </button>
        </div>

        {presetReason && (
          <p className={styles.subtitle} style={{ margin: '0 0 10px', color: '#1e8e63', fontWeight: 600 }}>
            {presetReason}
          </p>
        )}

        <div className={styles.bandGrid} role="group" aria-label="选择目标题段">
          {BAND_OPTIONS.map(([band, label]) => {
            const active = selectedBands.includes(band)
            return (
              <button
                key={band}
                type="button"
                aria-pressed={active}
                onClick={() => toggleBand(band)}
                className={`${styles.bandBtn} ${active ? styles.bandBtnActive : ''}`}
              >
                {label}
              </button>
            )
          })}
        </div>

        <div className={styles.optionsRow}>
          <label>
            讲义标题{' '}
            <input
              type="text"
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              className={styles.input}
              style={{ width: 250 }}
            />
          </label>
          <label>
            训练周期{' '}
            <select
              value={days}
              onChange={(e) => setDays(Number(e.target.value))}
              className={styles.input}
              aria-label="训练周期"
            >
              <option value={7}>7 天专项</option>
              <option value={14}>14 天冲刺</option>
            </select>
          </label>
          <label className={styles.checkLabel}>
            <input type="checkbox" checked={truncateThird} onChange={(e) => setTruncateThird(e.target.checked)} />
            解答 20/21 仅保留前两问
          </label>
          <label className={styles.checkLabel}>
            <input type="checkbox" checked={excludeDone} onChange={(e) => setExcludeDone(e.target.checked)} />
            自动排除近半年已做旧题
          </label>
          <label className={styles.checkLabel}>
            <input type="checkbox" checked={shanghaiOnly} onChange={(e) => setShanghaiOnly(e.target.checked)} />
            优先上海高三真题
          </label>
        </div>

        <div className={styles.actions}>
          <button type="button" className={styles.primaryBtn} disabled={generating} onClick={() => void handleGenerate()}>
            {generating ? <Loader2 size={14} aria-hidden /> : <Sparkles size={14} aria-hidden />}
            {generating ? '正在从题库编排…' : '从题库生成多日专项讲义'}
          </button>
          {plan && (
            <>
              <button
                type="button"
                className={edition === 'student' ? styles.bandBtnActive : styles.secondaryBtn}
                onClick={() => setEdition('student')}
              >
                学生实战版
              </button>
              <button
                type="button"
                className={edition === 'teacher' ? styles.bandBtnActive : styles.secondaryBtn}
                onClick={() => setEdition('teacher')}
              >
                教师解析版
              </button>
              <button type="button" className={styles.secondaryBtn} disabled={taskSynced} onClick={() => void handleSyncTask()}>
                {taskSynced ? '已建跟进任务' : '同步生成跟进任务'}
              </button>
              <button type="button" className={styles.primaryBtn} onClick={() => window.print()}>
                <Printer size={14} aria-hidden />
                打印 / 另存 PDF（{edition === 'student' ? '学生版' : '教师版'}）
              </button>
            </>
          )}
        </div>
      </section>

      {plan && (
        <article className={styles.sheet} aria-label={`${plan.title}预览`}>
          <header className={styles.cover}>
            <h2 className={styles.coverTitle}>
              {plan.title}（{edition === 'student' ? '学生实战版' : '教师解析版'}）
            </h2>
            <p className={styles.coverMeta}>
              适用学生：{plan.student_name} · 训练周期：{plan.days} 天 · 共 {plan.total_questions} 道题
              {plan.excluded_done_count > 0 ? ` · 已自动避开 ${plan.excluded_done_count} 道近半年已做原题` : ''}
              {` · 生成日期：${localDate()}`}
            </p>
          </header>

          {(plan.region_fallback || plan.shortfall_notes.length > 0) && (
            <div className={`${styles.warn} ${styles.noPrint}`}>
              {plan.region_fallback && <p style={{ margin: '0 0 4px' }}>部分题段在上海高三卷中可用新题不足，已补充其他地区同题位真题。</p>}
              {plan.shortfall_notes.map((note, i) => <p key={i} style={{ margin: 0 }}>{note}</p>)}
            </div>
          )}

          {plan.schedule.length === 0 ? (
            <p className={styles.subtitle}>当前题库中没有匹配所选题段的可用题目，请放宽地区限制或检查题库入库情况。</p>
          ) : (
            <>
              <table className={styles.scheduleTable}>
                <thead>
                  <tr>
                    <th>日程</th>
                    <th>类型</th>
                    <th>题量</th>
                    <th>建议用时</th>
                  </tr>
                </thead>
                <tbody>
                  {plan.schedule.map((day) => (
                    <tr key={day.day}>
                      <td><strong>{day.label}</strong></td>
                      <td>{day.is_checkpoint ? '阶段限时复测' : '专题训练'}</td>
                      <td>{day.items.length} 题</td>
                      <td>{day.minutes} 分钟</td>
                    </tr>
                  ))}
                </tbody>
              </table>

              {plan.schedule.map((day) => (
                <section key={day.day} className={styles.dayBlock}>
                  <h3 className={styles.dayTitle}>{day.label}（建议限时 {day.minutes} 分钟）</h3>
                  {day.items.map((item, idx) => {
                    const isSubj = item.question_type === 'subjective' || item.question_type === 'proof'
                    return (
                      <div key={item.question_id} className={styles.questionCard}>
                        <div className={styles.qHead}>
                          <div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 6 }}>
                            <strong>第 {idx + 1} 题</strong>
                            <span className={styles.sourcePill}>
                              {[item.exam_year ? `${item.exam_year}年` : null, item.source_paper, item.question_no ? `第${item.question_no}题` : null].filter(Boolean).join(' · ')}
                            </span>
                            {item.truncated_third_part && <span className={styles.truncPill}>已截选前两问</span>}
                          </div>
                          <button
                            type="button"
                            className={`${styles.ghostBtn} ${styles.noPrint}`}
                            aria-label={`移除第 ${day.day} 天第 ${idx + 1} 题`}
                            onClick={() => removeQuestion(day.day, item.question_id)}
                          >
                            <Trash2 size={12} aria-hidden />移除
                          </button>
                        </div>
                        <div className={styles.qStem}>
                          <GradingMathText text={item.stem_student} emptyText="（题干缺失）" />
                        </div>
                        {renderFigures(item)}
                        {edition === 'student' ? (
                          <div className={`${styles.workSpace} ${isSubj ? styles.workSpaceTall : ''}`} aria-hidden />
                        ) : (
                          <div className={styles.teacherBox}>
                            <div>
                              <strong>参考答案：</strong>
                              <GradingMathText text={item.answer_text} emptyText="暂无答案" />
                            </div>
                            {item.solution_text && (
                              <div style={{ marginTop: 4 }}>
                                <strong>解析：</strong>
                                <GradingMathText text={item.solution_text} emptyText="" />
                              </div>
                            )}
                          </div>
                        )}
                      </div>
                    )
                  })}
                </section>
              ))}
            </>
          )}
        </article>
      )}
    </div>
  )
}
