// 模块职责：前端业务功能模块（frontend/src/features/imports/SplitStrategySelector.tsx）。
/**
 * 模块职责：切题策略选择（规则切题 / 大模型切题）及大模型切题的费用确认。
 */

'use client'

import { useCallback, useEffect, useId, useRef, useState } from 'react'
import { getSplitOptions, type SplitOptionsDto, type SplitSelectionRequest } from '@/lib/api'

/** 管理切题策略状态：拉取切题配置、判断大模型切题可用性并生成提交参数。 */
export function useSplitSelection(admin: boolean) {
  const [strategy, setStrategy] = useState<'rule' | 'llm'>('rule')
  const [acknowledged, setAcknowledged] = useState(false)
  const [options, setOptions] = useState<SplitOptionsDto | null>(null)
  const [loading, setLoading] = useState(admin)
  const [error, setError] = useState<string | null>(null)
  const request = useRef(0)

  const refresh = useCallback(async () => {
    if (!admin) return
    // 用自增序号丢弃过期响应，避免刷新或卸载后旧结果覆盖新状态。
    const current = ++request.current
    setAcknowledged(false)
    setLoading(true)
    setError(null)
    try {
      const result = await getSplitOptions()
      if (current === request.current) setOptions(result)
    } catch {
      if (current === request.current) {
        setOptions(null)
        setError('切题配置暂时不可用，可刷新配置；规则切题仍可使用。')
      }
    } finally {
      if (current === request.current) setLoading(false)
    }
  }, [admin])

  useEffect(() => {
    const timer = window.setTimeout(() => void refresh(), 0)
    return () => { window.clearTimeout(timer); request.current += 1 }
  }, [refresh])

  const available = Boolean(admin && options?.analyzer && options?.limits &&
    options.strategies.some((item) => item.value === 'llm' && item.available))
  // 大模型切题必须显式确认费用与原文传输后，才算「就绪」可提交。
  const ready = strategy === 'rule' || (available && acknowledged && !loading)
  const payload: SplitSelectionRequest = strategy === 'llm'
    ? { split_strategy: 'llm', llm_cost_acknowledged: acknowledged,
      expected_analyzer_generation: options?.analyzer?.generation }
    : { split_strategy: 'rule' }

  return { admin, strategy, acknowledged, options, loading, error, available, ready, payload, refresh,
    choose: (value: 'rule' | 'llm') => { setStrategy(value); setAcknowledged(false) }, setAcknowledged }
}

/** 渲染切题策略单选与费用确认区；配置不可用时给出说明与刷新入口。 */
export function SplitStrategySelector({ selection, disabled = false }: {
  selection: ReturnType<typeof useSplitSelection>; disabled?: boolean
}) {
  const group = useId()
  const { strategy, options, available, loading } = selection
  return <fieldset disabled={disabled} className="mt-5 space-y-3 rounded-xl border border-slate-200 p-4">
    <legend className="px-1 text-sm font-semibold">切题策略</legend>
    <label className="flex items-center gap-2 text-sm"><input type="radio" name={group} checked={strategy === 'rule'} onChange={() => selection.choose('rule')} />规则切题</label>
    {selection.admin ? <label className="flex items-center gap-2 text-sm"><input type="radio" name={group} checked={strategy === 'llm'} disabled={!available || loading || disabled} onChange={() => selection.choose('llm')} />大模型切题</label> : null}
    <p className="text-xs text-slate-600">每次新建默认规则切题；失败不会自动切换策略。重试保留原模型与累计预算。</p>
    {selection.admin && loading ? <p className="text-xs text-slate-500">正在读取切题配置…</p> : null}
    {selection.admin && !loading && !available && !selection.error ? <p className="text-xs text-amber-800">大模型切题尚未开放，或缺少已测试的启用模型。</p> : null}
    {selection.error ? <p className="text-xs text-amber-800">{selection.error} <button type="button" onClick={() => void selection.refresh()} className="underline">刷新配置</button></p> : null}
    {strategy === 'llm' ? <div className="space-y-2 text-sm">
      {options?.analyzer ? <p>将使用 {options.analyzer.provider_name} · {options.analyzer.model_name} · v{options.analyzer.config_version}</p> : null}
      <p className="text-xs text-amber-900">原文将发送至上述服务商{options?.analyzer?.fallback_provider_name ? `，并已授权备用服务商 ${options.analyzer.fallback_provider_name} · ${options.analyzer.fallback_model_name}` : '，未配置备用服务商'}。结果必须人工确认。</p>
      {options?.limits ? <p className="text-xs text-slate-600">计量上限：每任务 {options.limits.job_units.toLocaleString('en-US')}、每批次 {options.limits.batch_units.toLocaleString('en-US')} Token 单位；最多 {options.limits.max_windows} 个窗口。</p> : null}
      <label className="flex items-start gap-2 text-sm font-medium"><input type="checkbox" checked={selection.acknowledged} disabled={disabled || !available || loading} onChange={(event) => selection.setAcknowledged(event.target.checked)} />确认费用及原文传输授权</label>
    </div> : null}
  </fieldset>
}
