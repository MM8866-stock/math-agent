// 模块职责：本人开发参考批次列表与显式创建页面入口。
import type { Metadata } from 'next'
import type { ReactElement } from 'react'

import { ReferencePage } from '@/features/difficulty-reference/ReferencePage'

export const metadata: Metadata = {
  title: '难度校准',
}

export default function Page(): ReactElement {
  return <ReferencePage />
}
