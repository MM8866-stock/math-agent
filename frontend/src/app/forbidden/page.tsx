// 模块职责：前端页面路由与页面布局（frontend/src/app/forbidden/page.tsx）。
/**
 * 模块职责：无权限提示页，说明当前账号无法访问并给出返回入口。
 */

import type { Metadata } from 'next'
import { ShieldAlert } from 'lucide-react'
import Link from 'next/link'

export const metadata: Metadata = {
  title: '权限不足',
}


/** 渲染「权限不足」提示页，返回一个带返回导入中心链接的静态页面。 */
export default function ForbiddenPage() {
  return (
    <main className="flex min-h-[70vh] items-center justify-center px-6 py-16">
      <section className="w-full max-w-md rounded-2xl border border-slate-200 bg-white p-8 text-center shadow-sm">
        <span className="mx-auto flex size-12 items-center justify-center rounded-full bg-amber-50 text-amber-700">
          <ShieldAlert aria-hidden="true" className="size-6" />
        </span>
        <h1 className="mt-5 text-2xl font-semibold text-slate-950">权限不足</h1>
        <p className="mt-2 text-sm leading-6 text-slate-600">
          当前账号无法访问此页面。如需修改全局设置，请联系管理员。
        </p>
        <Link
          href="/imports"
          className="mt-6 inline-flex rounded-lg bg-slate-950 px-4 py-2.5 text-sm font-medium text-white hover:bg-slate-800"
        >
          返回导入中心
        </Link>
      </section>
    </main>
  )
}
