// 模块职责：仅创建者可见的已保存组卷详情页面入口。
import type { Metadata } from 'next'
import type { ReactElement } from 'react'

import { PaperDetail } from '@/features/paper-composer/PaperDetail'

export const metadata: Metadata = {
  title: '组卷详情',
}

export default async function Page({
  params,
}: {
  params: Promise<{ id: string }>
}): Promise<ReactElement> {
  const { id } = await params
  return <PaperDetail paperId={id} />
}
