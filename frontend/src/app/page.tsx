'use client'

import React, { useState, useCallback, useEffect, useMemo, useRef } from 'react'
import Link from 'next/link'
import { useDropzone } from 'react-dropzone'
import type { AxiosError } from 'axios'
import { uploadFile, getTaskStatus, getFileInfo, type FileInfo, type TaskStatus } from '@/lib/api'
import {
  ACCEPTED_DROPZONE_TYPES,
  MAX_IMPORT_FILE_SIZE,
  buildImportTree,
  formatFileSize,
  getImportFilesFromEvent,
  isSupportedImportFile,
  pathForFile,
  type ImportTreeNode,
  type UploadState,
} from '@/lib/import-workspace'

type ApiErrorResponse = { error?: { message?: string } }

type UploadEntry = {
  id: string
  file: File
  path: string
  uploadState: UploadState
  fileInfo?: FileInfo
  taskStatus?: TaskStatus
  error?: string
  taskId?: string
}

function TreeView({ node, level = 0, collapsed, onToggle, onUpload, onApprove }: {
  node: ImportTreeNode<UploadEntry>
  level?: number
  collapsed: Set<string>
  onToggle: (path: string) => void
  onUpload: (id: string) => void
  onApprove: (id: string) => void
}) {
  if (node.type === 'file' && node.entry) {
    const entry = node.entry
    const progress = Math.round((entry.taskStatus?.progress ?? (entry.uploadState === 'done' || entry.uploadState === 'approved' ? 1 : 0)) * 100)
    return (
      <div className="rounded-xl border bg-white p-3 shadow-sm" style={{ marginLeft: level * 16 }}>
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="min-w-0">
            <p className="truncate font-medium text-gray-900">📄 {node.name}</p>
            <p className="truncate text-xs text-gray-500">{entry.path} · {formatFileSize(entry.file.size)}</p>
          </div>
          <div className="flex items-center gap-2">
            <span className="rounded-full bg-gray-100 px-2 py-1 text-xs text-gray-600">{entry.uploadState}</span>
            {entry.uploadState === 'idle' && <button onClick={() => onUpload(entry.id)} className="rounded-lg bg-blue-600 px-3 py-1.5 text-sm text-white hover:bg-blue-700">上传</button>}
            {entry.uploadState === 'done' && <button onClick={() => onApprove(entry.id)} className="rounded-lg bg-emerald-600 px-3 py-1.5 text-sm text-white hover:bg-emerald-700">审批</button>}
            {entry.fileInfo?.file_id && <Link href={`/review?file_id=${entry.fileInfo.file_id}`} className="rounded-lg border px-3 py-1.5 text-sm text-blue-700 hover:bg-blue-50">审核</Link>}
          </div>
        </div>
        {(entry.uploadState === 'uploading' || entry.uploadState === 'polling' || entry.uploadState === 'done' || entry.uploadState === 'approved') && (
          <div className="mt-3">
            <div className="h-2 overflow-hidden rounded-full bg-gray-100"><div className="h-full rounded-full bg-blue-600 transition-all" style={{ width: `${progress}%` }} /></div>
            <p className="mt-1 text-xs text-gray-500">阶段：{entry.taskStatus?.stage || entry.fileInfo?.parse_status || '-'} · 进度：{progress}%</p>
          </div>
        )}
        {entry.fileInfo && <p className="mt-2 text-xs text-gray-500">草稿 {entry.fileInfo.draft_count} 题，低置信 {entry.fileInfo.low_confidence_count} 题</p>}
        {entry.error && <p className="mt-2 text-sm text-red-600">{entry.error}</p>}
      </div>
    )
  }

  const isCollapsed = collapsed.has(node.path)
  return (
    <div className="space-y-2" style={{ marginLeft: level * 12 }}>
      {node.path && (
        <button onClick={() => onToggle(node.path)} className="flex w-full items-center justify-between rounded-xl bg-slate-100 px-3 py-2 text-left font-medium text-slate-800 hover:bg-slate-200">
          <span>{isCollapsed ? '▶' : '▼'} 📁 {node.name}</span>
          <span className="text-xs text-slate-500">{node.children.length} 项</span>
        </button>
      )}
      {!isCollapsed && node.children.map((child) => <TreeView key={`${child.type}-${child.path}`} node={child} level={node.path ? level + 1 : level} collapsed={collapsed} onToggle={onToggle} onUpload={onUpload} onApprove={onApprove} />)}
    </div>
  )
}

