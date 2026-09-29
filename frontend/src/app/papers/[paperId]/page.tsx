// 模块职责：前端页面路由与页面布局（frontend/src/app/papers/[paperId]/page.tsx）。

import { PaperDetail } from '@/features/papers/PaperDetail'


export default async function PaperPage({
  params,
}: {
  params: Promise<{ paperId: string }>
}) {
  const { paperId } = await params
  return <PaperDetail paperId={paperId} />
}
