// 模块职责：条件式智能组卷页面入口。
import type { Metadata } from 'next'
import type { ReactElement } from 'react'

import { ComposerPage } from '@/features/paper-composer/ComposerPage'

export const metadata: Metadata = {
  title: '智能组卷',
}

export default function Page(): ReactElement {
  return <ComposerPage />
}
