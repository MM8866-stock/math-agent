// 重新处理：流程选择与参数来源独立；预览未加载/失效时禁止提交。
// 已退役父流程须显式选择来源对应的新流程；打开时不提交、不静默升级。
'use client'

import { useEffect, useId, useRef, useState } from 'react'
import { isAxiosError } from 'axios'
import { getRecognitionOptions, getReprocessConfig, reprocessImport, type ImportJobDto, type RecognitionOptionsDto, type ReprocessConfigDto } from '@/lib/api'
import { toErrorView } from '@/lib/view-models/errors'
import { ExecutionConfigComparison } from './ExecutionConfig'
import { AI_RECOGNITION_STRATEGY, RULE_ASSEMBLY_STRATEGY, AI_REVIEW_POLICY } from '@/lib/view-models/imports'
import { MINERU_REGION_SELECTION, ZJW_QUESTION_SELECTION, MineruRegionChoice, layoutPipelineRetired, mineruRegionAvailable, zjwQuestionAvailable } from './MineruRegionChoice'

type PreviewState = { key: string; data: ReprocessConfigDto | null; error: string | null }

export function ReprocessDialog({ jobId, mode, parentPipeline, parentSource, onClose, onSubmitted }: {
  jobId: string; mode: 'reparse' | 'resplit' | 'relocate'; parentPipeline?: string; parentSource?: string; onClose: () => void
  onSubmitted: (job: ImportJobDto) => void | Promise<void>
}) {
  const titleId = useId()
  const configurationGroup = useId()
  const [options, setOptions] = useState<RecognitionOptionsDto | null>(null)
  const [optionsError, setOptionsError] = useState<string | null>(null)
  const [useNewFlow, setUseNewFlow] = useState(false)
  const [configurationMode, setConfigurationMode] = useState<'inherit' | 'current'>('inherit')
  const [previewState, setPreviewState] = useState<PreviewState | null>(null)
  const [reload, setReload] = useState(0)
  const [busy, setBusy] = useState(false)
  const busyRef = useRef(false)
  const [submitted, setSubmitted] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const label = mode === 'resplit' ? '重新切题' : mode === 'relocate' ? '重新定位' : '重新解析'
  const parentRetired = layoutPipelineRetired(parentPipeline)
  const unsupported = (mode === 'resplit' && (parentPipeline === 'mineru-region-v1' || parentPipeline === 'zjw-question-llm-v1' || parentRetired))
    || (mode === 'relocate' && parentPipeline !== 'mineru-region-v1')
  const newSelection = parentSource === 'zjw' ? ZJW_QUESTION_SELECTION
    : parentSource === 'local_upload' ? MINERU_REGION_SELECTION : null
  // 已退役父流程不能沿用：用户显式选择当前流程前不读取父流程预览，也不能提交。
  const awaitingFlow = mode === 'reparse' && parentRetired && !useNewFlow
  const pipelineVersion = useNewFlow ? newSelection?.pipeline_version : undefined
  const requestKey = `${jobId}:${mode}:${pipelineVersion || 'parent'}:${reload}`
  // 同步拒绝旧目标预览，即使新 effect 尚未启动也不能提交。
  const activePreview = previewState?.key === requestKey ? previewState : null
  const preview = activePreview?.data
  const originalValue = (key: string) => preview?.original.values.find((item) => item.key === key)?.value
  const currentValue = (key: string) => preview?.current?.values.find((item) => item.key === key)?.value
  const currentStrategy = currentValue('recognition_strategy')
  const currentUsesAiReview = (currentStrategy === AI_RECOGNITION_STRATEGY || currentStrategy === RULE_ASSEMBLY_STRATEGY)
    && currentValue('review_policy') === AI_REVIEW_POLICY
  // 即便 pipeline 名称相同，旧策略切到新策略也必须显式选新流程，不能声称仍沿用父流程。
  const currentChangesStrategy = !useNewFlow && configurationMode === 'current' && currentUsesAiReview
    && (originalValue('recognition_strategy') !== currentStrategy || originalValue('review_policy') !== currentValue('review_policy'))
  const canInherit = preview?.can_inherit === true && !useNewFlow
  const selectedAvailable = configurationMode === 'inherit' ? canInherit : Boolean(preview?.current)
  const newFlowAvailable = parentSource === 'zjw' ? zjwQuestionAvailable(options?.zjw_question)
    : parentSource === 'local_upload' && mineruRegionAvailable(options?.mineru_region)
  const ready = !unsupported && !submitted && !awaitingFlow && !currentChangesStrategy && selectedAvailable && Boolean(preview)
    && (mode !== 'reparse' || (Boolean(options) && !optionsError))
    && (!useNewFlow || (newSelection !== null && newFlowAvailable && configurationMode === 'current'))

  useEffect(() => {
    if (mode !== 'reparse') return
    let cancelled = false
    getRecognitionOptions().then((next) => {
      if (!cancelled) { setOptions(next); setOptionsError(null) }
    }).catch(() => {
      if (!cancelled) setOptionsError('读取导入流程配置失败，请重新读取后再提交。')
    })
    return () => { cancelled = true }
  }, [mode, reload])

  useEffect(() => {
    if (awaitingFlow) return
    let cancelled = false
    getReprocessConfig(jobId, { mode, pipeline_version: pipelineVersion }).then((data) => {
      if (!cancelled) setPreviewState({ key: requestKey, data, error: null })
    }).catch((cause) => {
      if (!cancelled) setPreviewState({ key: requestKey, data: null, error: `读取重处理配置预览失败：${toErrorView(cause).message} 请重新读取，不能使用旧预览提交。` })
    })
    return () => { cancelled = true }
  }, [awaitingFlow, jobId, mode, pipelineVersion, requestKey])

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape' && !busy) onClose()
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [busy, onClose])

  const submit = async () => {
    if (busyRef.current || !ready) return
    busyRef.current = true
    setBusy(true)
    setError(null)
    let created = false
    try {
      const job = await reprocessImport(jobId, { mode, configuration_mode: configurationMode, ...(useNewFlow && newSelection ? newSelection : {}) })
      created = true
      setSubmitted(true)
      await onSubmitted(job)
      onClose()
    } catch (cause) {
      const view = toErrorView(cause)
      setError(created ? '新任务已创建，但列表刷新失败。请返回并刷新列表，不要重复提交。'
        : isAxiosError(cause) && cause.response?.status === 422
          ? `所选流程与配置不兼容，或配置已变化；未自动切换参数来源。${view.message} 请重新读取预览并确认。`
          : view.message)
    } finally { busyRef.current = false; setBusy(false) }
  }
  return <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/45 p-4" onMouseDown={(event) => { if (event.target === event.currentTarget && !busy) onClose() }}>
    <section role="dialog" aria-modal="true" aria-labelledby={titleId} className="max-h-[92vh] w-full max-w-2xl space-y-4 overflow-y-auto rounded-2xl bg-white p-6 shadow-xl">
      <h2 id={titleId} className="text-lg font-semibold">{label}？</h2>
      <p className="text-sm text-slate-600">{mode === 'resplit'
        ? '复用已有 Markdown，新任务将保留旧结果，不会直接正式入库。'
        : mode === 'relocate'
          ? '复用已核验的 MinerU 版面产物，跳过 OCR 直达整卷定位阶段，并保留旧结果；后续整卷定位、识别与审核仍会调用模型并可能产生费用。是否自动通过取决于所选配置的审核策略，自动审核策略下全部通过将按门禁自动发布。若所选配置的 MinerU 指纹与父任务不一致，提交时将拒绝复用。'
          : '将创建新的处理任务并重新解析，保留旧结果；是否自动通过取决于所选配置的审核策略，发布仍遵守已有门禁。重新处理可能再次产生模型费用，整卷 MinerU 流程还会重跑 OCR。'}</p>
      {mode === 'reparse' ? <MineruRegionChoice option={options?.mineru_region} zjwOption={options?.zjw_question} source={parentSource} selected={useNewFlow} onChange={(value) => { setPreviewState(null); setUseNewFlow(value) }} disabled={busy || submitted} parentRetired={parentRetired} /> : null}
      <fieldset disabled={busy || submitted} className="space-y-2 rounded-xl border border-slate-200 p-4">
        <legend className="px-1 text-sm font-semibold">参数来源（与导入流程独立）</legend>
        <label className="flex gap-2 text-sm"><input type="radio" name={configurationGroup} checked={configurationMode === 'inherit'} disabled={!canInherit} onChange={() => setConfigurationMode('inherit')} />沿用原配置（默认）</label>
        {useNewFlow ? <p className="text-xs text-amber-800">已显式选择新流程，必须另选「使用当前配置」；不会自动替换原配置。</p>
          : preview && !preview.can_inherit ? <p className="text-xs text-amber-800">无法沿用原配置：{preview.inherit_reason || '原任务缺少可还原的配置。'} 请明确选择可用来源；不会自动选择当前配置。</p> : null}
        <label className="flex gap-2 text-sm"><input type="radio" name={configurationGroup} checked={configurationMode === 'current'} disabled={!preview?.current} onChange={() => setConfigurationMode('current')} />使用当前配置</label>
        {preview && !preview.current ? <p className="text-xs text-amber-800">当前配置不可用：{preview.current_error || '没有可用的当前配置预览。'}</p> : null}
        <p className="text-xs text-slate-500">包含模型及能力、流程预算、审核/去重、向量与 OCR 配置。新操作预算遵守任务上限；不恢复旧预算，不修改历史任务。普通重试仍保留原配置。</p>
      </fieldset>
      {currentChangesStrategy ? <p role="alert" className="text-sm text-amber-800">当前配置会将原策略改为{currentStrategy === RULE_ASSEMBLY_STRATEGY ? '规则字段组装＋AI 图文审核' : '逐题视觉识别＋AI 图文审核'}，即使流程版本号相同也不是沿用父流程。请在上方显式选择新流程，或改回沿用原配置；不会静默升级。</p> : null}
      {awaitingFlow ? <p role="status" className="text-sm text-amber-800">父任务的旧定位流程已退役。请先在上方显式选择来源对应的新流程，再读取并确认参数来源；未选择前不能提交。</p>
        : !activePreview ? <p role="status" className="text-sm text-slate-500">正在读取重处理配置预览…</p> : null}
      {activePreview?.error ? <p role="alert" className="text-sm text-red-700">{activePreview.error}</p> : null}
      {optionsError ? <p role="alert" className="text-sm text-red-700">{optionsError}</p> : null}
      {preview ? <ExecutionConfigComparison original={preview.original} current={preview.current} /> : null}
      <p className="text-xs text-slate-500">预览不创建任务或探测模型。提交时仍会校验兼容性；预览后的设置变化可能使提交被拒绝。</p>
      <button type="button" disabled={busy || submitted} onClick={() => { setPreviewState(null); setOptions(null); setError(null); setReload((value) => value + 1) }} className="rounded-lg border border-slate-300 px-3 py-1 text-sm hover:bg-slate-50 disabled:opacity-50">重新读取预览</button>
      {unsupported ? <p role="alert" className="text-sm text-amber-800">{mode === 'relocate'
        ? '仅 MinerU 整卷定位流程支持复用版面重新定位，请改用「重新解析」。'
        : parentRetired
          ? '父任务的旧定位流程已退役，且区域流程不支持 Markdown 重新切题；需要重新定位时请改用「重新解析」并显式选择来源对应的新流程。'
          : '新版导入不能通过 Markdown 重新切题，请显式重新解析或改用「重新定位」。'}</p> : null}
      {error ? <p role="alert" className="text-sm text-red-700">{error}</p> : null}
      <div className="flex justify-end gap-3"><button type="button" disabled={busy} onClick={onClose} className="rounded-lg border border-slate-300 px-4 py-2 text-sm hover:bg-slate-50 disabled:opacity-50">返回</button>
        <button type="button" disabled={busy || !ready} onClick={() => void submit()} className="rounded-lg bg-slate-950 px-4 py-2 text-sm text-white hover:bg-slate-800 disabled:opacity-50">{busy ? '提交中' : `确认${label}`}</button></div>
    </section>
  </div>
}
