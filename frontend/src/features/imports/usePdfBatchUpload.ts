'use client'

import { useCallback, useEffect, useRef, useState } from 'react'

import { uploadPdf } from '@/lib/api'
import type { FileImportDto, LocalPdfMetadata, PdfUploadLimitsDto } from '@/lib/api'
import { toErrorView } from '@/lib/view-models/errors'
import { pdfFileIssue } from './pdfUploadPolicy'

export type PdfBatchStatus = 'pending' | 'uploading' | 'success' | 'duplicate' | 'failed' | 'cancelled'

export interface PdfBatchItem {
  id: string
  file: File
  /** 浏览器提供的相对路径仅用于清单显示，不传给上传接口。 */
  displayName: string
  status: PdfBatchStatus
  error: string | null
  result?: FileImportDto
}

export interface PdfBatchSummary {
  results: FileImportDto[]
  totalCount: number
  successCount: number
  duplicateCount: number
  failedCount: number
  cancelledCount: number
}

export interface PdfBatchProgress {
  current: number
  total: number
  fileName: string
  percent: number | null
}

type ImportedCallback = (summary: PdfBatchSummary) => void | Promise<void>

export function summarizePdfBatch(items: readonly PdfBatchItem[]): PdfBatchSummary {
  return {
    results: items.flatMap((item) => item.result ? [item.result] : []),
    totalCount: items.length,
    successCount: items.filter((item) => item.status === 'success').length,
    duplicateCount: items.filter((item) => item.status === 'duplicate').length,
    failedCount: items.filter((item) => item.status === 'failed').length,
    cancelledCount: items.filter((item) => item.status === 'cancelled').length,
  }
}

function retryable(item: PdfBatchItem) {
  return item.status === 'pending' || item.status === 'failed' || item.status === 'cancelled'
}

