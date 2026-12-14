'use client'

import { useEffect, useId, useRef, useState } from 'react'

import {
  getZjwSolutionBackfillStatus,
  resetZjwSolutionBackfillCircuit,
  runOnceZjwSolutionBackfill,
  updateZjwSolutionBackfillConfig,
  type ZjwSolutionBackfillConfigPatchDto,
  type ZjwSolutionBackfillRunDto,
  type ZjwSolutionBackfillStatusDto,
} from '@/lib/api'
import { useCurrentUser } from '@/lib/auth/useCurrentUser'
import { toErrorView } from '@/lib/view-models/errors'

const CIRCUIT_BADGES: Record<
  ZjwSolutionBackfillStatusDto['circuit_state'],
  { label: string; badgeClass: string; boxClass: string }
> = {
  closed: {
    label: '正常待命',
    badgeClass: 'bg-emerald-50 text-emerald-800',
    boxClass: 'border-emerald-200 bg-emerald-50/50 text-emerald-900',
  },
  open_rate_limited: {
    label: '风控冷却中',
    badgeClass: 'bg-amber-50 text-amber-800',
    boxClass: 'border-amber-300 bg-amber-50 text-amber-950',
  },
  open_auth_required: {
    label: '登录态失效暂停',
    badgeClass: 'bg-red-50 text-red-700',
    boxClass: 'border-red-300 bg-red-50 text-red-900',
  },
}

const RUN_STATUS: Record<ZjwSolutionBackfillRunDto['status'], { label: string; color: string }> = {
  running: { label: '处理中', color: 'bg-sky-50 text-sky-800' },
  succeeded: { label: '已补齐', color: 'bg-emerald-50 text-emerald-800' },
  rate_limited: { label: '触发风控', color: 'bg-amber-50 text-amber-800' },
  auth_required: { label: '登录受限', color: 'bg-red-50 text-red-700' },
  failed: { label: '失败', color: 'bg-red-50 text-red-700' },
  skipped: { label: '已跳过', color: 'bg-slate-100 text-slate-700' },
}

export function ZjwSolutionBackfillSettings() {
  const user = useCurrentUser()
  if (user.role !== 'admin') return null
  return <ZjwSolutionBackfillCard key={user.id} />
}

