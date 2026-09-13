import type { ReactNode } from 'react'

import { SettingsNavigation } from '@/features/settings/SettingsNavigation'


export default function SettingsLayout({ children }: { children: ReactNode }) {
  return (
    <main aria-labelledby="settings-heading" className="mx-auto max-w-7xl space-y-5 p-4 sm:p-6 lg:p-8">
      <header>
        <h1 id="settings-heading" className="text-3xl font-semibold text-slate-950">系统设置</h1>
        <p className="mt-2 text-sm text-slate-600">管理员配置全局审核策略与模型服务。</p>
      </header>
      <SettingsNavigation />
      {children}
    </main>
  )
}
