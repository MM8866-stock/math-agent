// 模块职责：前端业务功能模块（frontend/src/features/imports/NewImportDialog.tsx）。
/**
 * 模块职责：新建导入弹窗，支持组卷网链接与 PDF 两条入口并处理提交。
 */

'use client'

import { useEffect, useId, useMemo, useRef, useState } from 'react'

import type { FileImportDto, RecognitionOptionsDto, ReviewMode, SourceEdition, ZjwBatchDto } from '@/lib/api'
import { createZjwBatch, getRecognitionOptions, uploadPdf } from '@/lib/api'
import { toErrorView } from '@/lib/view-models/errors'
import { classifyUrls } from './classifyUrls'
import { PdfUploadForm } from './PdfUploadForm'
import { ZjwUrlForm } from './ZjwUrlForm'
import { MINERU_REGION_SELECTION, MineruRegionChoice, mineruRegionAvailable } from './MineruRegionChoice'
import { pdfFileIssue, validPdfUploadLimits } from './pdfUploadPolicy'


/** 新建导入的提交结果：区分组卷网采集批次与 PDF 文件导入。 */
export type ImportSubmissionResult =
  | { kind: 'zjw'; result: ZjwBatchDto }
  | { kind: 'pdf'; result: FileImportDto }


interface NewImportDialogProps {
  open: boolean
  onClose?: () => void
  onImported?: (result: ImportSubmissionResult) => void | Promise<void>
}

/** 新建导入弹窗入口：未打开时返回 null，打开时挂载带状态的表单内容。 */
export function NewImportDialog(props: NewImportDialogProps) {
  return props.open ? <NewImportDialogContent {...props} /> : null
}

