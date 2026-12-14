'use client'

// 分析仅产生建议；此面板不调用人工决策接口，也不在前端计算总分。
import { useCallback, useEffect, useRef, useState } from 'react'
import type { QuestionDto } from '@/lib/api'
import {
  cancelQuestionMetadataRun, createQuestionMetadataRun, getQuestionMetadata, getQuestionMetadataRun,
  type MetadataAssessmentDto, type MetadataCourseScope, type MetadataRunDto,
  type MetadataRunStatus, type QuestionMetadataDto,
} from '@/lib/api/question-metadata'
import { usePolling } from '@/lib/hooks/usePolling'
import {
  metadataDecisionLabel, metadataErrorMessage, metadataEvidenceLabel, metadataFailureLabel,
  metadataEvidenceSteps,
  metadataRoleLabel, metadataRunActive, metadataScopeLabels, metadataSourceLabel, metadataStatusLabel,
} from '@/lib/view-models/question-metadata'
import { AnalysisPanel } from './AnalysisPanel'
import { MetadataReviewForm, reviewDimensions } from './MetadataReviewForm'

interface Props { question: QuestionDto; onQuestionChanged: () => Promise<void> }
const buttonClass = 'rounded-lg border border-slate-300 px-3 py-2 text-sm font-medium disabled:cursor-not-allowed disabled:opacity-50'

/** 即使调用方忘记 key，切题或内容版本改变也会终止旧请求并重新读取适用性。 */
export function QuestionMetadataPanel(props: Props) {
  return <MetadataSession key={`${props.question.id}:${props.question.version}`} {...props} />
}

