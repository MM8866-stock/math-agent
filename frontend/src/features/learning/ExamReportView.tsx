// 模块职责：可切换考试、支持打印与另存为 PDF 的学情考试分析报告视图。

'use client'

import { ArrowLeft, CheckCircle2, ExternalLink, FilePlus2, Printer, Sparkles } from 'lucide-react'
import Link from 'next/link'
import { useState } from 'react'

import type { Exam, Student, Task } from '@/lib/api/learning'

import { examTotal, reportSummary, scoreRate, trend } from './analysis'
import styles from './Dashboard.module.css'
import {
  formatDateCN,
  formatRankDelta,
  formatRankPercentile,
  formatRate,
  formatRateDelta,
  formatScore,
} from './formatters'
import { SubjectBarChart } from './SubjectBarChart'
import { TrendChart } from './TrendChart'
import { GradingReportSection } from './GradingReportSection'

export interface ExamReportViewProps {
  student: Student
  exams: Exam[]
  selectedExam: Exam | null
  onSelectExam: (examId: string) => void
  pendingTasks: Task[]
  awaitingTasks: Task[]
  overdueIds: ReadonlySet<string>
  reviewCorrect: number
  reviewTotal: number
  verifiedCount: number
  demo: boolean
  busy: boolean
  onBack: () => void
  onAddExam: () => void
}

