// 模块职责：前端可复用界面组件（frontend/src/components/AppShell.tsx）。
/**
 * 模块职责：控制台整体骨架，提供顶部/侧边导航、当前角色标识与页面内容插槽。
 */

'use client'

import {
  BookOpenCheck,
  BookOpenText,
  ClipboardCheck,
  FileStack,
  GraduationCap,
  Layers,
  ListChecks,
  LogOut,
  Settings,
  ShieldCheck,
  UploadCloud,
  User,
} from 'lucide-react'
import Link from 'next/link'
import { usePathname } from 'next/navigation'
import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react'

import { getWorkbenchCounts } from '@/lib/api/imports'
import type { WorkbenchCountsDto } from '@/lib/api/types'
import { useCurrentUser } from '@/lib/auth/useCurrentUser'
import { useAuth } from '@/lib/auth/AuthProvider'

type NavigationItem = {
  href: string
  label: string
  icon: typeof UploadCloud
  badge?: string
  adminOnly?: boolean
}

type NavigationGroup = {
  title: string
  items: ReadonlyArray<NavigationItem>
}

const navigationGroups: ReadonlyArray<NavigationGroup> = [
  {
    title: '采集与审核',
    items: [
      { href: '/imports', label: '导入中心', icon: UploadCloud },
      { href: '/reviews', label: '审核中心', icon: ClipboardCheck },
    ],
  },
  {
    title: '题库资产',
    items: [
      { href: '/papers', label: '试卷库', icon: FileStack },
      { href: '/questions', label: '题目库', icon: BookOpenCheck },
      { href: '/english-vocabulary', label: '英语词汇', icon: BookOpenText },
    ],
  },
  {
    title: '教学应用',
    items: [
      { href: '/paper-composer', label: '智能组卷', icon: ListChecks },
      { href: '/learning', label: '学情分析', icon: GraduationCap },
    ],
  },
  {
    title: '系统管理',
    items: [
      { href: '/settings/models', label: '系统设置', icon: Settings, adminOnly: true },
    ],
  },
]

interface AppShellProps {
  children: ReactNode
}

/** 渲染控制台外壳：左侧主导航（系统设置仅管理员可见）加右侧页面内容。 */
export function AppShell({ children }: AppShellProps) {
  const pathname = usePathname() || ''
  const { state, revalidate, logout, logoutPending } = useAuth()
  if (logoutPending) {
    return (
      <main className="flex min-h-screen items-center justify-center bg-slate-50 p-6" role="alert">
        <section className="w-full max-w-md space-y-4 rounded-2xl border border-amber-200 bg-white p-6 shadow-sm">
          <p className="text-sm leading-6 text-slate-700">
            退出结果未确认，请在此页重试；刷新或关闭后将重新核验会话，不能据此认为已退出。
          </p>
          <button
            type="button"
            className="rounded-lg bg-slate-950 px-4 py-2 text-sm font-medium text-white hover:bg-slate-800"
            onClick={() => void logout().catch(() => {})}
          >
            重试退出
          </button>
        </section>
      </main>
    )
  }
  if (pathname === '/login') return <>{children}</>
  if (state.status === 'error') {
    return (
      <main className="flex min-h-screen items-center justify-center bg-slate-50 p-6" role="alert">
        <section className="w-full max-w-md space-y-4 rounded-2xl border border-rose-200 bg-white p-6 shadow-sm">
          <p className="text-sm leading-6 text-slate-700">
            {state.message || '无法验证登录状态，请检查浏览器安全存储、网络或稍后重试。'}
          </p>
          <button
            type="button"
            className="rounded-lg bg-slate-950 px-4 py-2 text-sm font-medium text-white hover:bg-slate-800"
            onClick={() => void revalidate()}
          >
            重试
          </button>
        </section>
      </main>
    )
  }
  if (state.status !== 'authenticated') {
    return (
      <main className="flex min-h-screen items-center justify-center bg-slate-50 p-6" aria-live="polite">
        <div className="rounded-2xl border border-slate-200 bg-white px-6 py-4 text-sm text-slate-600 shadow-xs">
          {state.status === 'loading' ? '正在验证登录状态…' : '正在跳转至登录页…'}
        </div>
      </main>
    )
  }
  return <AuthenticatedShell key={`${state.user.id}:${state.user.role}`}>{children}</AuthenticatedShell>
}

const WORKBENCH_COUNTS_MIN_INTERVAL_MS = 30_000

