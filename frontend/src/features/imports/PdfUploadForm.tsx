// 模块职责：前端业务功能模块（frontend/src/features/imports/PdfUploadForm.tsx）。

'use client'

import { FileText, UploadCloud, X } from 'lucide-react'
import { useState } from 'react'

import type { PdfUploadLimitsDto } from '@/lib/api'

interface PdfUploadFormProps {
  file: File | null
  paperTitle: string
  subject: string
  disabled: boolean
  localError: string | null
  limits?: PdfUploadLimitsDto | null
  mineruRegion?: boolean
  onFileChange: (file: File | null) => void
  onPaperTitleChange: (value: string) => void
  onSubjectChange: (value: string) => void
}

export function PdfUploadForm({
  file,
  paperTitle,
  subject,
  disabled,
  localError,
  limits = null,
  mineruRegion = false,
  onFileChange,
  onPaperTitleChange,
  onSubjectChange,
}: PdfUploadFormProps) {
  const [isDragging, setIsDragging] = useState(false)

  const handleDragOver = (e: React.DragEvent) => {
    e.preventDefault()
    if (disabled) return
    setIsDragging(true)
  }

  const handleDragLeave = (e: React.DragEvent) => {
    e.preventDefault()
    setIsDragging(false)
  }

  const handleDrop = (e: React.DragEvent) => {
    e.preventDefault()
    setIsDragging(false)
    if (disabled) return
    const droppedFile = e.dataTransfer.files?.[0]
    if (droppedFile) {
      onFileChange(droppedFile)
      if (!paperTitle) {
        onPaperTitleChange(droppedFile.name.replace(/\.pdf$/i, ''))
      }
    }
  }

  const handleFileInputChange = (nextFile: File | null) => {
    onFileChange(nextFile)
    if (nextFile && !paperTitle) {
      onPaperTitleChange(nextFile.name.replace(/\.pdf$/i, ''))
    }
  }

  return (
    <div className="space-y-4">
      <label
        onDragOver={handleDragOver}
        onDragLeave={handleDragLeave}
        onDrop={handleDrop}
        className={`group relative grid cursor-pointer gap-2 rounded-2xl border-2 border-dashed p-6 text-center text-sm transition-all duration-200 ${
          isDragging
            ? 'border-indigo-500 bg-indigo-50/60 ring-4 ring-indigo-100 scale-[1.01]'
            : 'border-slate-300 bg-slate-50/70 hover:border-indigo-300 hover:bg-slate-100/70'
        } ${disabled ? 'cursor-not-allowed opacity-60' : ''}`}
      >
        <div className="mx-auto flex size-12 items-center justify-center rounded-xl bg-white text-indigo-600 shadow-2xs group-hover:scale-105 transition-transform">
          <UploadCloud className="size-6" />
        </div>
        <span className="font-semibold text-slate-800">
          {isDragging ? '松开鼠标即可上传 PDF 文件' : '选择 PDF 文件'}
        </span>
        <span className="text-xs text-slate-500">
          {limits ? `仅限 PDF · 最大 ${limits.max_file_bytes / 1024 / 1024} MiB · 最多 ${limits.max_pages} 页` : '正在读取导入容量，暂不能提交'}
        </span>
        <input
          type="file"
          aria-label="选择 PDF 文件"
          accept=".pdf,application/pdf"
          disabled={disabled}
          className="sr-only"
          onChange={(event) => handleFileInputChange(event.target.files?.[0] || null)}
        />
      </label>
      {limits ? (
        <div className="space-y-1 text-xs leading-5 text-slate-500">
          <p>上传后先检查 PDF、页数与页面渲染容量，通过后才创建任务；不支持加密或损坏文件。</p>
          <p>裁剪不设片段数量上限；单张图片最多 {limits.max_asset_bytes / 1024 / 1024} MiB，每题裁图累计最多 {limits.max_question_image_bytes / 1024 / 1024} MiB，实际用量取决于后续框选范围。</p>
          {mineruRegion ? <p>整卷定位容量：最多 {limits.max_questions} 题、{limits.max_layout_blocks} 个内容块、{limits.max_layout_input_chars.toLocaleString()} 字符。块数和题数需解析后确认；本地预检不代表模型识别必然成功。</p> : null}
        </div>
      ) : null}
      {file ? (
        <div className="flex items-center justify-between rounded-xl border border-indigo-100 bg-indigo-50/30 p-3.5 text-sm">
          <div className="flex items-center gap-3 min-w-0">
            <span className="flex size-9 items-center justify-center rounded-lg bg-indigo-100 text-indigo-700">
              <FileText className="size-5" />
            </span>
            <div className="min-w-0">
              <p className="truncate font-medium text-slate-900">{file.name}</p>
              <p className="text-xs text-slate-500">PDF · {formatBytes(file.size)}</p>
            </div>
          </div>
          <button
            type="button"
            onClick={() => onFileChange(null)}
            disabled={disabled}
            aria-label="移除已选文件"
            className="rounded-lg p-1 text-slate-400 hover:bg-slate-200/60 hover:text-slate-600 disabled:opacity-50"
          >
            <X className="size-4" />
          </button>
        </div>
      ) : null}
      {localError ? <p role="alert" className="text-sm text-red-700">{localError}</p> : null}
      <label className="grid gap-1.5 text-sm font-medium text-slate-700">
        试卷标题（可选）
        <input
          value={paperTitle}
          disabled={disabled}
          onChange={(event) => onPaperTitleChange(event.target.value)}
          placeholder="默认使用文件名（不含 .pdf）"
          className="rounded-lg border border-slate-300 px-3 py-2 font-normal text-slate-900"
        />
      </label>
      <label className="grid gap-1.5 text-sm font-medium text-slate-700">
        学科
        <select
          value={subject}
          disabled={disabled}
          onChange={(event) => onSubjectChange(event.target.value)}
          className="rounded-lg border border-slate-300 px-3 py-2 font-normal text-slate-900"
        >
          <option value="math">数学</option>
          <option value="physics">物理</option>
          <option value="chemistry">化学</option>
        </select>
      </label>
    </div>
  )
}

function formatBytes(bytes: number) {
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`
}
