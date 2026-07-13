import Link from 'next/link'

import { ReviewPolicySettings } from '@/features/settings/ReviewPolicySettings'


export default function SettingsPage() {
  return <main className="mx-auto max-w-6xl space-y-5 p-4 sm:p-6 lg:p-8"><header className="flex flex-wrap items-center justify-between gap-3"><div><h1 className="text-3xl font-semibold text-slate-950">系统设置</h1><p className="mt-2 text-sm text-slate-600">管理员配置全局审核策略与模型服务。</p></div><Link href="/settings/models" className="rounded-lg border border-slate-300 bg-white px-4 py-2 text-sm font-medium">模型服务</Link></header><ReviewPolicySettings /></main>
}
