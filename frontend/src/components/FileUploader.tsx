'use client'

import React, { useCallback } from 'react'
import { useDropzone } from 'react-dropzone'

const ACCEPTED_TYPES = {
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

export default function FileUploader({ onFilesAccepted, disabled }: FileUploaderProps) {
  const onDrop = useCallback(
    (acceptedFiles: File[]) => {
      if (acceptedFiles.length > 0) {
        onFilesAccepted(acceptedFiles)
      }
    },
    [onFilesAccepted],
  )

  const { getRootProps, getInputProps, isDragActive, fileRejections } = useDropzone({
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
        className={`border-2 border-dashed rounded-lg p-12 text-center cursor-pointer transition-colors ${
          isDragActive
            ? 'border-blue-500 bg-blue-50'
            : 'border-gray-300 hover:border-gray-400'
        } ${disabled ? 'opacity-50 cursor-not-allowed' : ''}`}
      >
        <input {...getInputProps()} data-testid="file-input" />
        {isDragActive ? (
          <p className="text-lg text-blue-600">松开鼠标上传文件...</p>
        ) : (
          <div>
            <p className="text-lg mb-2">
              拖拽文件到此处，或点击选择文件
            </p>
            <p className="text-sm text-gray-500">
              支持 PDF, DOCX, PNG, JPG, WebP（最大 100MB）
            </p>
          </div>
        )}
      </div>

      {fileRejections.length > 0 && (
        <div data-testid="rejection-messages" className="mt-2">
          {fileRejections.map((rejection, i) => (
            <p key={i} className="text-sm text-red-600">
              {rejection.file.name}:{' '}
              {rejection.errors
                .map((e) =>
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