/** 只串行复用单文件接口；成功表示服务端已接纳，不表示后台解析已结束。 */
export function usePdfBatchUpload(limits: PdfUploadLimitsDto | null) {
  const [items, setItems] = useState<PdfBatchItem[]>([])
  const itemsRef = useRef<PdfBatchItem[]>([])
  const [skippedCount, setSkippedCount] = useState(0)
  const [submission, setSubmission] = useState<{ metadata: LocalPdfMetadata; count: number } | null>(null)
  const [running, setRunning] = useState(false)
  const [refreshing, setRefreshing] = useState(false)
  const [refreshError, setRefreshError] = useState<string | null>(null)
  const [progress, setProgress] = useState<PdfBatchProgress | null>(null)
  const mountedRef = useRef(false)
  const disposedRef = useRef(false)
  const generationRef = useRef(0)
  const nextIdRef = useRef(0)
  const busyRef = useRef(false)
  const stopRef = useRef(false)
  const controllerRef = useRef<AbortController | null>(null)
  const metadataRef = useRef<LocalPdfMetadata | null>(null)

  useEffect(() => {
    mountedRef.current = true
    return () => {
      mountedRef.current = false
      generationRef.current += 1
      stopRef.current = true
      controllerRef.current?.abort()
    }
  }, [])

  const updateItems = useCallback((update: (current: PdfBatchItem[]) => PdfBatchItem[]) => {
    const next = update(itemsRef.current)
    itemsRef.current = next
    setItems(next)
    return next
  }, [])

  const addFiles = (files: readonly File[]) => {
    if (!mountedRef.current || disposedRef.current || busyRef.current || metadataRef.current) return
    const pdfs = files.filter((file) => file.name.toLowerCase().endsWith('.pdf')
      && (file.type === '' || file.type === 'application/pdf'))
    setSkippedCount((count) => count + files.length - pdfs.length)
    // 不按文件名、路径、体积或像素去重；内容去重由服务端 hash 判定。
    updateItems((current) => [...current, ...pdfs.map((file): PdfBatchItem => ({
      id: `pdf-${++nextIdRef.current}`,
      file,
      displayName: file.webkitRelativePath || file.name,
      status: 'pending',
      error: null,
    }))])
  }

  const clear = () => {
    if (!mountedRef.current || disposedRef.current || busyRef.current) return
    generationRef.current += 1
    updateItems(() => [])
    metadataRef.current = null
    setSubmission(null)
    setSkippedCount(0)
    setRefreshError(null)
    setProgress(null)
  }

  const removeFile = (id: string) => {
    if (!mountedRef.current || disposedRef.current || busyRef.current) return
    if (itemsRef.current.length === 1 && itemsRef.current[0].id === id) {
      clear()
      return
    }
    updateItems((current) => current.filter((item) => item.id !== id))
  }

  const cancel = () => {
    stopRef.current = true
    controllerRef.current?.abort()
  }

  /** 关闭时立即使本轮回调失效；不撤销已被服务端接纳的后台任务。 */
  const dispose = () => {
    disposedRef.current = true
    generationRef.current += 1
    cancel()
  }

  const notify = async (onImported: ImportedCallback, generation: number) => {
    if (!mountedRef.current || generation !== generationRef.current) return false
    setRefreshing(true)
    setRefreshError(null)
    try {
      await onImported(summarizePdfBatch(itemsRef.current))
      return mountedRef.current && generation === generationRef.current
    } catch (error) {
      if (mountedRef.current && generation === generationRef.current) {
        setRefreshError(`文件提交结果已保留，但列表刷新失败：${toErrorView(error).message}`)
      }
      return false
    } finally {
      if (mountedRef.current && generation === generationRef.current) setRefreshing(false)
    }
  }

  const refresh = async (onImported: ImportedCallback) => {
    if (!mountedRef.current || disposedRef.current || busyRef.current || !itemsRef.current.some((item) => item.result)) return false
    busyRef.current = true
    const generation = generationRef.current
    try {
      return await notify(onImported, generation)
    } finally {
      if (generation === generationRef.current) busyRef.current = false
    }
  }

  const submit = async (metadata: LocalPdfMetadata, onImported: ImportedCallback) => {
    if (!mountedRef.current || disposedRef.current || busyRef.current || !limits) return false
    const candidates = itemsRef.current.filter(retryable)
    if (!candidates.some((item) => pdfFileIssue(item.file, limits) === null)) return false
    const generation = ++generationRef.current
    const isCurrent = () => mountedRef.current && generation === generationRef.current
    busyRef.current = true
    stopRef.current = false
    metadataRef.current ??= {
      ...metadata,
      paper_title: itemsRef.current.length === 1 ? metadata.paper_title : undefined,
    }
    const frozenMetadata = metadataRef.current
    setSubmission((current) => current ?? { metadata: frozenMetadata, count: itemsRef.current.length })
    setRunning(true)
    setRefreshError(null)
    const patch = (id: string, value: Partial<PdfBatchItem>) => {
      if (isCurrent()) updateItems((current) => current.map((item) => item.id === id ? { ...item, ...value } : item))
    }
    try {
      for (let index = 0; index < candidates.length; index += 1) {
        if (!isCurrent() || stopRef.current) break
        const item = candidates[index]
        const issue = pdfFileIssue(item.file, limits)
        if (issue) {
          patch(item.id, { status: 'failed', error: issue })
          continue
        }
        const controller = new AbortController()
        controllerRef.current = controller
        patch(item.id, { status: 'uploading', error: null })
        setProgress({ current: index + 1, total: candidates.length, fileName: item.displayName, percent: null })
        try {
          const result = await uploadPdf(item.file, frozenMetadata, {
            signal: controller.signal,
            onUploadProgress: (event) => {
              if (!isCurrent() || controller.signal.aborted || controllerRef.current !== controller) return
              const percent = event.total ? Math.min(100, Math.round(event.loaded / event.total * 100)) : null
              setProgress({ current: index + 1, total: candidates.length, fileName: item.displayName, percent })
            },
          })
          // 即使用户刚点取消，已经返回的接纳结果也必须保留。
          patch(item.id, { result, status: result.duplicate ? 'duplicate' : 'success', error: null })
        } catch (error) {
          patch(item.id, {
            status: controller.signal.aborted ? 'cancelled' : 'failed',
            error: controller.signal.aborted
              ? '上传已取消；若服务端已接纳，后台任务仍会继续。重试时由服务端检查重复。'
              : toErrorView(error).message,
          })
        } finally {
          if (controllerRef.current === controller) controllerRef.current = null
        }
      }
      if (!isCurrent()) return false
      if (stopRef.current) {
        updateItems((current) => current.map((item) => {
          if (!retryable(item) || item.status === 'failed') return item
          const issue = pdfFileIssue(item.file, limits)
          return issue
            ? { ...item, status: 'failed', error: issue }
            : { ...item, status: 'cancelled', error: item.error || '尚未上传，本轮已取消。' }
        }))
      }
      setRunning(false)
      setProgress(null)
      return itemsRef.current.some((item) => item.result) ? await notify(onImported, generation) : false
    } finally {
      if (isCurrent()) {
        busyRef.current = false
        setRunning(false)
        setProgress(null)
      }
    }
  }

  return {
    items, skippedCount, started: submission !== null, submission, running, refreshing, refreshError, progress,
    busy: running || refreshing,
    summary: summarizePdfBatch(items),
    canSubmit: limits !== null && items.some((item) => retryable(item) && pdfFileIssue(item.file, limits) === null),
    addFiles, removeFile, clear, cancel, dispose, submit, refresh,
  }
}
