import { useEffect, useState } from 'react'

/** 从创建算起，包含排队时间。没有结束记录的历史任务不推算耗时。 */
export function GenerationElapsed({ created, finished, active }: {
  created?: string; finished?: string | null; active: boolean
}) {
  const [now, setNow] = useState(Date.now)
  useEffect(() => {
    if (!active || !created) return
    const timer = window.setInterval(() => setNow(Date.now()), 1000)
    return () => window.clearInterval(timer)
  }, [active, created])
  if (!created || (!active && !finished)) return null
  const elapsed = (finished ? Date.parse(finished) : now) - Date.parse(created)
  if (!Number.isFinite(elapsed) || elapsed < 0) return null
  return <span className="tabular-nums"> · 含排队耗时 {Math.floor(elapsed / 1000)} 秒</span>
}