export function ExamReportView({
  student,
  exams,
  selectedExam,
  onSelectExam,
  pendingTasks,
  awaitingTasks,
  overdueIds,
  reviewCorrect,
  reviewTotal,
  verifiedCount,
  demo,
  busy,
  onBack,
  onAddExam,
}: ExamReportViewProps) {
  const [loadedGrading, setLoadedGrading] = useState<string | null>(null)
  const awaitingDetail = !demo && selectedExam?.grading_id && loadedGrading !== selectedExam.grading_id
  const handlePrint = () => {
    window.print()
  }

  if (!selectedExam) {
    return (
      <div className={styles.viewStack}>
        <div className={`${styles.subviewBar} ${styles.noPrint}`}>
          <button type="button" className={styles.backButton} onClick={onBack}>
            <ArrowLeft size={15} aria-hidden="true" />
            返回学情总览
          </button>
        </div>

        <section className={styles.emptyGuideCard}>
          <h2 className={styles.emptyGuideTitle}>暂无可生成报告的考试记录</h2>
          <p className={styles.emptyGuideDesc}>
            录入任意一场考试成绩后，即可在此切换不同考试并一键打印或保存为 PDF 报告。
          </p>
          <button
            type="button"
            className={styles.primaryButton}
            onClick={onAddExam}
            disabled={demo || busy}
            title={demo ? '演示模式仅供预览，新建学生档案后可录入成绩' : undefined}
          >
            <FilePlus2 size={15} aria-hidden="true" />
            录入第一场考试
          </button>
        </section>
      </div>
    )
  }

  const currentTotal = examTotal(selectedExam)
  // 使用 ./analysis 的 reportSummary，确保历史考试报告仅引用本次及此前的考试，不掺入后续考试结论
  const historical = reportSummary(student, selectedExam, exams)
  const { previous: comparablePrevious, focus: reportFocus, praise: reportPraise } = historical
  const prevTotal = comparablePrevious ? examTotal(comparablePrevious) : null
  const totalRateDelta =
    currentTotal.rate !== null && prevTotal !== null && prevTotal.rate !== null
      ? formatRateDelta(currentTotal.rate - prevTotal.rate)
      : null
  const classRankDelta = comparablePrevious
    ? formatRankDelta(comparablePrevious.class_rank, selectedExam.class_rank)
    : null
  const gradeRankDelta = comparablePrevious
    ? formatRankDelta(comparablePrevious.grade_rank, selectedExam.grade_rank)
    : null

  const scoredSubjects = selectedExam.scores.filter(
    (s) => scoreRate(s.score, s.full_score) !== null,
  )
  const reachedTargetCount = scoredSubjects.filter((s) => {
    const r = scoreRate(s.score, s.full_score)
    return r !== null && r >= student.target_rate
  }).length

  // 为报告拉取截至本次考试的同类别总分趋势；若同类别总分全部缺失，退回第一门有分学科
  const totalTrendPoints = trend(historical.exams, '', selectedExam.category)
  const hasTotalTrend = totalTrendPoints.some((pt) => pt.rate !== null)
  const fallbackSubject = selectedExam.scores.find((s) => s.score !== null)?.subject ?? ''
  const reportTrendSubject = hasTotalTrend ? '' : fallbackSubject
  const reportTrendPoints = hasTotalTrend
    ? totalTrendPoints
    : fallbackSubject
      ? trend(historical.exams, fallbackSubject, selectedExam.category)
      : totalTrendPoints

  const metaItems = [
    student.school,
    student.class_name,
    student.term,
    `目标得分率 ${formatRate(student.target_rate)}`,
  ].filter((item): item is string => Boolean(item))

  const reviewRate = reviewTotal > 0 ? (reviewCorrect / reviewTotal) * 100 : null
  const actionTasks = [...pendingTasks, ...awaitingTasks].slice(0, 8)

  return (
    <div className={styles.viewStack}>
      {/* 屏幕操作栏（打印时自动隐藏） */}
      <div className={`${styles.reportToolbar} ${styles.noPrint}`}>
        <button type="button" className={styles.backButton} onClick={onBack}>
          <ArrowLeft size={15} aria-hidden="true" />
          返回学情总览
        </button>

        <div className={styles.reportToolbarRight}>
          <label className={styles.selectField}>
            <span className={styles.selectLabel}>切换考试</span>
            <select
              className={styles.selectControl}
              value={selectedExam.id}
              onChange={(e) => {
                setLoadedGrading(null)
                onSelectExam(e.target.value)
              }}
              aria-label="选择要生成报告的考试"
            >
              {exams.map((exam) => (
                <option key={exam.id} value={exam.id}>
                  {exam.name} · {exam.exam_date}（{exam.category}）
                </option>
              ))}
            </select>
          </label>

          <button type="button" className={styles.primaryButton} onClick={handlePrint} disabled={Boolean(awaitingDetail)}>
            <Printer size={15} aria-hidden="true" />
            打印 / 保存 PDF
          </button>
        </div>
      </div>

      <p className={`${styles.printHint} ${styles.noPrint}`}>
        在打印窗口中选择“另存为 PDF”即可保存这份报告。
      </p>

      {/* 可打印报告正文纸张 */}
      <article className={styles.reportSheet} aria-label={`${student.name}考试分析报告`}>
        <header className={styles.reportHeader}>
          <div className={styles.reportHeaderMain}>
            <div className={styles.eyebrowRow}>
              <span className={styles.eyebrow}>EXAM REPORT · 阶段考试分析报告</span>
              {demo && (
                <span className={styles.demoBadge}>
                  <Sparkles size={12} aria-hidden="true" />
                  虚构演示数据
                </span>
              )}
            </div>
            <h2 className={styles.reportTitle}>
              {student.name} · <span className={styles.accentText}>{selectedExam.name}</span>
            </h2>
            <p className={styles.reportMeta}>
              考试日期 {selectedExam.exam_date} ·{' '}
              {selectedExam.category}
              {metaItems.length > 0 ? ` · ${metaItems.join(' · ')}` : ''}
            </p>
          </div>

          {selectedExam.paper_id && (
            <Link
              href={`/papers/${encodeURIComponent(selectedExam.paper_id)}`}
              className={`${styles.paperLinkPill} ${styles.noPrint}`}
            >
              <ExternalLink size={13} aria-hidden="true" />
              <span>关联试卷：{selectedExam.paper_title || '查看试卷详情'}</span>
            </Link>
          )}
        </header>

        {/* 核心指标四宫格 */}
        <section className={styles.reportKpiGrid} aria-label="本次考试核心指标">
          <div className={styles.reportKpiBox}>
            <span className={styles.reportKpiLabel}>本次总分</span>
            <strong className={styles.reportKpiValue}>
              {currentTotal.score !== null
                ? `${formatScore(currentTotal.score)} / ${formatScore(currentTotal.full)}`
                : currentTotal.missing > 0
                  ? `${currentTotal.missing} 科无成绩`
                  : '暂无有效分数'}
            </strong>
            <span className={styles.reportKpiSub}>
              {currentTotal.rate !== null
                ? `总分得分率 ${formatRate(currentTotal.rate)}`
                : '含缺考或未出分科目，暂不汇总总分'}
            </span>
            {totalRateDelta && (
              <span
                className={`${styles.deltaBadge} ${
                  totalRateDelta.tone === 'up'
                    ? styles.deltaUp
                    : totalRateDelta.tone === 'down'
                      ? styles.deltaDown
                      : styles.deltaFlat
                }`}
              >
                {totalRateDelta.label}
              </span>
            )}
          </div>

          <div className={styles.reportKpiBox}>
            <span className={styles.reportKpiLabel}>班级总排名</span>
            <strong className={styles.reportKpiValue}>
              {selectedExam.class_rank !== null ? `第 ${selectedExam.class_rank} 名` : '未公布'}
              {selectedExam.class_rank !== null && selectedExam.class_size !== null && (
                <span className={styles.reportKpiUnit}> / {selectedExam.class_size} 人</span>
              )}
            </strong>
            <span className={styles.reportKpiSub}>
              {formatRankPercentile(selectedExam.class_rank, selectedExam.class_size) ?? '未录入班级人数'}
            </span>
            {classRankDelta && (
              <span
                className={`${styles.deltaBadge} ${
                  classRankDelta.tone === 'up'
                    ? styles.deltaUp
                    : classRankDelta.tone === 'down'
                      ? styles.deltaDown
                      : styles.deltaFlat
                }`}
              >
                {classRankDelta.label}
              </span>
            )}
          </div>

          <div className={styles.reportKpiBox}>
            <span className={styles.reportKpiLabel}>年级总排名</span>
            <strong className={styles.reportKpiValue}>
              {selectedExam.grade_rank !== null ? `第 ${selectedExam.grade_rank} 名` : '未公布'}
              {selectedExam.grade_rank !== null && selectedExam.grade_size !== null && (
                <span className={styles.reportKpiUnit}> / {selectedExam.grade_size} 人</span>
              )}
            </strong>
            <span className={styles.reportKpiSub}>
              {formatRankPercentile(selectedExam.grade_rank, selectedExam.grade_size) ?? '未录入年级人数'}
            </span>
            {gradeRankDelta && (
              <span
                className={`${styles.deltaBadge} ${
                  gradeRankDelta.tone === 'up'
                    ? styles.deltaUp
                    : gradeRankDelta.tone === 'down'
                      ? styles.deltaDown
                      : styles.deltaFlat
                }`}
              >
                {gradeRankDelta.label}
              </span>
            )}
          </div>

          <div className={styles.reportKpiBox}>
            <span className={styles.reportKpiLabel}>目标达标科目</span>
            <strong className={styles.reportKpiValue}>
              {scoredSubjects.length > 0
                ? `${reachedTargetCount} / ${scoredSubjects.length} 科`
                : '暂无'}
            </strong>
            <span className={styles.reportKpiSub}>
              目标得分率 {formatRate(student.target_rate)}
              {currentTotal.rate !== null
                ? ` · 总得分率比目标${currentTotal.rate >= student.target_rate ? '高' : '低'} ${Math.abs(currentTotal.rate - student.target_rate).toFixed(1)} 个百分点`
                : ''}
            </span>
          </div>
        </section>

        {/* 分科成绩明细表 */}
        <section className={styles.reportSection}>
          <h3 className={styles.reportSectionTitle}>一、各科成绩明细与目标对比</h3>
          {selectedExam.scores.length === 0 ? (
            <p className={styles.mutedParagraph}>本场考试尚未录入分科成绩。</p>
          ) : (
            <div className={styles.tableWrap}>
              <table className={styles.dataTable}>
                <thead>
                  <tr>
                    <th scope="col">学科</th>
                    <th scope="col">得分 / 满分</th>
                    <th scope="col">得分率</th>
                    <th scope="col">与目标差值（百分点）</th>
                    <th scope="col">班级均分</th>
                    <th scope="col">班级排名</th>
                    <th scope="col">年级排名</th>
                    <th scope="col">状态</th>
                  </tr>
                </thead>
                <tbody>
                  {selectedExam.scores.map((item) => {
                    const rate = scoreRate(item.score, item.full_score)
                    const gap = rate !== null ? rate - student.target_rate : null
                    const avgDiff =
                      item.score !== null && item.class_average !== null
                        ? item.score - item.class_average
                        : null
                    const statusBadge =
                      rate === null
                        ? { text: '缺考/未出分', cls: styles.tagNeutral }
                        : gap !== null && gap >= 0
                          ? { text: '达到目标', cls: styles.tagGreen }
                          : gap !== null && gap >= -5
                            ? { text: '接近目标', cls: styles.tagAmber }
                            : { text: '需加强', cls: styles.tagOrange }

                    return (
                      <tr key={item.subject}>
                        <td className={styles.tablePrimaryCell}>{item.subject}</td>
                        <td className={styles.tabular}>
                          {item.score !== null
                            ? `${formatScore(item.score)} / ${formatScore(item.full_score)}`
                            : `缺考或未出分 / ${formatScore(item.full_score)}`}
                        </td>
                        <td className={styles.tabular}>{formatRate(rate)}</td>
                        <td className={styles.tabular}>
                          {gap !== null ? `${gap >= 0 ? '+' : ''}${gap.toFixed(1)}` : '—'}
                        </td>
                        <td className={styles.tabular}>
                          {item.class_average !== null ? (
                            <>
                              {formatScore(item.class_average)}
                              {avgDiff !== null && (
                                <span className={styles.tableSubInline}>
                                  {' '}
                                  ({avgDiff >= 0 ? '+' : ''}
                                  {formatScore(avgDiff)})
                                </span>
                              )}
                            </>
                          ) : (
                            '—'
                          )}
                        </td>
                        <td className={styles.tabular}>
                          {item.class_rank !== null
                            ? `${item.class_rank}${selectedExam.class_size ? `/${selectedExam.class_size}` : ''}`
                            : '—'}
                        </td>
                        <td className={styles.tabular}>
                          {item.grade_rank !== null
                            ? `${item.grade_rank}${selectedExam.grade_size ? `/${selectedExam.grade_size}` : ''}`
                            : '—'}
                        </td>
                        <td>
                          <span className={`${styles.tag} ${statusBadge.cls}`}>
                            {statusBadge.text}
                          </span>
                        </td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
            </div>
          )}
        </section>

        {/* 矢量图表对比 */}
        <section className={styles.reportChartsGrid}>
          <SubjectBarChart
            exam={selectedExam}
            targetRate={student.target_rate}
            studentName={student.name}
            showList={false}
            showExport={false}
            compact
          />
          <TrendChart
            points={reportTrendPoints}
            subjectLabel={reportTrendSubject || '总分'}
            category={selectedExam.category}
            targetRate={student.target_rate}
            studentName={student.name}
            subtitle={`${selectedExam.category}同组趋势 · 仅统计同类别考试`}
            showExport={false}
            compact
          />
        </section>

        {/* 诊断建议与近期任务 */}
        <section className={styles.reportTwoCol}>
          <div className={styles.reportPanel}>
            <h3 className={styles.reportSectionTitle}>二、当前关注与阶段亮点</h3>
            <div className={styles.reportSubBlock}>
              <h4 className={styles.reportSubHeading}>当前关注</h4>
              {reportFocus.length === 0 ? (
                <p className={styles.mutedParagraph}>暂无突出预警项，保持当前复习节奏。</p>
              ) : (
                <ol className={styles.focusList}>
                  {reportFocus.map((item, idx) => (
                    <li key={`report-focus-${idx}`} className={styles.focusItem}>
                      <span className={styles.focusIndex}>{idx + 1}</span>
                      <p className={styles.focusText}>{item}</p>
                    </li>
                  ))}
                </ol>
              )}
            </div>

            <div className={styles.reportSubBlock}>
              <h4 className={styles.reportSubHeading}>值得肯定</h4>
              {reportPraise.length === 0 ? (
                <p className={styles.mutedParagraph}>累积更多同组考试或复查数据后自动汇总亮点。</p>
              ) : (
                <ul className={styles.praiseList}>
                  {reportPraise.map((item, idx) => (
                    <li key={`report-praise-${idx}`} className={styles.praiseItem}>
                      <CheckCircle2 size={16} className={styles.praiseIcon} aria-hidden="true" />
                      <p className={styles.praiseText}>{item}</p>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          </div>

          <div className={styles.reportPanel}>
            <h3 className={styles.reportSectionTitle}>三、当前任务与复查进度</h3>
            <p className={styles.reportTaskStats}>
              待完成 {pendingTasks.length} 项 · 待复查 {awaitingTasks.length} 项 · 已复查{' '}
              {verifiedCount} 项 · 复查正确率{' '}
              {reviewRate !== null
                ? `${formatRate(reviewRate)}（${reviewCorrect}/${reviewTotal} 题）`
                : '暂无复查记录'}
            </p>
            {actionTasks.length === 0 ? (
              <p className={styles.mutedParagraph}>当前没有未完成或待复查的学习任务。</p>
            ) : (
              <ul className={styles.reportTaskList}>
                {actionTasks.map((task) => {
                  const isOverdue = overdueIds.has(task.id)
                  return (
                    <li key={task.id} className={styles.reportTaskRow}>
                      <div className={styles.reportTaskTitleWrap}>
                        <span className={styles.reportTaskTitle}>{task.title}</span>
                        <span className={styles.reportTaskMeta}>
                          {task.subject ? `${task.subject} · ` : ''}
                          {task.due_date ? `截止 ${formatDateCN(task.due_date)}` : '未设截止日期'}
                        </span>
                      </div>
                      <span
                        className={`${styles.tag} ${
                          isOverdue
                            ? styles.tagRed
                            : task.status === 'done'
                              ? styles.tagAmber
                              : styles.tagNeutral
                        }`}
                      >
                        {isOverdue ? '已逾期' : task.status === 'done' ? '待复查' : '待完成'}
                      </span>
                    </li>
                  )
                })}
              </ul>
            )}

            {selectedExam.paper_id && (
              <p className={styles.reportPaperFooter}>
                关联试卷：{selectedExam.paper_title || selectedExam.paper_id}（/papers/
                {selectedExam.paper_id}）
              </p>
            )}
          </div>
        </section>

        {!demo && selectedExam.grading_id && (
          <GradingReportSection
            key={`${student.id}:${selectedExam.grading_id}`}
            studentId={student.id}
            gradingId={selectedExam.grading_id}
            onLoaded={setLoadedGrading}
          />
        )}
      </article>
    </div>
  )
}