export default function UploadPage() {
  const [files, setFiles] = useState<UploadEntry[]>([])
  const [collapsed, setCollapsed] = useState<Set<string>>(new Set())
  const [toast, setToast] = useState('')
  const folderInputRef = useRef<HTMLInputElement>(null)
  const pollRefs = useRef<Map<string, NodeJS.Timeout>>(new Map())

  const addFiles = useCallback((acceptedFiles: File[]) => {
    const incoming = acceptedFiles.filter(isSupportedImportFile).map((file) => ({
      id: `${pathForFile(file)}-${file.size}-${file.lastModified}-${crypto.randomUUID()}`,
      file,
      path: pathForFile(file),
      uploadState: 'idle' as const,
    }))
    setFiles((prev) => {
      const seen = new Set(prev.map((entry) => `${entry.path}-${entry.file.size}`))
      return [...prev, ...incoming.filter((entry) => !seen.has(`${entry.path}-${entry.file.size}`))]
    })
  }, [])

  const onDrop = useCallback((acceptedFiles: File[]) => addFiles(acceptedFiles), [addFiles])
  const { getRootProps, getInputProps, isDragActive, fileRejections } = useDropzone({ onDrop, getFilesFromEvent: getImportFilesFromEvent, accept: ACCEPTED_DROPZONE_TYPES, maxSize: MAX_IMPORT_FILE_SIZE, noClick: false })

  const stats = useMemo(() => ({
    total: files.length,
    done: files.filter((f) => f.uploadState === 'done' || f.uploadState === 'approved').length,
    approved: files.filter((f) => f.uploadState === 'approved').length,
    size: files.reduce((sum, f) => sum + f.file.size, 0),
  }), [files])
  const tree = useMemo(() => buildImportTree(files), [files])

  const patchEntry = (id: string, patch: Partial<UploadEntry>) => setFiles((prev) => prev.map((entry) => entry.id === id ? { ...entry, ...patch } : entry))

  const startPolling = useCallback((id: string, taskId: string, fileId: string) => {
    const interval = setInterval(async () => {
      try {
        const status = await getTaskStatus(taskId)
        patchEntry(id, { taskStatus: status })
        if (status.status === 'succeeded' || status.status === 'failed') {
          clearInterval(interval)
          pollRefs.current.delete(taskId)
          const info = await getFileInfo(fileId)
          patchEntry(id, { uploadState: status.status === 'failed' ? 'error' : 'done', fileInfo: info, error: status.status === 'failed' ? '解析任务失败' : undefined })
        }
      } catch {
        // keep polling through transient backend hiccups
      }
    }, 3000)
    pollRefs.current.set(taskId, interval)
  }, [])

  const handleUpload = useCallback(async (id: string) => {
    const entry = files.find((item) => item.id === id)
    if (!entry) return
    patchEntry(id, { uploadState: 'uploading', error: undefined })
    try {
      const result = await uploadFile(entry.file, { source_path: entry.path })
      patchEntry(id, { uploadState: 'polling', taskId: result.task_id, fileInfo: { file_id: result.file_id, filename: entry.file.name, file_type: '', parse_status: result.parse_status, draft_count: 0, low_confidence_count: 0, created_at: '', updated_at: '' } })
      startPolling(id, result.task_id, result.file_id)
    } catch (err) {
      const error = err as AxiosError<ApiErrorResponse>
      patchEntry(id, { uploadState: 'error', error: error.response?.data?.error?.message || error.message })
    }
  }, [files, startPolling])

  const uploadAll = () => files.filter((entry) => entry.uploadState === 'idle' || entry.uploadState === 'error').forEach((entry) => void handleUpload(entry.id))
  const approveEntry = (id: string) => patchEntry(id, { uploadState: 'approved' })
  const approveAll = () => {
    setFiles((prev) => prev.map((entry) => entry.uploadState === 'done' ? { ...entry, uploadState: 'approved' } : entry))
    setToast('已一键审批所有解析完成的文件，可继续进入草稿审核进行精修。')
  }

  useEffect(() => {
    const pollIntervals = pollRefs.current
    return () => pollIntervals.forEach((interval) => clearInterval(interval))
  }, [])

  return (
    <main className="min-h-screen bg-gradient-to-br from-slate-50 via-white to-blue-50 p-8">
      <div className="mx-auto max-w-7xl space-y-8">
        <header className="flex flex-wrap items-center justify-between gap-4">
          <div>
            <p className="text-sm font-semibold text-blue-600">Frontend Enhancement Lab</p>
            <h1 className="text-3xl font-bold text-slate-950">题库 MVP — 文件上传</h1>
            <p className="mt-2 text-slate-600">支持多文件、文件夹以及文件夹内嵌文件夹的循环导入，导入后以可折叠目录树预览。</p>
          </div>
          <nav className="flex gap-3 text-sm"><Link href="/questions" className="rounded-full border bg-white px-4 py-2 text-blue-700 hover:bg-blue-50">浏览题库</Link><Link href="/review?file_id=file-001" className="rounded-full border bg-white px-4 py-2 text-slate-700 hover:bg-slate-50">审核示例</Link></nav>
        </header>

        <section className="grid gap-4 md:grid-cols-4">
          {[['待处理文件', stats.total], ['完成导入', stats.done], ['已审批', stats.approved], ['总大小', formatFileSize(stats.size)]].map(([label, value]) => <div key={label} className="rounded-2xl border bg-white p-5 shadow-sm"><p className="text-sm text-slate-500">{label}</p><p className="mt-2 text-2xl font-bold text-slate-900">{value}</p></div>)}
        </section>

        <section className="grid gap-6 lg:grid-cols-[1.1fr_0.9fr]">
          <div className="rounded-3xl border bg-white p-6 shadow-sm">
            <div {...getRootProps()} className={`cursor-pointer rounded-3xl border-2 border-dashed p-12 text-center transition ${isDragActive ? 'border-blue-500 bg-blue-50' : 'border-slate-300 hover:border-blue-400 hover:bg-blue-50/40'}`}>
              <input {...getInputProps()} />
              <div className="mx-auto mb-4 flex h-16 w-16 items-center justify-center rounded-2xl bg-blue-100 text-3xl">📚</div>
              <p className="text-lg font-semibold text-slate-900">拖拽文件/文件夹到此处，或点击选择文件</p>
              <p className="mt-2 text-sm text-slate-500">支持 PDF, DOCX, PNG, JPG, WebP（最大 100MB）；拖拽目录时会递归读取所有子文件夹。</p>
            </div>
            <div className="mt-4 flex flex-wrap gap-3">
              <button onClick={() => folderInputRef.current?.click()} className="rounded-xl border px-4 py-2 text-sm font-medium hover:bg-slate-50">选择整个文件夹</button>
              <button onClick={uploadAll} disabled={!files.some((f) => f.uploadState === 'idle' || f.uploadState === 'error')} className="rounded-xl bg-blue-600 px-4 py-2 text-sm font-medium text-white hover:bg-blue-700 disabled:opacity-40">一键上传待处理</button>
              <button onClick={approveAll} disabled={!files.some((f) => f.uploadState === 'done')} className="rounded-xl bg-emerald-600 px-4 py-2 text-sm font-medium text-white hover:bg-emerald-700 disabled:opacity-40">一键审批完成项</button>
              <button onClick={() => setFiles([])} className="rounded-xl border px-4 py-2 text-sm font-medium text-red-600 hover:bg-red-50">清空</button>
              <input ref={folderInputRef} type="file" multiple className="hidden" {...{ webkitdirectory: '', directory: '' }} onChange={(event) => { addFiles(Array.from(event.target.files || [])); event.target.value = '' }} />
            </div>
            {fileRejections.length > 0 && <div className="mt-3 rounded-xl bg-red-50 p-3 text-sm text-red-700">{fileRejections.length} 个文件因类型或大小限制被拒绝。</div>}
            {toast && <div className="mt-3 rounded-xl bg-emerald-50 p-3 text-sm text-emerald-700">{toast}</div>}
          </div>

          <aside className="rounded-3xl border bg-slate-950 p-6 text-white shadow-sm">
            <h2 className="text-xl font-semibold">交互增强</h2>
            <ul className="mt-4 space-y-3 text-sm text-slate-200">
              <li>✅ 递归目录导入：支持文件夹里的文件夹。</li>
              <li>✅ 折叠式目录预览：按真实路径还原层级。</li>
              <li>✅ 批量动作：一键上传、一键审批、快速进入审核。</li>
              <li>✅ 任务进度联动：轮询解析状态并展示低置信题量。</li>
            </ul>
          </aside>
        </section>

        {files.length > 0 && <section className="rounded-3xl border bg-white p-6 shadow-sm"><div className="mb-4 flex items-center justify-between"><h2 className="text-xl font-semibold text-slate-900">导入预览</h2><button onClick={() => setCollapsed(new Set())} className="text-sm text-blue-700 hover:underline">全部展开</button></div><TreeView node={tree} collapsed={collapsed} onToggle={(path) => setCollapsed((prev) => { const next = new Set(prev); if (next.has(path)) next.delete(path); else next.add(path); return next })} onUpload={handleUpload} onApprove={approveEntry} /></section>}
      </div>
    </main>
  )
}
