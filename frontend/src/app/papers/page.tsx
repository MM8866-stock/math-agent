// 模块职责：前端页面路由与页面布局（frontend/src/app/papers/page.tsx）。
/**
 * 模块职责：试卷库路由页，渲染 PaperLibrary。
 */

import type { Metadata } from 'next'
import { PaperLibrary } from '@/features/papers/PaperLibrary'

export const metadata: Metadata = {
  title: '试卷库',
}


/** 渲染试卷库页面。 */
export default function PapersPage() {
  return <PaperLibrary />
}
