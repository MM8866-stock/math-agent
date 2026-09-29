// 模块职责：前端页面路由与页面布局（frontend/src/app/imports/crop-review/page.tsx）。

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

export default function CropReviewPage() {
  return (
    <Suspense fallback={<p className="p-4 text-sm text-slate-600">正在读取裁剪审核任务…</p>}>
      <CropReviewRoute />
    </Suspense>
  )
}
