// 模块职责：前端页面路由与页面布局（frontend/src/app/settings/page.tsx）。
/**
 * 模块职责：系统设置首页，渲染审核策略和组卷网登录态。
 */

import type { Metadata } from 'next'
import { ReviewPolicySettings } from '@/features/settings/ReviewPolicySettings'
import { ZjwImportConcurrencySettings } from '@/features/settings/ZjwImportConcurrencySettings'
import { ZjwSessionSettings } from '@/features/settings/ZjwSessionSettings'
import { ZjwSolutionBackfillSettings } from '@/features/settings/ZjwSolutionBackfillSettings'

export const metadata: Metadata = {
  title: '审核策略',
}

export default function SettingsPage() {
  return (
    <>
      <ReviewPolicySettings />
      <ZjwSessionSettings />
      <ZjwImportConcurrencySettings />
      <ZjwSolutionBackfillSettings />
    </>
  )
}
