// 模块职责：前端业务功能模块（frontend/src/features/settings/SettingsSectionNav.tsx）。
/**
 * 模块职责：系统设置分区导航（审核策略 / 模型服务）。
 */

'use client'

import Link from 'next/link'
import { usePathname } from 'next/navigation'

const SECTIONS = [
  { href: '/settings', label: '审核策略', exact: true },
  { href: '/settings/models', label: '模型服务', exact: false },
] as const

/** 渲染分区导航按钮，按当前路径高亮所在分区。 */
export function SettingsSectionNav() {
  const pathname = usePathname()
  return (
    <nav aria-label="系统设置分区" className="flex flex-wrap gap-2">
      {SECTIONS.map((section) => {
        const active = section.exact ? pathname === section.href : pathname.startsWith(section.href)
        return (
          <Link
            key={section.href}
            href={section.href}
            aria-current={active ? 'page' : undefined}
            className={
              active
                ? 'rounded-lg bg-slate-950 px-4 py-2 text-sm font-medium text-white'
                : 'rounded-lg border border-slate-300 bg-white px-4 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50'
            }
          >
            {section.label}
          </Link>
        )
      })}
    </nav>
  )
}
