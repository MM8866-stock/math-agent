// 模块职责：前端页面路由与页面布局（frontend/src/app/imports/page.tsx）。
/**
 * 模块职责：导入中心路由页，按 `job` 查询参数展开指定任务后渲染 ImportCenter。
 */

'use client'

import { Suspense } from 'react'
import { useSearchParams } from 'next/navigation'

import { ImportCenter } from '@/features/imports/ImportCenter'

/** 读取 job 查询参数的部分必须留在 Suspense 内，预渲染时才不会整页退化。 */
function ImportsRoute() {
  const jobId = useSearchParams().get('job')
  return <ImportCenter initialJobId={jobId} />
}

/** 渲染导入中心页面，等待查询参数就绪期间显示加载文案。 */
export default function ImportsPage() {
  return (
    <Suspense fallback={<p className="p-4 text-sm text-slate-600">正在读取导入任务…</p>}>
      <ImportsRoute />
    </Suspense>
  )
}
