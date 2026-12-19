// 模块职责：监听学情图表容器可用宽度（打印态自动回退为未测量态以使用完整打印视口）。

'use client'

import { useCallback, useEffect, useState } from 'react'

export interface ChartWidthState {
  containerRef: (node: HTMLDivElement | null) => void
  containerWidth: number | null
}

/**
 * 订阅图表横向滚动容器的内容宽度：
 * - 首屏 SSR / 水合阶段返回 null，避免服务端与客户端尺寸不一致。
 * - 打印期间自动返回 null，确保 A4 打印沿用完整桌面视口比例。
 */
export function useChartWidth(): ChartWidthState {
  const [node, setNode] = useState<HTMLDivElement | null>(null)
  const [measuredWidth, setMeasuredWidth] = useState<number | null>(null)
  const [isPrinting, setIsPrinting] = useState(false)

  const containerRef = useCallback((element: HTMLDivElement | null) => {
    setNode(element)
  }, [])

  useEffect(() => {
    if (typeof window === 'undefined') return

    const handleBeforePrint = () => setIsPrinting(true)
    const handleAfterPrint = () => setIsPrinting(false)

    window.addEventListener('beforeprint', handleBeforePrint)
    window.addEventListener('afterprint', handleAfterPrint)

    const mediaQuery =
      typeof window.matchMedia === 'function' ? window.matchMedia('print') : null
    const handleMediaChange = (event: MediaQueryListEvent) => {
      setIsPrinting(event.matches)
    }
    if (mediaQuery && typeof mediaQuery.addEventListener === 'function') {
      mediaQuery.addEventListener('change', handleMediaChange)
    }

    return () => {
      window.removeEventListener('beforeprint', handleBeforePrint)
      window.removeEventListener('afterprint', handleAfterPrint)
      if (mediaQuery && typeof mediaQuery.removeEventListener === 'function') {
        mediaQuery.removeEventListener('change', handleMediaChange)
      }
    }
  }, [])

  useEffect(() => {
    if (!node) return

    const updateWidth = (rawWidth: number) => {
      if (!Number.isFinite(rawWidth) || rawWidth <= 0) return
      const next = Math.round(rawWidth)
      setMeasuredWidth((prev) => (prev === next ? prev : next))
    }

    if (typeof ResizeObserver !== 'undefined') {
      const observer = new ResizeObserver((entries) => {
        const entry = entries[0]
        if (!entry) return
        updateWidth(entry.contentRect.width)
      })
      observer.observe(node)
      return () => {
        observer.disconnect()
      }
    }

    if (typeof window === 'undefined') return
    const rafId = window.requestAnimationFrame(() => updateWidth(node.clientWidth))
    const handleResize = () => updateWidth(node.clientWidth)
    window.addEventListener('resize', handleResize)
    return () => {
      window.cancelAnimationFrame(rafId)
      window.removeEventListener('resize', handleResize)
    }
  }, [node])

  return {
    containerRef,
    containerWidth: isPrinting ? null : measuredWidth,
  }
}
