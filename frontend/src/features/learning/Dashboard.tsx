// 模块职责：学情分析主仪表盘内容区，提供总览、学科分析、排名分析、任务复查、考试记录与考试报告视图。

'use client'

import {
  AlertTriangle,
  ArrowLeft,
  ArrowRight,
  Award,
  BarChart3,
  BookOpen,
  Calendar,
  Check,
  CheckCircle2,
  ClipboardCheck,
  ExternalLink,
  FilePlus2,
  FileText,
  ListTodo,
  Pencil,
  Plus,
  ShieldCheck,
  Sparkles,
  TrendingUp,
  Trophy,
  UploadCloud,
} from 'lucide-react'
import Link from 'next/link'
import { useMemo, useState } from 'react'

import type { Exam, Profile, Task, TaskInput } from '@/lib/api/learning'
import type { SummaryRange } from '@/lib/api/learningGrading'

import { examTotal, localDate, scoreRate, summarize, trend } from './analysis'
import styles from './Dashboard.module.css'
import { ExamReportView } from './ExamReportView'
import {
  extractCategories,
  formatDateCN,
  formatRankDelta,
  formatRankPercentile,
  formatRate,
  formatRateDelta,
  formatScore,
} from './formatters'
import { MistakeBookView, type MistakeBookFilterPreset } from './MistakeBookView'
import { HandoutGeneratorView } from './HandoutGeneratorView'
import { PreExamCheatSheetView } from './PreExamCheatSheetView'
import { RankTrendChart, type RankScope } from './RankTrendChart'
import { SprintInsightsPanel, type HandoutPreset } from './SprintInsightsPanel'
import { StageBriefingView } from './StageBriefingView'
import { SubjectBarChart } from './SubjectBarChart'
import { TrendChart } from './TrendChart'

export interface DashboardProps {
  profile: Profile
  demo: boolean
  pendingWorksCount?: number
  onOpenGrading?: () => void
  initialView?: DashboardView
  initialReportExamId?: string
  onAddExam: () => void
  onEditExam: (exam: Exam) => void
  onAddTask: () => void
  onAddTaskWithPreset?: (preset: Partial<TaskInput>) => void
  onEditTask: (task: Task) => void
  onToggleTask: (task: Task) => void
  busy: boolean
}

type DashboardView = 'overview' | 'subjects' | 'rankings' | 'tasks' | 'exams' | 'mistakes' | 'cheatSheet' | 'briefing' | 'handout' | 'report'
type TaskFilter = 'all' | 'pending' | 'overdue' | 'awaiting' | 'verified'

const VIEW_META: Record<DashboardView, { eyebrow: string; label: string }> = {
  overview: { eyebrow: 'PRE-CLASS BRIEF · 课前 10 分钟决策单', label: '课前总览' },
  subjects: { eyebrow: 'SUBJECTS · 学科分析', label: '学科分析' },
  rankings: { eyebrow: 'RANKINGS · 排名分析', label: '排名分析' },
  tasks: { eyebrow: 'TASKS · 错题与任务', label: '任务与复查' },
  exams: { eyebrow: 'EXAMS · 考试与原卷', label: '考试与原卷' },
  mistakes: { eyebrow: 'MISTAKES · 错题与任务', label: '错题本与重做卷' },
  cheatSheet: { eyebrow: 'CHEAT SHEET · 讲义与避坑', label: '考前避坑清单' },
  briefing: { eyebrow: 'BRIEFING · 复盘报告', label: '阶段复盘简报' },
  handout: { eyebrow: 'HANDOUT · 讲义与避坑', label: '专项提分讲义' },
  report: { eyebrow: 'REPORT · 复盘报告', label: '考试报告' },
}

