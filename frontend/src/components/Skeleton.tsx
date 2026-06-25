/**
 * 渲染加载占位骨架。
 *
 * 参数:
 * className: 追加到占位元素上的样式类名。
 *
 * 返回:
 * 带脉冲动画的占位块。
 */
export function Skeleton({ className = '' }: { className?: string }) {
  return (
    <div
      className={`animate-pulse rounded-xl bg-slate-200/50 ${className}`}
    />
  )
}
