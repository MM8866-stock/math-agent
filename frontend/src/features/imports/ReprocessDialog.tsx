// 重新处理：流程选择与参数来源独立；预览未加载/失效时禁止提交。
// 父任务为已退役旧定位流程（region-v1）时不能沿用父流程，须显式选择当前整卷 MinerU 流程；打开时不提交、不静默升级。
'use client'

import { useEffect, useId, useRef, useState } from 'react'
import { isAxiosError } from 'axios'
import { getRecognitionOptions, getReprocessConfig, reprocessImport, type ImportJobDto, type RecognitionOptionsDto, type ReprocessConfigDto } from '@/lib/api'
import { toErrorView } from '@/lib/view-models/errors'
import { ExecutionConfigComparison } from './ExecutionConfig'
import { MINERU_REGION_SELECTION, MineruRegionChoice, layoutPipelineRetired, mineruRegionAvailable } from './MineruRegionChoice'

type PreviewState = { key: string; data: ReprocessConfigDto | null; error: string | null }

export function ReprocessDialog({ jobId, mode, parentPipeline, onClose, onSubmitted }: {
  jobId: string; mode: 'reparse' | 'resplit'; parentPipeline?: string; onClose: () => void
  onSubmitted: (job: ImportJobDto) => void | Promise<void>
}) {
  const titleId = useId()
  const configurationGroup = useId()
  const [options, setOptions] = useState<RecognitionOptionsDto | null>(null)
  const [optionsError, setOptionsError] = useState<string | null>(null)
  const [useMineruRegion, setUseMineruRegion] = useState(false)
  const [configurationMode, setConfigurationMode] = useState<'inherit' | 'current'>('inherit')
  const [previewState, setPreviewState] = useState<PreviewState | null>(null)
  const [reload, setReload] = useState(0)
  const [busy, setBusy] = useState(false)
  const busyRef = useRef(false)
  const [submitted, setSubmitted] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const label = mode === 'resplit' ? '重新切题' : '重新解析'
  const parentRetired = layoutPipelineRetired(parentPipeline)
  const unsupported = mode === 'resplit' && (parentPipeline === 'mineru-region-v1' || parentRetired)
  // 已退役父流程不能沿用：用户显式选择当前流程前不读取父流程预览，也不能提交。
  const awaitingFlow = mode === 'reparse' && parentRetired && !useMineruRegion
  const pipelineVersion = useMineruRegion ? MINERU_REGION_SELECTION.pipeline_version : undefined
  const requestKey = `${jobId}:${mode}:${pipelineVersion || 'parent'}:${reload}`
  // 同步拒绝旧目标预览，即使新 effect 尚未启动也不能提交。
  const activePreview = previewState?.key === requestKey ? previewState : null
  const preview = activePreview?.data
  const selectedAvailable = configurationMode === 'inherit' ? preview?.can_inherit === true : Boolean(preview?.current)
  const ready = !unsupported && !submitted && !awaitingFlow && selectedAvailable && Boolean(preview)
    && (mode !== 'reparse' || (Boolean(options) && !optionsError))
    && (!useMineruRegion || mineruRegionAvailable(options?.mineru_region))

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

  const submit = async () => {
    if (busyRef.current || !ready) return
    busyRef.current = true
    setBusy(true)
    setError(null)
    let created = false
    try {
      const job = await reprocessImport(jobId, { mode, configuration_mode: configurationMode, ...(useMineruRegion ? MINERU_REGION_SELECTION : {}) })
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
  return <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/45 p-4">
    <section role="dialog" aria-modal="true" aria-labelledby={titleId} className="max-h-[92vh] w-full max-w-2xl space-y-4 overflow-y-auto rounded-2xl bg-white p-6 shadow-xl">
      <h2 id={titleId} className="text-lg font-semibold">{label}？</h2>
      <p className="text-sm text-slate-600">{mode === 'resplit' ? '复用已有 Markdown，新任务将保留旧结果，不会直接正式入库。' : '将创建新的处理任务并重新解析，保留旧结果；不会直接正式入库。整卷 MinerU 流程会重跑整卷 OCR，可能再次产生模型/OCR费用。'}</p>
      {mode === 'reparse' ? <MineruRegionChoice option={options?.mineru_region} selected={useMineruRegion} onChange={(value) => { setPreviewState(null); setUseMineruRegion(value) }} disabled={busy || submitted} parentRetired={parentRetired} /> : null}
      <fieldset disabled={busy || submitted} className="space-y-2 rounded-xl border p-4">
        <legend className="px-1 text-sm font-semibold">参数来源（与导入流程独立）</legend>
        <label className="flex gap-2 text-sm"><input type="radio" name={configurationGroup} checked={configurationMode === 'inherit'} disabled={!preview?.can_inherit} onChange={() => setConfigurationMode('inherit')} />沿用原配置（默认）</label>
        {preview && !preview.can_inherit ? <p className="text-xs text-amber-800">无法沿用原配置：{preview.inherit_reason || '原任务缺少可还原的配置。'} 请明确选择可用来源；不会自动选择当前配置。</p> : null}
        <label className="flex gap-2 text-sm"><input type="radio" name={configurationGroup} checked={configurationMode === 'current'} disabled={!preview?.current} onChange={() => setConfigurationMode('current')} />使用当前配置</label>
        {preview && !preview.current ? <p className="text-xs text-amber-800">当前配置不可用：{preview.current_error || '没有可用的当前配置预览。'}</p> : null}
        <p className="text-xs text-slate-500">包含模型及能力、流程预算、审核/去重、向量与 OCR 配置。新操作预算遵守任务上限；不恢复旧预算，不修改历史任务。普通重试仍保留原配置。</p>
      </fieldset>
      {awaitingFlow ? <p role="status" className="text-sm text-amber-800">父任务的旧定位流程已退役。请先在上方显式选择「新版整卷 MinerU 双审核」，再读取并确认参数来源；未选择前不能提交。</p>
        : !activePreview ? <p role="status" className="text-sm text-slate-500">正在读取重处理配置预览…</p> : null}
      {activePreview?.error ? <p role="alert" className="text-sm text-red-700">{activePreview.error}</p> : null}
      {optionsError ? <p role="alert" className="text-sm text-red-700">{optionsError}</p> : null}
      {preview ? <ExecutionConfigComparison original={preview.original} current={preview.current} /> : null}
      <p className="text-xs text-slate-500">预览不创建任务或探测模型。提交时仍会校验兼容性；预览后的设置变化可能使提交被拒绝。</p>
      <button type="button" disabled={busy || submitted} onClick={() => { setPreviewState(null); setOptions(null); setError(null); setReload((value) => value + 1) }} className="rounded-lg border px-3 py-1 text-sm disabled:opacity-50">重新读取预览</button>
      {unsupported ? <p role="alert" className="text-sm text-amber-800">{parentRetired
        ? '父任务的旧定位流程已退役，且区域流程不支持 Markdown 重新切题；需要重新定位时请改用「重新解析」并显式选择新版整卷 MinerU 流程。'
        : '新版导入不能通过 Markdown 重新切题，请显式重新解析。'}</p> : null}
      {error ? <p role="alert" className="text-sm text-red-700">{error}</p> : null}
      <div className="flex justify-end gap-3"><button type="button" disabled={busy} onClick={onClose} className="rounded-lg border px-4 py-2 text-sm">返回</button>
        <button type="button" disabled={busy || !ready} onClick={() => void submit()} className="rounded-lg bg-slate-950 px-4 py-2 text-sm text-white disabled:opacity-50">{busy ? '提交中' : `确认${label}`}</button></div>
    </section>
  </div>
}
