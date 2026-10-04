// 模块职责：前端业务功能模块（frontend/src/features/imports/PdfUploadForm.tsx）。
/**
 * 模块职责：PDF 导入表单，负责选文件、填标题与学科并展示容量限制。
 */

'use client'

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

/** 渲染 PDF 导入表单；容量上限未就绪时提示暂不能提交。 */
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
  return (
    <div className="space-y-4">
      <label className="grid cursor-pointer gap-2 rounded-xl border border-dashed border-slate-300 bg-slate-50 p-6 text-center text-sm text-slate-600 hover:border-slate-400">
        <span className="font-medium text-slate-800">选择 PDF 文件</span>
        <span>{limits ? `仅 PDF · 最大 ${limits.max_file_bytes / 1024 / 1024} MiB · 最多 ${limits.max_pages} 页` : '正在读取导入容量，暂不能提交'}</span>
        <input
          type="file"
          aria-label="选择 PDF 文件"
          accept=".pdf,application/pdf"
          disabled={disabled}
          className="sr-only"
          onChange={(event) => onFileChange(event.target.files?.[0] || null)}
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
        <dl className="grid grid-cols-[80px_1fr] gap-2 rounded-lg border border-slate-200 p-3 text-sm">
          <dt className="text-slate-500">文件名</dt>
          <dd className="break-all text-slate-900">{file.name}</dd>
          <dt className="text-slate-500">大小</dt>
          <dd className="text-slate-900">{formatBytes(file.size)}</dd>
          <dt className="text-slate-500">类型</dt>
          <dd className="text-slate-900">PDF</dd>
        </dl>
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
