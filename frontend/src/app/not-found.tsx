// 模块职责：全局 404 页面（frontend/src/app/not-found.tsx）。
/**
 * 模块职责：当访问不存在的路由时展示中文引导与返回入口。
 */

import { FileQuestion } from 'lucide-react'
import Link from 'next/link'

export default function NotFound() {
  return (
    <main className="flex min-h-[70vh] items-center justify-center px-6 py-16">
      <section className="w-full max-w-md rounded-2xl border border-slate-200 bg-white p-8 text-center shadow-sm">
        <span className="mx-auto flex size-12 items-center justify-center rounded-full bg-slate-100 text-slate-600">
          <FileQuestion aria-hidden="true" className="size-6" />
        </span>
        <h1 className="mt-5 text-2xl font-semibold text-slate-950">页面不存在</h1>
        <p className="mt-2 text-sm leading-6 text-slate-600">
          你访问的地址不存在或已被移除，请检查链接或返回控制台首页。
        </p>
        <div className="mt-6 flex flex-wrap justify-center gap-3">
          <Link
            href="/imports"
            className="rounded-lg bg-slate-950 px-4 py-2.5 text-sm font-medium text-white hover:bg-slate-800"
          >
            返回导入中心
          </Link>
          <Link
            href="/questions"
            className="rounded-lg border border-slate-300 bg-white px-4 py-2.5 text-sm font-medium text-slate-700 hover:bg-slate-50"
          >
            前往题目库
          </Link>
        </div>
      </section>
    </main>
  )
}
