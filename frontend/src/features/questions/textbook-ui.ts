'use client'

import { useEffect, useState } from 'react'

import { getTextbookCatalog, type TextbookCatalog, type TextbookNode } from '@/lib/api'
import { toErrorView } from '@/lib/view-models/errors'

export function nodeLabel(node: TextbookNode) {
  const number = node.id.split(':')[1]
  if (node.type === 'chapter' && /^\d+$/.test(number)) return `第 ${number} 章 ${node.title}`
  if (node.type === 'section' && /^\d+\.\d+$/.test(number)) return `${number} ${node.title}`
  return node.title
}

export function useTextbookCatalog(enabled: boolean) {
  const [catalog, setCatalog] = useState<TextbookCatalog | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [request, setRequest] = useState(0)
  useEffect(() => {
    if (!enabled || catalog) return
    const controller = new AbortController()
    void getTextbookCatalog(controller.signal).then(
      (result) => { if (!controller.signal.aborted) { setError(null); setCatalog(result) } },
      (failure: unknown) => { if (!controller.signal.aborted) setError(toErrorView(failure).message) },
    )
    return () => controller.abort()
  }, [catalog, enabled, request])
  return { catalog, error, retry: () => { setError(null); setRequest((value) => value + 1) } }
}

export const isLeaf = (node: TextbookNode) => node.type === 'section' || node.type === 'activity'
