// 模块职责：学情「导入答卷 · 自动批改 · 逐题诊断」独立工作区，负责历史恢复、轮询中止、草稿删除与未保存保护。

'use client'

import {
  AlertCircle,
  AlertTriangle,
  ArrowLeft,
  History,
  Loader2,
  Plus,
  RefreshCw,
  RotateCcw,
  Sparkles,
  Trash2,
} from 'lucide-react'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { toast } from 'sonner'

import { ConfirmDialog } from '@/components/ConfirmDialog'
import type { Student } from '@/lib/api/learning'
import {
  discardGrading,
  getGrading,
  listGradings,
  type GradingRun,
  type GradingSummary,
} from '@/lib/api/learningGrading'
import { usePolling } from '@/lib/hooks/usePolling'

import styles from './Grading.module.css'
import { GradingReviewPanel } from './GradingReviewPanel'
import { GradingStartPanel } from './GradingStartPanel'
import {
  RUN_STATUS_META,
  formatGradingTime,
  gradingErrorMessage,
  toGradingSummary,
  gradingTitle,
  WORK_KIND_LABEL,
} from './GradingTypes'
import { SheetPreviewProvider } from './SheetPreview'
import { StudentWorkPanel } from './StudentWorkPanel'

// 学生端上传尚无逐题结果时，用学生上传面板代替核对面板。
const STUDENT_WAITING: ReadonlyArray<GradingSummary['status']> = ['uploading', 'submitted', 'queued', 'failed', 'returned']
const DISCARDABLE: ReadonlyArray<GradingSummary['status']> = [
  'uploading', 'submitted', 'queued', 'ready', 'failed', 'returned',
]

export interface GradingWorkspaceProps {
  student: Student
  demo: boolean
  busyGlobal: boolean
  onBack: () => void
  onCreateStudent: () => void
  onConfirmed: (run: GradingRun, studentId: string) => void
  onViewExamReport: (examId: string) => void
  onDirtyChange: (dirty: boolean) => void
  onBusyChange: (busy: boolean) => void
}

type PendingNavigation =
  | { kind: 'back' }
  | { kind: 'new'; paperId?: string | null; paperTitle?: string | null }
  | { kind: 'run'; id: string }

function sortSummariesNewestFirst(items: GradingSummary[]): GradingSummary[] {
  return [...items].sort((a, b) => b.created_at.localeCompare(a.created_at))
}

function upsertSummary(list: GradingSummary[], summary: GradingSummary): GradingSummary[] {
  const without = list.filter((item) => item.id !== summary.id)
  return sortSummariesNewestFirst([summary, ...without])
}

