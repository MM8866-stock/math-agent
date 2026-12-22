// 模块职责：前端页面路由与页面布局（frontend/src/app/questions/page.tsx）。
/**
 * 模块职责：题目库路由页，渲染 QuestionLibrary。
 */

import type { Metadata } from 'next'
import { QuestionLibrary } from '@/features/questions/QuestionLibrary'

export const metadata: Metadata = {
  title: '题目库',
}


/** 渲染题目库页面。 */
export default async function QuestionsPage({ searchParams }: {
  searchParams: Promise<Record<string, string | string[] | undefined>>
}) {
  // 保留重复节点；服务端首屏和客户端水合必须使用同一组筛选条件。
  const query = new URLSearchParams()
  for (const [key, value] of Object.entries(await searchParams)) {
    if (typeof value === 'string') query.append(key, value)
    else value?.forEach((item) => query.append(key, item))
  }
  return <QuestionLibrary initialQuery={query.toString()} />
}
