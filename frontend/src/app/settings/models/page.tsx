// 模块职责：前端页面路由与页面布局（frontend/src/app/settings/models/page.tsx）。
/**
 * 模块职责：模型服务设置页，渲染 ModelServiceSettings。
 */

import type { Metadata } from 'next'
import { ModelServiceSettings } from '@/features/settings/ModelServiceSettings'

export const metadata: Metadata = {
  title: '模型服务',
}

/** 渲染模型服务设置页。 */
export default function ModelSettingsPage() {
  return <ModelServiceSettings />
}
