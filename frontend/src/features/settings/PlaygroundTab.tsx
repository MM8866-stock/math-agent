'use client'

import type { ModelBindingPurposeDto } from '@/lib/api'
import { EmbeddingSimilarityTester } from './EmbeddingSimilarityTester'


interface PlaygroundTabProps {
  purpose: ModelBindingPurposeDto | null
  onRefresh: () => Promise<void>
}

export function PlaygroundTab({ purpose, onRefresh }: PlaygroundTabProps) {
  return (
    <section aria-label="在线调试沙盒" className="space-y-4">
      <div>
        <h2 className="text-lg font-semibold">在线调试沙盒</h2>
        <p className="mt-1 text-sm text-slate-600">使用固定题目向量配置比较两个样本，不会修改题库或审核状态。</p>
      </div>
      <EmbeddingSimilarityTester bindings={purpose?.versions || []} onRefresh={onRefresh} />
    </section>
  )
}
