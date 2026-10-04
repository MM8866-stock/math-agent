// 模块职责：前端页面路由与页面布局（frontend/src/app/imports/page.tsx）。
/**
 * 模块职责：导入中心路由页，渲染 ImportCenter。
 */

import { ImportCenter } from '@/features/imports/ImportCenter'


/** 渲染导入中心页面。 */
export default function ImportsPage() {
  return <ImportCenter />
}
