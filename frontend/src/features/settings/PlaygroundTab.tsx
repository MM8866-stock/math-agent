'use client'

import { useState } from 'react'
import type { LlmBindingDto, ModelBindingPurposeDto } from '@/lib/api'
import { EmbeddingSimilarityTester } from './EmbeddingSimilarityTester'
import { LlmSplitTester } from './LlmSplitTester'


interface PlaygroundTabProps {
  purpose: ModelBindingPurposeDto | null
  onRefresh: () => Promise<void>
  llmBindings?: LlmBindingDto[]
}

export function PlaygroundTab({ purpose, onRefresh, llmBindings = [] }: PlaygroundTabProps) {
  const [mode, setMode] = useState<'embedding' | 'llm'>('embedding')
  return (
    <section aria-label="在线调试沙盒" className="space-y-4">
      <div>
        <h2 className="text-lg font-semibold">在线调试沙盒</h2>
        <p className="mt-1 text-sm text-slate-600">使用固定配置试算，不会修改题库或审核状态。</p>
      </div>
      <div role="group" aria-label="试算模式" className="flex flex-wrap gap-2">{([['embedding', '向量比对测试'], ['llm', '大模型切题测试']] as const).map(([value, label]) => <button key={value} type="button" aria-pressed={mode === value} onClick={() => setMode(value)} className={`rounded-lg border px-3 py-2 text-sm ${mode === value ? 'bg-slate-950 text-white' : 'border-slate-300'}`}>{label}</button>)}</div>
      {mode === 'embedding' ? <EmbeddingSimilarityTester bindings={purpose?.versions || []} onRefresh={onRefresh} /> : <LlmSplitTester bindings={llmBindings} />}
    </section>
  )
}
