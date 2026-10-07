// 模块职责：通用加载骨架屏组件（frontend/src/components/Skeleton.tsx）。

'use client'

import React from 'react'

interface SkeletonProps extends React.HTMLAttributes<HTMLDivElement> {
  className?: string
}

/**
 * 基础原子骨架屏，提供平滑脉冲微光效果
 */
export function Skeleton({ className = '', ...props }: SkeletonProps) {
  return (
    <div
      className={`animate-pulse rounded-lg bg-slate-200/80 ${className}`}
      {...props}
    />
  )
}

/**
 * 卡片网格骨架屏：模拟题目库/试卷库的多列卡片结构
 */
export function CardGridSkeleton({ count = 6, 'aria-label': ariaLabel = '正在加载内容' }: { count?: number; 'aria-label'?: string }) {
  return (
    <div aria-label={ariaLabel} className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
      {Array.from({ length: count }).map((_, index) => (
        <div
          key={index}
          className="card-elevated flex flex-col justify-between rounded-2xl border border-slate-200/80 bg-white p-5 shadow-2xs space-y-4"
        >
          <div className="space-y-3">
            <div className="flex items-center justify-between gap-3">
              <Skeleton className="h-5 w-24 rounded-full" />
              <Skeleton className="h-4 w-16" />
            </div>
            <Skeleton className="h-5 w-3/4" />
            <Skeleton className="h-4 w-full" />
            <Skeleton className="h-4 w-5/6" />
          </div>
          <div className="flex items-center justify-between pt-3 border-t border-slate-100">
            <div className="flex gap-2">
              <Skeleton className="h-5 w-12 rounded-full" />
              <Skeleton className="h-5 w-16 rounded-full" />
            </div>
            <Skeleton className="h-4 w-20" />
          </div>
        </div>
      ))}
    </div>
  )
}

/**
 * 表格骨架屏：模拟导入中心等列表的条目行结构
 */
export function TableSkeleton({ rows = 5, 'aria-label': ariaLabel = '正在加载列表' }: { rows?: number; 'aria-label'?: string }) {
  return (
    <div aria-label={ariaLabel} className="overflow-hidden rounded-2xl border border-slate-200/80 bg-white shadow-2xs">
      <div className="border-b border-slate-200/70 bg-slate-50/70 px-6 py-4 flex items-center gap-4">
        <Skeleton className="size-4 rounded" />
        <Skeleton className="h-4 w-32" />
        <Skeleton className="h-4 w-24 ml-auto" />
      </div>
      <div className="divide-y divide-slate-100 p-2">
        {Array.from({ length: rows }).map((_, index) => (
          <div key={index} className="flex items-center gap-4 px-4 py-3.5">
            <Skeleton className="size-4 rounded" />
            <div className="flex-1 space-y-2">
              <div className="flex items-center gap-3">
                <Skeleton className="h-4 w-48" />
                <Skeleton className="h-4 w-16 rounded-full" />
              </div>
              <Skeleton className="h-3 w-64" />
            </div>
            <Skeleton className="h-6 w-20 rounded-md" />
          </div>
        ))}
      </div>
    </div>
  )
}

/**
 * 详情页骨架屏：模拟顶部导航/标题与主体内容
 */
export function DetailSkeleton({ 'aria-label': ariaLabel = '正在加载详情' }: { 'aria-label'?: string }) {
  return (
    <main aria-label={ariaLabel} className="mx-auto max-w-6xl p-8 space-y-6">
      <div className="flex items-center justify-between">
        <Skeleton className="h-8 w-64" />
        <Skeleton className="h-9 w-24 rounded-lg" />
      </div>
      <div className="card-elevated rounded-2xl border border-slate-200/80 bg-white p-6 shadow-2xs space-y-6">
        <div className="flex gap-3">
          <Skeleton className="h-6 w-20 rounded-full" />
          <Skeleton className="h-6 w-24 rounded-full" />
          <Skeleton className="h-6 w-16 rounded-full" />
        </div>
        <div className="space-y-3 pt-2">
          <Skeleton className="h-4 w-full" />
          <Skeleton className="h-4 w-11/12" />
          <Skeleton className="h-4 w-4/5" />
          <Skeleton className="h-32 w-full rounded-xl" />
        </div>
      </div>
    </main>
  )
}
