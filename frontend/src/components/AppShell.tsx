// 模块职责：前端可复用界面组件（frontend/src/components/AppShell.tsx）。
/**
 * 模块职责：控制台整体骨架，提供顶部/侧边导航、当前角色标识与页面内容插槽。
 */

'use client'

import {
  BookOpenCheck,
  ClipboardCheck,
  FileStack,
  Layers,
  ListChecks,
  Settings,
  ShieldCheck,
  UploadCloud,
  User,
} from 'lucide-react'
import Link from 'next/link'
import { usePathname } from 'next/navigation'
import type { ReactNode } from 'react'

import type { CurrentUser } from '@/lib/auth/types'
import { useCurrentUser } from '@/lib/auth/useCurrentUser'

const navigation = [
  { href: '/imports', label: '导入中心', icon: UploadCloud },
  { href: '/papers', label: '试卷库', icon: FileStack },
  { href: '/paper-composer', label: '智能组卷', icon: ListChecks },
  { href: '/difficulty-calibration', label: '难度校准', icon: ClipboardCheck },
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
  const pathname = usePathname() || ''
  const detectedUser = useCurrentUser()
  const currentUser = user ?? detectedUser
  const visibleNavigation = navigation.filter(
    (item) => !item.adminOnly || currentUser.role === 'admin',
  )

  return (
    <div className="min-h-screen bg-slate-50/70 md:flex">
      <header className="border-b border-slate-800/80 bg-slate-900 text-slate-100 shadow-xl md:sticky md:top-0 md:flex md:h-screen md:w-64 md:flex-col md:border-b-0 md:border-r md:border-slate-800">
        <div className="flex items-center justify-between px-5 py-4 md:block md:px-6 md:py-6">
          <Link href="/imports" className="group flex items-center gap-3">
            <div className="flex size-9 items-center justify-center rounded-xl bg-gradient-to-tr from-indigo-600 via-blue-600 to-sky-400 text-white shadow-md shadow-indigo-500/20 transition-transform group-hover:scale-105">
              <Layers className="size-5" />
            </div>
            <div>
              <div className="flex items-center gap-1.5">
                <span className="text-base font-bold tracking-tight text-white">MathAgent</span>
                <span className="rounded bg-indigo-500/20 px-1 py-0.5 text-[10px] font-medium text-indigo-300">题库</span>
              </div>
              <p className="hidden text-xs text-slate-400 md:block">题目导入与审核控制台</p>
            </div>
          </Link>
          <div className="md:hidden">
            <span className="inline-flex items-center gap-1 rounded-full bg-slate-800/80 px-2.5 py-1 text-xs text-slate-300 border border-slate-700/50">
              {currentUser.role === 'admin' ? (
                <>
                  <ShieldCheck className="size-3 text-indigo-400" />
                  管理员
                </>
              ) : (
                <>
                  <User className="size-3 text-slate-400" />
                  普通用户
                </>
              )}
            </span>
          </div>
        </div>

        <nav
          aria-label="控制台主导航"
          className="flex gap-1.5 overflow-x-auto px-3 pb-3 md:flex-1 md:flex-col md:overflow-visible md:px-4 md:py-2"
        >
          {visibleNavigation.map(({ href, label, icon: Icon }) => {
            const isActive = pathname === href || (href !== '/' && pathname.startsWith(href))
            return (
              <Link
                key={href}
                href={href}
                className={`relative inline-flex shrink-0 items-center gap-2.5 rounded-xl px-3.5 py-2.5 text-sm font-medium transition-all duration-150 md:w-full ${
                  isActive
                    ? 'bg-indigo-600/20 text-white font-semibold border border-indigo-500/30 shadow-xs'
                    : 'text-slate-400 hover:bg-slate-800/60 hover:text-slate-200'
                }`}
              >
                {isActive && (
                  <span className="absolute left-1 top-2.5 bottom-2.5 hidden w-1 rounded-full bg-indigo-400 md:block" />
                )}
                <Icon
                  aria-hidden="true"
                  className={`size-4.5 transition-colors ${isActive ? 'text-indigo-400' : 'text-slate-400'}`}
                />
                {label}
              </Link>
            )
          })}
        </nav>

        {/* 底部用户信息卡片 */}
        <div className="hidden border-t border-slate-800/80 p-4 md:block">
          <div className="flex items-center gap-3 rounded-xl bg-slate-800/40 p-2.5 border border-slate-800/60">
            <div className="flex size-8 shrink-0 items-center justify-center rounded-lg bg-slate-700/60 text-slate-300">
              {currentUser.role === 'admin' ? <ShieldCheck className="size-4 text-indigo-400" /> : <User className="size-4 text-slate-400" />}
            </div>
            <div className="min-w-0 flex-1">
              <p className="truncate text-xs font-medium text-slate-200">
                {currentUser.role === 'admin' ? '系统管理员' : '题库专员'}
              </p>
              <p className="text-[11px] text-slate-400">
                {currentUser.role === 'admin' ? '全功能权限' : '标准权限'}
              </p>
            </div>
            <span className="shrink-0 rounded-md bg-slate-700/50 px-1.5 py-0.5 text-[10px] text-slate-300">
              {currentUser.role === 'admin' ? 'Admin' : 'User'}
            </span>
          </div>
        </div>
      </header>

      <div className="min-w-0 flex-1">{children}</div>
    </div>
  )
}
