// 模块职责：前端页面路由与页面布局（frontend/src/app/settings/page.tsx）。
/**
 * 模块职责：系统设置首页，渲染审核策略配置。
 */

import type { Metadata } from 'next'
import { ReviewPolicySettings } from '@/features/settings/ReviewPolicySettings'

export const metadata: Metadata = {
  title: '审核策略',
}

/** 渲染审核策略设置页。 */
export default function SettingsPage() {
  return <ReviewPolicySettings />
}
