'use client'

import { useCallback, useEffect, useMemo, useState } from 'react'

import { getLlmBindings, getMineruStatus, getModelBindings, getModelProviders, type LlmBindingPurposeDto, type MineruStatusDto, type ModelBindingPurposeDto, type ModelProviderDto } from '@/lib/api'
import type { CurrentUser } from '@/lib/auth/types'
import { useCurrentUser } from '@/lib/auth/useCurrentUser'
import { useLatestRequest } from '@/lib/hooks/useLatestRequest'
import { toErrorView } from '@/lib/view-models/errors'
import { toProviderView } from '@/lib/view-models/settings'
import { PurposesTab } from './PurposesTab'
import { MetricsAndAuditTab } from './MetricsAndAuditTab'
import { PlaygroundTab } from './PlaygroundTab'
import { ProviderTab } from './ProviderTab'
import { AccessDenied } from './ReviewPolicySettings'


type SettingsTab = 'purpose' | 'provider' | 'playground' | 'audit'

const loadSettings = () => Promise.all([getModelProviders(), getModelBindings(), getLlmBindings(), getMineruStatus()])

export function ModelServiceSettings({ user }: { user?: CurrentUser }) {
  const detectedUser = useCurrentUser()
  const currentUser = user ?? detectedUser
  const [providers, setProviders] = useState<ModelProviderDto[]>([])
  const [purposes, setPurposes] = useState<ModelBindingPurposeDto[]>([])
  const [llmPurposes, setLlmPurposes] = useState<LlmBindingPurposeDto[]>([])
  const [mineru, setMineru] = useState<MineruStatusDto | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [tab, setTab] = useState<SettingsTab>('purpose')
  const requests = useLatestRequest()

  const refresh = useCallback(async () => {
    const request = requests.next()
    const [providerResult, bindingResult, llmResult, mineruResult] = await loadSettings()
    if (!request.isCurrent()) return
    setProviders(providerResult)
    setPurposes(bindingResult)
    setLlmPurposes(llmResult)
    setMineru(mineruResult)
    setError(null)
  }, [requests])

  useEffect(() => {
    if (currentUser.role !== 'admin') return
    let cancelled = false
    const request = requests.next()
    void loadSettings()
      .then(([providerResult, bindingResult, llmResult, mineruResult]) => {
        if (!request.isCurrent()) return
        setProviders(providerResult); setPurposes(bindingResult)
        setLlmPurposes(llmResult); setMineru(mineruResult)
      })
      .catch((loadError) => { if (!cancelled) setError(toErrorView(loadError).message) })
      .finally(() => { if (!cancelled) setLoading(false) })
    return () => { cancelled = true; requests.invalidate() }
  }, [currentUser.role, requests])

  const purpose = purposes.find((item) => item.purpose === 'question_embedding') || null
  const boundProviderIds = useMemo(() => new Set([...purposes, ...llmPurposes].flatMap((item) => item.versions.map((binding) => binding.provider_id))), [purposes, llmPurposes])

  if (currentUser.role !== 'admin') return <AccessDenied />
  if (loading) return <section aria-label="正在加载模型服务" className="h-96 animate-pulse rounded-xl bg-slate-200" />

  return (
    <section className="min-w-0 space-y-5">
      <header><h1 className="text-2xl font-semibold text-slate-950">模型服务</h1><p className="mt-1 text-sm text-slate-600">统一管理模型用途、服务商连接和配置版本。</p></header>
      {error ? <p role="alert" className="rounded-lg bg-red-50 p-3 text-sm text-red-700">{error}</p> : null}
      <div className="grid gap-3 md:grid-cols-2">
        {providers.map((provider) => <div key={provider.id} className="rounded-xl border border-slate-200 bg-white p-4"><p className="font-medium">{provider.name}</p><p className="mt-1 text-sm text-slate-600">{toProviderView(provider).keyLabel}</p></div>)}
      </div>
      <div className="rounded-xl border border-slate-200 bg-white">
        <nav role="tablist" aria-label="模型设置标签" className="flex overflow-x-auto border-b border-slate-200 p-2">{([['purpose', '模型用途'], ['provider', '服务商连接'], ['playground', '在线调试'], ['audit', '监控与审计']] as const).map(([value, label]) => <button key={value} id={`model-settings-tab-${value}`} type="button" role="tab" aria-selected={tab === value} aria-controls={`model-settings-panel-${value}`} onClick={() => setTab(value)} className={`rounded-lg px-4 py-2 text-sm font-medium ${tab === value ? 'bg-slate-950 text-white' : 'text-slate-600'}`}>{label}</button>)}</nav>
        <div id={`model-settings-panel-${tab}`} role="tabpanel" aria-labelledby={`model-settings-tab-${tab}`} className="min-w-0 p-5">{tab === 'purpose' ? <PurposesTab embedding={purpose} llmPurposes={llmPurposes} mineru={mineru} providers={providers} onRefresh={refresh} /> : tab === 'provider' ? <ProviderTab providers={providers} boundProviderIds={boundProviderIds} onRefresh={refresh} /> : tab === 'playground' ? <PlaygroundTab purpose={purpose} llmBindings={llmPurposes.find((p) => p.purpose === 'llm_analyzer')?.versions || []} onRefresh={refresh} /> : <MetricsAndAuditTab providers={providers} purposes={purposes} llmPurposes={llmPurposes} />}</div>
      </div>
    </section>
  )
}
