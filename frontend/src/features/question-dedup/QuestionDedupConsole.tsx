// 模块职责：正式题自动化查重归并与冲突裁决可视化控制台（frontend/src/features/question-dedup/QuestionDedupConsole.tsx）。
/**
 * 模块职责：为管理员提供全库一键扫描预演、自动归并触发、解耦自动化策略配置、
 * 双列数学题面冲突裁决与最近任务执行记录。
 */

'use client'

import { isAxiosError } from 'axios'
import {
  AlertTriangle,
  CheckCircle2,
  GitMerge,
  Layers,
  Play,
  RefreshCw,
  Search,
  ShieldAlert,
  Sparkles,
} from 'lucide-react'
import { useCallback, useEffect, useMemo, useState } from 'react'
import { toast } from 'sonner'

import { ConfirmDialog } from '@/components/ConfirmDialog'
import { QuestionContent, QuestionOptions } from '@/components/QuestionContent'
import {
  getDedupOverview,
  listDedupCases,
  resolveDedupCase,
  startDedupRun,
  updateDedupConfig,
  type DedupCaseItemDto,
  type DedupConfigDto,
  type DedupConfigUpdateDto,
  type DedupOverviewDto,
} from '@/lib/api/question-dedup'
import { useCurrentUser } from '@/lib/auth/useCurrentUser'

const CONFLICT_TYPE_LABELS: Record<string, string> = {
  answer_conflict: '答案分歧',
  formula_conflict: '独立公式差异',
  stem_ambiguous: '题面边界差异',
  multi_human_conflict: '多人工版本冲突',
}

const RUN_MODE_LABELS: Record<string, string> = {
  preview: '零修改预演',
  apply: '自动归并',
  patrol: '定时巡检',
}

const RUN_STATUS_LABELS: Record<string, string> = {
  running: '执行中',
  succeeded: '已完成',
  failed: '失败',
}

const PURPOSE_LABELS: Record<string, string> = {
  question_extract_vision: '主识别视觉模型',
  question_review: '导入审核模型',
  question_secondary_review: '二次复核模型',
  question_solution_generation: '解答生成模型',
}

function extractErrorMessage(error: unknown, fallback: string): string {
  if (isAxiosError(error)) {
    const payload = error.response?.data as { error?: { message?: string }; detail?: string } | undefined
    if (payload?.error?.message) return payload.error.message
    if (typeof payload?.detail === 'string' && payload.detail) return payload.detail
  }
  return fallback
}

function formatDateTime(value: string | null): string {
  if (!value) return '暂无'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return value
  return date.toLocaleString('zh-CN', { hour12: false })
}

interface CaseDraftState {
  winnerId: string
  answerText: string
  solutionText: string
  notesText: string
  resolutionNote: string
  editingInline: boolean
}

