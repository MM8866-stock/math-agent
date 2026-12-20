// PDF 文件/文件夹选择、逐项提交状态与本地容量提示。
'use client'

import { FileText, FolderOpen, UploadCloud, X } from 'lucide-react'
import { useRef, useState } from 'react'

import type { PdfUploadLimitsDto } from '@/lib/api'
import {
  HIGH_SCHOOL_GRADE_OPTIONS,
  isHighSchoolGrade,
  isShanghaiRolloutSubject,
  shanghaiRolloutLabel,
  SUBJECT_OPTIONS,
} from '@/lib/subjects'
import { pdfFileIssue } from './pdfUploadPolicy'
import type { PdfBatchItem, PdfBatchStatus } from './usePdfBatchUpload'

interface PdfUploadFormProps {
  items: readonly PdfBatchItem[]
  skippedCount: number
  paperTitle: string
  subject: string
  grade?: string
  disabled: boolean
  started: boolean
  limits: PdfUploadLimitsDto | null
  onFilesChange: (files: readonly File[]) => void
  onRemoveFile: (id: string) => void
  onClear: () => void
  onPaperTitleChange: (value: string) => void
  onSubjectChange: (value: string) => void
  onGradeChange?: (value: string) => void
}

const STATUS_LABELS: Record<PdfBatchStatus, string> = {
  pending: '待处理',
  uploading: '上传 / 预检中',
  success: '已新建任务',
  duplicate: '重复，未新建',
  failed: '失败',
  cancelled: '已取消',
}

