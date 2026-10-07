// 模块职责：前端业务功能模块（frontend/src/features/settings/SettingsNavigation.tsx）。
/**
 * 模块职责：系统设置的顶部页签导航（仅管理员可见）。
 */

'use client'

import Link from 'next/link'
import { usePathname } from 'next/navigation'

import { useCurrentUser } from '@/lib/auth/useCurrentUser'


const sections = [
  { href: '/settings', label: '审核策略' },
  { href: '/settings/models', label: '模型服务' },
]

/** 渲染设置页签；非管理员返回 null，不显示任何设置入口。 */
export function SettingsNavigation() {
  const pathname = usePathname()
  const user = useCurrentUser()

  if (user.role !== 'admin') return null

  return (
    <nav aria-label="系统设置分类" className="flex gap-6 border-b border-slate-200">
      {sections.map(({ href, label }) => {
        const active = pathname === href || (href !== '/settings' && pathname.startsWith(`${href}/`))

        return (
          <Link
            key={href}
            href={href}
            aria-current={active ? 'page' : undefined}
            className={`inline-flex shrink-0 border-b-2 px-1 py-3 text-sm font-medium transition-colors focus-visible:rounded-sm focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-slate-950 ${active ? 'border-slate-950 text-slate-950' : 'border-transparent text-slate-500 hover:border-slate-300 hover:text-slate-950'}`}
          >
            {label}
          </Link>
        )
      })}
    </nav>
  )
}
