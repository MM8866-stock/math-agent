'use client'

import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { getModelBindings, getModelProviders, type ModelBindingPurposeDto, type ModelProviderDto } from '@/lib/api'
import { useCurrentUser } from '@/lib/auth/useCurrentUser'
import { toErrorView } from '@/lib/view-models/errors'
import { isProviderConnectionSuccess } from '@/lib/view-models/settings'
import { AssignmentPanel, type AssignmentNavigation } from './AssignmentPanel'
import { ASSIGNMENTS, assignmentSpec, getSlot } from './assignmentSettings'
import { cropBindings } from './cropModelSettings'
import { ProviderTab, type ProviderBindingUsage } from './ProviderTab'
import { UsageTab } from './UsageTab'
import { AccessDenied } from './ReviewPolicySettings'

const SETTINGS_TABS = [
  ['providers', '服务商与模型'],
  ['assignments', '业务模型分配'],
  ['usage', '调用明细'],
] as const

type SettingsTab = typeof SETTINGS_TABS[number][0]
type Route = {
  tab: SettingsTab
  navigation?: AssignmentNavigation
}

const PROTECTED_BINDING_STATUSES = new Set(['active', 'ready', 'testing', 'rebuilding', 'switching'])

function assignmentNavigation(purpose?: string): AssignmentNavigation {
  return { purpose: purpose ? assignmentSpec(purpose)?.purpose : undefined }
}

function readRoute(): Route {
  if (typeof window === 'undefined') return { tab: 'providers' }
  const params = new URLSearchParams(window.location.search)
  if (params.get('tab') === 'usage') return { tab: 'usage' }
  const purpose = params.get('purpose')
  return params.get('tab') === 'assignments'
    ? { tab: 'assignments', navigation: assignmentNavigation(purpose ?? undefined) }
    : { tab: 'providers' }
}