function NewImportDialogContent({
  onClose = () => undefined,
  onImported = () => undefined,
}: NewImportDialogProps) {
  const titleId = useId()
  const [mode, setMode] = useState<'zjw' | 'pdf'>('zjw')
  const [urls, setUrls] = useState('')
  const [autoPaginate, setAutoPaginate] = useState(true)
  const [subject, setSubject] = useState(lastSubject)
  const [file, setFile] = useState<File | null>(null)
  const [paperTitle, setPaperTitle] = useState('')
  const [localError, setLocalError] = useState<string | null>(null)
  const [submitError, setSubmitError] = useState<string | null>(null)
  const [submitting, setSubmitting] = useState(false)
  const [uploading, setUploading] = useState(false)
  const [uploadProgress, setUploadProgress] = useState<number | null>(null)
  const [recognitionMode, setRecognitionMode] = useState<'' | 'vision_llm' | 'mineru_llm'>('')
  const [reviewMode, setReviewMode] = useState<ReviewMode>('manual')
  const [sourceEdition, setSourceEdition] = useState<SourceEdition>('annotated')
  const [useMineruRegion, setUseMineruRegion] = useState(false)
  const [recognitionOptions, setRecognitionOptions] = useState<RecognitionOptionsDto | null>(null)
  const [recognitionOptionsFailed, setRecognitionOptionsFailed] = useState(false)
  const [optionsAttempt, setOptionsAttempt] = useState(0)
  const uploadAbortRef = useRef<AbortController | null>(null)
  const classification = useMemo(() => classifyUrls(urls), [urls])

  useEffect(() => {
    let cancelled = false
    getRecognitionOptions()
      .then((result) => {
        if (cancelled) return
        setRecognitionOptions(result)
        setRecognitionOptionsFailed(false)
        setUseMineruRegion(false)
        setReviewMode('manual')
        setRecognitionMode((current) => {
          if (current && result.modes.some((item) => item.value === current && item.available)) return current
          return result.default_mode ?? ''
        })
      })
      .catch(() => {
        if (cancelled) return
        setRecognitionOptions(null)
        setRecognitionOptionsFailed(true)
        setUseMineruRegion(false)
        setReviewMode('manual')
        setRecognitionMode((current) => current || 'mineru_llm')
      })
    return () => {
      cancelled = true
      uploadAbortRef.current?.abort()
    }
  }, [optionsAttempt])

  const updateSubject = (value: string) => {
    setSubject(value)
    if (typeof window !== 'undefined') localStorage.setItem('question-bank:last-subject', value)
  }

  const selectFile = (nextFile: File | null) => {
    setSubmitError(null)
    if (
      nextFile &&
      (!nextFile.name.toLowerCase().endsWith('.pdf') ||
        (nextFile.type !== '' && nextFile.type !== 'application/pdf'))
    ) {
      setFile(null)
      setLocalError('当前仅支持 PDF 文件。')
      return
    }
    setFile(nextFile)
    setLocalError(null)
  }

  const selectedOption = recognitionOptions?.modes.find((item) => item.value === recognitionMode)
  const candidateLimits = recognitionOptions?.pdf_upload_limits
  const uploadLimits = validPdfUploadLimits(candidateLimits) ? candidateLimits : null
  const fileError = localError ?? pdfFileIssue(file, uploadLimits)
  const modesToRender = recognitionOptions?.modes ?? []
  const zjwOption = recognitionOptions?.zjw_question
  const useZjwQuestion = mode === 'zjw' && zjwOption !== undefined
  // 识别对照实验开关：开启后新建任务只做两路识别评估，不进入题库。
  const evaluation = recognitionOptions?.recognition_evaluation
  const evaluationEnabled = evaluation?.enabled === true
  const modeReady = evaluationEnabled
    ? evaluation?.available === true && (!useZjwQuestion || sourceEdition === 'student' || zjwOption?.cookie_available === true)
    : useZjwQuestion
      ? zjwOption.available && (sourceEdition === 'student' || zjwOption.cookie_available)
      : useMineruRegion
        ? mineruRegionAvailable(recognitionOptions?.mineru_region)
        : selectedOption?.available === true
  const recognitionSelection = evaluationEnabled
    ? { recognition_mode: 'vision_llm' as const }
    : useMineruRegion ? MINERU_REGION_SELECTION : { recognition_mode: recognitionMode || undefined }
  const canSubmit = modeReady && (mode === 'zjw'
    ? classification.acceptedUrls.length > 0 && classification.invalidCount === 0
    : uploadLimits !== null && file !== null && fileError === null)

  const resetForm = () => {
    setUrls('')
    setAutoPaginate(true)
    setFile(null)
    setPaperTitle('')
    setLocalError(null)
    setSubmitError(null)
    setUploadProgress(null)
    setRecognitionMode('')
    setUseMineruRegion(false)
    setReviewMode('manual')
    setSourceEdition('annotated')
    setRecognitionOptions(null)
    setRecognitionOptionsFailed(false)
  }

  const closeDialog = () => {
    setUseMineruRegion(false)
    setReviewMode('manual')
    setRecognitionOptions(null)
    setSourceEdition('annotated')
    setRecognitionOptionsFailed(false)
    onClose()
  }

  const submit = async () => {
    if (!canSubmit || submitting) return
    let uploadController: AbortController | null = null
    setSubmitting(true)
    setSubmitError(null)
    setUploadProgress(null)
    try {
      if (mode === 'zjw') {
        const result = await createZjwBatch({
          urls: classification.acceptedUrls,
          subject,
          auto_paginate: autoPaginate,
          source_edition: sourceEdition,
          ...(useZjwQuestion ? {
            pipeline_version: 'zjw-question-llm-v1' as const,
            recognition_mode: 'vision_llm' as const,
            review_mode: 'manual' as const,
          } : { ...recognitionSelection, ...(useMineruRegion ? { review_mode: reviewMode } : {}) }),
        })
        await onImported({ kind: 'zjw', result })
      } else if (file) {
        uploadController = new AbortController()
        uploadAbortRef.current = uploadController
        setUploading(true)
        const result = await uploadPdf(
          file,
          {
            paper_title: paperTitle.trim() || undefined,
            subject,
            source_edition: sourceEdition,
            ...recognitionSelection,
            ...(useMineruRegion ? { review_mode: reviewMode } : {}),
          },
          {
            signal: uploadController.signal,
            onUploadProgress: (event) => {
              if (!event.total) {
                setUploadProgress(null)
                return
              }
              setUploadProgress(Math.min(100, Math.round((event.loaded / event.total) * 100)))
            },
          },
        )
        if (uploadAbortRef.current === uploadController) {
          uploadAbortRef.current = null
        }
        setUploading(false)
        await onImported({ kind: 'pdf', result })
      }
      resetForm()
      onClose()
    } catch (error) {
      setSubmitError(
        uploadController?.signal.aborted
          ? '上传已取消，可重新提交。'
          : toErrorView(error).message,
      )
    } finally {
      if (uploadAbortRef.current === uploadController) {
        uploadAbortRef.current = null
      }
      setSubmitting(false)
      setUploading(false)
      setUploadProgress(null)
    }
  }

  const cancelUpload = () => {
    uploadAbortRef.current?.abort()
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/45 p-4">
      <section
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        className="max-h-[92vh] w-full max-w-2xl overflow-y-auto rounded-2xl bg-white shadow-2xl"
      >
        <header className="flex items-start justify-between border-b border-slate-200 px-6 py-5">
          <div>
            <h2 id={titleId} className="text-xl font-semibold text-slate-950">新建导入</h2>
            <p className="mt-1 text-sm text-slate-500">提交后任务会在后台继续运行。</p>
          </div>
          <button
            type="button"
            disabled={submitting}
            onClick={closeDialog}
            className="rounded-lg px-3 py-2 text-sm font-medium text-slate-600 hover:bg-slate-100 disabled:opacity-50"
          >
            关闭
          </button>
        </header>

        <div className="px-6 py-5">
          <div className="mb-5 grid grid-cols-2 rounded-lg bg-slate-100 p-1">
            <button
              type="button"
              disabled={submitting}
              onClick={() => { setMode('zjw'); setReviewMode('manual') }}
              className={`rounded-md px-3 py-2 text-sm font-medium ${mode === 'zjw' ? 'bg-white text-slate-950 shadow-sm' : 'text-slate-600'}`}
            >
              组卷网链接
            </button>
            <button
              type="button"
              disabled={submitting}
              onClick={() => { setMode('pdf'); setReviewMode('manual') }}
              className={`rounded-md px-3 py-2 text-sm font-medium ${mode === 'pdf' ? 'bg-white text-slate-950 shadow-sm' : 'text-slate-600'}`}
            >
              PDF 文件
            </button>
          </div>
          <fieldset className="mb-5 space-y-2 rounded-xl border border-slate-200 p-4">
            <legend className="px-1 text-sm font-semibold text-slate-900">原卷版本</legend>
            <p className="text-xs leading-5 text-slate-600">按来源选择，和识别路径、审核方式分别设置。</p>
            <label className="flex items-start gap-2 rounded-lg border border-slate-200 p-2 text-sm">
              <input type="radio" name="source-edition" value="student" checked={sourceEdition === 'student'} disabled={submitting} onChange={() => setSourceEdition('student')} className="mt-0.5" />
              <span><strong className="block text-slate-800">学生版无答案</strong><span className="text-xs text-slate-500">以题干、公式和题图识别为准，不要求答案与解析。</span></span>
            </label>
            <label className="flex items-start gap-2 rounded-lg border border-slate-200 p-2 text-sm">
              <input type="radio" name="source-edition" value="annotated" checked={sourceEdition === 'annotated'} disabled={submitting} onChange={() => setSourceEdition('annotated')} className="mt-0.5" />
              <span><strong className="block text-slate-800">解析版有答案（默认）</strong><span className="text-xs text-slate-500">来源确认有答案或解析时，识别缺失将转人工核对。</span></span>
            </label>
          </fieldset>
          {useZjwQuestion ? (
            <section aria-label="组卷网逐题识别" className="mb-5 space-y-2 rounded-xl border border-blue-200 bg-blue-50 p-4">
              <h3 className="text-sm font-semibold text-slate-900">来源逐题 · 视觉 LLM</h3>
              <p className="text-xs leading-5 text-slate-600">按题获取来源图片并识别，随后进入人工内容审核。不生成整卷 PDF，不需要裁剪校对。</p>
              {zjwOption.model_name ? <p className="text-xs text-slate-600">识别模型：{zjwOption.model_name}</p> : null}
              {!zjwOption.available ? <p role="alert" className="text-xs text-amber-800">{zjwOption.reason || '视觉识别模型尚未就绪，请先完成模型配置。'}</p> : null}
              <p className="text-xs text-slate-600">{sourceEdition === 'student'
                ? '学生版只识别题面，不主动获取答案解析。'
                : zjwOption.cookie_available
                  ? '已配置登录态；实际访问权限以采集结果为准。'
                  : '解析版需要登录态，请先在服务器配置本账号的 Cookie 文件。'}</p>
            </section>
          ) : null}
          {evaluationEnabled ? (
            <section aria-label="识别对照评估模式" className="mb-5 space-y-2 rounded-xl border border-blue-200 bg-blue-50 p-4">
              <h3 className="text-sm font-semibold text-slate-900">识别对照评估模式（仅评估，不进入题库）</h3>
              <p className="text-xs leading-5 text-slate-600">新建任务按题执行两路识别：A 原图 → 视觉 LLM；B 逐题 PDF → MinerU → 文本 LLM。结果只做人工对比，不生成候选题、不写向量、不替换试卷正式结果。</p>
              {evaluation?.available ? (
                <p className="text-xs text-slate-600">A 模型：{evaluation.a_model_name ?? '已冻结'} · B 模型：{evaluation.b_model_name ?? '已冻结'}</p>
              ) : (
                <p role="alert" className="text-xs text-amber-800">实验入口暂不可用：{evaluation?.reason ?? '模型或 MinerU 服务未就绪'}</p>
              )}
            </section>
          ) : null}
          {!evaluationEnabled && !useZjwQuestion ? <MineruRegionChoice option={recognitionOptions?.mineru_region} selected={useMineruRegion} onChange={(selected) => {
            setUseMineruRegion(selected)
            setReviewMode('manual')
          }} disabled={submitting} /> : null}
          {!evaluationEnabled && !useZjwQuestion && useMineruRegion ? (
            <fieldset className="mb-5 space-y-2 rounded-xl border border-slate-200 p-4">
              <legend className="px-1 text-sm font-semibold text-slate-900">审核方式</legend>
              <p className="text-xs leading-5 text-slate-600">仅新版整卷 MinerU 支持规则自动审核；默认由人工审核。自动模式按规则处理，异常转人工。</p>
              <label className="flex items-start gap-2 rounded-lg border border-slate-200 p-2 text-sm">
                <input type="radio" name="review-mode" value="manual" checked={reviewMode === 'manual'} disabled={submitting} onChange={() => setReviewMode('manual')} className="mt-0.5" />
                <span><strong className="block text-slate-800">人工审核（默认）</strong><span className="text-xs text-slate-500">保留第一次裁剪审核和第二次题目审核。</span></span>
              </label>
              <label className="flex items-start gap-2 rounded-lg border border-slate-200 p-2 text-sm">
                <input type="radio" name="review-mode" value="automatic" checked={reviewMode === 'automatic'} disabled={submitting} onChange={() => setReviewMode('automatic')} className="mt-0.5" />
                <span><strong className="block text-slate-800">规则自动审核</strong><span className="text-xs text-slate-500">按后端规则处理可自动放行项，异常仍会转人工。</span></span>
              </label>
            </fieldset>
          ) : null}
          {!evaluationEnabled && !useZjwQuestion && !useMineruRegion ? <fieldset className="mb-5 space-y-2 rounded-xl border border-slate-200 p-4">
            <legend className="px-1 text-sm font-semibold text-slate-900">逐题识别路径</legend>
            <p className="text-xs leading-5 text-slate-600">先裁出每道题并人工确认。视觉 LLM 直接读裁图；MinerU + LLM 会按题数增加解析调用。不可用的路径不能选择。</p>
            {modesToRender.map((option) => (
              <label
                key={option.value}
                className={`flex items-start gap-2 rounded-lg border p-2 text-sm ${option.available ? 'cursor-pointer border-slate-200' : 'cursor-not-allowed border-slate-200 bg-slate-50 text-slate-400'}`}
              >
                <input
                  type="radio"
                  name="recognition-mode"
                  checked={recognitionMode === option.value}
                  disabled={submitting || !option.available}
                  onChange={() => setRecognitionMode(option.value)}
                  className="mt-0.5"
                />
                <span className="min-w-0">
                  <strong className="block text-slate-800">{option.label}{option.shared ? '（共用切题模型）' : ''}</strong>
                  {option.available ? (
                    <span className="text-xs text-slate-500">将使用 {option.model_name ?? '已启用模型'}</span>
                  ) : (
                    <span className="text-xs text-amber-700">不可用：{option.reason ?? '模型未就绪'}</span>
                  )}
                </span>
              </label>
            ))}
            {recognitionOptions === null ? <p className="text-xs text-slate-500">{recognitionOptionsFailed ? '读取识别配置失败，尚未接纳任何任务，请重试。' : '正在读取识别模型和导入容量…'}</p> : null}
            {recognitionOptions !== null && !recognitionOptions.layout.available ? (
              <p className="text-xs text-amber-800">题目定位模型不可用：{recognitionOptions.layout.reason ?? '未配置'}。请先在模型设置中绑定支持图片或文本的定位模型。</p>
            ) : null}
            {recognitionOptions !== null && recognitionOptions.modes.every((option) => !option.available) ? (
              <p className="text-xs text-amber-800">两条路径当前都不可用，请先在模型设置中完成绑定。</p>
            ) : null}
          </fieldset> : null}
          {recognitionOptionsFailed || (mode === 'pdf' && recognitionOptions !== null && !uploadLimits) ? (
            <div role="alert" className="mb-4 flex items-center justify-between gap-3 rounded-lg bg-amber-50 p-3 text-sm text-amber-900">
              <span>无法确认当前导入容量，暂不能提交。</span>
              <button type="button" disabled={submitting} onClick={() => {
                setRecognitionOptions(null)
                setRecognitionOptionsFailed(false)
                setOptionsAttempt((value) => value + 1)
              }} className="shrink-0 rounded border border-amber-300 px-3 py-1">重新读取配置</button>
            </div>
          ) : null}

          {mode === 'zjw' ? (
            <ZjwUrlForm
              urls={urls}
              subject={subject}
              autoPaginate={autoPaginate}
              classification={classification}
              disabled={submitting}
              onUrlsChange={(value) => {
                setUrls(value)
                setSubmitError(null)
              }}
              onSubjectChange={updateSubject}
              onAutoPaginateChange={setAutoPaginate}
            />
          ) : (
            <PdfUploadForm
              file={file}
              paperTitle={paperTitle}
              subject={subject}
              disabled={submitting}
              localError={fileError}
              limits={uploadLimits}
              mineruRegion={useMineruRegion}
              onFileChange={selectFile}
              onPaperTitleChange={setPaperTitle}
              onSubjectChange={updateSubject}
            />
          )}
          {submitError ? <p role="alert" className="mt-4 rounded-lg bg-red-50 px-3 py-2 text-sm text-red-700">{submitError}</p> : null}
          {uploadProgress !== null ? (
            <div className="mt-4" aria-label="上传进度">
              <div className="mb-1 flex justify-between text-xs text-slate-600">
                <span>{uploadProgress >= 100 ? '文件已传输，正在检查页数与页面容量；通过后才创建任务' : '正在上传 PDF'}</span>
                <span>{uploadProgress}%</span>
              </div>
              <div className="h-2 overflow-hidden rounded-full bg-slate-200">
                <div className="h-full bg-slate-950 transition-[width]" style={{ width: `${uploadProgress}%` }} />
              </div>
            </div>
          ) : null}
        </div>

        <footer className="flex justify-end gap-3 border-t border-slate-200 px-6 py-4">
          {uploading ? (
            <button
              type="button"
              onClick={cancelUpload}
              className="rounded-lg border border-red-300 px-4 py-2 text-sm font-medium text-red-700 hover:bg-red-50"
            >
              取消上传
            </button>
          ) : (
            <button
              type="button"
              disabled={submitting}
              onClick={closeDialog}
              className="rounded-lg border border-slate-300 px-4 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
            >
              返回
            </button>
          )}
          <button
            type="button"
            disabled={!canSubmit || submitting}
            onClick={() => void submit()}
            className="rounded-lg bg-slate-950 px-4 py-2 text-sm font-medium text-white hover:bg-slate-800 disabled:cursor-not-allowed disabled:opacity-50"
          >
            {submitting
              ? uploadProgress !== null
                ? uploadProgress >= 100 ? '预检中…' : `上传中 ${uploadProgress}%`
                : '提交中'
              : '开始导入'}
          </button>
        </footer>
      </section>
    </div>
  )
}

function lastSubject() {
  if (typeof window === 'undefined') return 'math'
  return localStorage.getItem('question-bank:last-subject') || 'math'
}
