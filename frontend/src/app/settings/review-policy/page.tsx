// 模块职责：前端页面路由与页面布局（frontend/src/app/settings/review-policy/page.tsx）。
/**
 * 模块职责：系统设置中的审核策略与组卷网采集配置页面。
 */

import type { Metadata } from 'next'
import { ReviewPolicySettings } from '@/features/settings/ReviewPolicySettings'
import { ZjwImportConcurrencySettings } from '@/features/settings/ZjwImportConcurrencySettings'
import { ZjwSessionSettings } from '@/features/settings/ZjwSessionSettings'
import { ZjwSolutionBackfillSettings } from '@/features/settings/ZjwSolutionBackfillSettings'

export const metadata: Metadata = {
  title: '审核策略',
}

export default function ReviewPolicyPage() {
  return (
    <>
      <ReviewPolicySettings />
      <ZjwSessionSettings />
      <ZjwImportConcurrencySettings />
      <ZjwSolutionBackfillSettings />
    </>
  )
}
