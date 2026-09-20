'use client'

import { useCallback, useEffect, useMemo, useState } from 'react'

import { getModelBindings, getModelProviders, type ModelBindingPurposeDto, type ModelProviderDto } from '@/lib/api'
import type { CurrentUser } from '@/lib/auth/types'
import { useCurrentUser } from '@/lib/auth/useCurrentUser'
import { toErrorView } from '@/lib/view-models/errors'
import { toProviderView } from '@/lib/view-models/settings'
import { EmbeddingTab } from './EmbeddingTab'
import { ModelAuditTab } from './ModelAuditTab'
import { ProviderTab } from './ProviderTab'
import { SplitModelTab } from './SplitModelTab'
import { AccessDenied } from './ReviewPolicySettings'


type SettingsTab = 'purpose' | 'split' | 'provider' | 'audit'

const PROTECTED_BINDING_STATUSES = new Set([
  'active',
  'ready',
  'testing',
  'rebuilding',
  'switching',
])

export function ModelServiceSettings({ user }: { user?: CurrentUser }) {
  const detectedUser = useCurrentUser()
  const currentUser = user ?? detectedUser
  const [providers, setProviders] = useState<ModelProviderDto[]>([])
  const [purposes, setPurposes] = useState<ModelBindingPurposeDto[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [tab, setTab] = useState<SettingsTab>('purpose')

  const refresh = useCallback(async () => {
    const [providerResult, bindingResult] = await Promise.all([getModelProviders(), getModelBindings()])
    setProviders(providerResult)
    setPurposes(bindingResult)
  }, [])

  useEffect(() => {
    if (currentUser.role !== 'admin') return
    let cancelled = false
    void Promise.all([getModelProviders(), getModelBindings()])
      .then(([providerResult, bindingResult]) => { if (!cancelled) { setProviders(providerResult); setPurposes(bindingResult) } })
      .catch((loadError) => { if (!cancelled) setError(toErrorView(loadError).message) })
      .finally(() => { if (!cancelled) setLoading(false) })
    return () => { cancelled = true }
  }, [currentUser.role])

  const splitPurpose = purposes.find((item) => item.purpose === 'question_split') || null
  const purpose = purposes.find((item) => item.purpose === 'question_embedding') || null
  // 服务商页签要展示每个服务商的模型，而模型只存在于绑定上；这里统一摊平一次。
  const allBindings = useMemo(() => purposes.flatMap((item) => item.versions), [purposes])
  const boundProviderIds = useMemo(() => new Set(allBindings.map((binding) => binding.provider_id)), [allBindings])
  const protectedProviderIds = useMemo(() => new Set(
    purposes
      .flatMap((item) => item.versions)
      .filter((binding) => PROTECTED_BINDING_STATUSES.has(binding.status))
      .map((binding) => binding.provider_id),
  ), [purposes])

  if (currentUser.role !== 'admin') return <AccessDenied />
  if (loading) return <section aria-label="正在加载模型服务" className="h-96 animate-pulse rounded-xl bg-slate-200" />

  return (
    <section className="space-y-5">
      <header><h1 className="text-2xl font-semibold text-slate-950">模型服务</h1><p className="mt-1 text-sm text-slate-600">统一管理模型用途、服务商连接和配置版本。</p></header>
      {error ? <p role="alert" className="rounded-lg bg-red-50 p-3 text-sm text-red-700">{error}</p> : null}
      <div className="grid gap-3 md:grid-cols-2">
        {providers.map((provider) => <div key={provider.id} className="rounded-xl border border-slate-200 bg-white p-4"><p className="font-medium">{provider.name}</p><p className="mt-1 text-sm text-slate-600">{toProviderView(provider).keyLabel}</p></div>)}
      </div>
      <div className="rounded-xl border border-slate-200 bg-white">
        <nav aria-label="模型设置标签" className="flex overflow-x-auto border-b border-slate-200 p-2">{([['purpose', '题目向量'], ['split', '切题模型'], ['provider', '服务商连接'], ['audit', '变更记录']] as const).map(([value, label]) => <button key={value} type="button" onClick={() => setTab(value)} className={`rounded-lg px-4 py-2 text-sm font-medium ${tab === value ? 'bg-slate-950 text-white' : 'text-slate-600'}`}>{label}</button>)}</nav>
        <div className="p-5">{tab === 'purpose' ? <EmbeddingTab purpose={purpose} providers={providers} onRefresh={refresh} /> : tab === 'split' ? <SplitModelTab purpose={splitPurpose} providers={providers} onRefresh={refresh} /> : tab === 'provider' ? <ProviderTab providers={providers} boundProviderIds={boundProviderIds} protectedProviderIds={protectedProviderIds} bindings={allBindings} onRefresh={refresh} /> : <ModelAuditTab providers={providers} purposes={purposes} />}</div>
      </div>
    </section>
  )
}
