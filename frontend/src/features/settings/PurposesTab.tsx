'use client'

import type { LlmBindingPurposeDto, MineruStatusDto, ModelBindingPurposeDto, ModelProviderDto } from '@/lib/api'
import { EmbeddingTab } from './EmbeddingTab'
import { PurposeCard } from './PurposeCard'

export function PurposesTab({ embedding, llmPurposes, mineru, providers, onRefresh }: {
  embedding: ModelBindingPurposeDto | null
  llmPurposes: LlmBindingPurposeDto[]
  mineru: MineruStatusDto | null
  providers: ModelProviderDto[]
  onRefresh: () => Promise<void>
}) {
  return <section aria-label="模型用途矩阵" className="grid items-start gap-4 xl:grid-cols-2">
    <article aria-label="题目向量" className="min-w-0 rounded-xl border border-slate-200 p-4"><EmbeddingTab purpose={embedding} providers={providers} onRefresh={onRefresh} /></article>
    {(['llm_analyzer', 'llm_auditor'] as const).map((key) => {
      const purpose = llmPurposes.find((item) => item.purpose === key)
      return purpose ? <PurposeCard key={key} purpose={purpose} providers={providers} onRefresh={onRefresh} /> : <article key={key} className="rounded-xl border border-slate-200 p-4"><h2 className="text-lg font-semibold">{key === 'llm_analyzer' ? '切题大模型' : '审核大模型'}</h2><p className="mt-2 text-sm text-slate-600">未取得用途状态，暂不可操作。</p></article>
    })}
    {mineru ? <PurposeCard purpose={mineru} providers={providers} onRefresh={onRefresh} /> : <article aria-label="MinerU OCR" className="rounded-xl border border-slate-200 p-4"><h2 className="text-lg font-semibold">MinerU OCR</h2><p className="mt-2 text-sm text-slate-600">部署配置，只读；暂未取得状态。</p></article>}
  </section>
}
