'use client'

import { useEffect } from 'react'

interface ModalProps {
  isOpen: boolean
  onClose: () => void
  onConfirm: () => void
  title: string
  description: string
  confirmText?: string
  cancelText?: string
  variant?: 'danger' | 'primary'
}

/**
 * 渲染确认弹窗。
 *
 * 参数:
 * isOpen: 是否显示弹窗。
 * onClose: 关闭弹窗回调。
 * onConfirm: 点击确认后的业务回调。
 * title: 弹窗标题。
 * description: 弹窗说明。
 * confirmText: 确认按钮文案。
 * cancelText: 取消按钮文案。
 * variant: 弹窗按钮样式类型。
 *
 * 返回:
 * 打开状态下的遮罩和弹窗内容；关闭时返回 null。
 */
export function Modal({
  isOpen,
  onClose,
  onConfirm,
  title,
  description,
  confirmText = '确认',
  cancelText = '取消',
  variant = 'primary',
}: ModalProps) {
  useEffect(() => {
    if (isOpen) {
      document.body.style.overflow = 'hidden'
    } else {
      document.body.style.overflow = 'unset'
    }
    return () => {
      document.body.style.overflow = 'unset'
    }
  }, [isOpen])

  if (!isOpen) return null

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-4">
      {/* 点击遮罩关闭弹窗。 */}
      <div 
        className="absolute inset-0 bg-slate-900/20 backdrop-blur-sm transition-opacity"
        onClick={onClose}
      />
      
      {/* 弹窗主体。 */}
      <div className="relative w-full max-w-md scale-100 transform overflow-hidden rounded-3xl bg-white/90 backdrop-blur-xl p-8 shadow-2xl transition-all border border-white/20">
        <h3 className="text-xl font-bold text-slate-800">{title}</h3>
        <p className="mt-3 text-slate-600 leading-relaxed">{description}</p>
        
        <div className="mt-8 flex justify-end gap-3">
          <button
            onClick={onClose}
            className="rounded-full px-5 py-2 text-sm font-medium text-slate-600 hover:bg-slate-100 transition-colors"
          >
            {cancelText}
          </button>
          <button
            onClick={() => {
              onConfirm()
              onClose()
            }}
            className={`rounded-full px-5 py-2 text-sm font-medium text-white transition-colors shadow-sm hover:shadow-md ${
              variant === 'danger' 
                ? 'bg-red-500 hover:bg-red-600' 
                : 'bg-gradient-to-r from-[var(--color-gemini-blue)] to-[var(--color-gemini-purple)] hover:opacity-90'
            }`}
          >
            {confirmText}
          </button>
        </div>
      </div>
    </div>
  )
}
