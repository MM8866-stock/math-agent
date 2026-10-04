// 模块职责：前端页面路由与页面布局（frontend/src/app/imports/recognition-comparison/page.tsx）。
/**
 * 模块职责：识别对比路由页，按 `job` 查询参数渲染双路识别对照。
 */

'use client'

import Link from 'next/link'
import { Suspense } from 'react'
import { useSearchParams } from 'next/navigation'

import { RecognitionComparison } from '@/features/imports/recognition-eval/RecognitionComparison'

/** 读取 job 查询参数的部分必须留在 Suspense 内，预渲染时才不会整页退化。 */
function RecognitionComparisonRoute() {
  const jobId = useSearchParams().get('job')
  if (jobId) return <RecognitionComparison jobId={jobId} />
  return (
    <section className="m-4 space-y-3 rounded-xl border border-dashed border-slate-300 bg-white p-6 text-sm text-slate-600">
      <p role="status">缺少任务参数，无法显示识别对比。</p>
      <Link href="/imports" className="font-medium text-slate-900 underline">返回导入列表</Link>
    </section>
  )
}

/** 渲染识别对比页面，等待查询参数就绪期间显示加载文案。 */
export default function RecognitionComparisonPage() {
  return (
    <Suspense fallback={<p className="p-4 text-sm text-slate-600">正在读取识别对比任务…</p>}>
      <RecognitionComparisonRoute />
    </Suspense>
  )
}
