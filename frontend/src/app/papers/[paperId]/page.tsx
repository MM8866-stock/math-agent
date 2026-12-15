// 模块职责：前端页面路由与页面布局（frontend/src/app/papers/[paperId]/page.tsx）。
/**
 * 模块职责：试卷详情路由页，把动态段 `paperId` 交给 PaperDetail。
 */

import type { Metadata } from 'next'
import { PaperDetail } from '@/features/papers/PaperDetail'

export const metadata: Metadata = {
  title: '试卷详情',
}


/** 解析路由参数中的试卷 ID，并渲染该试卷的详情页。 */
export default async function PaperPage({
  params,
}: {
  params: Promise<{ paperId: string }>
}) {
  const { paperId } = await params
  return <PaperDetail key={paperId} paperId={paperId} initialTab="reader" />
}
