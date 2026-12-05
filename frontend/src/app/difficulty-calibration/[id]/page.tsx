// 模块职责：仅本人可见的固定参考批次盲审页面入口。
import type { Metadata } from 'next'
import type { ReactElement } from 'react'

import { ReferenceReview } from '@/features/difficulty-reference/ReferenceReview'

export const metadata: Metadata = {
  title: '盲审详情',
}

export default async function Page({ params }: {
  params: Promise<{ id: string }>
}): Promise<ReactElement> {
  const { id } = await params
  return <ReferenceReview setId={id} />
}
