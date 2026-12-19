// 模块职责：正式题自动查重与归并中心页面路由（frontend/src/app/question-dedup/page.tsx）。
/**
 * 模块职责：渲染 QuestionDedupConsole。
 */

import type { Metadata } from 'next'

import { QuestionDedupConsole } from '@/features/question-dedup/QuestionDedupConsole'

export const metadata: Metadata = {
  title: '查重与归并',
}

export default function QuestionDedupPage() {
  return <QuestionDedupConsole />
}
