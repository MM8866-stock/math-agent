// 模块职责：前端共享 API、状态与视图逻辑（frontend/src/lib/hooks/useLatestRequest.ts）。

'use client'

import { useCallback, useMemo, useRef } from 'react'

export interface LatestRequestHandle {
  generation: number
  isCurrent: () => boolean
}

/**
 * 最新请求胜出：每次 next() 生成一代序号，旧请求 isCurrent() 为 false。
 * 组件卸载或主动 invalidate 时整代作废，避免 setState on unmounted。
 * 返回对象引用稳定，可安全放入 useCallback / useEffect 依赖。
 */
export function useLatestRequest() {
  const generationRef = useRef(0)

  const invalidate = useCallback(() => {
    generationRef.current += 1
  }, [])

  const next = useCallback((): LatestRequestHandle => {
    generationRef.current += 1
    const generation = generationRef.current
    return {
      generation,
      isCurrent: () => generation === generationRef.current,
    }
  }, [])

  return useMemo(
    () => ({ next, invalidate, generationRef }),
    [invalidate, next],
  )
}
