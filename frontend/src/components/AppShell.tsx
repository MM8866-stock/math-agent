// 模块职责：前端可复用界面组件（frontend/src/components/AppShell.tsx）。
/**
 * 模块职责：控制台整体骨架，提供顶部/侧边导航、当前角色标识与页面内容插槽。
 */

'use client'

import {
  BookOpenCheck,
  ClipboardCheck,
  FileStack,
  Settings,
  UploadCloud,
} from 'lucide-react'
import Link from 'next/link'
import type { ReactNode } from 'react'

import type { CurrentUser } from '@/lib/auth/types'
import { useCurrentUser } from '@/lib/auth/useCurrentUser'


const navigation = [
  { href: '/imports', label: '导入中心', icon: UploadCloud },
  { href: '/papers', label: '试卷库', icon: FileStack },
  { href: '/questions', label: '题目库', icon: BookOpenCheck },
  { href: '/reviews', label: '审核中心', icon: ClipboardCheck },
  { href: '/settings', label: '系统设置', icon: Settings, adminOnly: true },
]

interface AppShellProps {
  children: ReactNode
  user?: CurrentUser
}

/** 渲染控制台外壳：左侧主导航（系统设置仅管理员可见）加右侧页面内容。 */
export function AppShell({ children, user }: AppShellProps) {
  const detectedUser = useCurrentUser()
  const currentUser = user ?? detectedUser
  const visibleNavigation = navigation.filter(
    (item) => !item.adminOnly || currentUser.role === 'admin',
  )

  return (
    <div className="min-h-screen bg-slate-50 md:flex">
      <header className="border-b border-slate-200 bg-slate-950 text-white md:sticky md:top-0 md:flex md:h-screen md:w-64 md:flex-col md:border-b-0 md:border-r md:border-slate-800">
        <div className="flex items-center justify-between px-5 py-4 md:block md:px-6 md:py-7">
          <div>
            <Link href="/imports" className="text-lg font-semibold tracking-tight">
              共享题库
            </Link>
            <p className="mt-1 hidden text-xs text-slate-400 md:block">导入与审核控制台</p>
          </div>
          <span className="rounded-full bg-slate-800 px-2.5 py-1 text-xs text-slate-300 md:mt-4 md:inline-flex">
            {currentUser.role === 'admin' ? '管理员' : '普通用户'}
          </span>
        </div>

        <nav
          aria-label="控制台主导航"
          className="flex gap-1 overflow-x-auto px-3 pb-3 md:flex-1 md:flex-col md:overflow-visible md:px-4 md:pb-6"
        >
          {visibleNavigation.map(({ href, label, icon: Icon }) => (
            <Link
              key={href}
              href={href}
              className="inline-flex shrink-0 items-center gap-2 rounded-lg px-3 py-2.5 text-sm font-medium text-slate-300 transition-colors hover:bg-slate-800 hover:text-white md:w-full"
            >
              <Icon aria-hidden="true" className="size-4" />
              {label}
            </Link>
          ))}
        </nav>
      </header>

      <div className="min-w-0 flex-1">{children}</div>
    </div>
  )
}
