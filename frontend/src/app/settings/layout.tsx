// 模块职责：前端页面路由与页面布局（frontend/src/app/settings/layout.tsx）。
/**
 * 模块职责：系统设置区布局，统一标题与同级导航（模型服务 / 审核策略）。
 */

import type { Metadata } from 'next'
import type { ReactNode } from 'react'

import '@/features/settings/provider-setup.css'
import { SettingsSectionNav } from '@/features/settings/SettingsSectionNav'

export const metadata: Metadata = {
  title: '系统设置',
}

/** 渲染系统设置区布局：统一标题、同级导航与子页面内容。 */
export default function SettingsLayout({ children }: { children: ReactNode }) {
  return (
    <main className="mx-auto max-w-[1600px] space-y-5 p-4 sm:p-6 lg:p-8">
      <header className="space-y-4">
        <div>
          <h1 className="text-3xl font-semibold text-slate-950">系统设置</h1>
          <p className="mt-2 text-sm text-slate-600">模型服务与审核策略是同级配置，互不包含。</p>
        </div>
        <SettingsSectionNav />
      </header>
      {children}
    </main>
  )
}