export function QuestionDedupConsole() {
  const currentUser = useCurrentUser()
  const isAdmin = currentUser.role === 'admin'

  const [overview, setOverview] = useState<DedupOverviewDto | null>(null)
  const [cases, setCases] = useState<DedupCaseItemDto[]>([])
  const [casesTotal, setCasesTotal] = useState(0)
  const [caseStatus, setCaseStatus] = useState<'awaiting_review' | 'resolved_merged' | 'resolved_distinct'>('awaiting_review')
  const [conflictFilter, setConflictFilter] = useState<string>('')
  const [loading, setLoading] = useState(true)
  const [refreshing, setRefreshing] = useState(false)
  const [loadError, setLoadError] = useState<string | null>(null)

  // 策略表单本地草稿（仅在保存时按差异局部提交）
  const [draftConfig, setDraftConfig] = useState<DedupConfigDto | null>(null)
  const [savingConfig, setSavingConfig] = useState(false)

  // 任务触发与确认弹窗
  const [startingRun, setStartingRun] = useState(false)
  const [applyConfirmOpen, setApplyConfirmOpen] = useState(false)

  // 每条冲突单的本地选中主记录与可选在线修订草稿
  const [caseDrafts, setCaseDrafts] = useState<Record<string, CaseDraftState>>({})
  const [resolvingCaseId, setResolvingCaseId] = useState<string | null>(null)

  const syncDraftFromConfig = useCallback((cfg: DedupConfigDto) => {
    setDraftConfig({ ...cfg })
  }, [])

  const applyLoadedData = useCallback((ov: DedupOverviewDto, caseList: { items: DedupCaseItemDto[]; total: number }) => {
    setOverview(ov)
    setDraftConfig((prev) => (prev ? prev : { ...ov.config }))
    setCases(caseList.items)
    setCasesTotal(caseList.total)
    setCaseDrafts((prev) => {
      const next = { ...prev }
      for (const item of caseList.items) {
        if (!next[item.id]) {
          const defaultWinner =
            item.suggested_winner_id || (item.members.length > 0 ? item.members[0].id : '')
          const winnerObj = item.members.find((m) => m.id === defaultWinner) || item.members[0]
          next[item.id] = {
            winnerId: defaultWinner,
            answerText: winnerObj?.answer_text ?? '',
            solutionText: winnerObj?.solution_text ?? '',
            notesText: winnerObj?.notes_text ?? '',
            resolutionNote: '',
            editingInline: false,
          }
        }
      }
      return next
    })
    setLoadError(null)
  }, [])

  const loadAll = useCallback(
    async (silent = false) => {
      if (!isAdmin) return
      if (!silent) setRefreshing(true)
      try {
        const [ov, caseList] = await Promise.all([
          getDedupOverview(),
          listDedupCases({
            status: caseStatus,
            conflict_type: conflictFilter || undefined,
            limit: 30,
          }),
        ])
        applyLoadedData(ov, caseList)
      } catch (error) {
        setLoadError(extractErrorMessage(error, '加载查重与归并数据失败，请稍后重试'))
      } finally {
        setLoading(false)
        setRefreshing(false)
      }
    },
    [applyLoadedData, caseStatus, conflictFilter, isAdmin],
  )

  useEffect(() => {
    if (!isAdmin) return
    let cancelled = false
    async function fetchInitial() {
      try {
        const [ov, caseList] = await Promise.all([
          getDedupOverview(),
          listDedupCases({
            status: caseStatus,
            conflict_type: conflictFilter || undefined,
            limit: 30,
          }),
        ])
        if (!cancelled) {
          applyLoadedData(ov, caseList)
        }
      } catch (error) {
        if (!cancelled) {
          setLoadError(extractErrorMessage(error, '加载查重与归并数据失败，请稍后重试'))
        }
      } finally {
        if (!cancelled) {
          setLoading(false)
        }
      }
    }
    void fetchInitial()
    return () => {
      cancelled = true
    }
  }, [applyLoadedData, caseStatus, conflictFilter, isAdmin])

  // 存在运行中任务时每 3 秒自动刷新进度
  const activeRunId = overview?.active_run?.id ?? null
  useEffect(() => {
    if (!isAdmin || !activeRunId) return
    const timer = window.setInterval(() => {
      void loadAll(true)
    }, 3000)
    return () => window.clearInterval(timer)
  }, [activeRunId, isAdmin, loadAll])

  const configDiff = useMemo<DedupConfigUpdateDto>(() => {
    if (!overview || !draftConfig) return {}
    const base = overview.config
    const patch: DedupConfigUpdateDto = {}
    if (draftConfig.patrol_enabled !== base.patrol_enabled) {
      patch.patrol_enabled = draftConfig.patrol_enabled
    }
    if (draftConfig.llm_adjudication_enabled !== base.llm_adjudication_enabled) {
      patch.llm_adjudication_enabled = draftConfig.llm_adjudication_enabled
    }
    if (draftConfig.allow_incomplete_answer_merge !== base.allow_incomplete_answer_merge) {
      patch.allow_incomplete_answer_merge = draftConfig.allow_incomplete_answer_merge
    }
    if (draftConfig.auto_backfill_assessments !== base.auto_backfill_assessments) {
      patch.auto_backfill_assessments = draftConfig.auto_backfill_assessments
    }
    if (draftConfig.model_binding_id !== base.model_binding_id) {
      patch.model_binding_id = draftConfig.model_binding_id
    }
    if (draftConfig.daily_llm_limit !== base.daily_llm_limit) {
      patch.daily_llm_limit = draftConfig.daily_llm_limit
    }
    if (draftConfig.batch_group_limit !== base.batch_group_limit) {
      patch.batch_group_limit = draftConfig.batch_group_limit
    }
    return patch
  }, [draftConfig, overview])

  const hasConfigChanges = Object.keys(configDiff).length > 0

  async function handleSaveConfig() {
    if (!hasConfigChanges) return
    setSavingConfig(true)
    try {
      const saved = await updateDedupConfig(configDiff)
      setOverview((prev) => (prev ? { ...prev, config: saved } : prev))
      syncDraftFromConfig(saved)
      toast.success('查重与归并策略已保存，新启动的扫描或巡检将按新设置生效')
    } catch (error) {
      toast.error(extractErrorMessage(error, '保存策略设置失败'))
    } finally {
      setSavingConfig(false)
    }
  }

  async function handleTriggerRun(mode: 'preview' | 'apply') {
    setStartingRun(true)
    try {
      const started = await startDedupRun(mode)
      setOverview((prev) =>
        prev
          ? {
              ...prev,
              active_run: started,
              recent_runs: [started, ...prev.recent_runs.filter((r) => r.id !== started.id)].slice(0, 10),
            }
          : prev,
      )
      setApplyConfirmOpen(false)
      toast.success(mode === 'preview' ? '全库零修改扫描预演已启动' : '全库自动归并任务已启动')
    } catch (error) {
      toast.error(extractErrorMessage(error, '启动查重归并任务失败'))
    } finally {
      setStartingRun(false)
    }
  }

  function updateCaseDraft(caseId: string, updater: (prev: CaseDraftState) => CaseDraftState) {
    setCaseDrafts((prev) => {
      const current = prev[caseId]
      if (!current) return prev
      return { ...prev, [caseId]: updater(current) }
    })
  }

  function handleSelectWinner(item: DedupCaseItemDto, memberId: string) {
    const member = item.members.find((m) => m.id === memberId)
    updateCaseDraft(item.id, (prev) => ({
      ...prev,
      winnerId: memberId,
      answerText: member?.answer_text ?? '',
      solutionText: member?.solution_text ?? '',
      notesText: member?.notes_text ?? '',
    }))
  }

  async function handleResolveCase(item: DedupCaseItemDto, action: 'merge' | 'mark_distinct') {
    const draft = caseDrafts[item.id]
    setResolvingCaseId(item.id)
    try {
      if (action === 'mark_distinct') {
        await resolveDedupCase(item.id, {
          action: 'mark_distinct',
          resolution_note: draft?.resolutionNote.trim() || undefined,
        })
        toast.success('已标记为变式或不同题，后续后台巡检将永久跳过该组')
      } else {
        const winnerId = draft?.winnerId || item.suggested_winner_id || item.members[0]?.id
        if (!winnerId) {
          toast.error('请先选择要保留的主记录')
          return
        }
        const winnerObj = item.members.find((m) => m.id === winnerId)
        const payload = {
          action: 'merge' as const,
          winner_question_id: winnerId,
          resolution_note: draft?.resolutionNote.trim() || undefined,
          ...(draft?.editingInline
            ? {
                answer_text: draft.answerText !== (winnerObj?.answer_text ?? '') ? draft.answerText : undefined,
                solution_text:
                  draft.solutionText !== (winnerObj?.solution_text ?? '') ? draft.solutionText : undefined,
                notes_text: draft.notesText !== (winnerObj?.notes_text ?? '') ? draft.notesText : undefined,
              }
            : {}),
        }
        await resolveDedupCase(item.id, payload)
        toast.success('已完成主记录归并与试卷/原解析引用无损重定向')
      }
      await loadAll(true)
    } catch (error) {
      toast.error(extractErrorMessage(error, '提交冲突裁决失败'))
    } finally {
      setResolvingCaseId(null)
    }
  }

  if (!isAdmin) {
    return (
      <div className="mx-auto max-w-4xl p-6">
        <div className="flex items-start gap-3 rounded-2xl border border-amber-200 bg-amber-50 p-6 text-amber-900">
          <ShieldAlert className="mt-0.5 h-5 w-5 shrink-0" />
          <div className="space-y-1">
            <h1 className="text-base font-semibold">仅管理员可使用查重与归并中心</h1>
            <p className="text-sm text-amber-800">
              全库自动查重归并与冲突裁决涉及正式题主记录合并，请联系管理员操作。
            </p>
          </div>
        </div>
      </div>
    )
  }

  if (loading) {
    return (
      <div className="mx-auto max-w-7xl p-6">
        <div className="rounded-2xl border border-slate-200 bg-white p-8 text-sm text-slate-500">
          正在加载查重与归并控制台数据…
        </div>
      </div>
    )
  }

  if (loadError || !overview || !draftConfig) {
    return (
      <div className="mx-auto max-w-4xl p-6">
        <div className="space-y-4 rounded-2xl border border-rose-200 bg-white p-6">
          <p className="text-sm text-rose-700">{loadError || '未能读取控制台数据'}</p>
          <button
            type="button"
            onClick={() => void loadAll(false)}
            className="rounded-lg bg-slate-900 px-4 py-2 text-sm font-medium text-white hover:bg-slate-800"
          >
            重新加载
          </button>
        </div>
      </div>
    )
  }

  const runBusy = Boolean(overview.active_run) || startingRun

  return (
    <div className="mx-auto max-w-7xl space-y-6 p-6">
      {/* 顶部标题与操作栏 */}
      <header className="flex flex-col gap-4 rounded-2xl border border-slate-200 bg-white p-6 shadow-sm lg:flex-row lg:items-center lg:justify-between">
        <div className="space-y-1">
          <div className="flex items-center gap-2">
            <Layers className="h-5 w-5 text-slate-900" />
            <h1 className="text-xl font-semibold text-slate-950">正式题自动查重与归并中心</h1>
          </div>
          <p className="text-sm text-slate-600">
            导入时实时拦截重复题，后台定时自动巡检与一键清扫，仅将存在答案/条件冲突的疑难组送入下方裁决台。
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-3">
          <button
            type="button"
            onClick={() => void loadAll(false)}
            disabled={refreshing}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3.5 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-60"
          >
            <RefreshCw className={`h-4 w-4 ${refreshing ? 'animate-spin' : ''}`} />
            刷新状态
          </button>
          <button
            type="button"
            onClick={() => void handleTriggerRun('preview')}
            disabled={runBusy}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-900 bg-white px-4 py-2 text-sm font-medium text-slate-900 hover:bg-slate-50 disabled:opacity-50"
          >
            <Search className="h-4 w-4" />
            一键扫描预演（零修改）
          </button>
          <button
            type="button"
            onClick={() => setApplyConfirmOpen(true)}
            disabled={runBusy}
            className="inline-flex items-center gap-1.5 rounded-lg bg-slate-950 px-4 py-2 text-sm font-medium text-white hover:bg-slate-800 disabled:opacity-50"
          >
            <Play className="h-4 w-4" />
            立即执行自动归并
          </button>
        </div>
      </header>

      {/* 运行中任务提示条 */}
      {overview.active_run ? (
        <div
          role="status"
          className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-blue-200 bg-blue-50 px-4 py-3 text-sm text-blue-900"
        >
          <div className="flex items-center gap-2">
            <RefreshCw className="h-4 w-4 animate-spin" />
            <span>
              当前正在执行「{RUN_MODE_LABELS[overview.active_run.mode] || overview.active_run.mode}」任务，已扫描{' '}
              {overview.active_run.scanned_questions} 题，发现候选同题组 {overview.active_run.candidate_groups} 组…
            </span>
          </div>
          <span className="text-xs text-blue-700">每 3 秒自动刷新进度</span>
        </div>
      ) : null}

      {/* 核心状态指标卡 */}
      <section className="grid grid-cols-2 gap-4 lg:grid-cols-5">
        <div className="rounded-xl border border-slate-200 bg-white p-4">
          <div className="text-xs text-slate-500">活跃数学正式题</div>
          <div className="mt-1 text-2xl font-semibold text-slate-950">
            {overview.active_math_questions.toLocaleString('zh-CN')}
          </div>
        </div>
        <div className="rounded-xl border border-amber-200 bg-amber-50/60 p-4">
          <div className="text-xs text-amber-800">待人工裁决冲突组</div>
          <div className="mt-1 text-2xl font-semibold text-amber-950">{overview.awaiting_review_cases}</div>
        </div>
        <div className="rounded-xl border border-emerald-200 bg-emerald-50/50 p-4">
          <div className="text-xs text-emerald-800">已人工合并解决</div>
          <div className="mt-1 text-2xl font-semibold text-emerald-950">{overview.resolved_merged_cases}</div>
        </div>
        <div className="rounded-xl border border-slate-200 bg-white p-4">
          <div className="text-xs text-slate-500">已标记变式/不同题</div>
          <div className="mt-1 text-2xl font-semibold text-slate-900">{overview.resolved_distinct_cases}</div>
        </div>
        <div className="rounded-xl border border-slate-200 bg-white p-4">
          <div className="text-xs text-slate-500">语义裁决缓存池</div>
          <div className="mt-1 text-2xl font-semibold text-slate-900">{overview.cached_verdicts}</div>
          <div className="mt-0.5 text-xs text-slate-500">
            今日 AI 调用 {overview.config.today_llm_calls} / {overview.config.daily_llm_limit}
          </div>
        </div>
      </section>

      {/* 解耦自动化策略配置卡 */}
      <section className="rounded-2xl border border-slate-200 bg-white p-6 shadow-sm">
        <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
          <div>
            <h2 className="text-base font-semibold text-slate-950">自动化策略与安全护栏</h2>
            <p className="text-xs text-slate-500">
              所有开关与配额互相独立、局部保存生效；上次定时巡检：{formatDateTime(overview.config.last_patrol_at)}
            </p>
          </div>
          <button
            type="button"
            onClick={() => void handleSaveConfig()}
            disabled={!hasConfigChanges || savingConfig}
            className="rounded-lg bg-slate-900 px-4 py-2 text-sm font-medium text-white hover:bg-slate-800 disabled:opacity-40"
          >
            {savingConfig ? '保存中…' : '保存策略设置'}
          </button>
        </div>

        <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
          <label className="flex items-start gap-3 rounded-xl border border-slate-200 p-3.5">
            <input
              type="checkbox"
              className="mt-1 h-4 w-4 accent-slate-900"
              checked={draftConfig.patrol_enabled}
              onChange={(e) => setDraftConfig({ ...draftConfig, patrol_enabled: e.target.checked })}
            />
            <span className="space-y-0.5">
              <span className="block text-sm font-medium text-slate-900">后台定时自动巡检</span>
              <span className="block text-xs text-slate-500">
                开启后每 2 小时自动巡检新入库与存量正式题，安全组无感归并、冲突组送入下方队列。
              </span>
            </span>
          </label>

          <label className="flex items-start gap-3 rounded-xl border border-slate-200 p-3.5">
            <input
              type="checkbox"
              className="mt-1 h-4 w-4 accent-slate-900"
              checked={draftConfig.allow_incomplete_answer_merge}
              onChange={(e) =>
                setDraftConfig({ ...draftConfig, allow_incomplete_answer_merge: e.target.checked })
              }
            />
            <span className="space-y-0.5">
              <span className="block text-sm font-medium text-slate-900">缺答案确定性同题自动归并</span>
              <span className="block text-xs text-slate-500">
                题干、选项、题图及有效独立公式 100% 一致时，自动合并单边或双边缺答案的重复题。
              </span>
            </span>
          </label>

          <label className="flex items-start gap-3 rounded-xl border border-slate-200 p-3.5">
            <input
              type="checkbox"
              className="mt-1 h-4 w-4 accent-slate-900"
              checked={draftConfig.auto_backfill_assessments}
              onChange={(e) =>
                setDraftConfig({ ...draftConfig, auto_backfill_assessments: e.target.checked })
              }
            />
            <span className="space-y-0.5">
              <span className="block text-sm font-medium text-slate-900">互补评估与教材自动补跑</span>
              <span className="block text-xs text-slate-500">
                保留原卷/人工权威版本后，若归档侧拥有知识点/难度评估或教材关联，自动入队补全。
              </span>
            </span>
          </label>

          <label className="flex items-start gap-3 rounded-xl border border-slate-200 p-3.5">
            <input
              type="checkbox"
              className="mt-1 h-4 w-4 accent-slate-900"
              checked={draftConfig.llm_adjudication_enabled}
              onChange={(e) =>
                setDraftConfig({ ...draftConfig, llm_adjudication_enabled: e.target.checked })
              }
            />
            <span className="space-y-0.5">
              <span className="block text-sm font-medium text-slate-900">AI 语义等价自动裁决</span>
              <span className="block text-xs text-slate-500">
                对写法不同但可能等价的答案/公式调用模型裁决并永久缓存，疑似错题或冲突自动转人工。
              </span>
            </span>
          </label>
        </div>

        <div className="mt-4 grid grid-cols-1 gap-4 md:grid-cols-3">
          <div className="space-y-1">
            <label htmlFor="dedup-model-select" className="block text-xs font-medium text-slate-700">
              语义裁决模型
            </label>
            <select
              id="dedup-model-select"
              value={draftConfig.model_binding_id ?? ''}
              onChange={(e) =>
                setDraftConfig({ ...draftConfig, model_binding_id: e.target.value || null })
              }
              className="w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm text-slate-900"
            >
              <option value="">未选择模型</option>
              {overview.available_models.map((m) => (
                <option key={m.id} value={m.id}>
                  {m.model_name}（{PURPOSE_LABELS[m.purpose] || m.purpose}
                  {m.provider_name ? ` · ${m.provider_name}` : ''}）
                </option>
              ))}
            </select>
          </div>

          <div className="space-y-1">
            <label htmlFor="dedup-daily-limit" className="block text-xs font-medium text-slate-700">
              每日 AI 裁决上限（组/日）
            </label>
            <input
              id="dedup-daily-limit"
              type="number"
              min={1}
              max={5000}
              value={draftConfig.daily_llm_limit}
              onChange={(e) =>
                setDraftConfig({
                  ...draftConfig,
                  daily_llm_limit: Math.max(1, Number(e.target.value) || 1),
                })
              }
              className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm text-slate-900"
            />
          </div>

          <div className="space-y-1">
            <label htmlFor="dedup-batch-limit" className="block text-xs font-medium text-slate-700">
              单轮最大自动合并组数
            </label>
            <input
              id="dedup-batch-limit"
              type="number"
              min={10}
              max={5000}
              value={draftConfig.batch_group_limit}
              onChange={(e) =>
                setDraftConfig({
                  ...draftConfig,
                  batch_group_limit: Math.max(10, Number(e.target.value) || 10),
                })
              }
              className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm text-slate-900"
            />
          </div>
        </div>
      </section>

      {/* 冲突人工裁决队列 */}
      <section className="space-y-4 rounded-2xl border border-slate-200 bg-white p-6 shadow-sm">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h2 className="text-base font-semibold text-slate-950">冲突人工裁决队列（{casesTotal} 组）</h2>
            <p className="text-xs text-slate-500">
              仅展示存在实质答案冲突、疑似错题、额外公式条件或多人工分歧的候选组；确认无误后一键并入主记录。
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            {(
              [
                ['awaiting_review', '待裁决'],
                ['resolved_merged', '已合并'],
                ['resolved_distinct', '已标不同题'],
              ] as const
            ).map(([statusKey, label]) => (
              <button
                key={statusKey}
                type="button"
                onClick={() => setCaseStatus(statusKey)}
                className={`rounded-lg px-3 py-1.5 text-xs font-medium ${
                  caseStatus === statusKey
                    ? 'bg-slate-900 text-white'
                    : 'border border-slate-200 bg-white text-slate-700 hover:bg-slate-50'
                }`}
              >
                {label}
              </button>
            ))}
            <select
              aria-label="按冲突类型筛选"
              value={conflictFilter}
              onChange={(e) => setConflictFilter(e.target.value)}
              className="rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-xs text-slate-700"
            >
              <option value="">全部冲突类型</option>
              {Object.entries(CONFLICT_TYPE_LABELS).map(([k, v]) => (
                <option key={k} value={k}>
                  {v}
                </option>
              ))}
            </select>
          </div>
        </div>

        {cases.length === 0 ? (
          <div className="flex flex-col items-center justify-center rounded-xl border border-dashed border-slate-200 py-10 text-center text-sm text-slate-500">
            <CheckCircle2 className="mb-2 h-6 w-6 text-emerald-500" />
            当前筛选条件下暂无需要处理的冲突组。
          </div>
        ) : (
          <div className="space-y-6">
            {cases.map((item) => {
              const draft = caseDrafts[item.id]
              const busy = resolvingCaseId === item.id
              return (
                <article
                  key={item.id}
                  className="space-y-4 rounded-xl border border-slate-200 bg-slate-50/40 p-5"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="inline-flex items-center gap-1 rounded-full bg-amber-100 px-2.5 py-0.5 text-xs font-medium text-amber-900">
                        <AlertTriangle className="h-3.5 w-3.5" />
                        {CONFLICT_TYPE_LABELS[item.conflict_type] || item.conflict_type}
                      </span>
                      <span className="text-sm font-semibold text-slate-900">
                        题号组：{item.question_numbers.map((n) => `#${n}`).join(' / ')}
                      </span>
                    </div>
                    <span className="text-xs text-slate-500">发现时间：{formatDateTime(item.created_at)}</span>
                  </div>

                  {item.ai_summary ? (
                    <div className="flex items-start gap-2 rounded-lg border border-indigo-100 bg-indigo-50/70 px-3.5 py-2.5 text-xs text-indigo-950">
                      <Sparkles className="mt-0.5 h-4 w-4 shrink-0 text-indigo-600" />
                      <span>裁决依据：{item.ai_summary}</span>
                    </div>
                  ) : null}

                  <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
                    {item.members.map((member) => {
                      const selected = (draft?.winnerId || item.suggested_winner_id) === member.id
                      return (
                        <div
                          key={member.id}
                          className={`space-y-3 rounded-xl border bg-white p-4 ${
                            selected ? 'border-slate-900 ring-1 ring-slate-900' : 'border-slate-200'
                          }`}
                        >
                          <div className="flex flex-wrap items-center justify-between gap-2">
                            <label className="inline-flex cursor-pointer items-center gap-2 text-sm font-semibold text-slate-950">
                              {item.status === 'awaiting_review' ? (
                                <input
                                  type="radio"
                                  name={`winner-${item.id}`}
                                  checked={selected}
                                  onChange={() => handleSelectWinner(item, member.id)}
                                  className="h-4 w-4 accent-slate-900"
                                />
                              ) : null}
                              <span>题号 #{member.question_number}</span>
                              {item.suggested_winner_id === member.id ? (
                                <span className="rounded bg-emerald-100 px-1.5 py-0.5 text-[11px] font-medium text-emerald-800">
                                  推荐保留
                                </span>
                              ) : null}
                            </label>
                            <div className="flex flex-wrap gap-1">
                              {member.achievements.map((badge) => (
                                <span
                                  key={badge}
                                  className="rounded bg-slate-100 px-2 py-0.5 text-[11px] text-slate-700"
                                >
                                  {badge}
                                </span>
                              ))}
                            </div>
                          </div>

                          {member.paper_titles.length > 0 ? (
                            <div className="text-xs text-slate-500">
                              来源试卷：{member.paper_titles.slice(0, 3).join('；')}
                              {member.paper_titles.length > 3 ? ` 等 ${member.paper_titles.length} 份` : ''}
                            </div>
                          ) : null}

                          <div className="rounded-lg bg-slate-50 p-3 text-sm text-slate-900">
                            <QuestionContent text={member.stem_text} />
                            {member.options_json ? <QuestionOptions value={member.options_json} /> : null}
                          </div>

                          <div className="space-y-1.5 text-sm">
                            <div>
                              <span className="text-xs font-medium text-slate-500">答案：</span>
                              {member.answer_text ? (
                                <QuestionContent text={member.answer_text} className="mt-0.5 text-slate-900" />
                              ) : (
                                <span className="text-xs text-slate-400">（空）</span>
                              )}
                            </div>
                            {member.solution_text ? (
                              <div>
                                <span className="text-xs font-medium text-slate-500">解析摘要：</span>
                                <QuestionContent
                                  text={
                                    member.solution_text.length > 260
                                      ? `${member.solution_text.slice(0, 260)}…`
                                      : member.solution_text
                                  }
                                  className="mt-0.5 text-xs text-slate-700"
                                />
                              </div>
                            ) : null}
                          </div>
                        </div>
                      )
                    })}
                  </div>

                  {item.status === 'awaiting_review' && draft ? (
                    <div className="space-y-3 border-t border-slate-200 pt-3">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <label className="inline-flex cursor-pointer items-center gap-2 text-xs font-medium text-slate-700">
                          <input
                            type="checkbox"
                            checked={draft.editingInline}
                            onChange={(e) =>
                              updateCaseDraft(item.id, (prev) => ({
                                ...prev,
                                editingInline: e.target.checked,
                              }))
                            }
                            className="h-3.5 w-3.5 accent-slate-900"
                          />
                          归并前在线修订所选主记录的答案 / 解析 / 教学备注
                        </label>
                        <input
                          type="text"
                          placeholder="可选：填写裁决备注（如“确认按沪教版保留 626”）"
                          value={draft.resolutionNote}
                          onChange={(e) =>
                            updateCaseDraft(item.id, (prev) => ({
                              ...prev,
                              resolutionNote: e.target.value,
                            }))
                          }
                          className="w-full max-w-md rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-xs text-slate-900"
                        />
                      </div>

                      {draft.editingInline ? (
                        <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
                          <div className="space-y-1">
                            <label className="block text-xs font-medium text-slate-700">修订后答案</label>
                            <textarea
                              rows={3}
                              value={draft.answerText}
                              onChange={(e) =>
                                updateCaseDraft(item.id, (prev) => ({
                                  ...prev,
                                  answerText: e.target.value,
                                }))
                              }
                              className="w-full rounded-lg border border-slate-300 bg-white p-2 text-xs text-slate-900"
                            />
                          </div>
                          <div className="space-y-1">
                            <label className="block text-xs font-medium text-slate-700">修订后解析</label>
                            <textarea
                              rows={3}
                              value={draft.solutionText}
                              onChange={(e) =>
                                updateCaseDraft(item.id, (prev) => ({
                                  ...prev,
                                  solutionText: e.target.value,
                                }))
                              }
                              className="w-full rounded-lg border border-slate-300 bg-white p-2 text-xs text-slate-900"
                            />
                          </div>
                          <div className="space-y-1">
                            <label className="block text-xs font-medium text-slate-700">教学备注</label>
                            <textarea
                              rows={3}
                              value={draft.notesText}
                              onChange={(e) =>
                                updateCaseDraft(item.id, (prev) => ({
                                  ...prev,
                                  notesText: e.target.value,
                                }))
                              }
                              className="w-full rounded-lg border border-slate-300 bg-white p-2 text-xs text-slate-900"
                            />
                          </div>
                        </div>
                      ) : null}

                      <div className="flex flex-wrap items-center justify-end gap-2">
                        <button
                          type="button"
                          disabled={busy}
                          onClick={() => void handleResolveCase(item, 'mark_distinct')}
                          className="rounded-lg border border-slate-300 bg-white px-3.5 py-2 text-xs font-medium text-slate-700 hover:bg-slate-100 disabled:opacity-50"
                        >
                          标为变式/不同题（永久跳过）
                        </button>
                        <button
                          type="button"
                          disabled={busy}
                          onClick={() => void handleResolveCase(item, 'merge')}
                          className="inline-flex items-center gap-1.5 rounded-lg bg-slate-950 px-4 py-2 text-xs font-medium text-white hover:bg-slate-800 disabled:opacity-50"
                        >
                          <GitMerge className="h-3.5 w-3.5" />
                          {busy ? '处理中…' : '选为主记录并归并'}
                        </button>
                      </div>
                    </div>
                  ) : (
                    <div className="text-xs text-slate-500">
                      裁决时间：{formatDateTime(item.resolved_at)}
                      {item.resolution_note ? ` · 备注：${item.resolution_note}` : ''}
                    </div>
                  )}
                </article>
              )
            })}
          </div>
        )}
      </section>

      {/* 最近执行记录表 */}
      <section className="rounded-2xl border border-slate-200 bg-white p-6 shadow-sm">
        <h2 className="mb-3 text-base font-semibold text-slate-950">最近扫描与自动归并记录</h2>
        {overview.recent_runs.length === 0 ? (
          <p className="text-sm text-slate-500">暂无历史运行记录，可先点击右上角「一键扫描预演（零修改）」。</p>
        ) : (
          <div className="overflow-x-auto">
            <table className="min-w-full divide-y divide-slate-200 text-left text-xs">
              <thead className="bg-slate-50 text-slate-600">
                <tr>
                  <th className="px-3 py-2 font-medium">模式</th>
                  <th className="px-3 py-2 font-medium">状态</th>
                  <th className="px-3 py-2 font-medium">扫描题数</th>
                  <th className="px-3 py-2 font-medium">候选组</th>
                  <th className="px-3 py-2 font-medium">确定性可并/已并</th>
                  <th className="px-3 py-2 font-medium">AI 语义可并/已并</th>
                  <th className="px-3 py-2 font-medium">归档重复题</th>
                  <th className="px-3 py-2 font-medium">转人工冲突</th>
                  <th className="px-3 py-2 font-medium">开始时间</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100 text-slate-800">
                {overview.recent_runs.map((run) => (
                  <tr key={run.id}>
                    <td className="px-3 py-2 font-medium">{RUN_MODE_LABELS[run.mode] || run.mode}</td>
                    <td className="px-3 py-2">{RUN_STATUS_LABELS[run.status] || run.status}</td>
                    <td className="px-3 py-2">{run.scanned_questions}</td>
                    <td className="px-3 py-2">{run.candidate_groups}</td>
                    <td className="px-3 py-2">{run.deterministic_merged_groups}</td>
                    <td className="px-3 py-2">{run.llm_merged_groups}</td>
                    <td className="px-3 py-2">{run.archived_questions}</td>
                    <td className="px-3 py-2">{run.routed_to_review_groups}</td>
                    <td className="px-3 py-2 text-slate-500">{formatDateTime(run.started_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <ConfirmDialog
        open={applyConfirmOpen}
        title="确认执行全库自动归并？"
        description={`系统将按当前自动化策略合并确定性同题组（单轮最多 ${overview.config.batch_group_limit} 组），无损保留全部试卷归属、原解析来源与互补学段备注，冲突组自动送入人工裁决队列。`}
        confirmLabel="确认执行自动归并"
        busyLabel="启动中…"
        busy={startingRun}
        onCancel={() => setApplyConfirmOpen(false)}
        onConfirm={() => void handleTriggerRun('apply')}
      />
    </div>
  )
}
