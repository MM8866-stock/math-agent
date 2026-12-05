// 模块职责：前端页面路由与页面布局（frontend/src/app/review/page.tsx）。
/**
 * 模块职责：旧审核路由的兼容页，只负责跳转到 /reviews。
 */

import { redirect } from 'next/navigation'


/** 旧审核入口，透传查询参数并重定向到 /reviews。 */
export default async function LegacyReviewPage({
  searchParams,
}: {
  searchParams: Promise<Record<string, string | string[] | undefined>>
}) {
  const params = new URLSearchParams()
  for (const [key, value] of Object.entries(await searchParams)) {
    if (typeof value === 'string') params.set(key, value)
    else if (Array.isArray(value)) value.forEach((item) => params.append(key, item))
  }
  const query = params.toString()
  redirect(query ? `/reviews?${query}` : '/reviews')
}
