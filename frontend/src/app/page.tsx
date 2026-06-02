'use client'

import React, { useState, useCallback, useEffect, useRef } from 'react'
import Link from 'next/link'
import { useDropzone } from 'react-dropzone'
import type { AxiosError } from 'axios'
import { uploadFile, getTaskStatus, getFileInfo, type FileInfo, type TaskStatus } from '@/lib/api'

type ApiErrorResponse = {
  error?: {
    message?: string
  }
}

export default function UploadPage() {
  const [files, setFiles] = useState<Array<{
    file: File
    uploadState: 'idle' | 'uploading' | 'polling' | 'done' | 'error'
    fileInfo?: FileInfo
    taskStatus?: TaskStatus
    error?: string
    taskId?: string
  }>>([])

  const pollRefs = useRef<Map<string, NodeJS.Timeout>>(new Map())

  const onDrop = useCallback((acceptedFiles: File[]) => {
    const newFiles = acceptedFiles.map((file) => ({
      file,
      uploadState: 'idle' as const,
    }))
    setFiles((prev) => [...prev, ...newFiles])
  }, [])

  const { getRootProps, getInputProps, isDragActive } = useDropzone({
    onDrop,
    accept: {
      'application/pdf': ['.pdf'],
      'application/vnd.openxmlformats-officedocument.wordprocessingml.document': ['.docx'],
      'image/png': ['.png'],
      'image/jpeg': ['.jpg', '.jpeg'],
      'image/webp': ['.webp'],
    },
    maxSize: 100 * 1024 * 1024, // 100MB
  })

  // Upload a file
  const handleUpload = async (index: number) => {
    const entry = files[index]
    if (!entry) return

    setFiles((prev) => {
      const next = [...prev]
      next[index] = { ...next[index], uploadState: 'uploading' }
      return next
    })

    try {
      const result = await uploadFile(entry.file, {})

      setFiles((prev) => {
        const next = [...prev]
        next[index] = {
          ...next[index],
          uploadState: 'polling',
          taskId: result.task_id,
          fileInfo: { file_id: result.file_id, filename: entry.file.name, file_type: '', parse_status: result.parse_status, draft_count: 0, low_confidence_count: 0, created_at: '', updated_at: '' },
        }
        return next
      })

      // Start polling
      startPolling(index, result.task_id, result.file_id)
    } catch (err) {
      const error = err as AxiosError<ApiErrorResponse>
      setFiles((prev) => {
        const next = [...prev]
        next[index] = {
          ...next[index],
          uploadState: 'error',
          error: error.response?.data?.error?.message || error.message,
        }
        return next
      })
    }
  }

  const startPolling = (index: number, taskId: string, fileId: string) => {
    const interval = setInterval(async () => {
      try {
        const status = await getTaskStatus(taskId)
        setFiles((prev) => {
          const next = [...prev]
          next[index] = { ...next[index], taskStatus: status }
          return next
        })

        if (status.status === 'succeeded' || status.status === 'failed') {
          clearInterval(interval)
          pollRefs.current.delete(taskId)

          // Fetch final file info
          if (fileId) {
            const info = await getFileInfo(fileId)
            setFiles((prev) => {
              const next = [...prev]
              next[index] = { ...next[index], uploadState: 'done', fileInfo: info }
              return next
            })
          } else {
            setFiles((prev) => {
              const next = [...prev]
              next[index] = { ...next[index], uploadState: 'done' }
              return next
            })
          }
        }
      } catch {
        // Polling error, continue
      }
    }, 3000)

    pollRefs.current.set(taskId, interval)
  }

  // Cleanup intervals on unmount
  useEffect(() => {
    const pollIntervals = pollRefs.current
    return () => {
      pollIntervals.forEach((interval) => clearInterval(interval))
    }
  }, [])

  return (
    <div className="max-w-4xl mx-auto p-8">
      <h1 className="text-3xl font-bold mb-8">题库 MVP — 文件上传</h1>

      {/* Dropzone */}
      <div
        {...getRootProps()}
        className={`border-2 border-dashed rounded-lg p-12 text-center cursor-pointer transition-colors mb-8 ${
          isDragActive ? 'border-blue-500 bg-blue-50' : 'border-gray-300 hover:border-gray-400'
        }`}
      >
        <input {...getInputProps()} />
        {isDragActive ? (
          <p className="text-lg text-blue-600">松开鼠标上传文件...</p>
        ) : (
          <div>
            <p className="text-lg mb-2">拖拽文件到此处，或点击选择文件</p>
            <p className="text-sm text-gray-500">支持 PDF, DOCX, PNG, JPG, WebP（最大 100MB）</p>
          </div>
        )}
      </div>

      {/* File list */}
      {files.length > 0 && (
        <div className="space-y-4">
          <h2 className="text-xl font-semibold">上传文件列表</h2>
          {files.map((entry, i) => (
            <div
              key={i}
              className="border rounded-lg p-4 flex items-center justify-between"
            >
              <div className="flex-1">
                <p className="font-medium">{entry.file.name}</p>
                <p className="text-sm text-gray-500">
                  {(entry.file.size / 1024 / 1024).toFixed(2)} MB
                </p>
                {entry.taskStatus && (
                  <div className="mt-2">
                    <div className="flex items-center gap-2 text-sm">
                      <span className="text-gray-600">
                        阶段: {entry.taskStatus.stage || '-'}
                      </span>
                      <span className="text-gray-600">
                        状态: {entry.taskStatus.status}
                      </span>
                    </div>
                    <div className="w-full bg-gray-200 rounded-full h-2 mt-1">
                      <div
                        className="bg-blue-600 h-2 rounded-full transition-all"
                        style={{ width: `${entry.taskStatus.progress * 100}%` }}
                      />
                    </div>
                  </div>
                )}
                {entry.fileInfo && entry.uploadState === 'done' && (
                  <div className="mt-2 text-sm">
                    <span className={`px-2 py-0.5 rounded ${
                      entry.fileInfo.parse_status === 'review_pending'
                        ? 'bg-green-100 text-green-800'
                        : entry.fileInfo.parse_status === 'failed'
                        ? 'bg-red-100 text-red-800'
                        : 'bg-gray-100'
                    }`}>
                      {entry.fileInfo.parse_status}
                    </span>
                    <span className="ml-2 text-gray-600">
                      草稿: {entry.fileInfo.draft_count} 题
                    </span>
                    {entry.fileInfo.parse_status === 'review_pending' && (
                      <Link
                        href={`/review?file_id=${entry.fileInfo.file_id}`}
                        className="ml-4 text-blue-600 hover:underline"
                      >
                        进入审核 →
                      </Link>
                    )}
                  </div>
                )}
                {entry.error && (
                  <p className="text-sm text-red-600 mt-1">{entry.error}</p>
                )}
              </div>
              <button
                onClick={() => handleUpload(i)}
                disabled={entry.uploadState !== 'idle'}
                className={`px-4 py-2 rounded font-medium ${
                  entry.uploadState === 'idle'
                    ? 'bg-blue-600 text-white hover:bg-blue-700'
                    : 'bg-gray-300 text-gray-500 cursor-not-allowed'
                }`}
              >
                {entry.uploadState === 'idle' && '上传'}
                {entry.uploadState === 'uploading' && '上传中...'}
                {entry.uploadState === 'polling' && '解析中...'}
                {entry.uploadState === 'done' && '完成'}
                {entry.uploadState === 'error' && '重试'}
              </button>
            </div>
          ))}
        </div>
      )}
    </div>
  )
}