function MetadataSession({ question, onQuestionChanged }: Props) {
  const [view, setView] = useState<QuestionMetadataDto | null>(null)
  const [run, setRun] = useState<MetadataRunDto | null>(null)
  const [target, setTarget] = useState<{ id: string; status: MetadataRunStatus } | null>(null)
  const [scope, setScope] = useState<MetadataCourseScope | ''>('')
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const controller = useRef<AbortController | null>(null)
  const sequence = useRef(0)
  const requestKey = useRef<string | null>(null)
  const active = metadataRunActive(target?.status)

  useEffect(() => {
    const abort = new AbortController()
    controller.current = abort
    void getQuestionMetadata(question.id, abort.signal).then((data) => {
      if (abort.signal.aborted) return
      setView(data)
      if (data.latest_run) setTarget({ id: data.latest_run.id, status: data.latest_run.status })
    }).catch((cause) => {
      if (!abort.signal.aborted) setError(metadataErrorMessage(cause))
    }).finally(() => {
      if (!abort.signal.aborted) setLoading(false)
    })
    return () => { abort.abort(); sequence.current += 1 }
  }, [question.id])

  const refreshRun = useCallback(async (id: string) => {
    const signal = controller.current?.signal
    const serial = ++sequence.current
    const current = () => !signal?.aborted && sequence.current === serial
    try {
      const data = await getQuestionMetadataRun(question.id, id, signal)
      if (!current()) return false
      setRun(data)
      setTarget({ id: data.run_id, status: data.status })
      setError(null)
      if (!metadataRunActive(data.status)) {
        const metadata = await getQuestionMetadata(question.id, signal)
        if (current()) setView(metadata)
      }
      return true
    } catch (cause) {
      if (current()) setError(metadataErrorMessage(cause))
      return false
    }
  }, [question.id])

  const targetId = target?.id
  useEffect(() => {
    if (targetId) void refreshRun(targetId)
  }, [targetId, refreshRun])
  usePolling(active && !busy, () => targetId ? refreshRun(targetId) : false)

  const start = async () => {
    if (!scope || busy || active) return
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
      // 复用同一 ID 时 effect 不会重跑，仍需主动刷新。
      if (data.run_id === targetId) await refreshRun(data.run_id)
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
    const signal = controller.current?.signal
    try {
      const data = await getQuestionMetadata(question.id, signal)
      if (signal?.aborted) return
      setView(data)
      setError(null)
      if (data.latest_run) {
        setTarget({ id: data.latest_run.id, status: data.latest_run.status })
        await refreshRun(data.latest_run.id)
      }
      await onQuestionChanged()
    } catch (cause) {
      if (!signal?.aborted) setError(metadataErrorMessage(cause))
    } finally {
      if (!signal?.aborted) setBusy(false)
    }
  }

  const states = view && Object.values(view.dimensions)
  const expired = states?.some((state) => state.stale || state.applicability === 'stale')
  const pending = view && reviewDimensions(view).length > 0
  const failed = target?.status === 'failed' || target?.status === 'cancelled'
  function status() {
    if (error) return '读取或操作失败'
    if (loading) return '正在读取'
    if (target && (active || failed)) return metadataStatusLabel(target.status)
    if (expired) return '结果已过期'
    if (pending) return '待复核'
    if (states?.every((state) => state.review_status === 'confirmed')) return '已人工确认'
    if (view?.legacy) return '历史数据'
    return target || view?.has_metadata ? '已有记录' : '未分析'
  }
  return (
    <AnalysisPanel label="题目元数据分析" title="知识点与难度" description="选择课程范围，生成待复核的建议"
      status={status()} attention={Boolean(error || expired || pending || failed)}>
      <p className="text-sm text-slate-600">仅支持高中数学。请明确确认课程范围，不根据题目年级自动推断。分析仅生成建议，不会自动应用知识点或难度。</p>
      <div className="flex flex-wrap items-end gap-3">
        <label className="grid gap-1 text-sm">课程范围
          <select className={buttonClass} value={scope} disabled={busy || active} onChange={(event) => {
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
        <button type="button" className={buttonClass} disabled={!scope || busy || loading || active || !view} onClick={() => void start()}>{target?.status === 'failed' || target?.status === 'cancelled' ? '重新分析' : '发起分析'}</button>
        {active ? <button type="button" className={buttonClass} disabled={busy} onClick={() => void cancel()}>取消分析</button> : null}
        <button type="button" className={buttonClass} disabled={busy || loading} onClick={() => void reload()}>刷新分析状态</button>
      </div>
      {loading ? <p role="status">正在读取元数据…</p> : null}
      {error ? <p role="alert" className="rounded-lg bg-red-50 p-3 text-sm text-red-700">{error}</p> : null}
      {notice ? <p role="status" className="text-sm text-slate-600">{notice}</p> : null}
      {view?.legacy ? <p className="rounded-lg bg-amber-50 p-3 text-sm text-amber-800">历史元数据，未按新规则验证；不能视为本次分析确认结果。</p> : null}
      {view && (view.has_metadata || pending || expired) ? <div className="grid gap-2 sm:grid-cols-2">{(['knowledge', 'difficulty'] as const).map((dimension) => {
        const state = view.dimensions[dimension]
        return <div key={dimension} className="rounded-lg bg-slate-50 p-3 text-sm">
          {dimension === 'knowledge' ? '知识点' : '难度'}：{metadataStatusLabel(state.review_status ?? 'none')}
          {state.stale || state.applicability === 'stale' ? <p className="text-amber-800">结果已过期，不再适用于当前题目，请重新分析。</p> : null}
          {state.legacy && !view.legacy ? <p>历史元数据，未按新规则验证。</p> : null}
          {dimension === 'difficulty' && state.current_assessment && state.calibration_status !== 'calibrated' ? <p className="text-amber-800">当前难度仍为未校准估计分，人工确认不代表规则已校准。</p> : null}
        </div>
      })}</div> : null}
      {target ? <div className="space-y-2 rounded-lg border border-slate-200 p-3 text-sm">
        <p role="status">任务状态：{metadataStatusLabel(target.status)}</p>
          {run && (run.error_code || run.error_message || run.stop_reason) ? <p className="text-amber-800">停止原因：{metadataFailureLabel(run.error_code) ?? run.error_message ?? run.stop_reason ?? run.error_code}</p> : null}
          <details className="space-y-2 text-slate-600">
            <summary className="w-fit cursor-pointer font-medium">运行详情</summary>
            <p className="break-all">分析运行 ID：{target.id}</p>
            {run ? <>
              <p>本次范围：{metadataScopeLabels[run.course_scope]} · 输入题目版本：{run.question_version}</p>
              <p>调用预算：已用 {run.budget.used_calls} / {run.budget.max_calls} 次，剩余 {run.budget.remaining_calls} 次</p>
            </> : null}
          </details>
      </div> : !loading && view ? <p className="text-sm text-slate-500">尚未发起分析。</p> : null}
      {run?.assessment ? <AssessmentResult assessment={run.assessment} /> : null}
      {view && pending ? <MetadataReviewForm
        key={`${question.id}:${run?.run_id ?? view.latest_run?.id ?? 'none'}:${view.dimensions.knowledge.latest_suggestion?.id ?? ''}:${view.dimensions.difficulty.latest_suggestion?.id ?? ''}`}
        questionId={question.id}
        view={view}
        assessment={run?.assessment ?? null}
        runStatus={target?.status ?? view.latest_run?.status ?? null}
        onApplied={reload}
      /> : null}
      {view && (Boolean(view.assessment_history?.length) || Boolean(view.decision_history?.length)) ? <section aria-label="元数据历史" className="space-y-2 border-t border-slate-200 pt-4">
        <h3 className="font-medium">历史记录摘要</h3>
        {view.assessment_history?.length ? <ul className="space-y-2 text-sm">{view.assessment_history.map((item) => <li key={item.id} className="break-all">
          {metadataSourceLabel(item.source)} · 题目版本 {item.question_version} · {new Date(item.created_at).toLocaleString('zh-CN')} · 评估 {item.id}
          <span> · {item.calibration_status === 'calibrated' ? '难度分' : '未校准估计分'}：{item.difficulty_final_score ?? '未知'}</span>
          {item.legacy ? <span> · 未按新规则验证</span> : null}
        </li>)}</ul> : null}
        {view.decision_history?.length ? <ul className="space-y-2 text-sm">{view.decision_history.map((item) => <li key={item.id}>
          {item.dimension === 'knowledge' ? '知识点' : '难度'}{metadataDecisionLabel(item.action)} · {new Date(item.created_at).toLocaleString('zh-CN')} · {item.reason || '未填写理由'}
        </li>)}</ul> : null}
      </section> : null}
    </AnalysisPanel>
  )
}

function AssessmentResult({ assessment }: { assessment: MetadataAssessmentDto }) {
  return <section aria-label="分析建议" className="space-y-3">
    <h3 className="font-medium">分析建议（尚不代表人工确认）</h3>
    <ul className="space-y-2 text-sm">{metadataEvidenceSteps(assessment.evidence).map((step) => <li key={step.id} className="rounded-lg bg-slate-50 p-3">
      {step.id} · {metadataEvidenceLabel(step.type)}：{step.action}
    </li>)}</ul>
    <p className="text-sm text-amber-800">{assessment.calibration_status === 'calibrated' ? '已校准难度分' : '未校准估计分'}：{assessment.difficulty_final_score ?? '未知（存在不确定维度）'}；原始总分：{assessment.difficulty_total_score ?? '未知'}</p>
    {assessment.calibration_status === 'calibrated' && assessment.difficulty_label ? <p>难度标签：{assessment.difficulty_label}</p> : null}
    <ul className="space-y-2 text-sm">{assessment.knowledge_entries?.map((entry) => <li key={`${entry.stable_id}:${entry.role}:${entry.sub_question ?? ''}`} className="rounded-lg bg-slate-50 p-3">
      <p>{entry.stable_id} · {metadataRoleLabel(entry.role)}{entry.sub_question ? ` · 小问 ${entry.sub_question}` : ''}</p>
      {entry.evidence?.length ? entry.evidence.map((evidence, index) => <p key={`${evidence.ref}:${index}`}>{metadataEvidenceLabel(evidence.type)}：{evidence.ref}</p>) : <p>未提供证据引用</p>}
    </li>)}</ul>
    <div className="overflow-x-auto"><table className="w-full text-left text-sm">
      <caption className="pb-2 text-left font-medium">八维难度明细（分数由后端规则计算）</caption>
      <thead><tr><th scope="col">维度</th><th scope="col">等级</th><th scope="col">分数</th><th scope="col">依据</th></tr></thead>
      <tbody>{assessment.difficulty_dimensions?.map((dimension) => <tr key={dimension.key} className="border-t border-slate-100">
        <td className="py-2">{dimension.name}</td><td>{dimension.uncertain ? '不确定' : dimension.level ?? '未知'}</td><td>{dimension.score ?? '未知'} / {dimension.max_score}</td>
        <td>{metadataEvidenceLabel(dimension.evidence_type)}：{dimension.evidence_ref || '未提供引用'}{dimension.note ? `；${dimension.note}` : ''}</td>
      </tr>)}</tbody>
    </table></div>
    {assessment.issues?.length ? <ul className="space-y-1 text-sm text-amber-800">{assessment.issues.map((issue, index) => <li key={`${issue.type}:${index}`}>{issue.reason}；建议：{issue.action}</li>)}</ul> : null}
  </section>
}
