// 模块职责：前端可复用界面组件（frontend/src/components/ToastProvider.tsx）。
/**
 * 模块职责：全局消息提示容器，统一 sonner 提示的位置与毛玻璃样式。
 */

'use client'

import { Toaster } from 'sonner'

/**
 * 渲染全局消息提示容器。
 *
 * 返回:
 * 统一定位和样式的 sonner 提示组件。
 */
export function ToastProvider() {
  return (
    <Toaster 
      position="bottom-right"
      toastOptions={{
        className: 'bg-white/80 backdrop-blur-xl border-slate-200 shadow-xl rounded-2xl',
        style: {
          background: 'rgba(255, 255, 255, 0.8)',
          backdropFilter: 'blur(16px)',
          border: '1px solid rgba(226, 232, 240, 0.8)',
        }
      }}
    />
  )
}
