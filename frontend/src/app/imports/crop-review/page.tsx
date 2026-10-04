// 模块职责：前端页面路由与页面布局（frontend/src/app/imports/crop-review/page.tsx）。
/**
 * 模块职责：裁剪审核路由页，按 `job` 查询参数在真实任务工作区与演示数据之间切换。
 */

'use client'

import { Suspense } from 'react'
import { useSearchParams } from 'next/navigation'

import { CropReviewDemo } from '@/features/imports/crop-review/CropReviewDemo'
import { CropReviewJob } from '@/features/imports/crop-review/CropReviewJob'

/** 读取 job 查询参数的部分必须留在 Suspense 内，预渲染时才不会整页退化。 */
function CropReviewRoute() {
  const jobId = useSearchParams().get('job')
  if (jobId) return <CropReviewJob jobId={jobId} />
  return <CropReviewDemo />
}

/** 渲染裁剪审核页面，等待查询参数就绪期间显示加载文案。 */
export default function CropReviewPage() {
  return (
    <Suspense fallback={<p className="p-4 text-sm text-slate-600">正在读取裁剪审核任务…</p>}>
      <CropReviewRoute />
    </Suspense>
  )
}