export function GradingWorkspace({
  student,
  demo,
  busyGlobal,
  onBack,
  onCreateStudent,
  onConfirmed,
  onViewExamReport,
  onDirtyChange,
  onBusyChange,
}: GradingWorkspaceProps) {
  const [history, setHistory] = useState<GradingSummary[]>([])
  const [historyLoading, setHistoryLoading] = useState(!demo)
  const [historyError, setHistoryError] = useState<string | null>(null)
  const [historyReloadNonce, setHistoryReloadNonce] = useState(0)

  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [activeRun, setActiveRun] = useState<GradingRun | null>(null)
  const [sheet, setSheet] = useState<{ runId: string, file: File } | null>(null)
  const [detailLoading, setDetailLoading] = useState(false)
  const [detailError, setDetailError] = useState<string | null>(null)
  const [pollError, setPollError] = useState<string | null>(null)

  const [startPreset, setStartPreset] = useState<{
    nonce: number
    paperId: string | null
    paperTitle: string | null
  }>({ nonce: 0, paperId: null, paperTitle: null })

  const [dirty, setDirty] = useState(false)
  const [pendingNav, setPendingNav] = useState<PendingNavigation | null>(null)
  const [discardTarget, setDiscardTarget] = useState<GradingSummary | null>(null)
  const [discarding, setDiscarding] = useState(false)
  const [startSubmitting, setStartSubmitting] = useState(false)
  const [reviewBusy, setReviewBusy] = useState(false)

  const mountedRef = useRef(true)
  const studentIdRef = useRef(student.id)
  const selectedIdRef = useRef<string | null>(selectedId)
  const autoResumeRef = useRef(true)
  const listControllerRef = useRef<AbortController | null>(null)
  const detailControllerRef = useRef<AbortController | null>(null)
  const pollControllerRef = useRef<AbortController | null>(null)

  const isWriting = startSubmitting || reviewBusy || discarding
  const workspaceBusy = busyGlobal || isWriting

  useEffect(() => {
    studentIdRef.current = student.id
  }, [student.id])

  useEffect(() => {
    selectedIdRef.current = selectedId
  }, [selectedId])

  useEffect(() => {
    onBusyChange(isWriting)
  }, [isWriting, onBusyChange])

  const reportDirty = useCallback(
    (next: boolean) => {
      setDirty(next)
      onDirtyChange(next)
    },
    [onDirtyChange],
  )

  useEffect(() => {
    mountedRef.current = true
    return () => {
      mountedRef.current = false
      listControllerRef.current?.abort()
      detailControllerRef.current?.abort()
      pollControllerRef.current?.abort()
      onDirtyChange(false)
      onBusyChange(false)
    }
  }, [onBusyChange, onDirtyChange])

  // 存在未保存修改或写入进行中时阻止浏览器误刷新或关闭页签。
  useEffect(() => {
    if (!dirty && !isWriting) return
    const handleBeforeUnload = (event: BeforeUnloadEvent) => {
      event.preventDefault()
      event.returnValue = ''
    }
    window.addEventListener('beforeunload', handleBeforeUnload)
    return () => window.removeEventListener('beforeunload', handleBeforeUnload)
  }, [dirty, isWriting])

  const loadRunDetail = useCallback(
    async (id: string) => {
      if (demo) return
      const reqStudentId = student.id
      detailControllerRef.current?.abort()
      const controller = new AbortController()
      detailControllerRef.current = controller
      selectedIdRef.current = id
      setSelectedId(id)
      setActiveRun((prev) => (prev?.id === id ? prev : null))
      setDetailLoading(true)
      setDetailError(null)
      setPollError(null)
      try {
        const run = await getGrading(reqStudentId, id, controller.signal)
        if (
          controller.signal.aborted
          || !mountedRef.current
          || studentIdRef.current !== reqStudentId
          || detailControllerRef.current !== controller
        ) {
          return
        }
        setHistory((prev) => upsertSummary(prev, toGradingSummary(run)))
        if (selectedIdRef.current === id) {
          setActiveRun(run)
        }
      } catch (error) {
        if (
          controller.signal.aborted
          || !mountedRef.current
          || studentIdRef.current !== reqStudentId
          || detailControllerRef.current !== controller
        ) {
          return
        }
        if (selectedIdRef.current === id) {
          setDetailError(gradingErrorMessage(error, '加载批改记录详情失败，请检查网络后重试。'))
        }
      } finally {
        if (
          !controller.signal.aborted
          && mountedRef.current
          && studentIdRef.current === reqStudentId
          && detailControllerRef.current === controller
        ) {
          setDetailLoading(false)
        }
      }
    },
    [demo, student.id],
  )

  const refreshHistoryNow = useCallback(
    (autoResumeProcessing: boolean) => {
      if (demo) return
      autoResumeRef.current = autoResumeProcessing
      setHistoryLoading(true)
      setHistoryError(null)
      setHistoryReloadNonce((prev) => prev + 1)
    },
    [demo],
  )

  const loadHistory = useCallback(
    (autoResumeProcessing: boolean) => {
      if (workspaceBusy) return
      refreshHistoryNow(autoResumeProcessing)
    },
    [refreshHistoryNow, workspaceBusy],
  )

  useEffect(() => {
    if (demo) return
    const reqStudentId = student.id
    const shouldAutoResume = autoResumeRef.current
    listControllerRef.current?.abort()
    const controller = new AbortController()
    listControllerRef.current = controller
    async function runFetch() {
      try {
        const rows = sortSummariesNewestFirst(await listGradings(reqStudentId, controller.signal))
        if (
          controller.signal.aborted
          || !mountedRef.current
          || studentIdRef.current !== reqStudentId
          || listControllerRef.current !== controller
        ) {
          return
        }
        setHistory(rows)
        setHistoryError(null)
        if (shouldAutoResume && selectedIdRef.current === null) {
          const inFlight = rows.find((item) => item.status === 'processing')
          if (inFlight) {
            void loadRunDetail(inFlight.id)
          }
        }
      } catch (error) {
        if (
          controller.signal.aborted
          || !mountedRef.current
          || studentIdRef.current !== reqStudentId
          || listControllerRef.current !== controller
        ) {
          return
        }
        setHistoryError(gradingErrorMessage(error, '加载本学生批改历史失败，请重试。'))
      } finally {
        if (
          !controller.signal.aborted
          && mountedRef.current
          && studentIdRef.current === reqStudentId
          && listControllerRef.current === controller
        ) {
          setHistoryLoading(false)
        }
      }
    }
    void runFetch()
    return () => {
      controller.abort()
    }
  }, [demo, historyReloadNonce, loadRunDetail, student.id])

  const processingSummary = useMemo(() => {
    if (activeRun?.status === 'processing') return toGradingSummary(activeRun)
    return history.find((item) => item.status === 'processing') ?? null
  }, [activeRun, history])

  const latestReadyDraft = useMemo(() => {
    return history.find((item) => item.status === 'ready') ?? null
  }, [history])

  const pollingId = !demo
    ? (processingSummary?.id ?? (activeRun?.status === 'queued' ? activeRun.id : null))
    : null

  useEffect(() => {
    return () => {
      pollControllerRef.current?.abort()
      pollControllerRef.current = null
    }
  }, [pollingId])

  const pollOnce = useCallback(async (): Promise<boolean> => {
    if (demo || !pollingId) return true
    const reqStudentId = student.id
    pollControllerRef.current?.abort()
    const controller = new AbortController()
    pollControllerRef.current = controller
    try {
      const next = await getGrading(reqStudentId, pollingId, controller.signal)
      if (
        controller.signal.aborted
        || !mountedRef.current
        || studentIdRef.current !== reqStudentId
      ) {
        return true
      }
      setPollError(null)
      setHistory((prev) => upsertSummary(prev, toGradingSummary(next)))
      if (selectedIdRef.current === next.id) {
        if (next.status === 'failed') setSheet(null)
        setActiveRun(next)
        setDetailError(null)
        setDetailLoading(false)
      }
      if (next.status === 'ready') {
        toast.success('答卷识别与批改已完成，请逐题核对')
      } else if (next.status === 'failed') {
        toast.error('答卷识别批改失败，请查看失败原因')
      }
      return true
    } catch (error) {
      if (
        controller.signal.aborted
        || !mountedRef.current
        || studentIdRef.current !== reqStudentId
      ) {
        return true
      }
      setPollError(gradingErrorMessage(error, '状态查询暂时失败，系统将自动退避重试。'))
      return false
    } finally {
      if (pollControllerRef.current === controller) {
        pollControllerRef.current = null
      }
    }
  }, [demo, pollingId, student.id])

  usePolling(Boolean(pollingId), pollOnce, {
    intervalMs: 2500,
    pauseWhenHidden: true,
    pauseWhenOffline: true,
    backoffOnError: true,
  })

  const executeNavigation = useCallback(
    (nav: PendingNavigation) => {
      reportDirty(false)
      setSheet(null)
      if (nav.kind === 'back') {
        onBack()
        return
      }
      if (nav.kind === 'new') {
        detailControllerRef.current?.abort()
        selectedIdRef.current = null
        setSelectedId(null)
        setActiveRun(null)
        setDetailError(null)
        setDetailLoading(false)
        setStartPreset((prev) => ({
          nonce: prev.nonce + 1,
          paperId: nav.paperId ?? null,
          paperTitle: nav.paperTitle ?? null,
        }))
        return
      }
      void loadRunDetail(nav.id)
    },
    [loadRunDetail, onBack, reportDirty],
  )

  const requestNavigation = useCallback(
    (nav: PendingNavigation) => {
      if (workspaceBusy) return
      if (nav.kind === 'run' && nav.id === selectedId && activeRun && !detailError) {
        return
      }
      if (dirty) {
        setPendingNav(nav)
        return
      }
      executeNavigation(nav)
    },
    [activeRun, detailError, dirty, executeNavigation, selectedId, workspaceBusy],
  )

  const handleStarted = (run: GradingRun, originStudentId: string, file: File | null) => {
    if (!mountedRef.current || studentIdRef.current !== originStudentId) return
    setHistory((prev) => upsertSummary(prev, toGradingSummary(run)))
    if (selectedIdRef.current !== null) return
    setSheet(file && run.status !== 'failed' ? { runId: run.id, file } : null)
    selectedIdRef.current = run.id
    setSelectedId(run.id)
    setActiveRun(run)
    setDetailError(null)
    setDetailLoading(false)
    setPollError(null)
    if (run.status === 'ready') {
      toast.success('标准卷题目已载入，可手填作答并保存自动批改')
    } else if (run.status === 'processing') {
      toast.success('答卷已提交识别与批改，正在处理中…')
    }
  }

  const handleRunUpdated = (updated: GradingRun, originStudentId: string) => {
    if (!mountedRef.current || studentIdRef.current !== originStudentId) return
    setHistory((prev) => upsertSummary(prev, toGradingSummary(updated)))
    if (selectedIdRef.current === updated.id) {
      setActiveRun(updated)
    }
  }

  const handleConfirmed = (confirmed: GradingRun, originStudentId: string) => {
    if (!mountedRef.current || studentIdRef.current !== originStudentId) return
    setHistory((prev) => upsertSummary(prev, toGradingSummary(confirmed)))
    if (selectedIdRef.current !== confirmed.id) return
    setActiveRun(confirmed)
    onConfirmed(confirmed, originStudentId)
  }

  const handleConfirmDiscard = async () => {
    if (!discardTarget || workspaceBusy) return
    if (!DISCARDABLE.includes(discardTarget.status)) return
    const target = discardTarget
    const originStudentId = student.id
    setDiscarding(true)
    try {
      await discardGrading(originStudentId, target.id, target.version)
      if (!mountedRef.current || studentIdRef.current !== originStudentId) return
      setHistory((prev) => prev.filter((item) => item.id !== target.id))
      if (selectedIdRef.current === target.id) {
        reportDirty(false)
        setSheet(null)
        selectedIdRef.current = null
        setSelectedId(null)
        setActiveRun(null)
        setDetailError(null)
      }
      setDiscardTarget(null)
      toast.success('已删除该条批改记录')
    } catch (error) {
      if (!mountedRef.current || studentIdRef.current !== originStudentId) return
      toast.error(gradingErrorMessage(error, '删除记录失败，请刷新历史记录后重试。'))
      refreshHistoryNow(false)
    } finally {
      if (mountedRef.current) setDiscarding(false)
    }
  }

  /* ==================== 演示档案只读拦截 ==================== */
  if (demo) {
    return (
      <div className={styles.workspace}>
        <header className={styles.topBar}>
          <div className={styles.topBarLeft}>
            <div className={styles.topBarNavRow}>
              <button type="button" className={styles.backBtn} onClick={onBack}>
                <ArrowLeft size={15} aria-hidden="true" />
                返回学情总览
              </button>
              <span className={styles.eyebrow}>ANSWER SHEET GRADING · 导入答卷与自动批改</span>
            </div>
            <h1 className={styles.pageTitle}>答卷自动批改与逐题诊断</h1>
          </div>
        </header>

        <section className={styles.statePanel} role="region" aria-label="演示档案不可写提示">
          <span className={`${styles.stateIcon} ${styles.stateIconAmber}`} aria-hidden="true">
            <Sparkles size={24} />
          </span>
          <h2 className={styles.stateTitle}>当前为演示学生档案（只读示例），无法导入答卷</h2>
          <p className={styles.stateDesc}>
            演示数据仅供预览学情图表与报告，不支持上传答卷、调用自动批改或保存逐题诊断。请先新建真实学生档案，或从顶部下拉菜单切换到已有真实学生。
          </p>
          <div className={styles.stateActions}>
            <button
              type="button"
              className={styles.primaryBtn}
              disabled={busyGlobal}
              onClick={onCreateStudent}
            >
              <Plus size={15} aria-hidden="true" />
              新建学生档案
            </button>
            <button type="button" className={styles.secondaryBtn} onClick={onBack}>
              <ArrowLeft size={15} aria-hidden="true" />
              返回学情总览
            </button>
          </div>
        </section>
      </div>
    )
  }

  return (
    <div className={styles.workspace} aria-busy={workspaceBusy}>
      {/* 顶部返回与工作区标题 */}
      <header className={styles.topBar}>
        <div className={styles.topBarLeft}>
          <div className={styles.topBarNavRow}>
            <button
              type="button"
              className={styles.backBtn}
              disabled={workspaceBusy}
              onClick={() => requestNavigation({ kind: 'back' })}
            >
              <ArrowLeft size={15} aria-hidden="true" />
              返回学情总览
            </button>
            <span className={styles.eyebrow}>ANSWER SHEET GRADING · 导入答卷与自动批改</span>
            {dirty && (
              <span className={`${styles.badge} ${styles.badgeOrange}`}>有未保存的批改修改</span>
            )}
          </div>
          <h1 className={styles.pageTitle}>{student.name} · 答卷批改与逐题诊断工作区</h1>
          <p className={styles.pageSubtitle}>
            上传答卷自动批改，或选择标准卷手填答案。核对并确认后，成绩会写入学情并生成考试报告。
          </p>
        </div>

        <div className={styles.topBarActions}>
          <button
            type="button"
            className={styles.secondaryBtn}
            disabled={historyLoading || workspaceBusy}
            onClick={() => loadHistory(false)}
          >
            <RefreshCw size={14} className={historyLoading ? styles.spin : undefined} aria-hidden="true" />
            刷新记录
          </button>
          <button
            type="button"
            className={styles.primaryBtn}
            disabled={Boolean(processingSummary) || workspaceBusy}
            title={
              processingSummary
                ? '当前学生已有一份答卷正在处理，完成后可新建'
                : '开始新的答卷导入或标准卷手填批改'
            }
            onClick={() => requestNavigation({ kind: 'new' })}
          >
            <Plus size={15} aria-hidden="true" />
            新建答卷批改
          </button>
        </div>
      </header>

      {/* 主两栏：左历史轨 + 右工作区 */}
      <div className={styles.layout}>
        {/* 左侧历史记录栏 */}
        <aside className={styles.historyRail} aria-label="本学生批改历史记录">
          <div className={styles.railHeader}>
            <h2 className={styles.railTitle}>
              <History size={15} aria-hidden="true" />
              历史批改记录（{history.length}）
            </h2>
          </div>

          <button
            type="button"
            className={`${styles.secondaryBtn} ${styles.railNewBtn}`}
            disabled={Boolean(processingSummary) || workspaceBusy}
            onClick={() => requestNavigation({ kind: 'new' })}
          >
            <Plus size={14} aria-hidden="true" />
            {selectedId === null ? '正在新建答卷批改' : '新建答卷批改'}
          </button>

          {historyLoading && history.length === 0 ? (
            <div className={styles.callout} role="status">
              <Loader2 size={15} className={`${styles.calloutIcon} ${styles.spin}`} aria-hidden="true" />
              <span>正在加载本学生历史记录…</span>
            </div>
          ) : historyError ? (
            <div className={`${styles.callout} ${styles.calloutRed}`} role="alert">
              <AlertCircle size={15} className={styles.calloutIcon} aria-hidden="true" />
              <div className={styles.calloutBody}>
                <span>{historyError}</span>
                <div>
                  <button
                    type="button"
                    className={styles.quickBtn}
                    disabled={workspaceBusy}
                    onClick={() => loadHistory(false)}
                  >
                    重试加载
                  </button>
                </div>
              </div>
            </div>
          ) : history.length === 0 ? (
            <p className={styles.mutedText}>
              暂无批改记录。请在右侧选择标准卷或上传私有答卷开始首次自动批改。
            </p>
          ) : (
            <ul className={styles.historyList}>
              {history.map((item) => {
                const isSelected = selectedId === item.id
                const meta = RUN_STATUS_META[item.status]
                const title = gradingTitle(item)
                return (
                  <li key={item.id}>
                    <button
                      type="button"
                      className={`${styles.historyItemBtn} ${isSelected ? styles.historyItemActive : ''}`}
                      disabled={workspaceBusy}
                      aria-current={isSelected ? 'true' : undefined}
                      onClick={() => requestNavigation({ kind: 'run', id: item.id })}
                    >
                      <div className={styles.historyItemTop}>
                        <span className={`${styles.badge} ${meta.badgeClass}`}>
                          {item.status === 'processing' && (
                            <Loader2 size={11} className={styles.spin} aria-hidden="true" />
                          )}
                          {meta.label}
                        </span>
                        <span className={styles.mutedText}>
                          {item.page_count > 0 ? `${item.page_count} 页` : '手填'}
                        </span>
                      </div>
                      <span className={styles.historyItemTitle}>{title}</span>
                      <span className={styles.historyItemMeta}>
                        <span>{formatGradingTime(item.created_at)}</span>
                        {item.work_kind && (
                          <span>· 学生上传{WORK_KIND_LABEL[item.work_kind]} {item.work_date}</span>
                        )}
                        {item.exam_name && item.paper_title && item.exam_name !== item.paper_title && (
                          <span>· {item.paper_title}</span>
                        )}
                      </span>
                      {item.status === 'failed' && item.error && (
                        <p className={styles.historyItemErr}>{item.error}</p>
                      )}
                    </button>
                  </li>
                )
              })}
            </ul>
          )}
        </aside>

        {/* 右侧主内容区 */}
        <section className={styles.mainStage} aria-label="答卷批改操作区">
          {selectedId === null ? (
            <GradingStartPanel
              key={`${student.id}:${startPreset.nonce}`}
              studentId={student.id}
              studentName={student.name}
              busyGlobal={busyGlobal || reviewBusy || discarding}
              processingRun={processingSummary}
              latestReadyDraft={latestReadyDraft}
              initialPaperId={startPreset.paperId}
              initialPaperTitle={startPreset.paperTitle}
              onStarted={handleStarted}
              onSelectRun={(id) => requestNavigation({ kind: 'run', id })}
              onRefreshHistory={() => refreshHistoryNow(true)}
              onBusyChange={setStartSubmitting}
            />
          ) : detailLoading && !activeRun ? (
            <div className={styles.statePanel} role="status">
              <span className={`${styles.stateIcon} ${styles.stateIconBlue}`} aria-hidden="true">
                <Loader2 size={24} className={styles.spin} />
              </span>
              <h2 className={styles.stateTitle}>正在加载批改记录…</h2>
              <p className={styles.stateDesc}>正在读取该份答卷的逐题识别与诊断数据，请稍候。</p>
            </div>
          ) : detailError && !activeRun ? (
            <div className={styles.statePanel} role="alert">
              <span className={`${styles.stateIcon} ${styles.stateIconRed}`} aria-hidden="true">
                <AlertCircle size={24} />
              </span>
              <h2 className={styles.stateTitle}>加载批改记录失败</h2>
              <p className={styles.stateDesc}>{detailError}</p>
              <div className={styles.stateActions}>
                <button
                  type="button"
                  className={styles.primaryBtn}
                  disabled={workspaceBusy}
                  onClick={() => void loadRunDetail(selectedId)}
                >
                  <RefreshCw size={14} aria-hidden="true" />
                  重试加载
                </button>
                <button
                  type="button"
                  className={styles.secondaryBtn}
                  disabled={workspaceBusy}
                  onClick={() => requestNavigation({ kind: 'new' })}
                >
                  返回新建答卷
                </button>
              </div>
            </div>
          ) : activeRun?.work_kind && STUDENT_WAITING.includes(activeRun.status) ? (
            <SheetPreviewProvider key={activeRun.id} studentId={student.id} run={activeRun} file={null}>
              <StudentWorkPanel
                studentId={student.id}
                run={activeRun}
                dirty={false}
                busyGlobal={busyGlobal || startSubmitting || discarding}
                onUpdated={handleRunUpdated}
                onRequestDiscard={() => setDiscardTarget(toGradingSummary(activeRun))}
                onBusyChange={setReviewBusy}
              />
            </SheetPreviewProvider>
          ) : activeRun?.status === 'processing' ? (
            <div className={styles.statePanel} role="status" aria-live="polite">
              <span className={`${styles.stateIcon} ${styles.stateIconBlue}`} aria-hidden="true">
                <Loader2 size={26} className={styles.spin} />
              </span>
              <h2 className={styles.stateTitle}>正在识别答卷并自动批改…</h2>
              <p className={styles.stateDesc}>
                「{gradingTitle(activeRun, '私有答卷')}」提交于 {formatGradingTime(activeRun.created_at)}
                {activeRun.page_count > 0 ? `（共 ${activeRun.page_count} 页）` : ''}
                。系统正在自动轮询处理进度；即使刷新页面，也可从左侧历史记录继续查看结果。处理完成前不可重复提交新答卷。
              </p>
              {pollError && (
                <div className={`${styles.callout} ${styles.calloutAmber}`} role="alert">
                  <AlertTriangle size={16} className={styles.calloutIcon} aria-hidden="true" />
                  <span>{pollError}</span>
                </div>
              )}
              <div className={styles.stateActions}>
                <button
                  type="button"
                  className={styles.secondaryBtn}
                  disabled={workspaceBusy}
                  onClick={() => void pollOnce()}
                >
                  <RefreshCw size={14} aria-hidden="true" />
                  立即刷新状态
                </button>
              </div>
            </div>
          ) : activeRun?.status === 'failed' ? (
            <div className={styles.statePanel} role="alert">
              <span className={`${styles.stateIcon} ${styles.stateIconRed}`} aria-hidden="true">
                <AlertCircle size={26} />
              </span>
              <h2 className={styles.stateTitle}>答卷识别或批改失败</h2>
              <p className={styles.stateDesc}>
                {activeRun.error || '本次答卷未能成功完成识别与批改，请检查图像清晰度、页数（≤ 12 页）或视觉模型配置后重新上传。'}
              </p>
              <p className={styles.mutedText}>
                提交时间 {formatGradingTime(activeRun.created_at)}
                {activeRun.paper_title ? ` · 关联标准卷：${activeRun.paper_title}` : ''}
              </p>
              <div className={styles.stateActions}>
                <button
                  type="button"
                  className={styles.primaryBtn}
                  disabled={Boolean(processingSummary) || workspaceBusy}
                  onClick={() =>
                    requestNavigation({
                      kind: 'new',
                      paperId: activeRun.paper_id,
                      paperTitle: activeRun.paper_title,
                    })
                  }
                >
                  <RotateCcw size={14} aria-hidden="true" />
                  重新上传另起一次
                </button>
                <button
                  type="button"
                  className={styles.dangerBtn}
                  disabled={workspaceBusy}
                  onClick={() => setDiscardTarget(toGradingSummary(activeRun))}
                >
                  <Trash2 size={14} aria-hidden="true" />
                  删除失败记录
                </button>
              </div>
            </div>
          ) : activeRun ? (
            <SheetPreviewProvider
              key={activeRun.id}
              studentId={student.id}
              run={activeRun}
              file={sheet?.runId === activeRun.id ? sheet.file : null}
            >
              {activeRun.work_kind && (
                <StudentWorkPanel
                  studentId={student.id}
                  run={activeRun}
                  dirty={dirty}
                  busyGlobal={busyGlobal || startSubmitting || discarding || reviewBusy}
                  onUpdated={handleRunUpdated}
                  onRequestDiscard={() => setDiscardTarget(toGradingSummary(activeRun))}
                  onBusyChange={setReviewBusy}
                />
              )}
              <GradingReviewPanel
                studentId={student.id}
                run={activeRun}
                busyGlobal={busyGlobal || startSubmitting || discarding}
                onRunUpdated={handleRunUpdated}
                onConfirmed={handleConfirmed}
                onRequestDiscard={() => setDiscardTarget(toGradingSummary(activeRun))}
                onDirtyChange={reportDirty}
                onBusyChange={setReviewBusy}
                onViewExamReport={onViewExamReport}
              />
            </SheetPreviewProvider>
          ) : null}
        </section>
      </div>

      {/* 未保存改动离开确认 */}
      <ConfirmDialog
        open={pendingNav !== null}
        title="放弃未保存的批改修改？"
        description="当前答卷有尚未保存的分值、学生答案或人工给分修改。继续切换后这些修改将会丢失，建议先取消并点击「保存并重判」。"
        confirmLabel="放弃修改并继续"
        busy={workspaceBusy}
        danger
        onCancel={() => {
          if (!workspaceBusy) setPendingNav(null)
        }}
        onConfirm={() => {
          if (workspaceBusy) return
          const target = pendingNav
          setPendingNav(null)
          if (target) executeNavigation(target)
        }}
      />

      {/* 删除未确认草稿 / 失败记录二次确认 */}
      <ConfirmDialog
        open={discardTarget !== null}
        title={discardTarget?.work_kind
          ? '确认删除这份学生上传？'
          : discardTarget?.status === 'failed' ? '确认删除这条失败记录？' : '确认删除这份未确认草稿？'}
        description={
          discardTarget
            ? `即将永久删除「${gradingTitle(discardTarget)}」（创建于 ${formatGradingTime(discardTarget.created_at)}）${discardTarget.work_kind ? '及学生上传的照片' : ''}，删除后无法恢复。`
            : ''
        }
        confirmLabel="确认删除"
        busyLabel="删除中…"
        busy={discarding}
        danger
        onCancel={() => {
          if (!discarding) setDiscardTarget(null)
        }}
        onConfirm={handleConfirmDiscard}
      />
    </div>
  )
}
