// 模块职责：前端页面路由与页面布局（frontend/src/app/page.tsx）。

import { redirect } from 'next/navigation'


export default function HomePage() {
  redirect('/imports')
}
