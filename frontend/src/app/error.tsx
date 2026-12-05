// 模块职责：全局路由错误边界（frontend/src/app/error.tsx）。
/**
 * 模块职责：捕获路由段内的未预期渲染错误，提供重试与返回导入中心的恢复入口。
 */

'use client'

import Link from 'next/link'
import { AlertTriangle } from 'lucide-react'
import { useEffect } from 'react'

export default function GlobalSegmentError({
  error,
  reset,
}: {
  error: Error & { digest?: string }
  reset: () => void
}) {
  useEffect(() => {
    console.error(error)
  }, [error])

  return (
    <main className="flex min-h-[70vh] items-center justify-center px-6 py-16">
      <section className="w-full max-w-md rounded-2xl border border-slate-200 bg-white p-8 text-center shadow-sm">
        <span className="mx-auto flex size-12 items-center justify-center rounded-full bg-rose-50 text-rose-700">
          <AlertTriangle aria-hidden="true" className="size-6" />
        </span>
        <h1 className="mt-5 text-2xl font-semibold text-slate-950">页面渲染异常</h1>
        <p className="mt-2 text-sm leading-6 text-slate-600">
          当前页面遇到未预期错误，已阻止影响其他模块。你可以重试加载，或返回导入中心继续工作。
        </p>
        {error.digest ? (
          <p className="mt-2 font-mono text-xs text-slate-400">错误编号：{error.digest}</p>
        ) : null}
        <div className="mt-6 flex flex-wrap justify-center gap-3">
          <button
            type="button"
            onClick={() => reset()}
            className="rounded-lg bg-slate-950 px-4 py-2.5 text-sm font-medium text-white hover:bg-slate-800"
          >
            重试加载
          </button>
          <Link
            href="/imports"
            className="rounded-lg border border-slate-300 bg-white px-4 py-2.5 text-sm font-medium text-slate-700 hover:bg-slate-50"
          >
            返回导入中心
          </Link>
        </div>
      </section>
    </main>
  )
}
