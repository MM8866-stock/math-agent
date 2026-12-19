// 新建导入弹窗：组卷网链接与 PDF 串行批量上传。
'use client'

import { useEffect, useId, useMemo, useRef, useState } from 'react'

import type { FileImportDto, LocalPdfMetadata, MetadataCourseScope, RecognitionOptionsDto, SourceEdition, ZjwBatchDto, ZjwBatchRequest } from '@/lib/api'
import { createZjwBatch, getRecognitionOptions } from '@/lib/api'
import {
  HIGH_SCHOOL_STAGE,
  isEnglishSubject,
  isHighSchoolGrade,
  isKnownSubject,
  normalizeSubjectParam,
  SHANGHAI_REGION,
} from '@/lib/subjects'
import { toErrorView } from '@/lib/view-models/errors'
import { classifyUrls } from './classifyUrls'
import { PdfUploadForm } from './PdfUploadForm'
import { ZjwUrlForm } from './ZjwUrlForm'
import { MINERU_REGION_SELECTION, ZJW_QUESTION_SELECTION, MineruRegionRoute, mineruRegionAvailable, zjwQuestionAvailable } from './MineruRegionChoice'
import { validPdfUploadLimits } from './pdfUploadPolicy'
import { usePdfBatchUpload, type PdfBatchSummary } from './usePdfBatchUpload'

/** 单文件保留旧合同；批量结果是当前清单的累计接纳结果，不是后台解析结果。 */
export type ImportSubmissionResult =
  | { kind: 'zjw'; result: ZjwBatchDto }
  | { kind: 'pdf'; result: FileImportDto }
  | ({ kind: 'pdf-batch' } & PdfBatchSummary)

interface NewImportDialogProps {
  open: boolean
  initialSource?: 'zjw' | 'local_upload'
  onClose?: () => void
  onImported?: (result: ImportSubmissionResult) => void | Promise<void>
}

export function NewImportDialog(props: NewImportDialogProps) {
  return props.open ? <NewImportDialogContent {...props} /> : null
}

