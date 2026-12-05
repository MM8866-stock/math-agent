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
export default function QuestionsPage() {
  return <QuestionLibrary />
}
