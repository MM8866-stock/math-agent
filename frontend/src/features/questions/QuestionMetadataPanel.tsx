'use client'

// 分析仅产生建议；此面板不调用人工决策接口，也不在前端计算总分或难度档位。
import { useCallback, useEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { GenerationElapsed } from './GenerationElapsed'
import type { QuestionDto } from '@/lib/api'
import {
  cancelQuestionMetadataRun, createQuestionMetadataRun, getQuestionMetadata, getQuestionMetadataRun,
  type MetadataCourseScope, type MetadataRunDto,
  type MetadataRunStatus, type QuestionMetadataDto,
} from '@/lib/api/question-metadata'
import { usePolling } from '@/lib/hooks/usePolling'
import {
  isMatrixV2Scheme, metadataDecisionLabel, metadataDifficultySummary, metadataErrorMessage, metadataFailureLabel,
  metadataRunActive, metadataScopeLabels, metadataSourceLabel, metadataStatusLabel,
} from '@/lib/view-models/question-metadata'
import { MetadataSummary, metadataDescription } from './MetadataSummary'
import { AnalysisPanel } from './AnalysisPanel'
import { MetadataReviewForm, reviewDimensions } from './MetadataReviewForm'

interface Props {
  initialScope?: MetadataCourseScope
  question: QuestionDto; onQuestionChanged: () => Promise<void>
  actions?: HTMLDivElement | null; processingActive?: boolean; onActiveChange?: (active: boolean) => void
}
const buttonClass = 'rounded-lg border border-slate-300 px-3 py-2 text-sm font-medium disabled:cursor-not-allowed disabled:opacity-50'

/** 即使调用方忘记 key，切题或内容版本改变也会终止旧请求并重新读取适用性。 */
export function QuestionMetadataPanel(props: Props) {
  const [openId, setOpenId] = useState<string | null>(null)
  return <MetadataSession key={`${props.question.id}:${props.question.version}`} {...props}
    open={openId === props.question.id} setOpen={(open) => setOpenId(open ? props.question.id : null)} />
}

function MetadataSession({ initialScope, question, onQuestionChanged, actions, processingActive, onActiveChange, open, setOpen }: Props & {
  open: boolean; setOpen: (open: boolean) => void
}) {
  const scopeSelect = useRef<HTMLSelectElement>(null)
  const [view, setView] = useState<QuestionMetadataDto | null>(null)
  const [run, setRun] = useState<MetadataRunDto | null>(null)
  const [target, setTarget] = useState<{ id: string; status: MetadataRunStatus } | null>(null)
  const [chosenScope, setScope] = useState<MetadataCourseScope | ''>()
  const pilotScope = question.pilot_solution?.version === question.version ? question.pilot_solution.assessment_scope : undefined
  const generatedScope = view && 'generated_course_scope' in view
    ? view.generated_course_scope : initialScope ?? pilotScope
  const scope = chosenScope ?? generatedScope ?? ''
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const controller = useRef<AbortController | null>(null)
  const sequence = useRef(0)
  const requestKey = useRef<string | null>(null)
  const active = metadataRunActive(target?.status)
  const disabled = view?.analysis_enabled === false
  const syncing = !!view && view.version > question.version
  const occupied = active || busy || syncing
  const blocked = occupied || loading || !view || disabled || processingActive
  // 建议或人工复核可能推进题目版本。每个新版本只通知一次，失败后由手动刷新重试。
  const syncedVersion = useRef(question.version)
  useEffect(() => {
    if (!view || view.version <= syncedVersion.current) return
    syncedVersion.current = view.version
    const signal = controller.current?.signal
    void onQuestionChanged().catch((cause) => {
      if (!signal?.aborted) setError(metadataErrorMessage(cause))
    })
  }, [view, onQuestionChanged])
  useEffect(() => {
    onActiveChange?.(occupied)
    return () => onActiveChange?.(false)
  }, [occupied, onActiveChange])

  const refreshRun = useCallback(async (id: string, knownStatus?: MetadataRunStatus) => {
    const signal = controller.current?.signal
    const serial = ++sequence.current
    const current = () => !signal?.aborted && sequence.current === serial
    try {
      const data = await getQuestionMetadataRun(question.id, id, signal)
      if (!current()) return false
      if (!metadataRunActive(data.status) && knownStatus !== data.status) {
        const metadata = await getQuestionMetadata(question.id, signal)
        if (!current()) return false
        setView(metadata)
        if (data.status === 'succeeded' && metadata.latest_run?.id === id && 'generated_course_scope' in metadata) {
          setScope(undefined)
        }
      }
      setRun(data)
      setTarget({ id: data.run_id, status: data.status })
      setError(null)
      return true
    } catch (cause) {
      if (current()) setError(metadataErrorMessage(cause))
      return false
    }
  }, [question.id])

  useEffect(() => {
    const abort = new AbortController()
    controller.current = abort
    void getQuestionMetadata(question.id, abort.signal).then((data) => {
      if (abort.signal.aborted) return
      setView(data)
      if (data.latest_run && data.version <= question.version) {
        setTarget({ id: data.latest_run.id, status: data.latest_run.status })
        void refreshRun(data.latest_run.id, data.latest_run.status)
      }
    }).catch((cause) => {
      if (!abort.signal.aborted) setError(metadataErrorMessage(cause))
    }).finally(() => {
      if (!abort.signal.aborted) setLoading(false)
    })
    return () => { abort.abort(); sequence.current += 1 }
  }, [question, refreshRun])

  const targetId = target?.id
  usePolling(active && !busy, () => targetId ? refreshRun(targetId) : false)

  const start = async () => {
    if (!scope || blocked) return
    sequence.current += 1
    const signal = controller.current?.signal
    setBusy(true)
    setError(null)
    requestKey.current ??= crypto.randomUUID()
    try {
      const data = await createQuestionMetadataRun(question.id, {
        question_version: question.version, course_scope: scope, idempotency_key: requestKey.current,
      }, signal)
      if (signal?.aborted) return
      requestKey.current = null
      setNotice(data.reused ? '已复用相同输入的分析任务。' : data.dispatched ? '分析任务已提交。' : '任务已保存，等待后台补派。')
      setRun(null)
      setTarget({ id: data.run_id, status: data.status })
      await refreshRun(data.run_id)
    } catch (cause) {
      if (!signal?.aborted) setError(metadataErrorMessage(cause))
    } finally {
      if (!signal?.aborted) setBusy(false)
    }
  }
  const cancel = async () => {
    if (!targetId || busy) return
    const signal = controller.current?.signal
    setBusy(true)
    sequence.current += 1 // 作废取消之前在途的轮询，不能让迟到的 running 覆盖取消结果。
    try {
      const data = await cancelQuestionMetadataRun(question.id, targetId, signal)
      if (signal?.aborted) return
      setTarget({ id: data.run_id, status: data.status })
      setNotice('取消请求已完成；已发生的模型调用仍计入用量。')
      await refreshRun(targetId)
    } catch (cause) {
      if (!signal?.aborted) setError(metadataErrorMessage(cause))
    } finally {
      if (!signal?.aborted) setBusy(false)
    }
  }
  const reload = async () => {
    setBusy(true)
    sequence.current += 1
    const signal = controller.current?.signal
    try {
      const data = await getQuestionMetadata(question.id, signal)
      if (signal?.aborted) return
      syncedVersion.current = question.version
      setView(data)
      setError(null)
      if (data.latest_run) {
        setTarget({ id: data.latest_run.id, status: data.latest_run.status })
        if (data.version <= question.version) await refreshRun(data.latest_run.id, data.latest_run.status)
      }
    } catch (cause) {
      if (!signal?.aborted) setError(metadataErrorMessage(cause))
    } finally {
      if (!signal?.aborted) setBusy(false)
    }
  }

  const assessment = run?.status === 'succeeded' && run.run_id === targetId ? run.assessment : null
  const pendingDimensions = view ? reviewDimensions(view, assessment) : []
  const difficulty = view?.dimensions.difficulty
  const showDifficulty = pendingDimensions.includes('difficulty') || isMatrixV2Scheme(
    difficulty?.difficulty?.scheme ?? difficulty?.current_assessment?.difficulty_scheme, difficulty?.difficulty?.dimensions,
  )
  const states = view && (showDifficulty ? Object.values(view.dimensions) : [view.dimensions.knowledge])
  const decisions = view?.decision_history?.filter(item => item.dimension === 'knowledge' || view.assessment_history?.some(
    row => row.id === item.assessment_id && isMatrixV2Scheme(row.difficulty_scheme),
  ))
  const expired = states?.some((state) => state.stale || state.applicability === 'stale')
  const pending = pendingDimensions.length > 0
  const failed = target?.status === 'failed' || target?.status === 'cancelled'
  function status() {
    if (error) return '读取或操作失败'
    if (loading) return '正在读取'
    if (target && (active || failed)) return metadataStatusLabel(target.status)
    if (expired && !states?.some((state) => state.fresh_suggestion)) return '结果已过期'
    if (pending) return '待复核'
    if (states?.every((state) => state.review_status === 'confirmed')) return '已人工确认'
    if (view?.legacy) return '历史数据'
    return target || view?.has_metadata ? '已有记录' : '未分析'
  }
  return (
    <>
    {actions && createPortal(<>
      <button type="button" disabled={blocked} aria-expanded={open} onClick={() => {
        setOpen(true)
        requestAnimationFrame(() => scopeSelect.current?.focus())
      }} className="w-full rounded-lg border border-indigo-600 bg-indigo-50 px-3 py-2 font-medium text-indigo-800 hover:bg-indigo-100 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-indigo-700 enabled:active:bg-indigo-200 disabled:cursor-not-allowed disabled:opacity-50">生成难度与知识点</button>
      {disabled && <p className="text-amber-800">独立评分尚未开启，请启用 METADATA_ANALYSIS_ENABLED。</p>}
      {active && target ? <p role="status" className="text-indigo-700">{metadataStatusLabel(target.status)}<GenerationElapsed key={target.id} created={run?.created_at ?? (target.id === view?.latest_run?.id ? view.latest_run.created_at : undefined)} active /></p>
        : processingActive ? <p>答案与解析生成中，请等待任务结束后再分析。</p>
        : !disabled && <p>{loading ? '正在读取分析状态…' : failed && target ? metadataStatusLabel(target.status) : 'AI 将同时分析知识点、解题方法和三维难度。'}</p>}
      {error && !open && <p role="alert" className="text-rose-700">{error} 请展开知识点与难度面板刷新。</p>
      }
    </>, actions)}
    <AnalysisPanel expanded={open} onExpandedChange={setOpen} label="题目元数据分析" title="知识点与难度" description={metadataDescription(view)}
      status={status()} attention={Boolean(error || expired || pending || failed)}>
      {view && <MetadataSummary view={view} assessment={assessment} />}
      <p className="text-sm text-slate-600">请核对课程范围。AI 将同时分析知识点、解题方法和三维难度，可能产生费用。新建议保留供复核，已有人工确认结果不变。</p>
      {disabled && !actions && <p className="text-amber-800">独立评分尚未开启，请启用 METADATA_ANALYSIS_ENABLED。</p>}
      {processingActive && <p className="text-amber-800">请等待答案与解析生成结束后再分析。</p>}
      <div className="flex flex-wrap items-end gap-3">
        <label className="grid min-w-0 max-w-full gap-1 text-sm">课程范围
          <select ref={scopeSelect} className={`${buttonClass} min-w-0 max-w-full scroll-mt-24`} value={scope} disabled={blocked} onChange={(event) => {
            const value = event.target.value
            if (value === '' || value === 'hs_required' || value === 'hs_required_plus_selective') {
              setScope(value); requestKey.current = null
            }
          }}>
            <option value="">请选择并确认高中数学范围</option>
            <option value="hs_required">高中数学必修</option>
            <option value="hs_required_plus_selective">高中数学必修与选择性必修</option>
          </select>
        </label>
        <button type="button" className={buttonClass} disabled={!scope || blocked} onClick={() => void start()}>{target?.status === 'failed' || target?.status === 'cancelled' ? '重新分析' : '发起分析'}</button>
        {active ? <button type="button" className={buttonClass} disabled={busy} onClick={() => void cancel()}>取消分析</button> : null}
        <button type="button" className={buttonClass} disabled={busy || loading} onClick={() => void reload()}>刷新分析状态</button>
      </div>
      {loading ? <p role="status">正在读取元数据…</p> : null}
      {error ? <p role="alert" className="rounded-lg bg-red-50 p-3 text-sm text-red-700">{error}</p> : null}
      {notice ? <p role="status" className="text-sm text-slate-600">{notice}</p> : null}
      {target ? <div className="space-y-2 rounded-lg border border-slate-200 p-3 text-sm">
        <p role="status">任务状态：{view?.generated_with_solution && target.status === 'succeeded' ? '已随解答生成' : metadataStatusLabel(target.status)}{run?.run_id === target.id && <GenerationElapsed key={target.id} created={run.created_at} finished={run.finished_at} active={active} />}</p>
          {run && (run.error_code || run.error_message || run.stop_reason) ? <p className="text-amber-800">停止原因：{metadataFailureLabel(run.error_code) ?? run.error_message ?? run.stop_reason ?? run.error_code}</p> : null}
          <details className="space-y-2 text-slate-600">
            <summary className="w-fit cursor-pointer font-medium">运行详情</summary>
            <p className="break-all">分析运行 ID：{target.id}</p>
            {run ? <>
              <p>本次范围：{metadataScopeLabels[run.course_scope]} · 输入题目版本：{run.question_version}</p>
              {!view?.generated_with_solution && <p>调用预算：已用 {run.budget.used_calls} / {run.budget.max_calls} 次，剩余 {run.budget.remaining_calls} 次</p>}
            </> : null}
          </details>
      </div> : !loading && view ? <p className="text-sm text-slate-500">尚未发起分析。</p> : null}
      {view && pending ? <MetadataReviewForm
        key={`${question.id}:${run?.assessment?.assessment_id ?? 'none'}:${view.dimensions.knowledge.latest_suggestion?.id ?? ''}:${view.dimensions.difficulty.latest_suggestion?.id ?? ''}`}
        questionId={question.id}
        view={view}
        assessment={assessment}
        runStatus={target?.status ?? view.latest_run?.status ?? null}
        onApplied={reload}
      /> : null}
      {view && (Boolean(view.assessment_history?.length) || Boolean(decisions?.length)) ? <section aria-label="元数据历史" className="space-y-2 border-t border-slate-200 pt-4">
        <h3 className="font-medium">历史记录摘要</h3>
        {view.assessment_history?.length ? <ul className="space-y-2 text-sm">{view.assessment_history.map((item) => <li key={item.id} className="break-all">
          {metadataSourceLabel(item.source)} · 题目版本 {item.question_version} · {new Date(item.created_at).toLocaleString('zh-CN')} · 评估 {item.id}
          {isMatrixV2Scheme(item.difficulty_scheme) && <span> · {metadataDifficultySummary(item)}</span>}
          {item.legacy ? <span> · 未按新规则验证</span> : null}
        </li>)}</ul> : null}
        {decisions?.length ? <ul className="space-y-2 text-sm">{decisions.map((item) => <li key={item.id}>
          {item.dimension === 'knowledge' ? '知识点' : '难度'}{metadataDecisionLabel(item.action)} · {new Date(item.created_at).toLocaleString('zh-CN')} · {item.reason || '未填写理由'}
        </li>)}</ul> : null}
      </section> : null}
    </AnalysisPanel>
    </>
  )
}