function ZjwSolutionBackfillCard() {
  const headingId = useId()
  const dailyId = useId()
  const minIntervalId = useId()
  const maxIntervalId = useId()
  const cooldownId = useId()

  const [status, setStatus] = useState<ZjwSolutionBackfillStatusDto | null>(null)
  const [dailyLimitInput, setDailyLimitInput] = useState('1000')
  const [minIntervalInput, setMinIntervalInput] = useState('25')
  const [maxIntervalInput, setMaxIntervalInput] = useState('45')
  const [cooldownHoursInput, setCooldownHoursInput] = useState('24')
  const [saving, setSaving] = useState(false)
  const [toggling, setToggling] = useState(false)
  const [resettingCircuit, setResettingCircuit] = useState(false)
  const [runningOnce, setRunningOnce] = useState(false)
  const [refreshing, setRefreshing] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [loadNonce, setLoadNonce] = useState(0)
  const inFlight = useRef(false)

  const syncForm = (next: ZjwSolutionBackfillStatusDto) => {
    setStatus(next)
    setDailyLimitInput(String(next.daily_limit))
    setMinIntervalInput(String(next.min_interval_seconds))
    setMaxIntervalInput(String(next.max_interval_seconds))
    setCooldownHoursInput(String(next.cooldown_hours))
  }

  useEffect(() => {
    const controller = new AbortController()
    void getZjwSolutionBackfillStatus(controller.signal)
      .then((result) => {
        if (!controller.signal.aborted) {
          syncForm(result)
        }
      })
      .catch((cause) => {
        if (!controller.signal.aborted) {
          setError(`读取组卷网慢补解析状态失败。${toErrorView(cause).message}`)
        }
      })
    return () => controller.abort()
  }, [loadNonce])

  const busy = saving || toggling || resettingCircuit || runningOnce || refreshing

  const refresh = async () => {
    if (inFlight.current || busy) return
    inFlight.current = true
    setRefreshing(true)
    setError(null)
    try {
      const next = await getZjwSolutionBackfillStatus()
      syncForm(next)
    } catch (cause) {
      setError(`刷新慢补解析状态失败。${toErrorView(cause).message}`)
    } finally {
      setRefreshing(false)
      inFlight.current = false
    }
  }

  const toggleEnabled = async () => {
    if (!status || inFlight.current || busy) return
    inFlight.current = true
    setToggling(true)
    setError(null)
    setNotice(null)
    const targetEnabled = !status.enabled
    try {
      const next = await updateZjwSolutionBackfillConfig({ enabled: targetEnabled })
      syncForm(next)
      setNotice(next.enabled ? '已开启后台自动慢补解析。' : '已暂停后台自动慢补解析。')
    } catch (cause) {
      setError(`切换自动慢补开关失败。${toErrorView(cause).message}`)
    } finally {
      setToggling(false)
      inFlight.current = false
    }
  }

  const saveParameters = async (event: React.FormEvent) => {
    event.preventDefault()
    if (!status || inFlight.current || busy) return

    const dailyLimit = Number(dailyLimitInput)
    const minInterval = Number(minIntervalInput)
    const maxInterval = Number(maxIntervalInput)
    const cooldownHours = Number(cooldownHoursInput)

    if (!Number.isInteger(dailyLimit) || dailyLimit < 1 || dailyLimit > 1000) {
      setError('每日补解析上限必须是 1 到 1000 之间的整数。')
      return
    }
    if (!Number.isInteger(minInterval) || minInterval < 5 || minInterval > 600) {
      setError('最小单题间隔必须是 5 到 600 秒之间的整数。')
      return
    }
    if (!Number.isInteger(maxInterval) || maxInterval < minInterval || maxInterval > 900) {
      setError('最大单题间隔不能小于最小间隔，且不能超过 900 秒。')
      return
    }
    if (!Number.isInteger(cooldownHours) || cooldownHours < 1 || cooldownHours > 72) {
      setError('风控冷却时间必须是 1 到 72 小时之间的整数。')
      return
    }

    const patch: ZjwSolutionBackfillConfigPatchDto = {}
    if (dailyLimit !== status.daily_limit) patch.daily_limit = dailyLimit
    if (minInterval !== status.min_interval_seconds) patch.min_interval_seconds = minInterval
    if (maxInterval !== status.max_interval_seconds) patch.max_interval_seconds = maxInterval
    if (cooldownHours !== status.cooldown_hours) patch.cooldown_hours = cooldownHours

    if (Object.keys(patch).length === 0) {
      setNotice('参数未发生变化，无需重复保存。')
      return
    }

    inFlight.current = true
    setSaving(true)
    setError(null)
    setNotice(null)
    try {
      const next = await updateZjwSolutionBackfillConfig(patch)
      syncForm(next)
      setNotice('慢补解析配额与间隔设置已保存。')
    } catch (cause) {
      setError(`保存慢补解析设置失败。${toErrorView(cause).message}`)
    } finally {
      setSaving(false)
      inFlight.current = false
    }
  }

  const resetCircuit = async () => {
    if (!status || inFlight.current || busy) return
    inFlight.current = true
    setResettingCircuit(true)
    setError(null)
    setNotice(null)
    try {
      const next = await resetZjwSolutionBackfillCircuit()
      syncForm(next)
      setNotice('已解除熔断状态，恢复后续试探与慢补。')
    } catch (cause) {
      setError(`解除熔断失败。${toErrorView(cause).message}`)
    } finally {
      setResettingCircuit(false)
      inFlight.current = false
    }
  }

  const runOnce = async () => {
    if (!status || inFlight.current || busy) return
    inFlight.current = true
    setRunningOnce(true)
    setError(null)
    setNotice(null)
    try {
      const response = await runOnceZjwSolutionBackfill()
      syncForm(response.status)
      const outcome = response.result
      if (outcome.executed && outcome.status === 'succeeded') {
        const paperLabel = outcome.paper_title ? `${outcome.paper_title}` : '目标试卷'
        const qLabel = outcome.question_no ? `第 ${outcome.question_no} 题` : '单题'
        const reviewLabel = outcome.candidate_status === 'approved' ? 'AI 审核已通过' : '已转人工核对'
        setNotice(`试跑完成：${paperLabel} ${qLabel}已补齐解析（${reviewLabel}）。`)
      } else if (outcome.status === 'idle') {
        setNotice('当前没有待补解析的组卷网题目。')
      } else {
        setError(outcome.message || `试跑未完成（${outcome.reason || outcome.status || 'unknown'}）。`)
      }
    } catch (cause) {
      setError(`试跑 1 题失败。${toErrorView(cause).message}`)
    } finally {
      setRunningOnce(false)
      inFlight.current = false
    }
  }

  const circuitMeta = status ? CIRCUIT_BADGES[status.circuit_state] : null
  const quotaPct = status && status.daily_limit > 0
    ? Math.min(100, Math.round((status.today_used / status.daily_limit) * 100))
    : 0

  return (
    <section aria-labelledby={headingId} className="space-y-4 rounded-xl border border-slate-200 bg-white p-5">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <div className="flex flex-wrap items-center gap-2">
            <h2 id={headingId} className="text-xl font-semibold text-slate-950">组卷网解析慢速自动补全</h2>
            {status ? (
              <span
                role="status"
                className={`rounded-full px-2.5 py-1 text-xs font-medium ${
                  status.enabled ? 'bg-emerald-50 text-emerald-800' : 'bg-slate-100 text-slate-700'
                }`}
              >
                {status.enabled ? '自动运行中' : '已暂停'}
              </span>
            ) : null}
            {circuitMeta ? (
              <span className={`rounded-full px-2.5 py-1 text-xs font-medium ${circuitMeta.badgeClass}`}>
                {circuitMeta.label}
              </span>
            ) : null}
          </div>
          <p className="mt-1 text-sm text-slate-600">
            先以“学生版无答案”批量导入原题后，后台按单通道、固定间隔与单日上限慢速补拉答案与解析；一旦命中风控或登录失效立即自动熔断，不影响原有题干与配图。
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            disabled={!status || busy}
            onClick={() => void refresh()}
            className="rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm font-medium text-slate-800 hover:bg-slate-50 disabled:opacity-50"
          >
            {refreshing ? '刷新中…' : '刷新状态'}
          </button>
          <button
            type="button"
            disabled={!status || busy}
            onClick={() => void runOnce()}
            className="rounded-lg border border-slate-300 bg-white px-4 py-2 text-sm font-medium text-slate-900 hover:bg-slate-50 disabled:opacity-50"
          >
            {runningOnce ? '试跑中…' : '试跑 1 题'}
          </button>
          <button
            type="button"
            disabled={!status || busy}
            onClick={() => void toggleEnabled()}
            className={`rounded-lg px-4 py-2 text-sm font-medium text-white disabled:opacity-50 ${
              status?.enabled ? 'bg-amber-600 hover:bg-amber-700' : 'bg-slate-950 hover:bg-slate-800'
            }`}
          >
            {toggling
              ? '处理中…'
              : status?.enabled
                ? '暂停自动慢补'
                : '开启自动慢补'}
          </button>
        </div>
      </div>

      {notice ? <p role="status" className="rounded-lg bg-emerald-50 p-3 text-sm text-emerald-800">{notice}</p> : null}
      {error ? <p role="alert" className="rounded-lg bg-red-50 p-3 text-sm text-red-700">{error}</p> : null}

      {status ? (
        <div className="space-y-4">
          {status.circuit_state !== 'closed' && circuitMeta ? (
            <div role="alert" className={`flex flex-wrap items-center justify-between gap-3 rounded-lg border p-3 text-sm ${circuitMeta.boxClass}`}>
              <div className="space-y-0.5">
                <p className="font-medium">
                  {status.circuit_state === 'open_rate_limited' ? '已触发解析风控熔断冷却' : '组卷网登录态失效，慢补已暂停'}
                </p>
                <p className="text-xs opacity-90">
                  {status.circuit_reason || '请等待冷却结束或处理登录态后解除熔断。'}
                  {status.circuit_until
                    ? `（预计恢复时间：${new Date(status.circuit_until).toLocaleString('zh-CN', { hour12: false })}）`
                    : ''}
                </p>
              </div>
              <button
                type="button"
                disabled={busy}
                onClick={() => void resetCircuit()}
                className="rounded-lg border border-current bg-white px-3 py-1.5 text-xs font-medium hover:bg-slate-50 disabled:opacity-50"
              >
                {resettingCircuit ? '解除中…' : '解除熔断'}
              </button>
            </div>
          ) : null}

          <dl className="grid gap-3 rounded-lg bg-slate-50 p-3 text-sm sm:grid-cols-2 lg:grid-cols-4">
            <div>
              <dt className="text-slate-600">总待补解析</dt>
              <dd className="mt-1 font-medium text-slate-950">
                {status.backlog.total_questions} 题 / {status.backlog.total_papers} 份试卷
              </dd>
            </div>
            <div>
              <dt className="text-slate-600">风控受损 / 空解析（优先）</dt>
              <dd className="mt-1 font-medium text-amber-800">{status.backlog.rate_limited_questions} 题</dd>
            </div>
            <div>
              <dt className="text-slate-600">纯原题待补</dt>
              <dd className="mt-1 font-medium text-slate-900">{status.backlog.student_questions} 题</dd>
            </div>
            <div>
              <dt className="text-slate-600">今日配额进度（{status.today_quota_date}）</dt>
              <dd className="mt-1 font-medium text-slate-950">
                {status.today_used} / {status.daily_limit} 题
                <span className="ml-2 text-xs font-normal text-slate-600">
                  （成功 {status.today_succeeded} · 失败/受限 {status.today_failed}）
                </span>
              </dd>
              <div className="mt-1.5 h-1.5 w-full overflow-hidden rounded-full bg-slate-200">
                <div className="h-full bg-slate-900 transition-all" style={{ width: `${quotaPct}%` }} />
              </div>
            </div>
          </dl>

          <form noValidate onSubmit={(e) => void saveParameters(e)} className="grid gap-3 rounded-lg border border-slate-200 p-4 sm:grid-cols-2 lg:grid-cols-5">
            <div>
              <label htmlFor={dailyId} className="block text-xs font-medium text-slate-700">每日补解析上限（1–1000 题）</label>
              <input
                id={dailyId}
                type="number"
                min={1}
                max={1000}
                value={dailyLimitInput}
                onChange={(e) => setDailyLimitInput(e.target.value)}
                disabled={busy}
                className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-1.5 text-sm text-slate-900"
              />
            </div>
            <div>
              <label htmlFor={minIntervalId} className="block text-xs font-medium text-slate-700">最小间隔（秒）</label>
              <input
                id={minIntervalId}
                type="number"
                min={5}
                max={600}
                value={minIntervalInput}
                onChange={(e) => setMinIntervalInput(e.target.value)}
                disabled={busy}
                className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-1.5 text-sm text-slate-900"
              />
            </div>
            <div>
              <label htmlFor={maxIntervalId} className="block text-xs font-medium text-slate-700">最大间隔（秒）</label>
              <input
                id={maxIntervalId}
                type="number"
                min={5}
                max={900}
                value={maxIntervalInput}
                onChange={(e) => setMaxIntervalInput(e.target.value)}
                disabled={busy}
                className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-1.5 text-sm text-slate-900"
              />
            </div>
            <div>
              <label htmlFor={cooldownId} className="block text-xs font-medium text-slate-700">风控冷却（小时）</label>
              <input
                id={cooldownId}
                type="number"
                min={1}
                max={72}
                value={cooldownHoursInput}
                onChange={(e) => setCooldownHoursInput(e.target.value)}
                disabled={busy}
                className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-1.5 text-sm text-slate-900"
              />
            </div>
            <div className="flex items-end">
              <button
                type="submit"
                disabled={busy}
                className="w-full rounded-lg bg-slate-900 px-4 py-2 text-sm font-medium text-white hover:bg-slate-800 disabled:opacity-50"
              >
                {saving ? '保存中…' : '保存设置'}
              </button>
            </div>
          </form>

          {status.recent_runs.length > 0 ? (
            <div className="space-y-2">
              <h3 className="text-sm font-medium text-slate-800">最近补解析记录</h3>
              <div className="overflow-x-auto rounded-lg border border-slate-200">
                <table className="min-w-full divide-y divide-slate-200 text-left text-xs">
                  <thead className="bg-slate-50 text-slate-600">
                    <tr>
                      <th className="px-3 py-2 font-medium">试卷</th>
                      <th className="px-3 py-2 font-medium">题号</th>
                      <th className="px-3 py-2 font-medium">状态</th>
                      <th className="px-3 py-2 font-medium">时间</th>
                      <th className="px-3 py-2 font-medium">说明</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100 bg-white">
                    {status.recent_runs.map((run) => {
                      const runMeta = RUN_STATUS[run.status] ?? { label: run.status, color: 'bg-slate-100 text-slate-700' }
                      const timestamp = run.finished_at || run.started_at
                      return (
                        <tr key={run.id}>
                          <td className="max-w-xs truncate px-3 py-2 text-slate-900" title={run.paper_title}>
                            {run.paper_title}
                          </td>
                          <td className="whitespace-nowrap px-3 py-2 text-slate-700">
                            {run.question_no ? `第 ${run.question_no} 题` : run.question_key}
                          </td>
                          <td className="whitespace-nowrap px-3 py-2">
                            <span className={`rounded-full px-2 py-0.5 font-medium ${runMeta.color}`}>{runMeta.label}</span>
                          </td>
                          <td className="whitespace-nowrap px-3 py-2 text-slate-600">
                            {timestamp ? new Date(timestamp).toLocaleString('zh-CN', { hour12: false }) : '—'}
                          </td>
                          <td className="max-w-sm truncate px-3 py-2 text-slate-600" title={run.error_message || ''}>
                            {run.error_message || '已写入解析并触发核对'}
                          </td>
                        </tr>
                      )
                    })}
                  </tbody>
                </table>
              </div>
            </div>
          ) : (
            <p className="text-xs text-slate-500">暂无补解析执行记录。账号解封后可先点击「试跑 1 题」确认正常，再开启自动慢补。</p>
          )}
        </div>
      ) : !error ? (
        <p role="status" className="text-sm text-slate-600">正在读取慢补解析状态…</p>
      ) : (
        <button
          type="button"
          onClick={() => {
            setError(null)
            setLoadNonce((n) => n + 1)
          }}
          className="rounded-lg border border-slate-300 px-3 py-1.5 text-sm text-slate-700"
        >
          重新读取
        </button>
      )}
    </section>
  )
}