/** 渲染单个学生档案的完整学情仪表盘与子视图。 */
export function Dashboard({
  profile,
  demo,
  pendingWorksCount = 0,
  onOpenGrading,
  initialView,
  initialReportExamId,
  onAddExam,
  onEditExam,
  onAddTask,
  onAddTaskWithPreset,
  onEditTask,
  onToggleTask,
  busy,
}: DashboardProps) {
  const { student, tasks } = profile
  const summary = useMemo(() => summarize(profile), [profile])
  const categories = useMemo(() => extractCategories(summary.exams), [summary.exams])
  const overdueIdSet = useMemo(
    () => new Set(summary.overdue.map((item) => item.id)),
    [summary.overdue],
  )

  const [activeView, setActiveView] = useState<DashboardView>(initialView ?? 'overview')
  const [selectedCategory, setSelectedCategory] = useState<string>('')
  const [selectedSubject, setSelectedSubject] = useState<string | null>(null)
  const [selectedDetailExamId, setSelectedDetailExamId] = useState<string>('')
  const [selectedReportExamId, setSelectedReportExamId] = useState<string>(initialReportExamId ?? '')
  const [rankScope, setRankScope] = useState<RankScope | null>(null)
  const [taskFilter, setTaskFilter] = useState<TaskFilter>('all')
  const [taskSubjectFilter, setTaskSubjectFilter] = useState<string>('all')
  const [examCategoryFilter, setExamCategoryFilter] = useState<string>('all')
  const [mistakeFilterPreset, setMistakeFilterPreset] = useState<{
    nonce: number
    filter?: MistakeBookFilterPreset
  }>({ nonce: 0 })
  const [overviewRange, setOverviewRange] = useState<SummaryRange>('90d')
  const [handoutPreset, setHandoutPreset] = useState<{
    nonce: number
    preset?: HandoutPreset
  }>({ nonce: 0 })

  const mutationsDisabled = demo || busy
  const disabledReason = demo
    ? '当前为演示数据（只读模式），新建或切换到真实学生档案后即可录入与编辑'
    : busy
      ? '正在保存变更，请稍候…'
      : undefined

  // 派生有效选择值：避免切换学生或数据更新时出现悬空 ID，无需在 effect 中同步 state
  const effectiveCategory =
    selectedCategory && categories.includes(selectedCategory)
      ? selectedCategory
      : (summary.latest?.category ?? categories[0] ?? '')

  const group = summary.exams.filter(exam => exam.category === effectiveCategory)
  const groupSubjects = [...new Set(group.flatMap(exam => exam.scores.map(item => item.subject)))]
  const groupLatest = group.find(exam => exam.scores.some(item => item.score !== null)) ?? group[0]
  const defaultSubject = groupLatest && examTotal(groupLatest).missing
    ? groupLatest.scores.find(item => item.score !== null)?.subject ?? ''
    : ''

  const effectiveSubject =
    selectedSubject !== null
      && (selectedSubject === '' || groupSubjects.includes(selectedSubject))
      ? selectedSubject
      : defaultSubject

  const effectiveDetailExam =
    group.find((e) => e.id === selectedDetailExamId) ?? groupLatest ?? null

  const effectiveReportExam =
    summary.exams.find((e) => e.id === selectedReportExamId)
    ?? summary.latest
    ?? summary.exams[0]
    ?? null

  const effectiveExamCategoryFilter =
    examCategoryFilter === 'all' || categories.includes(examCategoryFilter)
      ? examCategoryFilter
      : 'all'

  // 趋势点数据统一调用 ./analysis.ts 的 trend()
  const activeTrendPoints = useMemo(() => {
    if (!effectiveCategory) return []
    return trend(summary.exams, effectiveSubject, effectiveCategory)
  }, [summary.exams, effectiveSubject, effectiveCategory])

  // 课前总览的走势图与右侧题位诊断共享同一时间范围
  const overviewTrendPoints = useMemo(() => {
    if (overviewRange === 'all') return activeTrendPoints
    const cutoff = new Date()
    cutoff.setDate(cutoff.getDate() - (overviewRange === '30d' ? 30 : 90))
    const cutoffStr = localDate(cutoff)
    return activeTrendPoints.filter((pt) => pt.exam.exam_date > cutoffStr)
  }, [activeTrendPoints, overviewRange])

  // 排名维度默认优先展示有数据的维度
  const effectiveRankScope: RankScope = useMemo(() => {
    if (rankScope !== null) return rankScope
    const hasGrade = activeTrendPoints.some((pt) => pt.gradeRank !== null)
    if (hasGrade) return 'grade'
    const hasClass = activeTrendPoints.some((pt) => pt.classRank !== null)
    return hasClass ? 'class' : 'grade'
  }, [rankScope, activeTrendPoints])

  // 最近一次有效考试与可比上次考试的指标
  const latestTotal = summary.latest ? examTotal(summary.latest) : null
  const previousTotal = summary.previous ? examTotal(summary.previous) : null

  const totalRateDelta =
    latestTotal !== null
    && latestTotal.rate !== null
    && previousTotal !== null
    && previousTotal.rate !== null
      ? formatRateDelta(latestTotal.rate - previousTotal.rate)
      : null

  const classRankDelta =
    summary.latest && summary.previous
      ? formatRankDelta(summary.previous.class_rank, summary.latest.class_rank)
      : null

  const gradeRankDelta =
    summary.latest && summary.previous
      ? formatRankDelta(summary.previous.grade_rank, summary.latest.grade_rank)
      : null

  const hasClassRank = summary.exams.some((exam) => exam.class_rank !== null)
  const hasGradeRank = summary.exams.some((exam) => exam.grade_rank !== null)
  const showMultiSubjectNav = summary.subjects.length >= 2
  const showRankingNav = hasClassRank || hasGradeRank
  const validExams = summary.exams.filter((exam) => examTotal(exam).score !== null)
  const bestExamEntry = validExams.reduce<{ name: string; score: number; full: number; rate: number | null } | null>(
    (best, exam) => {
      const total = examTotal(exam)
      if (total.score === null) return best
      if (!best || (total.rate ?? -1) > (best.rate ?? -1)) {
        return { name: exam.name, score: total.score, full: total.full, rate: total.rate }
      }
      return best
    },
    null,
  )
  const hasMultiSubjects = (summary.latest?.scores.length ?? 0) >= 2
  const hasStagePoints = summary.focus.length > 0 || summary.praise.length > 0

  // 任务与复查统计
  const completedTaskCount = tasks.filter(
    (t) => t.status === 'done' || t.status === 'verified',
  ).length
  const completionRate = tasks.length > 0 ? (completedTaskCount / tasks.length) * 100 : null
  const reviewAccuracy =
    summary.reviewTotal > 0 ? (summary.reviewCorrect / summary.reviewTotal) * 100 : null

  // 首页任务预览：优先展示逾期 -> 进行中 -> 待复查
  const previewTasks = useMemo(() => {
    const ordered: Task[] = []
    const added = new Set<string>()
    const pushIfNew = (list: Task[]) => {
      for (const t of list) {
        if (!added.has(t.id)) {
          added.add(t.id)
          ordered.push(t)
        }
      }
    }
    pushIfNew(summary.overdue)
    pushIfNew(summary.pending)
    pushIfNew(summary.awaiting)
    pushIfNew(tasks)
    return ordered.slice(0, 5)
  }, [summary.overdue, summary.pending, summary.awaiting, tasks])

  // 任务视图筛选
  const taskSubjects = useMemo(() => {
    const set = new Set<string>()
    for (const t of tasks) {
      if (t.subject) set.add(t.subject)
    }
    return Array.from(set)
  }, [tasks])

  const effectiveTaskSubjectFilter =
    taskSubjectFilter === 'all' || taskSubjects.includes(taskSubjectFilter)
      ? taskSubjectFilter
      : 'all'

  const filteredTasks = useMemo(() => {
    return tasks.filter((task) => {
      if (effectiveTaskSubjectFilter !== 'all' && task.subject !== effectiveTaskSubjectFilter) {
        return false
      }
      if (taskFilter === 'pending') return task.status === 'pending'
      if (taskFilter === 'overdue') return overdueIdSet.has(task.id)
      if (taskFilter === 'awaiting') return task.status === 'done'
      if (taskFilter === 'verified') return task.status === 'verified'
      return true
    })
  }, [tasks, taskFilter, effectiveTaskSubjectFilter, overdueIdSet])

  const filteredExams = useMemo(() => {
    if (effectiveExamCategoryFilter === 'all') return summary.exams
    return summary.exams.filter((exam) => exam.category === effectiveExamCategoryFilter)
  }, [summary.exams, effectiveExamCategoryFilter])

  // 跳转辅助
  const openSubjectDetail = (subject: string) => {
    setSelectedCategory(summary.latest?.category ?? '')
    setSelectedDetailExamId(summary.latest?.id ?? '')
    setSelectedSubject(subject)
    setActiveView('subjects')
  }

  const openReportForExam = (examId?: string) => {
    setSelectedReportExamId(examId ?? '')
    setActiveView('report')
  }

  const openMistakesWithFilter = (filter: MistakeBookFilterPreset) => {
    setMistakeFilterPreset((prev) => ({ nonce: prev.nonce + 1, filter }))
    setActiveView('mistakes')
  }

  const openHandoutWithPreset = (preset?: HandoutPreset) => {
    setHandoutPreset((prev) => ({ nonce: prev.nonce + 1, preset }))
    setActiveView('handout')
  }

  // 学生档案摘要元信息
  const studentMetaParts = [
    student.school,
    student.class_name,
    student.term,
    `目标得分率 ${formatRate(student.target_rate)}`,
  ].filter((part): part is string => Boolean(part))

  const hasExams = summary.exams.length > 0
  const allExamsAbsent = hasExams && summary.latest === null

  // 趋势图通用筛选控件（考试类别 + 学科切换）
  const renderTrendFilters = () => {
    if (categories.length === 0) return null
    return (
      <>
        {categories.length > 1 && <div className={styles.filterGroup} role="group" aria-label="选择考试类别">
          <span className={styles.filterLabel}>考试类别</span>
          <div className={styles.pillRow}>
            {categories.map((cat) => (
              <button
                key={cat}
                type="button"
                className={`${styles.pillButton} ${effectiveCategory === cat ? styles.pillButtonActive : ''}`}
                aria-pressed={effectiveCategory === cat}
                onClick={() => setSelectedCategory(cat)}
              >
                {cat}
              </button>
            ))}
          </div>
        </div>}

        <div className={styles.filterGroup} role="group" aria-label="选择学科">
          <span className={styles.filterLabel}>学科维度</span>
          <div className={styles.pillRow}>
            <button
              type="button"
              className={`${styles.pillButton} ${effectiveSubject === '' ? styles.pillButtonActive : ''}`}
              aria-pressed={effectiveSubject === ''}
              onClick={() => setSelectedSubject('')}
            >
              总分
            </button>
            {groupSubjects.map((sub) => (
              <button
                key={sub}
                type="button"
                className={`${styles.pillButton} ${effectiveSubject === sub ? styles.pillButtonActive : ''}`}
                aria-pressed={effectiveSubject === sub}
                onClick={() => setSelectedSubject(sub)}
              >
                {sub}
              </button>
            ))}
          </div>
        </div>
      </>
    )
  }

  // 任务行渲染（pending / done 可勾选切换；verified 仅允许编辑，不可勾选回退）
  const renderTaskRow = (task: Task) => {
    const isOverdue = overdueIdSet.has(task.id)
    const isVerified = task.status === 'verified'
    const isDone = task.status === 'done'
    const taskReviewRate =
      task.review_correct !== null && task.review_total !== null && task.review_total > 0
        ? (task.review_correct / task.review_total) * 100
        : null

    return (
      <li key={task.id} className={styles.taskRow}>
        <div className={styles.taskCheckWrap}>
          {isVerified ? (
            <span
              className={styles.taskVerifiedBadgeIcon}
              title="已复查的任务不可直接取消勾选，如需修改请点击编辑"
              aria-label="已复查"
            >
              <ShieldCheck size={16} aria-hidden="true" />
            </span>
          ) : (
            <button
              type="button"
              className={`${styles.taskCheckbox} ${isDone ? styles.taskCheckboxChecked : ''}`}
              onClick={() => onToggleTask(task)}
              disabled={mutationsDisabled}
              title={disabledReason ?? (isDone ? '切换回待完成' : '标记为已完成（待复查）')}
              aria-label={
                isDone ? `将任务“${task.title}”恢复为待完成` : `将任务“${task.title}”标记为已完成`
              }
              aria-pressed={isDone}
            >
              {isDone && <Check size={13} strokeWidth={2.8} aria-hidden="true" />}
            </button>
          )}
        </div>

        <div className={styles.taskBody}>
          <div className={styles.taskTitleLine}>
            <span className={`${styles.taskTitle} ${isDone || isVerified ? styles.taskTitleDone : ''}`}>
              {task.title}
            </span>
          </div>
          <div className={styles.taskMetaRow}>
            {task.subject && <span className={`${styles.tag} ${styles.tagNeutral}`}>{task.subject}</span>}
            {task.due_date && (
              <span className={styles.taskDueText}>截止 {formatDateCN(task.due_date)}</span>
            )}
            {isOverdue && <span className={`${styles.tag} ${styles.tagRed}`}>已逾期</span>}
            {isDone && <span className={`${styles.tag} ${styles.tagAmber}`}>待复查</span>}
            {isVerified && (
              <span className={`${styles.tag} ${styles.tagGreen}`}>
                已复查
                {task.review_correct !== null && task.review_total !== null && task.review_total > 0
                  ? ` · ${task.review_correct}/${task.review_total}（${formatRate(taskReviewRate)}）`
                  : ''}
              </span>
            )}
          </div>
        </div>

        <div className={styles.taskRowActions}>
          <button
            type="button"
            className={styles.taskEditBtn}
            onClick={() => onEditTask(task)}
            disabled={mutationsDisabled}
            title={disabledReason ?? (isDone ? '编辑任务并录入复查结果' : '编辑任务')}
          >
            <Pencil size={13} aria-hidden="true" />
            <span>{isDone ? '录复查' : '编辑'}</span>
          </button>
        </div>
      </li>
    )
  }

  return (
    <div className={styles.root} aria-busy={busy}>
      {/* 顶部标题区（屏幕展示，打印报告时隐藏） */}
      <header className={`${styles.heroHeader} ${styles.noPrint}`}>
        <div className={styles.heroLeft}>
          <p className={styles.eyebrow}>{VIEW_META[activeView].eyebrow}</p>
          <h1 className={styles.heroTitle}>
            这里是 <span className={styles.heroStudentName}>{student.name}</span> 的成长档案
          </h1>
          <p className={styles.heroSubtitle}>
            {studentMetaParts.length > 0
              ? studentMetaParts.join(' · ')
              : !hasExams
                ? '录入首场考试或导入答卷后，系统自动生成课前总览与专项讲义'
                : '查看学情态势、布置练习与阶段复盘'}
          </p>
        </div>

        <div className={styles.heroActions}>
          {demo && (
            <span
              className={styles.demoBadge}
              title="当前为内置演示数据，仅供功能预览，不可修改"
            >
              <Sparkles size={13} aria-hidden="true" />
              虚构演示数据 · 只读
            </span>
          )}
          {onOpenGrading && (
            <button
              type="button"
              className={demo ? styles.secondaryButton : styles.primaryButton}
              onClick={onOpenGrading}
              disabled={busy}
              title={
                demo
                  ? '演示档案不可写，点击查看说明并新建真实学生档案'
                  : '上传私有答卷、批改学生上传或关联标准卷核分'
              }
            >
              <UploadCloud size={15} aria-hidden="true" />
              导入答卷
              {!demo && pendingWorksCount > 0 && (
                <span className={styles.heroBadge}>{pendingWorksCount} 待批</span>
              )}
            </button>
          )}
          <button
            type="button"
            className={onOpenGrading && !demo ? styles.secondaryButton : styles.primaryButton}
            onClick={onAddExam}
            disabled={mutationsDisabled}
            title={disabledReason ?? '录入新的考试与各科成绩'}
          >
            <Pencil size={15} aria-hidden="true" />
            录入成绩
          </button>
        </div>
      </header>

      {/* 页面内横向主导航（按老师高频工作流收口为 5 个主入口；多科或有排名档案按需追加） */}
      <nav aria-label="学情分析模块导航" className={`${styles.viewNav} ${styles.noPrint}`}>
        {(
          [
            {
              id: 'overview',
              label: '课前总览',
              icon: BarChart3,
              count: null,
              active: activeView === 'overview',
              target: 'overview' as DashboardView,
            },
            {
              id: 'work',
              label: '错题与任务',
              icon: BookOpen,
              count: summary.pending.length + summary.awaiting.length || null,
              active: activeView === 'mistakes' || activeView === 'tasks',
              target: (demo ? 'tasks' : 'mistakes') as DashboardView,
            },
            {
              id: 'prep',
              label: '讲义与避坑',
              icon: FilePlus2,
              count: null,
              active: activeView === 'handout' || activeView === 'cheatSheet',
              target: 'handout' as DashboardView,
            },
            {
              id: 'reportGroup',
              label: '复盘报告',
              icon: FileText,
              count: null,
              active: activeView === 'briefing' || activeView === 'report',
              target: (demo ? 'report' : 'briefing') as DashboardView,
            },
            {
              id: 'exams',
              label: '考试与原卷',
              icon: Calendar,
              count: summary.exams.length || null,
              active: activeView === 'exams',
              target: 'exams' as DashboardView,
            },
            ...(showMultiSubjectNav
              ? [{
                  id: 'subjects',
                  label: '学科分析',
                  icon: TrendingUp,
                  count: summary.subjects.length || null,
                  active: activeView === 'subjects',
                  target: 'subjects' as DashboardView,
                }]
              : []),
            ...(showRankingNav
              ? [{
                  id: 'rankings',
                  label: '排名分析',
                  icon: Trophy,
                  count: null,
                  active: activeView === 'rankings',
                  target: 'rankings' as DashboardView,
                }]
              : []),
          ]
        ).map(({ id, label, icon: Icon, count, active, target }) => (
          <button
            key={id}
            type="button"
            className={`${styles.viewNavItem} ${active ? styles.viewNavItemActive : ''}`}
            aria-current={active ? 'page' : undefined}
            onClick={() => setActiveView(target)}
          >
            <Icon size={15} aria-hidden="true" />
            <span>{label}</span>
            {count !== null && count > 0 && (
              <span className={`${styles.navCount} ${active ? styles.navCountActive : ''}`}>
                {count}
              </span>
            )}
          </button>
        ))}
      </nav>

      {/* 分组二级切换栏 */}
      {(activeView === 'mistakes' || activeView === 'tasks') && (
        <div className={`${styles.subTabBar} ${styles.noPrint}`} role="tablist" aria-label="错题与任务切换">
          <button
            type="button"
            role="tab"
            aria-selected={activeView === 'mistakes'}
            className={`${styles.subTabBtn} ${activeView === 'mistakes' ? styles.subTabBtnActive : ''}`}
            onClick={() => setActiveView('mistakes')}
          >
            <BookOpen size={14} aria-hidden="true" />
            错题本与重做卷
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={activeView === 'tasks'}
            className={`${styles.subTabBtn} ${activeView === 'tasks' ? styles.subTabBtnActive : ''}`}
            onClick={() => setActiveView('tasks')}
          >
            <ListTodo size={14} aria-hidden="true" />
            任务与复查
          </button>
        </div>
      )}

      {(activeView === 'handout' || activeView === 'cheatSheet') && (
        <div className={`${styles.subTabBar} ${styles.noPrint}`} role="tablist" aria-label="讲义与避坑切换">
          <button
            type="button"
            role="tab"
            aria-selected={activeView === 'handout'}
            className={`${styles.subTabBtn} ${activeView === 'handout' ? styles.subTabBtnActive : ''}`}
            onClick={() => setActiveView('handout')}
          >
            <FilePlus2 size={14} aria-hidden="true" />
            专项提分讲义
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={activeView === 'cheatSheet'}
            className={`${styles.subTabBtn} ${activeView === 'cheatSheet' ? styles.subTabBtnActive : ''}`}
            onClick={() => setActiveView('cheatSheet')}
          >
            <ClipboardCheck size={14} aria-hidden="true" />
            考前避坑清单
          </button>
        </div>
      )}

      {(activeView === 'briefing' || activeView === 'report') && (
        <div className={`${styles.subTabBar} ${styles.noPrint}`} role="tablist" aria-label="复盘报告切换">
          <button
            type="button"
            role="tab"
            aria-selected={activeView === 'briefing'}
            className={`${styles.subTabBtn} ${activeView === 'briefing' ? styles.subTabBtnActive : ''}`}
            onClick={() => setActiveView('briefing')}
          >
            <Sparkles size={14} aria-hidden="true" />
            阶段复盘简报
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={activeView === 'report'}
            className={`${styles.subTabBtn} ${activeView === 'report' ? styles.subTabBtnActive : ''}`}
            onClick={() => setActiveView('report')}
          >
            <FileText size={14} aria-hidden="true" />
            单场考试报告
          </button>
        </div>
      )}

      {/* ==================== 视图 1：课前总览（一页三区决策单） ==================== */}
      {activeView === 'overview' && !demo && (
        <div className={styles.viewStack}>
          {(!hasExams || allExamsAbsent) && (
            <section className={styles.emptyGuideBanner} role="region" aria-label="成绩录入引导">
              <div className={styles.emptyGuideContent}>
                <span className={styles.emptyGuideIcon} aria-hidden="true">
                  <AlertTriangle size={20} />
                </span>
                <div className={styles.emptyGuideText}>
                  <h2 className={styles.emptyGuideTitle}>
                    {!hasExams
                      ? '还没有为该学生录入考试成绩'
                      : `已记录 ${summary.exams.length} 场考试，但当前全部为缺考或未出分`}
                  </h2>
                  <p className={styles.emptyGuideDesc}>
                    {!hasExams
                      ? '录入第一场考试或导入批改答卷后，课前总览会自动生成总分走势、六题段诊断与优先突破建议。'
                      : '系统严格区分缺考与 0 分，不会用 0 分填充曲线。待出分后可点击编辑补录。'}
                  </p>
                </div>
              </div>
              <div className={styles.emptyGuideActions}>
                {onOpenGrading && (
                  <button
                    type="button"
                    className={styles.primaryButton}
                    onClick={onOpenGrading}
                    disabled={busy}
                  >
                    <UploadCloud size={15} aria-hidden="true" />
                    导入答卷
                  </button>
                )}
                <button
                  type="button"
                  className={onOpenGrading ? styles.secondaryButton : styles.primaryButton}
                  onClick={onAddExam}
                  disabled={mutationsDisabled}
                  title={disabledReason}
                >
                  <FilePlus2 size={15} aria-hidden="true" />
                  {hasExams ? '录入新考试' : '录入第一场考试'}
                </button>
              </div>
            </section>
          )}

          <SprintInsightsPanel
            key={student.id}
            studentId={student.id}
            studentName={student.name}
            busy={busy}
            range={overviewRange}
            onRangeChange={setOverviewRange}
            latestSummary={{
              score: latestTotal?.score ?? null,
              full: latestTotal?.full ?? 150,
              rate: latestTotal?.rate ?? null,
              targetRate: student.target_rate,
              validExamCount: validExams.length,
              bestScore: bestExamEntry?.score ?? null,
              bestFull: bestExamEntry?.full ?? null,
              bestName: bestExamEntry?.name ?? null,
              latestName: summary.latest?.name ?? null,
            }}
            trendChart={
              hasExams ? (
                <TrendChart
                  points={overviewTrendPoints}
                  subjectLabel={effectiveSubject || '总分'}
                  category={effectiveCategory}
                  targetRate={student.target_rate}
                  studentName={student.name}
                  compact
                  showExport={false}
                  filters={categories.length > 1 || groupSubjects.length > 1 ? renderTrendFilters() : undefined}
                />
              ) : undefined
            }
            taskLoop={{
              pendingCount: summary.pending.length,
              overdueCount: summary.overdue.length,
              awaitingCount: summary.awaiting.length,
              verifiedCount: summary.verifiedCount,
              content: previewTasks.length === 0 ? (
                <p className={styles.calmNote}>当前没有待跟进任务，可从上方勾选薄弱点一键建任务。</p>
              ) : (
                <ul className={styles.taskList}>{previewTasks.slice(0, 3).map(renderTaskRow)}</ul>
              ),
            }}
            onOpenMistakes={openMistakesWithFilter}
            onOpenBriefing={() => setActiveView('briefing')}
            onOpenHandout={openHandoutWithPreset}
            onOpenTasks={() => setActiveView('tasks')}
            onOpenExams={() => setActiveView('exams')}
            onOpenGrading={onOpenGrading}
            onAddTask={onAddTask}
            onAddTaskWithPreset={(preset) => {
              if (onAddTaskWithPreset) onAddTaskWithPreset(preset)
              else onAddTask()
            }}
          />
        </div>
      )}

      {/* ==================== 演示模式总览 ==================== */}
      {activeView === 'overview' && demo && (
        <div className={styles.viewStack}>
          {/* 核心 KPI 卡片（无排名档案自动隐藏空排名卡，换成考试走势速览） */}
          <section className={styles.kpiGrid} aria-label="核心学情指标">
            {/* 卡 1：最近总分 */}
            <div className={styles.kpiCard}>
              <div className={styles.kpiHeader}>
                <span className={styles.kpiLabel}>最近总分</span>
                <span className={`${styles.kpiIconBox} ${styles.kpiIconOrange}`}>
                  <Award size={16} aria-hidden="true" />
                </span>
              </div>
              <div className={styles.kpiValueRow}>
                {summary.latest && latestTotal ? (
                  latestTotal.score !== null ? (
                    <>
                      <span className={styles.kpiValue}>{formatScore(latestTotal.score)}</span>
                      <span className={styles.kpiUnit}>/ {formatScore(latestTotal.full)} 分</span>
                    </>
                  ) : (
                    <span className={styles.kpiValueMuted}>
                      {latestTotal.missing > 0 ? `${latestTotal.missing} 科无成绩` : '未计总分'}
                    </span>
                  )
                ) : (
                  <span className={styles.kpiValueMuted}>暂无数据</span>
                )}
              </div>
              <p className={styles.kpiDesc}>
                {summary.latest && latestTotal
                  ? latestTotal.rate !== null
                    ? `总分得分率 ${formatRate(latestTotal.rate)} · 目标 ${formatRate(student.target_rate)}`
                    : `暂不计总分，已出分科目 ${summary.latest.scores.length - latestTotal.missing}/${summary.latest.scores.length}`
                  : allExamsAbsent
                    ? '已有考试均缺考或未出分'
                    : '录入首场考试后自动计算'}
              </p>
              <div className={styles.kpiFooter}>
                <span className={styles.kpiFooterMeta}>
                  {summary.latest
                    ? `${summary.latest.name} · ${formatDateCN(summary.latest.exam_date)}`
                    : '等待有效考试成绩'}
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
                    {totalRateDelta.tone === 'up' ? '↑ ' : totalRateDelta.tone === 'down' ? '↓ ' : ''}
                    {totalRateDelta.label}
                  </span>
                )}
              </div>
            </div>

            {/* 卡 2：班级总排名（有排名数据时显示） */}
            {hasClassRank && (
              <div className={styles.kpiCard}>
                <div className={styles.kpiHeader}>
                  <span className={styles.kpiLabel}>班级总排名</span>
                  <span className={`${styles.kpiIconBox} ${styles.kpiIconGreen}`}>
                    <Trophy size={16} aria-hidden="true" />
                  </span>
                </div>
                <div className={styles.kpiValueRow}>
                  {summary.latest?.class_rank !== null && summary.latest?.class_rank !== undefined ? (
                    <>
                      <span className={styles.kpiValue}>第 {summary.latest.class_rank} 名</span>
                      {summary.latest.class_size !== null && (
                        <span className={styles.kpiUnit}>/ {summary.latest.class_size} 人</span>
                      )}
                    </>
                  ) : (
                    <span className={styles.kpiValueMuted}>
                      {summary.latest ? '未公布' : '暂无数据'}
                    </span>
                  )}
                </div>
                <p className={styles.kpiDesc}>
                  {summary.latest
                    ? formatRankPercentile(summary.latest.class_rank, summary.latest.class_size)
                      ? `${formatRankPercentile(summary.latest.class_rank, summary.latest.class_size)} · 班级位次`
                      : summary.latest.class_rank !== null
                        ? '未填写班级总人数'
                        : '可在编辑考试中补充班级名次'
                    : '录入考试名次后追踪进步'}
                </p>
                <div className={styles.kpiFooter}>
                  {classRankDelta ? (
                    <span
                      className={`${styles.deltaBadge} ${
                        classRankDelta.tone === 'up'
                          ? styles.deltaUp
                          : classRankDelta.tone === 'down'
                            ? styles.deltaDown
                            : styles.deltaFlat
                      }`}
                    >
                      {classRankDelta.tone === 'up' ? '↑ ' : classRankDelta.tone === 'down' ? '↓ ' : ''}
                      {classRankDelta.label}
                    </span>
                  ) : (
                    <button
                      type="button"
                      className={styles.inlineLinkBtn}
                      onClick={() => setActiveView('rankings')}
                    >
                      查看排名趋势 →
                    </button>
                  )}
                </div>
              </div>
            )}

            {/* 卡 3：年级总排名（有排名数据时显示） */}
            {hasGradeRank && (
              <div className={styles.kpiCard}>
                <div className={styles.kpiHeader}>
                  <span className={styles.kpiLabel}>年级总排名</span>
                  <span className={`${styles.kpiIconBox} ${styles.kpiIconBlue}`}>
                    <TrendingUp size={16} aria-hidden="true" />
                  </span>
                </div>
                <div className={styles.kpiValueRow}>
                  {summary.latest?.grade_rank !== null && summary.latest?.grade_rank !== undefined ? (
                    <>
                      <span className={styles.kpiValue}>第 {summary.latest.grade_rank} 名</span>
                      {summary.latest.grade_size !== null && (
                        <span className={styles.kpiUnit}>/ {summary.latest.grade_size} 人</span>
                      )}
                    </>
                  ) : (
                    <span className={styles.kpiValueMuted}>
                      {summary.latest ? '未公布' : '暂无数据'}
                    </span>
                  )}
                </div>
                <p className={styles.kpiDesc}>
                  {summary.latest
                    ? formatRankPercentile(summary.latest.grade_rank, summary.latest.grade_size)
                      ? `${formatRankPercentile(summary.latest.grade_rank, summary.latest.grade_size)} · 年级位次`
                      : summary.latest.grade_rank !== null
                        ? '未填写年级总人数'
                        : '可在编辑考试中补充年级名次'
                    : '支持跨场次对比同组位次'}
                </p>
                <div className={styles.kpiFooter}>
                  {gradeRankDelta ? (
                    <span
                      className={`${styles.deltaBadge} ${
                        gradeRankDelta.tone === 'up'
                          ? styles.deltaUp
                          : gradeRankDelta.tone === 'down'
                            ? styles.deltaDown
                            : styles.deltaFlat
                      }`}
                    >
                      {gradeRankDelta.tone === 'up' ? '↑ ' : gradeRankDelta.tone === 'down' ? '↓ ' : ''}
                      {gradeRankDelta.label}
                    </span>
                  ) : (
                    <button
                      type="button"
                      className={styles.inlineLinkBtn}
                      onClick={() => setActiveView('rankings')}
                    >
                      进入排名分析 →
                    </button>
                  )}
                </div>
              </div>
            )}

            {/* 无排名档案替代卡：考试记录与历史最高分 */}
            {!hasClassRank && !hasGradeRank && hasExams && (
              <div className={styles.kpiCard}>
                <div className={styles.kpiHeader}>
                  <span className={styles.kpiLabel}>考试记录与最高分</span>
                  <span className={`${styles.kpiIconBox} ${styles.kpiIconGreen}`}>
                    <TrendingUp size={16} aria-hidden="true" />
                  </span>
                </div>
                <div className={styles.kpiValueRow}>
                  {bestExamEntry ? (
                    <>
                      <span className={styles.kpiValue}>{formatScore(bestExamEntry.score)}</span>
                      <span className={styles.kpiUnit}>/ {formatScore(bestExamEntry.full)} 分</span>
                    </>
                  ) : (
                    <span className={styles.kpiValueMuted}>暂无有效分</span>
                  )}
                </div>
                <p className={styles.kpiDesc}>
                  {bestExamEntry
                    ? `已录 ${validExams.length} 场有效考试 · 最高 ${bestExamEntry.name}`
                    : `已录 ${summary.exams.length} 场考试，均暂未出分`}
                </p>
                <div className={styles.kpiFooter}>
                  <button
                    type="button"
                    className={styles.inlineLinkBtn}
                    onClick={() => setActiveView('exams')}
                  >
                    查看全部考试 →
                  </button>
                </div>
              </div>
            )}

            {/* 卡 4：待完成任务 */}
            <div className={styles.kpiCard}>
              <div className={styles.kpiHeader}>
                <span className={styles.kpiLabel}>待完成任务</span>
                <span className={`${styles.kpiIconBox} ${styles.kpiIconAmber}`}>
                  <ClipboardCheck size={16} aria-hidden="true" />
                </span>
              </div>
              <div className={styles.kpiValueRow}>
                <span className={styles.kpiValue}>{summary.pending.length}</span>
                <span className={styles.kpiUnit}>项</span>
              </div>
              <p className={styles.kpiDesc}>完成练习后，另行记录复查结果</p>
              <div className={styles.kpiFooter}>
                <div className={styles.kpiTagCluster}>
                  <span
                    className={`${styles.tag} ${summary.overdue.length > 0 ? styles.tagRed : styles.tagNeutral}`}
                  >
                    逾期 {summary.overdue.length} 项
                  </span>
                  <span
                    className={`${styles.tag} ${summary.awaiting.length > 0 ? styles.tagAmber : styles.tagNeutral}`}
                  >
                    待复查 {summary.awaiting.length} 项
                  </span>
                  <span className={`${styles.tag} ${styles.tagGreen}`}>
                    已复查 {summary.verifiedCount} 项
                  </span>
                </div>
              </div>
            </div>
          </section>

          {/* 演示模式不渲染真实 SprintInsightsPanel */}

          {/* 无考试或全缺考时的清晰录入引导 */}
          {(!hasExams || allExamsAbsent) && (
            <section className={styles.emptyGuideBanner} role="region" aria-label="成绩录入引导">
              <div className={styles.emptyGuideContent}>
                <span className={styles.emptyGuideIcon} aria-hidden="true">
                  <AlertTriangle size={20} />
                </span>
                <div className={styles.emptyGuideText}>
                  <h2 className={styles.emptyGuideTitle}>
                    {!hasExams
                      ? '还没有为该学生录入考试成绩'
                      : `已记录 ${summary.exams.length} 场考试，但当前全部为缺考或未出分`}
                  </h2>
                  <p className={styles.emptyGuideDesc}>
                    {!hasExams
                      ? '录入第一场考试（含各科分数、满分与可选排名）后，系统将自动生成成绩趋势图、学科目标对比、当前关注建议与可打印考试报告。'
                      : '系统严格区分缺考与 0 分，不会用 0 分填充曲线。待成绩公布后，可点击下方按钮编辑补录或新增考试。'}
                  </p>
                </div>
              </div>
              <div className={styles.emptyGuideActions}>
                {onOpenGrading && (
                  <button
                    type="button"
                    className={styles.primaryButton}
                    onClick={onOpenGrading}
                    disabled={busy}
                    title={
                      demo
                        ? '演示档案不可写，新建真实学生后即可导入答卷'
                        : '导入私有已作答试卷或选标准卷自动批改'
                    }
                  >
                    <UploadCloud size={15} aria-hidden="true" />
                    导入答卷
                  </button>
                )}
                {allExamsAbsent && summary.exams[0] && (
                  <button
                    type="button"
                    className={styles.secondaryButton}
                    onClick={() => {
                      const firstExam = summary.exams[0]
                      if (firstExam) onEditExam(firstExam)
                    }}
                    disabled={mutationsDisabled}
                    title={disabledReason}
                  >
                    <Pencil size={15} aria-hidden="true" />
                    补录最近考试
                  </button>
                )}
                <button
                  type="button"
                  className={onOpenGrading ? styles.secondaryButton : styles.primaryButton}
                  onClick={onAddExam}
                  disabled={mutationsDisabled}
                  title={disabledReason}
                >
                  <FilePlus2 size={15} aria-hidden="true" />
                  {hasExams ? '录入新考试' : '录入第一场考试'}
                </button>
              </div>
            </section>
          )}

          {/* 主内容紧凑左右分栏 */}
          <div className={styles.mainSplit}>
            {/* 左列：趋势图 + 各科概览柱图 */}
            <div className={styles.mainLeft}>
              <TrendChart
                points={activeTrendPoints}
                subjectLabel={effectiveSubject || '总分'}
                category={effectiveCategory}
                targetRate={student.target_rate}
                studentName={student.name}
                filters={renderTrendFilters()}
                headerAction={
                  <button
                    type="button"
                    className={styles.linkAction}
                    onClick={() => setActiveView('subjects')}
                  >
                    学科分析
                    <ArrowRight size={14} aria-hidden="true" />
                  </button>
                }
              />

              {hasMultiSubjects && (
                <SubjectBarChart
                  exam={summary.latest}
                  targetRate={student.target_rate}
                  studentName={student.name}
                  onSelectSubject={openSubjectDetail}
                  headerAction={
                    <button
                      type="button"
                      className={styles.linkAction}
                      onClick={() => openSubjectDetail(effectiveSubject)}
                    >
                      学科详情
                      <ArrowRight size={14} aria-hidden="true" />
                    </button>
                  }
                />
              )}
            </div>

            {/* 右列：学习任务（含推进率/复查率） + 合并后的阶段要点 */}
            <div className={styles.mainRight}>
              {/* 近期任务 */}
              <section className={styles.card} aria-label="近期学习任务">
                <div className={styles.cardHeader}>
                  <div className={styles.cardTitleGroup}>
                    <div className={styles.cardTitleRow}>
                      <span className={styles.accentDot} aria-hidden="true" />
                      <h2 className={styles.cardTitle}>学习任务</h2>
                    </div>
                    <p className={styles.cardSubtitle}>
                      待完成 {summary.pending.length} 项 · 逾期 {summary.overdue.length} 项 · 待复查{' '}
                      {summary.awaiting.length} 项
                      {completionRate !== null ? ` · 推进率 ${formatRate(completionRate)}` : ''}
                      {reviewAccuracy !== null ? ` · 复查正确率 ${formatRate(reviewAccuracy)}` : ''}
                    </p>
                  </div>
                  <div className={styles.cardActions}>
                    <button
                      type="button"
                      className={styles.ghostButton}
                      onClick={onAddTask}
                      disabled={mutationsDisabled}
                      title={disabledReason ?? '新建学习或错题巩固任务'}
                    >
                      <Plus size={14} aria-hidden="true" />
                      新建
                    </button>
                    <button
                      type="button"
                      className={styles.linkAction}
                      onClick={() => setActiveView('tasks')}
                    >
                      全部任务
                      <ArrowRight size={14} aria-hidden="true" />
                    </button>
                  </div>
                </div>

                {previewTasks.length === 0 ? (
                  <div className={styles.emptyInlineBox}>
                    <p className={styles.calmNote}>
                      还没有安排跟进任务，可针对薄弱知识点新建练习与复查计划。
                    </p>
                    <button
                      type="button"
                      className={styles.secondaryButton}
                      onClick={onAddTask}
                      disabled={mutationsDisabled}
                      title={disabledReason}
                    >
                      <Plus size={14} aria-hidden="true" />
                      新建任务
                    </button>
                  </div>
                ) : (
                  <ul className={styles.taskList}>{previewTasks.map(renderTaskRow)}</ul>
                )}
              </section>

              {/* 阶段要点（合并原“当前关注”与“值得肯定”，无内容时自动隐藏） */}
              {hasStagePoints && (
                <section className={styles.card} aria-label="阶段要点">
                  <div className={styles.cardHeader}>
                    <div className={styles.cardTitleGroup}>
                      <div className={styles.cardTitleRow}>
                        <span className={styles.accentDot} aria-hidden="true" />
                        <h2 className={styles.cardTitle}>阶段要点</h2>
                      </div>
                      <p className={styles.cardSubtitle}>优先关注风险与已达标亮点</p>
                    </div>
                    <button
                      type="button"
                      className={styles.linkAction}
                      onClick={() => setActiveView('subjects')}
                    >
                      查看全部
                      <ArrowRight size={14} aria-hidden="true" />
                    </button>
                  </div>

                  {summary.focus.length > 0 && (
                    <ol className={styles.focusList}>
                      {summary.focus.slice(0, 2).map((item, idx) => (
                        <li key={`focus-${idx}`} className={styles.focusItem}>
                          <span className={styles.focusIndex}>{idx + 1}</span>
                          <p className={styles.focusText}>{item}</p>
                        </li>
                      ))}
                    </ol>
                  )}

                  {summary.praise.length > 0 && (
                    <ul className={styles.praiseList}>
                      {summary.praise.slice(0, 2).map((item, idx) => (
                        <li key={`praise-${idx}`} className={styles.praiseItem}>
                          <CheckCircle2 size={16} className={styles.praiseIcon} aria-hidden="true" />
                          <p className={styles.praiseText}>{item}</p>
                        </li>
                      ))}
                    </ul>
                  )}
                </section>
              )}
            </div>
          </div>
        </div>
      )}

      {/* ==================== 视图 2：学科分析 ==================== */}
      {activeView === 'subjects' && (
        <div className={styles.viewStack}>
          <div className={styles.subviewBar}>
            <button
              type="button"
              className={styles.backButton}
              onClick={() => setActiveView('overview')}
            >
              <ArrowLeft size={15} aria-hidden="true" />
              返回学情总览
            </button>
            {summary.exams.length > 0 && effectiveDetailExam && (
              <label className={styles.selectField}>
                <span className={styles.selectLabel}>对比考试</span>
                <select
                  className={styles.selectControl}
                  value={effectiveDetailExam.id}
                  onChange={(e) => {
                    const selected = summary.exams.find(exam => exam.id === e.target.value)
                    if (!selected) return
                    setSelectedCategory(selected.category)
                    setSelectedDetailExamId(selected.id)
                  }}
                  aria-label="选择要分析学科明细的考试"
                >
                  {summary.exams.map((exam) => (
                    <option key={exam.id} value={exam.id}>
                      {exam.name}（{exam.exam_date} · {exam.category}）
                    </option>
                  ))}
                </select>
              </label>
            )}
          </div>

          {!hasExams ? (
            <section className={styles.emptyGuideCard}>
              <h2 className={styles.emptyGuideTitle}>暂无学科分析数据</h2>
              <p className={styles.emptyGuideDesc}>
                录入考试成绩后，可在此对比各科趋势、班级均分与目标达成差距。
              </p>
              <button
                type="button"
                className={styles.primaryButton}
                onClick={onAddExam}
                disabled={mutationsDisabled}
                title={disabledReason}
              >
                <FilePlus2 size={15} aria-hidden="true" />
                录入第一场考试
              </button>
            </section>
          ) : (
            <>
              <TrendChart
                points={activeTrendPoints}
                subjectLabel={effectiveSubject || '总分'}
                category={effectiveCategory}
                targetRate={student.target_rate}
                studentName={student.name}
                filters={renderTrendFilters()}
              />

              <SubjectBarChart
                exam={effectiveDetailExam}
                targetRate={student.target_rate}
                studentName={student.name}
                onSelectSubject={(sub) => setSelectedSubject(sub)}
              />

              {/* 各科明细表 */}
              {effectiveDetailExam && (
                <section className={styles.card} aria-label="各科成绩明细对比">
                  <div className={styles.cardHeader}>
                    <div className={styles.cardTitleGroup}>
                      <div className={styles.cardTitleRow}>
                        <span className={styles.accentDot} aria-hidden="true" />
                        <h2 className={styles.cardTitle}>分科明细对比</h2>
                        <span className={styles.cardTitleSub}>{effectiveDetailExam.name}</span>
                      </div>
                      <p className={styles.cardSubtitle}>
                        点击任意学科行即可将上方趋势图切换至该学科
                        {summary.latest
                          && summary.previous
                          && effectiveDetailExam.id === summary.latest.id
                          ? ` · 变化列对比上次同组考试（${summary.previous.name}）`
                          : ''}
                      </p>
                    </div>
                    <button
                      type="button"
                      className={styles.ghostButton}
                      onClick={() => openReportForExam(effectiveDetailExam.id)}
                    >
                      <FileText size={14} aria-hidden="true" />
                      本场报告
                    </button>
                  </div>

                  {effectiveDetailExam.scores.length === 0 ? (
                    <p className={styles.calmNote}>该场考试暂无分科明细。</p>
                  ) : (
                    <div className={styles.tableWrap}>
                      <table className={styles.dataTable}>
                        <thead>
                          <tr>
                            <th scope="col">学科</th>
                            <th scope="col">原始分 / 满分</th>
                            <th scope="col">得分率</th>
                            <th scope="col">距目标</th>
                            <th scope="col">班级均分</th>
                            <th scope="col">班排</th>
                            <th scope="col">年排</th>
                            {summary.latest
                              && summary.previous
                              && effectiveDetailExam.id === summary.latest.id && (
                                <th scope="col">较上次得分率</th>
                              )}
                          </tr>
                        </thead>
                        <tbody>
                          {effectiveDetailExam.scores.map((item) => {
                            const rate = scoreRate(item.score, item.full_score)
                            const gap = rate !== null ? rate - student.target_rate : null
                            const prevScore =
                              summary.latest
                              && summary.previous
                              && effectiveDetailExam.id === summary.latest.id
                                ? summary.previous.scores.find((s) => s.subject === item.subject)
                                : undefined
                            const prevRate = prevScore
                              ? scoreRate(prevScore.score, prevScore.full_score)
                              : null
                            const delta =
                              rate !== null && prevRate !== null
                                ? formatRateDelta(rate - prevRate)
                                : null
                            const isSelected = effectiveSubject === item.subject

                            return (
                              <tr
                                key={item.subject}
                                className={isSelected ? styles.tableRowActive : undefined}
                              >
                                <td className={styles.tablePrimaryCell}>
                                  <button
                                    type="button"
                                    className={styles.tableLinkBtn}
                                    onClick={() => setSelectedSubject(item.subject)}
                                  >
                                    {item.subject}
                                  </button>
                                </td>
                                <td className={styles.tabular}>
                                  {item.score !== null
                                    ? `${formatScore(item.score)} / ${formatScore(item.full_score)}`
                                    : `缺考或未出分 / ${formatScore(item.full_score)}`}
                                </td>
                                <td className={styles.tabular}>{formatRate(rate)}</td>
                                <td className={styles.tabular}>
                                  {gap !== null ? (
                                    <span
                                      className={
                                        gap >= 0 ? styles.textPositive : styles.textWarning
                                      }
                                    >
                                      {gap >= 0 ? '+' : ''}
                                      {gap.toFixed(1)} 个百分点
                                    </span>
                                  ) : (
                                    '—'
                                  )}
                                </td>
                                <td className={styles.tabular}>
                                  {item.class_average !== null
                                    ? formatScore(item.class_average)
                                    : '—'}
                                </td>
                                <td className={styles.tabular}>
                                  {item.class_rank !== null
                                    ? `${item.class_rank}${effectiveDetailExam.class_size ? `/${effectiveDetailExam.class_size}` : ''}`
                                    : '—'}
                                </td>
                                <td className={styles.tabular}>
                                  {item.grade_rank !== null
                                    ? `${item.grade_rank}${effectiveDetailExam.grade_size ? `/${effectiveDetailExam.grade_size}` : ''}`
                                    : '—'}
                                </td>
                                {summary.latest
                                  && summary.previous
                                  && effectiveDetailExam.id === summary.latest.id && (
                                    <td className={styles.tabular}>
                                      {delta ? (
                                        <span
                                          className={`${styles.deltaBadge} ${
                                            delta.tone === 'up'
                                              ? styles.deltaUp
                                              : delta.tone === 'down'
                                                ? styles.deltaDown
                                                : styles.deltaFlat
                                          }`}
                                        >
                                          {delta.label}
                                        </span>
                                      ) : (
                                        '—'
                                      )}
                                    </td>
                                  )}
                              </tr>
                            )
                          })}
                        </tbody>
                      </table>
                    </div>
                  )}
                </section>
              )}

              {/* 完整关注与肯定列表 */}
              <div className={styles.twoColEqual}>
                <section className={styles.card} aria-label="全部关注项">
                  <div className={styles.cardHeader}>
                    <div className={styles.cardTitleRow}>
                      <span className={styles.accentDot} aria-hidden="true" />
                      <h2 className={styles.cardTitle}>全部当前关注（{summary.focus.length}）</h2>
                    </div>
                  </div>
                  {summary.focus.length === 0 ? (
                    <p className={styles.calmNote}>当前暂无需要额外预警的关注项。</p>
                  ) : (
                    <ol className={styles.focusList}>
                      {summary.focus.map((item, idx) => (
                        <li key={`all-focus-${idx}`} className={styles.focusItem}>
                          <span className={styles.focusIndex}>{idx + 1}</span>
                          <p className={styles.focusText}>{item}</p>
                        </li>
                      ))}
                    </ol>
                  )}
                </section>

                <section className={styles.card} aria-label="全部值得肯定项">
                  <div className={styles.cardHeader}>
                    <div className={styles.cardTitleRow}>
                      <span className={styles.accentDotGreen} aria-hidden="true" />
                      <h2 className={styles.cardTitle}>全部值得肯定（{summary.praise.length}）</h2>
                    </div>
                  </div>
                  {summary.praise.length === 0 ? (
                    <p className={styles.calmNote}>持续积累同组考试或复查数据后展示亮点。</p>
                  ) : (
                    <ul className={styles.praiseList}>
                      {summary.praise.map((item, idx) => (
                        <li key={`all-praise-${idx}`} className={styles.praiseItem}>
                          <CheckCircle2 size={16} className={styles.praiseIcon} aria-hidden="true" />
                          <p className={styles.praiseText}>{item}</p>
                        </li>
                      ))}
                    </ul>
                  )}
                </section>
              </div>
            </>
          )}
        </div>
      )}

      {/* ==================== 视图 3：排名分析 ==================== */}
      {activeView === 'rankings' && (
        <div className={styles.viewStack}>
          <div className={styles.subviewBar}>
            <button
              type="button"
              className={styles.backButton}
              onClick={() => setActiveView('overview')}
            >
              <ArrowLeft size={15} aria-hidden="true" />
              返回学情总览
            </button>
          </div>

          {!hasExams ? (
            <section className={styles.emptyGuideCard}>
              <h2 className={styles.emptyGuideTitle}>暂无排名分析记录</h2>
              <p className={styles.emptyGuideDesc}>
                录入考试成绩并填写班级或年级排名后，即可追踪同类别考试的位次变化与百分比区间。
              </p>
              <button
                type="button"
                className={styles.primaryButton}
                onClick={onAddExam}
                disabled={mutationsDisabled}
                title={disabledReason}
              >
                <FilePlus2 size={15} aria-hidden="true" />
                录入考试成绩
              </button>
            </section>
          ) : (
            <>
              <RankTrendChart
                points={activeTrendPoints}
                scope={effectiveRankScope}
                onScopeChange={setRankScope}
                subjectLabel={effectiveSubject || '总分'}
                category={effectiveCategory}
                studentName={student.name}
                filters={renderTrendFilters()}
              />

              <section className={styles.card} aria-label="同组历次排名明细">
                <div className={styles.cardHeader}>
                  <div className={styles.cardTitleGroup}>
                    <div className={styles.cardTitleRow}>
                      <span className={styles.accentDot} aria-hidden="true" />
                      <h2 className={styles.cardTitle}>
                        同组位次变化明细（{effectiveSubject || '总分'}）
                      </h2>
                    </div>
                    <p className={styles.cardSubtitle}>
                      按时间从新到旧排列 · 类别：{effectiveCategory}
                    </p>
                  </div>
                </div>

                {activeTrendPoints.length === 0 ? (
                  <p className={styles.calmNote}>当前分组下暂无考试记录。</p>
                ) : (
                  <div className={styles.tableWrap}>
                    <table className={styles.dataTable}>
                      <thead>
                        <tr>
                          <th scope="col">考试名称</th>
                          <th scope="col">日期</th>
                          <th scope="col">得分 / 得分率</th>
                          <th scope="col">班级排名</th>
                          <th scope="col">班排变化</th>
                          <th scope="col">年级排名</th>
                          <th scope="col">年排变化</th>
                        </tr>
                      </thead>
                      <tbody>
                        {[...activeTrendPoints].reverse().map((pt, revIdx, arr) => {
                          const prevPt = arr[revIdx + 1] ?? null
                          const cDelta = prevPt
                            ? formatRankDelta(prevPt.classRank, pt.classRank)
                            : null
                          const gDelta = prevPt
                            ? formatRankDelta(prevPt.gradeRank, pt.gradeRank)
                            : null
                          const classPct = formatRankPercentile(pt.classRank, pt.exam.class_size)
                          const gradePct = formatRankPercentile(pt.gradeRank, pt.exam.grade_size)

                          return (
                            <tr key={pt.exam.id}>
                              <td className={styles.tablePrimaryCell}>{pt.exam.name}</td>
                              <td className={styles.tabular}>{pt.exam.exam_date}</td>
                              <td className={styles.tabular}>
                                {pt.score !== null
                                  ? `${formatScore(pt.score)}/${formatScore(pt.full)}（${formatRate(pt.rate)}）`
                                  : '缺考 / 未计分'}
                              </td>
                              <td className={styles.tabular}>
                                {pt.classRank !== null ? (
                                  <>
                                    第 {pt.classRank} 名
                                    {pt.exam.class_size ? ` / ${pt.exam.class_size}` : ''}
                                    {classPct && (
                                      <span className={styles.tableSubInline}> · {classPct}</span>
                                    )}
                                  </>
                                ) : (
                                  '未公布'
                                )}
                              </td>
                              <td>
                                {cDelta ? (
                                  <span
                                    className={`${styles.deltaBadge} ${
                                      cDelta.tone === 'up'
                                        ? styles.deltaUp
                                        : cDelta.tone === 'down'
                                          ? styles.deltaDown
                                          : styles.deltaFlat
                                    }`}
                                  >
                                    {cDelta.label}
                                  </span>
                                ) : (
                                  '—'
                                )}
                              </td>
                              <td className={styles.tabular}>
                                {pt.gradeRank !== null ? (
                                  <>
                                    第 {pt.gradeRank} 名
                                    {pt.exam.grade_size ? ` / ${pt.exam.grade_size}` : ''}
                                    {gradePct && (
                                      <span className={styles.tableSubInline}> · {gradePct}</span>
                                    )}
                                  </>
                                ) : (
                                  '未公布'
                                )}
                              </td>
                              <td>
                                {gDelta ? (
                                  <span
                                    className={`${styles.deltaBadge} ${
                                      gDelta.tone === 'up'
                                        ? styles.deltaUp
                                        : gDelta.tone === 'down'
                                          ? styles.deltaDown
                                          : styles.deltaFlat
                                    }`}
                                  >
                                    {gDelta.label}
                                  </span>
                                ) : (
                                  '—'
                                )}
                              </td>
                            </tr>
                          )
                        })}
                      </tbody>
                    </table>
                  </div>
                )}
              </section>
            </>
          )}
        </div>
      )}

      {/* ==================== 视图 4：任务与复查 ==================== */}
      {activeView === 'tasks' && (
        <div className={styles.viewStack}>
          <div className={styles.subviewBar}>
            <button
              type="button"
              className={styles.backButton}
              onClick={() => setActiveView('overview')}
            >
              <ArrowLeft size={15} aria-hidden="true" />
              返回学情总览
            </button>
            <button
              type="button"
              className={styles.primaryButton}
              onClick={onAddTask}
              disabled={mutationsDisabled}
              title={disabledReason ?? '新建学习任务或复查计划'}
            >
              <Plus size={15} aria-hidden="true" />
              新建任务
            </button>
          </div>

          {/* 顶部复查指标带 */}
          <section className={styles.kpiGrid} aria-label="任务与复查统计">
            <div className={styles.kpiCard}>
              <span className={styles.kpiLabel}>待完成任务</span>
              <div className={styles.kpiValueRow}>
                <span className={styles.kpiValue}>{summary.pending.length}</span>
                <span className={styles.kpiUnit}>项</span>
              </div>
              <p className={styles.kpiDesc}>含已逾期 {summary.overdue.length} 项</p>
            </div>
            <div className={styles.kpiCard}>
              <span className={styles.kpiLabel}>待复查</span>
              <div className={styles.kpiValueRow}>
                <span className={styles.kpiValue}>{summary.awaiting.length}</span>
                <span className={styles.kpiUnit}>项</span>
              </div>
              <p className={styles.kpiDesc}>点击“录复查”补充复查对题数</p>
            </div>
            <div className={styles.kpiCard}>
              <span className={styles.kpiLabel}>已复查</span>
              <div className={styles.kpiValueRow}>
                <span className={styles.kpiValue}>{summary.verifiedCount}</span>
                <span className={styles.kpiUnit}>项</span>
              </div>
              <p className={styles.kpiDesc}>点击“编辑”可修改复查记录</p>
            </div>
            <div className={styles.kpiCard}>
              <span className={styles.kpiLabel}>复查正确率</span>
              <div className={styles.kpiValueRow}>
                <span className={styles.kpiValue}>
                  {reviewAccuracy !== null ? formatRate(reviewAccuracy) : '—'}
                </span>
              </div>
              <p className={styles.kpiDesc}>
                {summary.reviewTotal > 0
                  ? `累计复查 ${summary.reviewCorrect} / ${summary.reviewTotal} 题`
                  : '录入复查题数后自动统计'}
              </p>
            </div>
          </section>

          <section className={styles.card} aria-label="任务列表">
            <div className={styles.cardHeader}>
              <div className={styles.cardTitleGroup}>
                <div className={styles.cardTitleRow}>
                  <span className={styles.accentDot} aria-hidden="true" />
                  <h2 className={styles.cardTitle}>全部任务与复查记录</h2>
                </div>
                <p className={styles.cardSubtitle}>
                  完成练习后勾选任务，再点击“录复查”记录正确题数。已复查的任务可随时编辑。
                </p>
              </div>
            </div>

            <div className={styles.filterBar}>
              <div className={styles.filterGroup} role="group" aria-label="按任务状态筛选">
                <span className={styles.filterLabel}>状态</span>
                <div className={styles.pillRow}>
                  {(
                    [
                      { id: 'all', label: `全部 (${tasks.length})` },
                      { id: 'pending', label: `待完成 (${summary.pending.length})` },
                      { id: 'overdue', label: `已逾期 (${summary.overdue.length})` },
                      { id: 'awaiting', label: `待复查 (${summary.awaiting.length})` },
                      { id: 'verified', label: `已复查 (${summary.verifiedCount})` },
                    ] as const
                  ).map((opt) => (
                    <button
                      key={opt.id}
                      type="button"
                      className={`${styles.pillButton} ${taskFilter === opt.id ? styles.pillButtonActive : ''}`}
                      aria-pressed={taskFilter === opt.id}
                      onClick={() => setTaskFilter(opt.id)}
                    >
                      {opt.label}
                    </button>
                  ))}
                </div>
              </div>

              {taskSubjects.length > 0 && (
                <div className={styles.filterGroup} role="group" aria-label="按学科筛选任务">
                  <span className={styles.filterLabel}>学科</span>
                  <div className={styles.pillRow}>
                    <button
                      type="button"
                      className={`${styles.pillButton} ${effectiveTaskSubjectFilter === 'all' ? styles.pillButtonActive : ''}`}
                      aria-pressed={effectiveTaskSubjectFilter === 'all'}
                      onClick={() => setTaskSubjectFilter('all')}
                    >
                      全部学科
                    </button>
                    {taskSubjects.map((sub) => (
                      <button
                        key={sub}
                        type="button"
                        className={`${styles.pillButton} ${effectiveTaskSubjectFilter === sub ? styles.pillButtonActive : ''}`}
                        aria-pressed={effectiveTaskSubjectFilter === sub}
                        onClick={() => setTaskSubjectFilter(sub)}
                      >
                        {sub}
                      </button>
                    ))}
                  </div>
                </div>
              )}
            </div>

            {filteredTasks.length === 0 ? (
              <div className={styles.emptyInlineBox}>
                <p className={styles.calmNote}>
                  {tasks.length === 0
                    ? '当前尚未创建任何学习任务。'
                    : '当前筛选条件下没有匹配的任务。'}
                </p>
                {tasks.length === 0 && (
                  <button
                    type="button"
                    className={styles.primaryButton}
                    onClick={onAddTask}
                    disabled={mutationsDisabled}
                    title={disabledReason}
                  >
                    <Plus size={14} aria-hidden="true" />
                    新建第一项任务
                  </button>
                )}
              </div>
            ) : (
              <ul className={styles.taskList}>{filteredTasks.map(renderTaskRow)}</ul>
            )}
          </section>
        </div>
      )}

      {/* ==================== 视图 5：考试记录 ==================== */}
      {activeView === 'exams' && (
        <div className={styles.viewStack}>
          <div className={styles.subviewBar}>
            <button
              type="button"
              className={styles.backButton}
              onClick={() => setActiveView('overview')}
            >
              <ArrowLeft size={15} aria-hidden="true" />
              返回学情总览
            </button>
            <div className={styles.heroActions}>
              {onOpenGrading && (
                <button
                  type="button"
                  className={styles.secondaryButton}
                  onClick={onOpenGrading}
                  disabled={busy}
                  title={demo ? '演示档案不可写，新建真实学生后即可导入答卷' : '导入答卷自动批改并写入考试'}
                >
                  <UploadCloud size={15} aria-hidden="true" />
                  导入答卷
                </button>
              )}
              <button
                type="button"
                className={styles.primaryButton}
                onClick={onAddExam}
                disabled={mutationsDisabled}
                title={disabledReason ?? '录入一场新考试'}
              >
                <FilePlus2 size={15} aria-hidden="true" />
                录入新考试
              </button>
            </div>
          </div>

          <section className={styles.card} aria-label="全部考试记录">
            <div className={styles.cardHeader}>
              <div className={styles.cardTitleGroup}>
                <div className={styles.cardTitleRow}>
                  <span className={styles.accentDot} aria-hidden="true" />
                  <h2 className={styles.cardTitle}>考试记录（{summary.exams.length}）</h2>
                </div>
                <p className={styles.cardSubtitle}>
                  按考试日期从新到旧排列；可编辑成绩、打开关联试卷或生成单场考试报告
                </p>
              </div>
            </div>

            {categories.length > 1 && (
              <div className={styles.filterBar}>
                <div className={styles.filterGroup} role="group" aria-label="按考试类别筛选">
                  <span className={styles.filterLabel}>类别筛选</span>
                  <div className={styles.pillRow}>
                    <button
                      type="button"
                      className={`${styles.pillButton} ${effectiveExamCategoryFilter === 'all' ? styles.pillButtonActive : ''}`}
                      aria-pressed={effectiveExamCategoryFilter === 'all'}
                      onClick={() => setExamCategoryFilter('all')}
                    >
                      全部 ({summary.exams.length})
                    </button>
                    {categories.map((cat) => (
                      <button
                        key={cat}
                        type="button"
                        className={`${styles.pillButton} ${effectiveExamCategoryFilter === cat ? styles.pillButtonActive : ''}`}
                        aria-pressed={effectiveExamCategoryFilter === cat}
                        onClick={() => setExamCategoryFilter(cat)}
                      >
                        {cat}
                      </button>
                    ))}
                  </div>
                </div>
              </div>
            )}

            {filteredExams.length === 0 ? (
              <div className={styles.emptyInlineBox}>
                <p className={styles.calmNote}>暂无考试记录，点击右上“录入新考试”开始建档。</p>
                <button
                  type="button"
                  className={styles.primaryButton}
                  onClick={onAddExam}
                  disabled={mutationsDisabled}
                  title={disabledReason}
                >
                  <FilePlus2 size={15} aria-hidden="true" />
                  录入第一场考试
                </button>
              </div>
            ) : (
              <ul className={styles.examRecordList}>
                {filteredExams.map((exam) => {
                  const tot = examTotal(exam)
                  return (
                    <li key={exam.id} className={styles.examRecordCard}>
                      <div className={styles.examRecordTop}>
                        <div className={styles.examRecordTitleArea}>
                          <div className={styles.examRecordTitleLine}>
                            <h3 className={styles.examRecordName}>{exam.name}</h3>
                            <span className={`${styles.tag} ${styles.tagOrange}`}>
                              {exam.category}
                            </span>
                            {exam.grading_id && (
                              <span className={`${styles.tag} ${styles.tagGreen}`}>
                                答卷批改
                              </span>
                            )}
                            <span className={styles.examRecordDate}>
                              {exam.exam_date}
                            </span>
                          </div>

                          <div className={styles.examRecordMetrics}>
                            <span className={styles.examRecordTotal}>
                              {tot.score !== null ? (
                                <>
                                  总分 <strong>{formatScore(tot.score)}</strong> /{' '}
                                  {formatScore(tot.full)}（{formatRate(tot.rate)}）
                                </>
                              ) : tot.missing > 0 ? (
                                <>{tot.missing} 科无成绩 · 暂不计总分</>
                              ) : (
                                <>暂无有效科目分数</>
                              )}
                            </span>
                            {exam.class_rank !== null && (
                              <span className={styles.examRecordRank}>
                                班排 {exam.class_rank}
                                {exam.class_size ? `/${exam.class_size}` : ''}
                              </span>
                            )}
                            {exam.grade_rank !== null && (
                              <span className={styles.examRecordRank}>
                                年排 {exam.grade_rank}
                                {exam.grade_size ? `/${exam.grade_size}` : ''}
                              </span>
                            )}
                            {exam.paper_id && (
                              <Link
                                href={`/papers/${encodeURIComponent(exam.paper_id)}`}
                                className={styles.paperLinkPill}
                              >
                                <BookOpen size={13} aria-hidden="true" />
                                <span>{exam.paper_title || '查看关联试卷'}</span>
                                <ExternalLink size={12} aria-hidden="true" />
                              </Link>
                            )}
                          </div>
                        </div>

                        <div className={styles.examRecordActions}>
                          <button
                            type="button"
                            className={styles.ghostButton}
                            onClick={() => openReportForExam(exam.id)}
                          >
                            <FileText size={14} aria-hidden="true" />
                            报告
                          </button>
                          <button
                            type="button"
                            className={styles.secondaryButtonSm}
                            onClick={() => onEditExam(exam)}
                            disabled={mutationsDisabled}
                            title={
                              disabledReason
                              ?? (exam.grading_id
                                ? `编辑“${exam.name}”其他信息或删除（成绩与关联试卷由答卷批改锁定）`
                                : `编辑“${exam.name}”成绩与排名`)
                            }
                          >
                            <Pencil size={13} aria-hidden="true" />
                            编辑
                          </button>
                        </div>
                      </div>

                      {exam.scores.length > 0 && (
                        <div className={styles.scoreChipRow}>
                          {exam.scores.map((s) => {
                            const r = scoreRate(s.score, s.full_score)
                            const reached = r !== null && r >= student.target_rate
                            return (
                              <span
                                key={s.subject}
                                className={`${styles.scoreChip} ${
                                  s.score === null
                                    ? styles.scoreChipMissing
                                    : reached
                                      ? styles.scoreChipGood
                                      : ''
                                }`}
                              >
                                <span className={styles.scoreChipSub}>{s.subject}</span>
                                <span className={styles.scoreChipVal}>
                                  {s.score !== null
                                    ? `${formatScore(s.score)}/${formatScore(s.full_score)}`
                                    : '缺考或未出分'}
                                </span>
                                {r !== null && (
                                  <span className={styles.scoreChipRate}>{formatRate(r)}</span>
                                )}
                              </span>
                            )
                          })}
                        </div>
                      )}
                    </li>
                  )
                })}
              </ul>
            )}
          </section>
        </div>
      )}

      {/* ==================== 视图 6：错题本与重做卷 ==================== */}
      {activeView === 'mistakes' && (
        demo ? (
          <section className={styles.emptyGuideCard}>
            <h2 className={styles.emptyGuideTitle}>演示模式暂不支持错题本与重做卷</h2>
            <p className={styles.emptyGuideDesc}>新建或切换到真实学生档案并发布批改结果后，即可筛选错题、三态销账并打印 A4 重做巩固卷。</p>
          </section>
        ) : (
          <MistakeBookView
            key={`${student.id}:${mistakeFilterPreset.nonce}`}
            studentId={student.id}
            studentName={student.name}
            initialFilter={mistakeFilterPreset.filter}
            onBack={() => setActiveView('overview')}
          />
        )
      )}

      {/* ==================== 视图 7：考前避坑清单 ==================== */}
      {activeView === 'cheatSheet' && (
        demo ? (
          <section className={styles.emptyGuideCard}>
            <h2 className={styles.emptyGuideTitle}>演示模式暂不支持考前避坑清单</h2>
            <p className={styles.emptyGuideDesc}>新建或切换到真实学生档案后，即可自动提炼个人高频易错红线并导出 1 页 A4 考前速览单。</p>
          </section>
        ) : (
          <PreExamCheatSheetView
            key={student.id}
            studentId={student.id}
            studentName={student.name}
            targetRate={student.target_rate}
            onBack={() => setActiveView('overview')}
          />
        )
      )}

      {/* ==================== 视图 8：阶段复盘简报 ==================== */}
      {activeView === 'briefing' && (
        demo ? (
          <section className={styles.emptyGuideCard}>
            <h2 className={styles.emptyGuideTitle}>演示模式暂不支持阶段复盘简报</h2>
            <p className={styles.emptyGuideDesc}>新建或切换到真实学生档案后，即可生成 1–2 页周期性家校复盘简报并保存为 PDF。</p>
          </section>
        ) : (
          <StageBriefingView
            key={student.id}
            student={student}
            tasks={tasks}
            reviewCorrect={summary.reviewCorrect}
            reviewTotal={summary.reviewTotal}
            verifiedCount={summary.verifiedCount}
            onBack={() => setActiveView('overview')}
          />
        )
      )}

      {/* ==================== 视图 9：专项提分讲义 ==================== */}
      {activeView === 'handout' && (
        demo ? (
          <section className={styles.emptyGuideCard}>
            <h2 className={styles.emptyGuideTitle}>演示模式暂不支持专项提分讲义生成</h2>
            <p className={styles.emptyGuideDesc}>新建或切换到真实学生档案后，即可按上海高三题位从题库生成学生版与教师解析版讲义。</p>
          </section>
        ) : (
          <HandoutGeneratorView
            key={`${student.id}:${handoutPreset.nonce}`}
            studentId={student.id}
            studentName={student.name}
            initialBands={handoutPreset.preset?.bands}
            initialDays={handoutPreset.preset?.days}
            presetReason={handoutPreset.preset?.reason}
            onBack={() => setActiveView('overview')}
          />
        )
      )}

      {/* ==================== 视图 10：考试报告 ==================== */}
      {activeView === 'report' && (
        <ExamReportView
          key={effectiveReportExam?.id}
          student={student}
          exams={summary.exams}
          selectedExam={effectiveReportExam}
          onSelectExam={(id) => setSelectedReportExamId(id)}
          pendingTasks={summary.pending}
          awaitingTasks={summary.awaiting}
          overdueIds={overdueIdSet}
          reviewCorrect={summary.reviewCorrect}
          reviewTotal={summary.reviewTotal}
          verifiedCount={summary.verifiedCount}
          demo={demo}
          busy={busy}
          onBack={() => setActiveView('overview')}
          onAddExam={onAddExam}
        />
      )}
    </div>
  )
}
