import type { Metadata } from 'next'
import { Inter } from 'next/font/google'
import 'katex/dist/katex.min.css'
import './globals.css'
import { ToastProvider } from '@/components/ToastProvider'

const inter = Inter({ subsets: ['latin'], variable: '--font-inter' })

export const metadata: Metadata = {
  title: '题库 MVP',
  description: '智能题库解析与入库',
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
    <html lang="zh-CN" className={`h-full antialiased ${inter.variable}`}>
      <body className="min-h-full flex flex-col bg-slate-50 text-slate-800 font-sans selection:bg-blue-200 selection:text-blue-900">
        {children}
        <ToastProvider />
      </body>
    </html>
  )
}
