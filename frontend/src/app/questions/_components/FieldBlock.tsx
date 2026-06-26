import type { ReactNode } from 'react'

/**
 * 渲染题目详情中的字段块。
 *
 * 参数:
 * label: 字段标题。
 * children: 字段内容。
 *
 * 返回:
 * 带标题和内容的详情块。
 */
export function FieldBlock({
  label,
  children,
}: {
  label: string
  children: ReactNode
}) {
  return (
    <div className="rounded-2xl border bg-white p-4">
      <p className="mb-2 text-xs font-semibold uppercase tracking-wide text-slate-400">
        {label}
      </p>
      <div className="text-sm text-slate-800">{children}</div>
    </div>
  )
}