function NewImportDialogContent({
  initialSource = 'zjw',
  onClose = () => undefined,
  onImported = () => undefined,
}: NewImportDialogProps) {
  const titleId = useId()
  const editionName = useId()
  const metadataName = useId()
  const [mode, setMode] = useState<'zjw' | 'pdf'>(initialSource === 'local_upload' ? 'pdf' : 'zjw')
  const [urls, setUrls] = useState('')
  const [autoPaginate, setAutoPaginate] = useState(true)
  const [subject, setSubject] = useState(lastSubject)
  const [grade, setGrade] = useState('')
  const [paperTitle, setPaperTitle] = useState('')
  const [sourceEdition, setSourceEdition] = useState<SourceEdition>('annotated')
  const [metadataScope, setMetadataScope] = useState<MetadataCourseScope | null>(null)
  const [submitError, setSubmitError] = useState<string | null>(null)
  const [submitting, setSubmitting] = useState(false)
  const [acceptedZjw, setAcceptedZjw] = useState<ZjwBatchDto | null>(null)
  const [zjwRefreshError, setZjwRefreshError] = useState<string | null>(null)
  const [recognitionOptions, setRecognitionOptions] = useState<RecognitionOptionsDto | null>(null)
  const [recognitionOptionsFailed, setRecognitionOptionsFailed] = useState(false)
  const [optionsAttempt, setOptionsAttempt] = useState(0)
  const mountedRef = useRef(false)
  const closedRef = useRef(false)
  const generationRef = useRef(0)
  const submittingRef = useRef(false)
  const classification = useMemo(() => classifyUrls(urls), [urls])
  const candidateLimits = recognitionOptions?.pdf_upload_limits
  const uploadLimits = validPdfUploadLimits(candidateLimits) ? candidateLimits : null
  const pdf = usePdfBatchUpload(uploadLimits)

  useEffect(() => {
    mountedRef.current = true
    return () => {
      mountedRef.current = false
      generationRef.current += 1
    }
  }, [])

  useEffect(() => {
    let cancelled = false
    getRecognitionOptions()
      .then((result) => {
        if (cancelled || closedRef.current) return
        setRecognitionOptions(result)
        setRecognitionOptionsFailed(false)
      })
      .catch(() => {
        if (cancelled || closedRef.current) return
        setRecognitionOptions(null)
        setRecognitionOptionsFailed(true)
      })
    return () => { cancelled = true }
  }, [optionsAttempt])

  const updateSubject = (value: string) => {
    if (!isKnownSubject(value)) return
    setSubject(value)
    setGrade('')
    setSubmitError(null)
    if (isEnglishSubject(value)) setMetadataScope(null)
    if (typeof window !== 'undefined') {
      try { localStorage.setItem('question-bank:last-subject', value) } catch { /* ignore storage restrictions */ }
    }
  }
  const closeDialog = () => {
    closedRef.current = true
    generationRef.current += 1
    pdf.dispose()
    onClose()
  }
  const zjwOption = recognitionOptions?.zjw_question
  const regionOption = recognitionOptions?.mineru_region
  const displayedSubject = mode === 'pdf' && pdf.submission ? pdf.submission.metadata.subject ?? subject : subject
  const displayedGrade = mode === 'pdf' && pdf.submission ? pdf.submission.metadata.grade ?? '' : grade
  const displayedEdition = mode === 'pdf' ? pdf.submission?.metadata.source_edition ?? sourceEdition : sourceEdition
  const metadataOption = recognitionOptions?.metadata_analysis
  const displayedMetadataScope = mode === 'pdf' && pdf.submission
    ? pdf.submission.metadata.metadata_course_scope ?? null
    : metadataScope
  const isEnglish = isEnglishSubject(displayedSubject)
  const gradeReady = !isEnglish || isHighSchoolGrade(displayedGrade)
  const busy = submitting || pdf.busy

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape' && !busy) {
        closedRef.current = true
        generationRef.current += 1
        pdf.dispose()
        onClose()
      }
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [busy, onClose, pdf])
  const modeReady = mode === 'zjw'
    ? zjwQuestionAvailable(zjwOption) && (displayedEdition === 'student' || zjwOption?.cookie_available === true)
    : mineruRegionAvailable(regionOption)
  const canSubmit = modeReady && gradeReady && (mode === 'zjw'
    ? acceptedZjw === null && classification.acceptedUrls.length > 0 && classification.invalidCount === 0
    : pdf.canSubmit)

  const notifyPdfImported = async (summary: PdfBatchSummary) => {
    const generation = generationRef.current
    const single = (pdf.submission?.count ?? pdf.items.length) === 1
    const result = summary.results[0]
    await onImported(single && result ? { kind: 'pdf', result } : { kind: 'pdf-batch', ...summary })
    if (mountedRef.current && !closedRef.current && generation === generationRef.current
      && single && result && summary.failedCount === 0 && summary.cancelledCount === 0) {
      closeDialog()
    }
  }

  const notifyZjwImported = async (result: ZjwBatchDto, generation: number) => {
    try {
      await onImported({ kind: 'zjw', result })
      if (!mountedRef.current || closedRef.current || generation !== generationRef.current) return
      setUrls('')
      setAutoPaginate(true)
      setGrade('')
      setSourceEdition('annotated')
      setAcceptedZjw(null)
      closeDialog()
    } catch (error) {
      if (mountedRef.current && !closedRef.current && generation === generationRef.current) {
        setZjwRefreshError(`采集任务已提交，但列表刷新失败：${toErrorView(error).message}`)
      }
    }
  }

  const submit = async () => {
    if (!canSubmit || busy || submittingRef.current || closedRef.current) return
    setSubmitError(null)
    if (mode === 'pdf') {
      const pdfMetadata: LocalPdfMetadata = isEnglishSubject(subject)
        ? {
            paper_title: paperTitle.trim() || undefined,
            subject,
            grade,
            region: SHANGHAI_REGION,
            stage: HIGH_SCHOOL_STAGE,
            source_edition: sourceEdition,
            ...MINERU_REGION_SELECTION,
            review_mode: 'automatic',
          }
        : {
            paper_title: paperTitle.trim() || undefined,
            subject,
            source_edition: sourceEdition,
            metadata_course_scope: metadataScope,
            ...MINERU_REGION_SELECTION,
            review_mode: 'automatic',
          }
      await pdf.submit(pdfMetadata, notifyPdfImported)
      return
    }
    submittingRef.current = true
    setSubmitting(true)
    setZjwRefreshError(null)
    const generation = generationRef.current
    try {
      const zjwPayload: ZjwBatchRequest = isEnglishSubject(subject)
        ? {
            urls: classification.acceptedUrls,
            subject,
            grade,
            auto_paginate: autoPaginate,
            source_edition: sourceEdition,
            ...ZJW_QUESTION_SELECTION,
            review_mode: 'automatic',
          }
        : {
            urls: classification.acceptedUrls,
            subject,
            auto_paginate: autoPaginate,
            source_edition: sourceEdition,
            metadata_course_scope: metadataScope,
            ...ZJW_QUESTION_SELECTION,
            review_mode: 'automatic',
          }
      const result = await createZjwBatch(zjwPayload)
      if (!mountedRef.current || closedRef.current || generation !== generationRef.current) return
      setAcceptedZjw(result)
      await notifyZjwImported(result, generation)
    } catch (error) {
      if (mountedRef.current && !closedRef.current && generation === generationRef.current) {
        setSubmitError(toErrorView(error).message)
      }
    } finally {
      submittingRef.current = false
      if (mountedRef.current && generation === generationRef.current) setSubmitting(false)
    }
  }

  const refreshZjw = async () => {
    if (!acceptedZjw || submittingRef.current || closedRef.current) return
    submittingRef.current = true
    setSubmitting(true)
    setZjwRefreshError(null)
    const generation = generationRef.current
    try {
      await notifyZjwImported(acceptedZjw, generation)
    } finally {
      submittingRef.current = false
      if (mountedRef.current && generation === generationRef.current) setSubmitting(false)
    }
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/45 p-4">
      <section role="dialog" aria-modal="true" aria-labelledby={titleId} className="max-h-[92vh] w-full max-w-2xl overflow-y-auto rounded-2xl bg-white shadow-2xl">
        <header className="flex items-start justify-between gap-3 border-b border-slate-200 px-6 py-5">
          <div>
            <h2 id={titleId} className="text-xl font-semibold text-slate-950">新建导入</h2>
            <p className="mt-1 text-sm text-slate-500">支持组卷网链接、多份 PDF 或文件夹，提交后后台处理。</p>
          </div>
          <button type="button" disabled={submitting} onClick={closeDialog} className="shrink-0 whitespace-nowrap rounded-lg px-3 py-2 text-sm font-medium text-slate-600 hover:bg-slate-100 disabled:opacity-50">关闭</button>
        </header>

        <div className="space-y-5 px-6 py-5">
          <div aria-label="导入来源" className="grid grid-cols-2 rounded-lg bg-slate-100 p-1">
            <button type="button" aria-pressed={mode === 'zjw'} disabled={busy} onClick={() => setMode('zjw')} className={`rounded-md px-3 py-2 text-sm font-medium ${mode === 'zjw' ? 'bg-white text-slate-950 shadow-sm' : 'text-slate-600'}`}>组卷网链接</button>
            <button type="button" aria-pressed={mode === 'pdf'} disabled={busy} onClick={() => setMode('pdf')} className={`rounded-md px-3 py-2 text-sm font-medium ${mode === 'pdf' ? 'bg-white text-slate-950 shadow-sm' : 'text-slate-600'}`}>PDF 文件</button>
          </div>

          {mode === 'pdf' ? (
            <PdfUploadForm
              items={pdf.items}
              skippedCount={pdf.skippedCount}
              paperTitle={pdf.submission ? pdf.submission.metadata.paper_title ?? '' : paperTitle}
              subject={displayedSubject}
              grade={displayedGrade}
              disabled={busy}
              started={pdf.started}
              limits={uploadLimits}
              onFilesChange={pdf.addFiles}
              onRemoveFile={pdf.removeFile}
              onClear={() => { pdf.clear(); setPaperTitle('') }}
              onPaperTitleChange={setPaperTitle}
              onSubjectChange={updateSubject}
              onGradeChange={(value) => { setGrade(value); setSubmitError(null) }}
            />
          ) : (
            <ZjwUrlForm
              urls={urls}
              subject={subject}
              grade={grade}
              autoPaginate={autoPaginate}
              classification={classification}
              disabled={busy || acceptedZjw !== null}
              onUrlsChange={(value) => { setUrls(value); setSubmitError(null) }}
              onSubjectChange={updateSubject}
              onGradeChange={(value) => { setGrade(value); setSubmitError(null) }}
              onAutoPaginateChange={setAutoPaginate}
            />
          )}

          <fieldset disabled={busy || (mode === 'pdf' ? pdf.started : acceptedZjw !== null)} className="space-y-2">
            <legend className="mb-2 text-sm font-semibold text-slate-900">原卷版本</legend>
            <div className="flex flex-wrap gap-x-5 gap-y-2">
              <label className="flex items-center gap-2 text-sm text-slate-700"><input type="radio" name={editionName} value="student" checked={displayedEdition === 'student'} onChange={() => setSourceEdition('student')} />学生版无答案</label>
              <label className="flex items-center gap-2 text-sm text-slate-700"><input type="radio" name={editionName} value="annotated" checked={displayedEdition === 'annotated'} onChange={() => setSourceEdition('annotated')} />解析版有答案（默认）</label>
            </div>
            <p className="text-xs text-slate-500">按原文件选择；答案与解析仅转录，不自动生成。</p>
          </fieldset>

          {isEnglish ? (
            <section aria-label="发布后知识点与难度建议" className="rounded-xl border border-slate-200 bg-slate-50/70 px-3 py-2.5 text-xs leading-5 text-slate-600">
              英语暂不启用数学知识点与三维难度建议；本次导入不选择也不发送课程范围参数，入库后保留原题与原解。
            </section>
          ) : (
            <fieldset disabled={busy || (mode === 'pdf' ? pdf.started : acceptedZjw !== null)} className="space-y-2 rounded-xl border border-slate-200 p-3">
              <legend className="px-1 text-sm font-semibold text-slate-900">发布后知识点与难度建议（可选）</legend>
              <div className="flex flex-wrap gap-x-5 gap-y-2">
                <label className="flex items-center gap-2 text-sm text-slate-700"><input type="radio" name={metadataName} value="off" checked={displayedMetadataScope === null} onChange={() => setMetadataScope(null)} />不自动分析（默认）</label>
                {(metadataOption?.scopes ?? [
                  { value: 'hs_required' as const, label: '高中必修' },
                  { value: 'hs_required_plus_selective' as const, label: '高中必修＋选择性必修' },
                ]).map((scope) => (
                  <label key={scope.value} className="flex items-center gap-2 text-sm text-slate-700"><input type="radio" name={metadataName} value={scope.value} disabled={metadataOption?.available !== true} checked={displayedMetadataScope === scope.value} onChange={() => setMetadataScope(scope.value)} />{scope.label}</label>
                ))}
              </div>
              <p className="text-xs leading-5 text-slate-500">启用会新增付费模型调用；只在新正式题发布后异步生成建议，不阻断入库。知识点与难度须在题目详情人工确认；不对重复关联的旧题补跑。</p>
              {metadataOption?.available !== true ? <p className="text-xs text-amber-800">{metadataOption?.reason || '暂未取得可用的元数据分析配置；仍可选择不分析并正常导入。'}</p> : (
                <p className="text-xs text-slate-500">分析模型：{metadataOption.model_name}；定向复核模型：{metadataOption.review_model_name}。提交时冻结所选配置，重试不自动换模型。</p>
              )}
            </fieldset>
          )}

          {recognitionOptions === null && !recognitionOptionsFailed ? <p role="status" className="text-xs text-slate-500">正在读取导入流程、识别模型和导入容量…</p> : null}
          {mode === 'pdf' && recognitionOptions !== null ? <MineruRegionRoute option={regionOption} subject={displayedSubject} /> : null}
          {mode === 'zjw' && recognitionOptions !== null ? (
            <section aria-label="组卷网逐题识别" className="space-y-2 rounded-xl bg-slate-50 p-3">
              <p className="text-sm font-medium text-slate-800">
                {isEnglish ? 'AI 核对原图与文字，英语题须人工确认后入库' : '自动提取与图文核对，仅疑问需人工处理'}
              </p>
              {isEnglish ? (
                <p className="text-xs leading-5 text-slate-600">
                  AI 仅对照图文，不会替代人工入库；遇缺音频或缺少材料须人工核对。本批次选择的年级对全部试卷生效。
                </p>
              ) : null}
              {displayedEdition === 'annotated' ? (
                <p className="text-xs leading-5 text-slate-600">
                  {isEnglish
                    ? '题干、选项和答案严格核对。解析允许不影响原意的排版差异。转写有修正、发现解析配图或仍有疑点时，会尝试 AI 二审，可能产生额外费用；英语题须统一人工确认后入库。'
                    : '题干、选项和答案严格核对。解析允许不影响原意的排版差异。转写有修正、发现解析配图或仍有疑点时，会尝试 AI 二审，可能产生额外费用。二审无法确认时转人工。'}
                </p>
              ) : null}
              {!zjwQuestionAvailable(zjwOption) ? <p role="alert" className="rounded-lg bg-amber-50 p-2 text-sm text-amber-900">{zjwOption?.reason || '逐题流程、主识别模型或独立审核模型尚未就绪。'} 暂不能提交；整卷流程已弃用，不会自动回退或改用其他审核模型。</p> : null}
              {sourceEdition === 'annotated' && !zjwOption?.cookie_available ? <p role="alert" className="rounded-lg border border-amber-300 bg-amber-50 p-3 text-sm text-amber-900">解析版需要登录态，请先在服务器配置本账号的 Cookie 文件。</p> : null}
              <details className="text-xs leading-5 text-slate-600">
                <summary className="cursor-pointer py-1 font-medium">流程与责任说明</summary>
                <div className="mt-2 space-y-1">
                  {isEnglish ? (
                    <>
                      <p>来源逐题图片 → 主视觉模型识别 → AI 仅对照原图与文字核对；英语题不会自动通过，须全部经人工确认后入库。</p>
                      <p>{sourceEdition === 'student'
                        ? '学生版不生成整卷 PDF，不使用 MinerU、裁剪或规则字段组装。'
                        : '解析版只将已封存的答案与解析原图发送给 MinerU 定位配图，再由系统从原图裁剪。'}</p>
                      <p>本批次选择的年级对全部试卷生效；如存在缺音频、缺少材料或图文疑点，须人工核对。不解题、不生成答案或解析，原图没有答案或解析时可正常留空，发布仍遵守已有门禁。</p>
                    </>
                  ) : (
                    <>
                      <p>来源逐题图片 → 主视觉模型识别 → AI 仅图文核对。正常题目自动通过，仅疑问进入人工队列。</p>
                      <p>{sourceEdition === 'student'
                        ? '学生版不生成整卷 PDF，不使用 MinerU、裁剪或规则字段组装。'
                        : '解析版只将已封存的答案与解析原图发送给 MinerU 定位配图，再由系统从原图裁剪。'}</p>
                      <p>不解题、不判断数学正确性、不生成答案或解析；原图没有答案或解析时可正常留空。自动审核不保证绝对正确，发布仍遵守已有门禁。</p>
                    </>
                  )}
                  {zjwOption?.model_name ? <p>主识别模型：{zjwOption.model_name}</p> : null}
                  {zjwOption?.review_model_name ? <p>审核模型：{zjwOption.review_model_name}</p> : null}
                  <p>{sourceEdition === 'student' ? '学生版不主动获取来源答案解析；缺省内容保持留空，不自动生成。' : zjwOption?.cookie_available ? '已配置登录态；实际访问权限以采集结果为准。' : '未配置登录态，解析版暂不能提交。'}</p>
                </div>
              </details>
            </section>
          ) : null}
          {recognitionOptionsFailed || (mode === 'pdf' && recognitionOptions !== null && !uploadLimits) ? (
            <div role="alert" className="flex items-center justify-between gap-3 rounded-lg bg-amber-50 p-3 text-sm text-amber-900">
              <span>{recognitionOptionsFailed ? '读取导入流程配置失败，无法确认当前导入流程与容量，暂不能提交。' : '无法确认当前导入容量，暂不能提交。'}</span>
              <button type="button" disabled={busy} onClick={() => { setRecognitionOptions(null); setRecognitionOptionsFailed(false); setOptionsAttempt((value) => value + 1) }} className="shrink-0 rounded border border-amber-300 px-3 py-1">重新读取配置</button>
            </div>
          ) : null}

          {submitError ? <p role="alert" className="rounded-lg bg-red-50 px-3 py-2 text-sm text-red-700">{submitError}</p> : null}
          {mode === 'pdf' && pdf.progress ? (
            <div role="status" aria-label="上传进度" className="space-y-2">
              <p className="break-all text-sm font-medium text-slate-800">当前 {pdf.progress.current}/{pdf.progress.total} · {pdf.progress.fileName}</p>
              <p className="text-xs text-slate-600">{pdf.progress.percent === 100 ? '文件已传输，正在检查页数与页面容量；通过后才创建任务' : `正在上传 PDF${pdf.progress.percent === null ? '…' : ` · ${pdf.progress.percent}%`}`}</p>
              {pdf.progress.percent !== null ? <progress aria-label="当前文件传输进度" value={pdf.progress.percent} max={100} className="h-2 w-full accent-indigo-600" /> : null}
            </div>
          ) : null}
          {mode === 'pdf' && pdf.started ? (
            <div role="status" className="space-y-1 rounded-lg bg-slate-50 px-3 py-2 text-sm text-slate-700">
              <p>本批 {pdf.summary.totalCount} 份：新建 {pdf.summary.successCount} · 重复 {pdf.summary.duplicateCount} · 失败 {pdf.summary.failedCount} · 取消 {pdf.summary.cancelledCount}</p>
              <p className="text-xs text-slate-500">已接纳的任务会在后台继续处理；取消上传或关闭不会撤销这些任务。</p>
            </div>
          ) : null}
          {mode === 'pdf' && pdf.refreshError ? (
            <div role="alert" className="space-y-2 rounded-lg bg-amber-50 p-3 text-sm text-amber-900">
              <p>{pdf.refreshError}</p>
              <button type="button" disabled={busy} onClick={() => void pdf.refresh(notifyPdfImported)} className="rounded border border-amber-300 px-3 py-1 disabled:opacity-50">重新刷新列表</button>
            </div>
          ) : null}
          {mode === 'zjw' && zjwRefreshError ? (
            <div role="alert" className="space-y-2 rounded-lg bg-amber-50 p-3 text-sm text-amber-900"><p>{zjwRefreshError}</p><button type="button" disabled={busy} onClick={() => void refreshZjw()} className="rounded border border-amber-300 px-3 py-1">重新刷新列表</button></div>
          ) : null}
        </div>

        <footer className="flex flex-wrap justify-end gap-3 border-t border-slate-200 px-6 py-4">
          {mode === 'pdf' && pdf.running ? <button type="button" onClick={pdf.cancel} className="rounded-lg border border-red-300 px-4 py-2 text-sm font-medium text-red-700 hover:bg-red-50">取消上传</button> : null}
          <button type="button" disabled={submitting} onClick={closeDialog} className="rounded-lg border border-slate-300 px-4 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50">{mode === 'pdf' && pdf.started && !pdf.busy ? '完成' : '返回'}</button>
          <button type="button" disabled={!canSubmit || busy} onClick={() => void submit()} className="rounded-lg bg-slate-950 px-4 py-2 text-sm font-medium text-white hover:bg-slate-800 disabled:cursor-not-allowed disabled:opacity-50">
            {pdf.refreshing ? '刷新列表中…' : busy ? '提交中' : mode === 'pdf' && pdf.started ? '重试失败文件' : '开始导入'}
          </button>
        </footer>
      </section>
    </div>
  )
}

function lastSubject() {
  if (typeof window === 'undefined') return 'math'
  try {
    return normalizeSubjectParam(localStorage.getItem('question-bank:last-subject')) ?? 'math'
  } catch {
    return 'math'
  }
}
