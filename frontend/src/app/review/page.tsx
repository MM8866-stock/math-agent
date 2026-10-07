// 模块职责：前端页面路由与页面布局（frontend/src/app/review/page.tsx）。
/**
 * 模块职责：旧审核路由的兼容页，只负责跳转到 /reviews。
 */

import { redirect } from 'next/navigation'


/** 旧审核入口，直接重定向到 /reviews。 */
export default function LegacyReviewPage() {
  redirect('/reviews')
}