export function PdfUploadForm({
  items, skippedCount, paperTitle, subject, grade = '', disabled, started, limits,
  onFilesChange, onRemoveFile, onClear, onPaperTitleChange, onSubjectChange, onGradeChange,
}: PdfUploadFormProps) {
  const [isDragging, setIsDragging] = useState(false)
  const fileInputRef = useRef<HTMLInputElement | null>(null)
  const folderInputRef = useRef<HTMLInputElement | null>(null)
  const selectionDisabled = disabled || started
  const shanghaiRollout = isShanghaiRolloutSubject(subject)
  const rolloutTitle = shanghaiRolloutLabel(subject)

  return (
    <div className="space-y-4">
      <div
        onDragOver={(event) => {
          event.preventDefault()
          if (!selectionDisabled) setIsDragging(true)
        }}
        onDragLeave={(event) => {
          event.preventDefault()
          setIsDragging(false)
        }}
        onDrop={(event) => {
          event.preventDefault()
          setIsDragging(false)
          if (!selectionDisabled) onFilesChange(Array.from(event.dataTransfer.files))
        }}
        className={`rounded-xl border-2 border-dashed p-5 text-center ${isDragging ? 'border-indigo-500 bg-indigo-50' : 'border-slate-300 bg-slate-50'} ${selectionDisabled ? 'opacity-60' : ''}`}
      >
        <UploadCloud aria-hidden="true" className="mx-auto mb-3 size-7 text-indigo-600" />
        <div className="flex flex-wrap justify-center gap-3">
          <button type="button" disabled={selectionDisabled} onClick={() => fileInputRef.current?.click()} className="rounded-lg bg-indigo-600 px-4 py-2 text-sm font-medium text-white hover:bg-indigo-700 disabled:cursor-not-allowed">
            选择 PDF 文件
          </button>
          <button type="button" disabled={selectionDisabled} onClick={() => folderInputRef.current?.click()} className="inline-flex items-center gap-2 rounded-lg border border-slate-300 bg-white px-4 py-2 text-sm font-medium text-slate-800 hover:bg-slate-100 disabled:cursor-not-allowed">
            <FolderOpen aria-hidden="true" className="size-4" />选择文件夹
          </button>
        </div>
        <p className="mt-3 text-xs text-slate-500">支持多选或拖放多个 PDF；选择文件夹会包含子目录，仅导入 PDF。</p>
        <input ref={fileInputRef} type="file" multiple accept=".pdf,application/pdf" aria-label="选择 PDF 文件" disabled={selectionDisabled} className="sr-only" onChange={(event) => {
          onFilesChange(Array.from(event.target.files ?? []))
          event.target.value = ''
        }} />
        <input ref={(element) => {
          folderInputRef.current = element
          element?.setAttribute('webkitdirectory', '')
        }} type="file" multiple accept=".pdf,application/pdf" aria-label="选择文件夹" disabled={selectionDisabled} className="sr-only" onChange={(event) => {
          onFilesChange(Array.from(event.target.files ?? []))
          event.target.value = ''
        }} />
      </div>
      {skippedCount > 0 ? <p role="status" className="text-sm text-amber-800">已略过 {skippedCount} 个非 PDF 文件，仅支持 PDF。</p> : null}
      {items.length > 0 ? (
        <section aria-label="已选 PDF 清单" className="overflow-hidden rounded-xl border border-slate-200">
          <div className="flex items-center justify-between gap-3 bg-slate-50 px-3 py-2 text-sm">
            <p className="font-medium text-slate-800">已选 {items.length} 份 PDF · {formatBytes(items.reduce((total, item) => total + item.file.size, 0))}</p>
            <button type="button" disabled={disabled} onClick={onClear} className="rounded px-2 py-1 text-slate-600 hover:bg-slate-200 disabled:opacity-50">清空</button>
          </div>
          <ul className="max-h-60 divide-y divide-slate-100 overflow-y-auto">
            {items.map((item) => {
              const issue = item.error ?? (item.status === 'success' || item.status === 'duplicate' ? null : pdfFileIssue(item.file, limits))
              return (
                <li key={item.id} className="flex items-start gap-3 px-3 py-3 text-sm">
                  <FileText aria-hidden="true" className="mt-0.5 size-4 shrink-0 text-indigo-600" />
                  <div className="min-w-0 flex-1">
                    <p className="break-all font-medium text-slate-900">{item.displayName}</p>
                    <p className="mt-0.5 text-xs text-slate-600">{formatBytes(item.file.size)} · {STATUS_LABELS[item.status]}</p>
                    {issue ? <p className="mt-1 text-xs text-red-700">{issue}</p> : null}
                  </div>
                  <button type="button" disabled={disabled} onClick={() => onRemoveFile(item.id)} aria-label={`移除 ${item.displayName}`} className="rounded p-1 text-slate-500 hover:bg-slate-100 disabled:opacity-50"><X aria-hidden="true" className="size-4" /></button>
                </li>
              )
            })}
          </ul>
        </section>
      ) : null}
      {items.length === 1 ? (
        <label className="grid gap-1.5 text-sm font-medium text-slate-700">
          试卷标题（可选）
          <input value={paperTitle} disabled={selectionDisabled} onChange={(event) => onPaperTitleChange(event.target.value)} placeholder="默认使用文件名（不含 .pdf）" className="rounded-lg border border-slate-300 px-3 py-2 font-normal text-slate-900" />
        </label>
      ) : items.length > 1 ? <p className="text-xs text-slate-500">每份试卷默认使用各自文件名作为标题。</p> : null}
      <div className={shanghaiRollout ? 'grid gap-3 sm:grid-cols-2' : ''}>
        <label className="grid gap-1.5 text-sm font-medium text-slate-700">
          学科{items.length > 1 ? '（应用于全部文件）' : ''}
          <select value={subject} disabled={selectionDisabled} onChange={(event) => onSubjectChange(event.target.value)} className="rounded-lg border border-slate-300 px-3 py-2 font-normal text-slate-900 disabled:bg-slate-50">
            {SUBJECT_OPTIONS.map((option) => (
              <option key={option.value} value={option.value}>{option.label}</option>
            ))}
          </select>
        </label>
        {shanghaiRollout ? (
          <label className="grid gap-1.5 text-sm font-medium text-slate-700">
            年级（必选）{items.length > 1 ? '（应用于全部文件）' : ''}
            <select
              value={grade}
              required
              aria-required="true"
              disabled={selectionDisabled}
              onChange={(event) => onGradeChange?.(event.target.value)}
              className="rounded-lg border border-slate-300 px-3 py-2 font-normal text-slate-900 disabled:bg-slate-50"
            >
              <option value="">请选择高一、高二或高三</option>
              {HIGH_SCHOOL_GRADE_OPTIONS.map((option) => (
                <option key={option} value={option}>{option}</option>
              ))}
            </select>
          </label>
        ) : null}
      </div>
      {shanghaiRollout ? (
        <p className={`text-xs leading-5 ${!started && !isHighSchoolGrade(grade) ? 'text-amber-800' : 'text-slate-500'}`}>
          {rolloutTitle}导入固定附带地区「上海」与学段「高中」；{!started && !isHighSchoolGrade(grade) ? '请先明确选择高一、高二或高三后再开始导入。' : '已按所选年级准备提交。'}
        </p>
      ) : null}
      {started ? (
        <p className="text-xs text-slate-500">
          {shanghaiRollout
            ? '本批次学科、年级、地区、学段、原卷版本与标题已固定；重试沿用该配置，清空后可重新选择。'
            : '本批次学科、原卷版本与标题已固定；清空后可重新选择。'}
        </p>
      ) : null}
      <details className="text-xs leading-5 text-slate-500">
        <summary className="cursor-pointer rounded py-1 font-medium text-slate-700">文件限制与预检说明</summary>
        {limits ? <div className="mt-2 space-y-1">
          <p>每份 PDF 最大 {limits.max_file_bytes / 1024 / 1024} MiB、最多 {limits.max_pages} 页。上传后检查 PDF 结构、页数与页面渲染容量，通过后才创建任务；不支持加密或损坏文件。</p>
          <p>页面渲染上限 {limits.max_render_pixels.toLocaleString()} 像素；裁图 {limits.crop_dpi} DPI，页面预览 {limits.page_preview_dpi} DPI。单张图片最多 {limits.max_asset_bytes / 1024 / 1024} MiB，每题裁图累计最多 {limits.max_question_image_bytes / 1024 / 1024} MiB，实际用量取决于框选范围。</p>
          <p>整卷定位最多 {limits.max_questions} 题、{limits.max_layout_blocks} 个内容块、{limits.max_layout_input_chars.toLocaleString()} 字符；题数与块数在解析后确认，本地检查不代表后续处理必然成功。</p>
        </div> : <p className="mt-2">导入容量未就绪，暂不能提交。</p>}
      </details>
    </div>
  )
}

function formatBytes(bytes: number) {
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KiB`
  return `${(bytes / 1024 / 1024).toFixed(1)} MiB`
}
