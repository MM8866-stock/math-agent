// 模块职责：前端页面路由与页面布局（frontend/src/app/reviews/page.tsx）。
/**
 * 模块职责：审核工作台路由页，按 `paper` 查询参数进入指定试卷的审核队列。
 */

'use client'

import { Suspense } from 'react'
import { useSearchParams } from 'next/navigation'

import { PaperReviewCenter } from '@/features/reviews/PaperReviewCenter'

/** 读取 paper 查询参数的部分必须留在 Suspense 内，预渲染时才不会整页退化。 */
function ReviewsRoute() {
  const paperId = useSearchParams().get('paper')
  return <PaperReviewCenter initialPaperId={paperId} />
}

/** 渲染审核工作台，等待查询参数就绪期间显示加载文案。 */
export default function ReviewsPage() {
  return (
    <Suspense fallback={<p className="p-4 text-sm text-slate-600">正在读取审核队列…</p>}>
      <ReviewsRoute />
    </Suspense>
  )
}
