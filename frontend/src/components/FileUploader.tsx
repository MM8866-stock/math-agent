'use client'

import React, { useCallback } from 'react'
import { useDropzone } from 'react-dropzone'
import { UploadCloud } from 'lucide-react'

const ACCEPTED_TYPES = {
  // 与后端上传白名单保持一致，先让 dropzone 拦截不可解析的题源文件。
  'application/pdf': ['.pdf'],
  'application/vnd.openxmlformats-officedocument.wordprocessingml.document': ['.docx'],
  'image/png': ['.png'],
  'image/jpeg': ['.jpg', '.jpeg'],
  'image/webp': ['.webp'],
}

const MAX_SIZE = 100 * 1024 * 1024 // 100MB

interface FileUploaderProps {
  onFilesAccepted: (files: File[]) => void
  disabled?: boolean
}

/**
 * 渲染文件拖拽上传控件。
 *
 * 参数:
 * onFilesAccepted: 文件通过前端格式和大小校验后的回调。
 * disabled: 是否禁用上传入口。
 *
 * 返回:
 * 支持拖拽、点击选择和错误提示的上传区域。
 */
export default function FileUploader({ onFilesAccepted, disabled }: FileUploaderProps) {
  const onDrop = useCallback(
    (acceptedFiles: File[]) => {
      // 只把 dropzone 已通过格式/大小校验的文件交给业务上传流程。
      if (acceptedFiles.length > 0) {
        onFilesAccepted(acceptedFiles)
      }
    },
    [onFilesAccepted],
  )

  const { getRootProps, getInputProps, isDragActive, fileRejections } = useDropzone({
    // dropzone 负责前端体验校验；真正的安全校验仍由后端 security 模块执行。
    onDrop,
    accept: ACCEPTED_TYPES,
    maxSize: MAX_SIZE,
    disabled,
  })

  return (
    <div>
      <div
        {...getRootProps()}
        data-testid="dropzone"
        className={`relative overflow-hidden rounded-3xl p-16 text-center cursor-pointer transition-all duration-300 ease-in-out border-2 ${
          isDragActive
            ? 'border-[var(--color-gemini-blue)] bg-blue-50/50 scale-[1.02] shadow-[0_0_30px_rgba(66,133,244,0.15)]'
            : 'border-slate-200 bg-white/50 hover:border-[var(--color-gemini-purple)] hover:shadow-[0_8px_30px_rgba(138,43,226,0.08)] hover:-translate-y-1'
        } ${disabled ? 'opacity-50 cursor-not-allowed hover:transform-none hover:shadow-none' : ''}`}
      >
        <div className="absolute inset-0 bg-gradient-to-r from-transparent via-[rgba(255,255,255,0.4)] to-transparent pointer-events-none opacity-0 group-hover:animate-gradient" />
        <input {...getInputProps()} data-testid="file-input" />
        
        <div className="flex flex-col items-center justify-center space-y-4">
          <div className={`p-4 rounded-full transition-colors duration-300 ${isDragActive ? 'bg-blue-100 text-blue-600' : 'bg-slate-100 text-slate-400'}`}>
            <UploadCloud size={40} className={isDragActive ? 'animate-bounce' : ''} />
          </div>
          
          {isDragActive ? (
            <p className="text-xl font-medium text-[var(--color-gemini-blue)]">松开鼠标上传文件...</p>
          ) : (
            <div className="space-y-2">
              <p className="text-xl font-medium text-slate-700">
                拖拽文件到此处，或点击选择文件
              </p>
              <p className="text-sm font-medium text-slate-400">
                支持 PDF, DOCX, PNG, JPG, WebP（最大 100MB）
              </p>
            </div>
          )}
        </div>
      </div>

      {fileRejections.length > 0 && (
        <div data-testid="rejection-messages" className="mt-2">
          {fileRejections.map((rejection, i) => (
            <p key={i} className="text-sm text-red-600">
              {rejection.file.name}:{' '}
              {rejection.errors
                .map((e) =>
                  // 把 dropzone 的技术错误码翻译成上传者能处理的中文提示。
                  e.code === 'file-too-large'
                    ? '文件超过 100MB'
                    : e.code === 'file-invalid-type'
                      ? '不支持的文件类型'
                      : e.message,
                )
                .join(', ')}
            </p>
          ))}
        </div>
      )}
    </div>
  )
}