function AuthenticatedShell({ children }: AppShellProps) {
  const pathname = usePathname() || ''
  const { logout } = useAuth()
  const currentUser = useCurrentUser()
  const [counts, setCounts] = useState<WorkbenchCountsDto | null>(null)
  const lastFetchedAtRef = useRef<number>(0)
  const activeControllerRef = useRef<AbortController | null>(null)
  const inFlightRef = useRef<boolean>(false)

  const fetchCounts = useCallback((force = false) => {
    if (!force) {
      if (inFlightRef.current) return
      if (
        lastFetchedAtRef.current > 0
        && Date.now() - lastFetchedAtRef.current < WORKBENCH_COUNTS_MIN_INTERVAL_MS
      ) {
        return
      }
    }
    activeControllerRef.current?.abort()
    const controller = new AbortController()
    activeControllerRef.current = controller
    inFlightRef.current = true
    void getWorkbenchCounts(controller.signal)
      .then((next) => {
        if (!controller.signal.aborted) {
          lastFetchedAtRef.current = Date.now()
          setCounts(next)
        }
      })
      .catch(() => {
        // 侧边栏角标为增强信息，失败静默忽略，不干扰主流程
      })
      .finally(() => {
        if (activeControllerRef.current === controller) {
          activeControllerRef.current = null
          inFlightRef.current = false
        }
      })
  }, [])

  useEffect(() => {
    fetchCounts(true)
    const onRefresh = () => fetchCounts(true)
    const onVisible = () => {
      if (document.visibilityState === 'visible') fetchCounts(false)
    }
    window.addEventListener('mathagent:workbench-counts-changed', onRefresh)
    document.addEventListener('visibilitychange', onVisible)
    return () => {
      activeControllerRef.current?.abort()
      activeControllerRef.current = null
      inFlightRef.current = false
      window.removeEventListener('mathagent:workbench-counts-changed', onRefresh)
      document.removeEventListener('visibilitychange', onVisible)
    }
  }, [fetchCounts])

  useEffect(() => {
    fetchCounts(false)
  }, [pathname, fetchCounts])

  const navBadge = (href: string): { text: string; tone: string } | null => {
    if (!counts) return null
    if (href === '/imports') {
      if (counts.import_attention_count > 0) {
        return { text: counts.import_attention_count > 99 ? '99+' : String(counts.import_attention_count), tone: 'bg-amber-500/20 text-amber-300' }
      }
      if (counts.active_jobs > 0) {
        return { text: counts.active_jobs > 99 ? '99+' : String(counts.active_jobs), tone: 'bg-blue-500/20 text-blue-300' }
      }
    }
    if (href === '/reviews' && counts.review_actionable_papers > 0) {
      return { text: counts.review_actionable_papers > 99 ? '99+' : String(counts.review_actionable_papers), tone: 'bg-indigo-500/25 text-indigo-200' }
    }
    return null
  }

  const visibleGroups = navigationGroups
    .map((group) => ({
      ...group,
      items: group.items.filter((item) => !item.adminOnly || currentUser.role === 'admin'),
    }))
    .filter((group) => group.items.length > 0)

  return (
    <div className="min-h-screen bg-slate-50/70 md:flex">
      <header className={`border-b border-slate-800/80 bg-slate-900 text-slate-100 shadow-xl md:sticky md:top-0 md:flex md:h-screen md:w-64 md:flex-col md:border-b-0 md:border-r md:border-slate-800 ${pathname === '/learning' ? 'print:hidden' : ''}`}>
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
          className="flex gap-1.5 overflow-x-auto px-3 pb-3 md:flex-1 md:flex-col md:gap-4 md:overflow-y-auto md:px-4 md:py-2"
        >
          {visibleGroups.map((group) => (
            <div key={group.title} className="flex shrink-0 items-center gap-1.5 md:block md:space-y-1">
              <p className="hidden px-3 pb-1 text-[11px] font-semibold tracking-wider text-slate-500 md:block">
                {group.title}
              </p>
              {group.items.map(({ href, label, icon: Icon, badge }) => {
                const isActive = href === '/settings/models'
                  ? pathname === '/settings' || pathname.startsWith('/settings/')
                  : pathname === href || (href !== '/' && pathname.startsWith(`${href}/`))
                const liveBadge = navBadge(href)
                return (
                  <Link
                    key={href}
                    href={href}
                    aria-current={isActive ? 'page' : undefined}
                    className={`relative inline-flex shrink-0 items-center gap-2.5 rounded-xl px-3.5 py-2.5 text-sm font-medium transition-all duration-150 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-indigo-400 md:w-full ${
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
                    <span>{label}</span>
                    {liveBadge ? (
                      <span
                        aria-hidden="true"
                        className={`ml-auto rounded-full px-1.5 py-0.5 text-[10px] font-semibold tabular-nums ${liveBadge.tone}`}
                      >
                        {liveBadge.text}
                      </span>
                    ) : badge ? (
                      <span
                        aria-hidden="true"
                        className="ml-auto rounded bg-slate-800 px-1.5 py-0.5 text-[10px] font-medium text-slate-400"
                      >
                        {badge}
                      </span>
                    ) : null}
                  </Link>
                )
              })}
            </div>
          ))}
        </nav>
        {currentUser.localDevelopment ? (
          <p className="mx-4 mb-3 px-3 py-2 text-sm text-slate-300">本机开发免登录</p>
        ) : (
          <button
            type="button"
            className="mx-4 mb-3 inline-flex items-center gap-2 rounded-lg px-3 py-2 text-left text-sm text-slate-300 transition-colors hover:bg-slate-800 hover:text-white focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-indigo-400"
            onClick={() => { void logout().catch(() => {}) }}
          >
            <LogOut aria-hidden="true" className="size-4 text-slate-400" />
            退出登录
          </button>
        )}

        {/* 底部用户信息卡片 */}
        <div className="hidden border-t border-slate-800/80 p-4 md:block">
          <div className="flex items-center gap-3 rounded-xl bg-slate-800/40 p-2.5 border border-slate-800/60">
            <div className="flex size-8 shrink-0 items-center justify-center rounded-lg bg-slate-700/60 text-slate-300">
              {currentUser.role === 'admin' ? <ShieldCheck className="size-4 text-indigo-400" /> : <User className="size-4 text-slate-400" />}
            </div>
            <div className="min-w-0 flex-1">
              <p className="truncate text-xs font-medium text-slate-200">
                {currentUser.name || (currentUser.role === 'admin' ? '系统管理员' : '题库专员')}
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
