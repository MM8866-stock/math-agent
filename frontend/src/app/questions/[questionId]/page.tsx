// 模块职责：前端页面路由与页面布局（frontend/src/app/questions/[questionId]/page.tsx）。

import { QuestionDetail } from '@/features/questions/QuestionDetail'


export default async function QuestionPage({
  params,
  searchParams,
}: {
  params: Promise<{ questionId: string }>
  searchParams: Promise<{ fromPaper?: string | string[] }>
}) {
  const [{ questionId }, { fromPaper }] = await Promise.all([params, searchParams])
  const fromPaperId = typeof fromPaper === 'string' && fromPaper ? fromPaper : undefined
  return <QuestionDetail questionId={questionId} fromPaperId={fromPaperId} />
}
