// 模块职责：前端页面路由与页面布局（frontend/src/app/page.tsx）。
/**
 * 模块职责：站点根路由，只负责把 `/` 重定向到导入中心。
 */

import { redirect } from 'next/navigation'


/** 站点根路由：直接重定向到导入中心。 */
export default function HomePage() {
  redirect('/imports')
}