export function ModelServiceSettings() {
  const currentUser = useCurrentUser()
  const [providers, setProviders] = useState<ModelProviderDto[]>([])
  const [purposes, setPurposes] = useState<ModelBindingPurposeDto[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [route, setRoute] = useState(readRoute)
  const refreshRequest = useRef<Promise<void> | null>(null)

  const navigate = (next: Route) => {
    setRoute(next)
    const url = new URL(window.location.href)
    url.searchParams.set('tab', next.tab)
    url.searchParams.delete('purpose')
    url.searchParams.delete('view')
    if (next.navigation?.purpose) url.searchParams.set('purpose', next.navigation.purpose)
    window.history.replaceState(window.history.state, '', url)
  }
  const goToAssignment = (purpose: string) => navigate({ tab: 'assignments', navigation: assignmentNavigation(purpose) })

  useEffect(() => {
    const onPopState = () => setRoute(readRoute())
    window.addEventListener('popstate', onPopState)
    return () => window.removeEventListener('popstate', onPopState)
  }, [])

  const refresh = useCallback(() => {
    const request: Promise<void> = Promise.all([getModelProviders(), getModelBindings()])
      .then(([providerResult, bindingResult]) => {
        if (refreshRequest.current !== request) return refreshRequest.current ?? undefined
        setProviders(providerResult)
        setPurposes(bindingResult)
        setError(null)
      }, (cause: unknown) => {
        if (refreshRequest.current !== request) return refreshRequest.current ?? undefined
        setError(toErrorView(cause).message)
        throw cause
      })
    refreshRequest.current = request
    return request
  }, [])

  useEffect(() => {
    if (currentUser.role !== 'admin') return
    let cancelled = false
    const finish = () => { if (!cancelled) setLoading(false) }
    void refresh().then(finish, finish)
    return () => { cancelled = true }
  }, [currentUser.role, refresh])

  // 汇总每个服务商被哪些用途引用（含主绑定与已审批备用模型），供服务商卡片明示阻塞原因及编辑前影响提醒。
  const allBindings = useMemo(() => purposes.flatMap(cropBindings), [purposes])
  const boundProviderIds = useMemo(() => {
    const ids = new Set<string>()
    for (const binding of allBindings) {
      ids.add(binding.provider_id)
      if (binding.fallback) ids.add(binding.fallback.provider_id)
    }
    return ids
  }, [allBindings])
  const protectedProviderIds = useMemo(() => new Set(
    purposes
      .flatMap(cropBindings)
      .filter((binding) => PROTECTED_BINDING_STATUSES.has(binding.status))
      .map((binding) => binding.provider_id),
  ), [purposes])
  const providerBindings = useMemo(() => {
    const order = new Map<string, number>(ASSIGNMENTS.map((item, idx) => [item.purpose, idx]))
    const sortPurposes = (values: Set<string>) =>
      Array.from(values).sort((left, right) => (order.get(left) ?? 999) - (order.get(right) ?? 999))
    const byProvider = new Map<string, {
      protectedSet: Set<string>
      historicalSet: Set<string>
      primarySet: Set<string>
      fallbackSet: Set<string>
      activeFallbackSet: Set<string>
      allSet: Set<string>
      activeBindings: Array<{ purpose: string; modelName: string; enabled: boolean; status: string; role: 'primary' | 'fallback' }>
    }>()
    const ensureEntry = (providerId: string) => {
      let entry = byProvider.get(providerId)
      if (!entry) {
        entry = {
          protectedSet: new Set(),
          historicalSet: new Set(),
          primarySet: new Set(),
          fallbackSet: new Set(),
          activeFallbackSet: new Set(),
          allSet: new Set(),
          activeBindings: [],
        }
        byProvider.set(providerId, entry)
      }
      return entry
    }
    for (const item of purposes) {
      for (const binding of cropBindings(item)) {
        const entry = ensureEntry(binding.provider_id)
        entry.primarySet.add(item.purpose)
        entry.allSet.add(item.purpose)
        if (PROTECTED_BINDING_STATUSES.has(binding.status)) {
          entry.protectedSet.add(item.purpose)
          if (binding.status !== 'active' || binding.enabled) {
            entry.activeBindings.push({
              purpose: item.purpose,
              modelName: binding.model_name,
              enabled: binding.enabled,
              status: binding.status,
              role: 'primary',
            })
          }
        } else {
          entry.historicalSet.add(item.purpose)
        }
        if (binding.fallback) {
          const fallbackEntry = ensureEntry(binding.fallback.provider_id)
          fallbackEntry.fallbackSet.add(item.purpose)
          fallbackEntry.allSet.add(item.purpose)
          if (PROTECTED_BINDING_STATUSES.has(binding.status) && (binding.status !== 'active' || binding.enabled)) {
            fallbackEntry.activeFallbackSet.add(item.purpose)
            fallbackEntry.activeBindings.push({
              purpose: item.purpose,
              modelName: binding.fallback.model_name,
              enabled: binding.enabled,
              status: binding.status,
              role: 'fallback',
            })
          } else {
            fallbackEntry.historicalSet.add(item.purpose)
          }
        }
      }
    }
    const result = new Map<string, ProviderBindingUsage>()
    for (const [providerId, entry] of byProvider.entries()) {
      result.set(providerId, {
        protectedPurposes: sortPurposes(entry.protectedSet),
        historicalPurposes: sortPurposes(entry.historicalSet),
        primaryPurposes: sortPurposes(entry.primarySet),
        fallbackPurposes: sortPurposes(entry.fallbackSet),
        activeFallbackPurposes: sortPurposes(entry.activeFallbackSet),
        allPurposes: sortPurposes(entry.allSet),
        activeBindings: entry.activeBindings,
      })
    }
    return result
  }, [purposes])

  if (currentUser.role !== 'admin') return <AccessDenied />
  if (loading && route.tab !== 'usage') return <section aria-label="正在加载模型服务" className="h-96 animate-pulse rounded-xl bg-slate-200" />

  const enabledProviders = providers.filter((provider) => provider.enabled)
  const connected = enabledProviders.filter((provider) => isProviderConnectionSuccess(provider.connection_status)).length
  const coreChecks = ASSIGNMENTS.map((spec) => {
    const dto = purposes.find((item) => item.purpose === spec.purpose)
    const slot = getSlot(spec, dto, providers)
    const issue = slot.enabled ? slot.issue : slot.optionalInactive ? null : slot.active ? slot.inactiveLabel : slot.issue ?? slot.inactiveLabel
    return { spec, issue, optionalInactive: slot.optionalInactive, inactiveLabel: slot.inactiveLabel }
  })
  const chip = 'rounded-full px-2.5 py-0.5 font-medium focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-blue-600'

  return <section className="space-y-4">
    <h1 className="text-2xl font-semibold tracking-tight text-slate-950">模型服务</h1>
    {!loading && <section aria-label="模型服务状态" className="flex flex-wrap items-center gap-x-3 gap-y-1.5 rounded-xl border border-slate-200 bg-white px-3 py-2 text-xs text-slate-600">
      <button type="button" className={`${chip} ${connected && connected === enabledProviders.length ? 'bg-emerald-50 text-emerald-800' : 'bg-amber-50 text-amber-900'}`} onClick={() => navigate({ tab: 'providers' })}>
        服务商已连通 {connected}/{enabledProviders.length}
      </button>
      {coreChecks.map(({ spec, issue, optionalInactive, inactiveLabel }) => <button key={spec.purpose} type="button" className={`${chip} ${optionalInactive ? 'bg-slate-100 text-slate-700 hover:bg-slate-200' : issue ? 'bg-amber-50 text-amber-900 hover:bg-amber-100' : 'bg-emerald-50 text-emerald-800 hover:bg-emerald-100'}`} onClick={() => goToAssignment(spec.purpose)}>
        {spec.title} · {optionalInactive ? inactiveLabel : issue ?? '就绪'}
      </button>)}
    </section>}
    <div className="space-y-4 rounded-2xl border border-slate-200 bg-white p-3 sm:p-4">
      <nav aria-label="模型设置标签" className="flex flex-wrap gap-1.5 border-b border-slate-200 pb-2">
        {SETTINGS_TABS.map(([tab, label]) => <button
          key={tab} type="button" aria-current={route.tab === tab ? 'page' : undefined}
          className={`rounded-lg px-3 py-2 text-sm font-medium ${route.tab === tab ? 'bg-slate-950 text-white' : 'text-slate-700 hover:bg-slate-100'}`}
          onClick={() => { if (route.tab !== tab) navigate({ tab }) }}
        >{label}</button>)}
      </nav>
      {error && route.tab !== 'assignments' && <div role="alert" className="flex flex-wrap items-center justify-between gap-2 rounded-lg bg-amber-50 p-3 text-sm text-amber-900">
        <p>配置列表刷新失败。{error}</p>
        <button type="button" className="rounded-lg border border-amber-300 px-2.5 py-1" onClick={() => void refresh().catch(() => undefined)}>重新读取</button>
      </div>}
      {route.tab === 'providers' && <ProviderTab
        providers={providers} boundProviderIds={boundProviderIds} protectedProviderIds={protectedProviderIds}
        providerBindings={providerBindings} stale={Boolean(error)} onSelectTab={goToAssignment} onRefresh={refresh}
      />}
      {route.tab === 'usage' && <UsageTab />}
      {route.tab === 'assignments' && <AssignmentPanel
        purposes={purposes} providers={providers} onRefresh={refresh} navigation={route.navigation} stale={Boolean(error)}
      />}
    </div>
  </section>
}
