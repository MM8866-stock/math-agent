'use client'

import { Toaster } from 'sonner'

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
