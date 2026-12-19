// 模块职责：前端页面路由与页面布局（frontend/src/app/papers/page.tsx）。
/**
 * 模块职责：试卷库路由页，渲染 PaperLibrary。
 */

import type { Metadata } from 'next'
import { PaperLibrary } from '@/features/papers/PaperLibrary'

export const metadata: Metadata = {
  title: '试卷库',
}


/** 渲染试卷库页面，服务端与客户端首屏共享 URL 查询参数。 */
export default async function PapersPage({
  searchParams,
}: {
  searchParams: Promise<Record<string, string | string[] | undefined>>
}) {
  const query = new URLSearchParams()
  for (const [key, value] of Object.entries(await searchParams)) {
    if (typeof value === 'string') query.append(key, value)
    else value?.forEach((item) => query.append(key, item))
  }
  return <PaperLibrary initialQuery={query.toString()} />
}
