// 模块职责：前端页面路由与页面布局（frontend/src/app/questions/[questionId]/page.tsx）。
/**
 * 模块职责：题目详情路由页，解析 `questionId` 与来源试卷参数后交给 QuestionDetail。
 */

import type { Metadata } from 'next'
import { QuestionDetail } from '@/features/questions/QuestionDetail'

export const metadata: Metadata = {
  title: '题目详情',
}


/** 解析路由参数与 `fromPaper` 查询参数，并渲染题目详情页。 */
export default async function QuestionPage({
  params,
  searchParams,
}: {
  params: Promise<{ questionId: string }>
  searchParams: Promise<Record<string, string | string[] | undefined>>
}) {
  const [{ questionId }, { fromPaper, solutionView, solutionSourceId, sourceOrder, bank }] = await Promise.all([params, searchParams])
  const fromPaperId = typeof fromPaper === 'string' && fromPaper ? fromPaper : undefined
  const invalidPilotSource =
    (fromPaper !== undefined && (typeof fromPaper !== 'string' || !fromPaper)) ||
    (sourceOrder !== undefined && typeof sourceOrder !== 'string')
  const view = solutionView === 'original' || solutionView === 'ai' ? solutionView : undefined
  return (
    <QuestionDetail
      questionId={questionId}
      bankQuery={typeof bank === 'string' && bank.length <= 8192 ? bank : undefined}
      fromPaperId={fromPaperId}
      solutionView={view}
      solutionSourceId={typeof solutionSourceId === 'string' ? solutionSourceId : undefined}
      sourceOrder={typeof sourceOrder === 'string' ? sourceOrder : undefined}
      invalidPilotSource={invalidPilotSource || undefined}
    />
  )
}
