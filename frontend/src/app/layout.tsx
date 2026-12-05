// 模块职责：前端页面路由与页面布局（frontend/src/app/layout.tsx）。
/**
 * 模块职责：应用根布局，加载全局样式与字体，并包住导航骨架和全局消息提示容器。
 */

import type { Metadata } from 'next'
import 'katex/dist/katex.min.css'
import './globals.css'
import { AppShell } from '@/components/AppShell'
import { ToastProvider } from '@/components/ToastProvider'
import { AuthProvider } from '@/lib/auth/AuthProvider'

/** 全站默认页面标题与描述，具体页面可自行覆盖。 */
export const metadata: Metadata = {
  title: {
    default: '共享题库控制台',
    template: '%s · MathAgent',
  },
  description: '试卷导入、题目管理与审核控制台',
}

/**
 * 渲染应用根布局。
 *
 * 参数:
 * children: 当前路由页面内容。
 *
 * 返回:
 * 带全局字体、背景和消息提示容器的页面骨架。
 */
export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode
}>) {
  return (
    <html lang="zh-CN" className="h-full antialiased">
      <body className="min-h-full flex flex-col bg-slate-50 text-slate-800 font-sans selection:bg-blue-200 selection:text-blue-900">
        <AuthProvider><AppShell>{children}</AppShell></AuthProvider>
        <ToastProvider />
      </body>
    </html>
  )
}
