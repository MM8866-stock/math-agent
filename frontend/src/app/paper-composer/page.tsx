// 模块职责：条件式智能组卷页面入口。
import type { ReactElement } from 'react'

import { ComposerPage } from '@/features/paper-composer/ComposerPage'

export default function Page(): ReactElement {
  return <ComposerPage />
}
