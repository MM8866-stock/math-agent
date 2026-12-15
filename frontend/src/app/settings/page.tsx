// 模块职责：前端页面路由与页面布局（frontend/src/app/settings/page.tsx）。
/**
 * 模块职责：系统设置默认入口，自动跳转至模型服务配置页面。
 */

import { redirect } from 'next/navigation'

export default function SettingsIndexPage() {
  redirect('/settings/models')
}
