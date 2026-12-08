// 模块职责：前端业务功能模块（frontend/src/features/settings/ModelServiceSettings.tsx）。
/**
 * 模块职责：模型服务设置页，加载服务商与绑定数据并按页签组织各用途配置。
 */

'use client'

import { CheckCircle2, CircleAlert } from 'lucide-react'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'

import { getModelBindings, getModelProviders, type ModelBindingDto, type ModelBindingPurposeDto, type ModelProviderDto } from '@/lib/api'
import { useCurrentUser } from '@/lib/auth/useCurrentUser'
import { toErrorView } from '@/lib/view-models/errors'
import { isProviderConnectionSuccess, PURPOSE_ORDER, toProviderView } from '@/lib/view-models/settings'
import { ChatBindingPanel, type ChatBindingCopy } from './ChatBindingPanel'
import { CropModelTab } from './CropModelTab'
import { EmbeddingTab } from './EmbeddingTab'
import { RetrievalEmbeddingPanel } from './RetrievalEmbeddingPanel'
import { ModelAuditTab } from './ModelAuditTab'
import { ProviderTab, type ProviderBindingUsage } from './ProviderTab'
import { AccessDenied } from './ReviewPolicySettings'
import { UsageTab } from './UsageTab'


type SettingsTab = 'purpose' | 'split' | 'crop' | 'processing' | 'provider' | 'usage' | 'audit'

const SETTINGS_TABS: ReadonlyArray<readonly [SettingsTab, string]> = [
  ['provider', '服务商连接'],
  ['crop', '裁剪模型'],
  ['purpose', '题目向量'],
  ['split', '切题模型'],
  ['processing', '题目初加工'],
  ['usage', '用量统计'],
  ['audit', '变更记录'],
]

const TAB_GUIDES: Record<SettingsTab, string> = {
  purpose: '影响环节：导入自动查重与题库相似题检索。启用后为入库题目生成向量表示。',
  split: '影响环节：传统文本切题流程；启用后对后续新导入任务生效，不影响已有候选题。',
  crop: '影响环节：PDF 定位裁剪、视觉主识别、AI 图文异常审核与元数据标注，决定核心导入通道是否就绪。',
  processing: '影响环节：题目正式入库后的特征卡提炼与检索增强，独立运行、不阻塞导入和审核主流程。',
  provider: '推荐第一步：先添加模型服务商（API 地址与密钥）并完成连通性测试，再为各业务用途绑定具体模型。',
  usage: '汇总各时间段内不同模型与用途的 Token 消耗及估算费用，可下钻查看单次导入任务明细。',
  audit: '按时间倒序保留所有服务商与模型配置变更记录，便于排查版本切换影响。',
}

function parseSettingsTab(raw: string | null): SettingsTab {
  if (raw && SETTINGS_TABS.some(([value]) => value === raw)) return raw as SettingsTab
  return 'provider'
}

const PROCESSING_COPY: ChatBindingCopy = {
  noun: '题目初加工模型', heading: '题目初加工模型配置',
  description: '为正式题生成完整性结论、数学题意、解法骨架、知识与方法特征卡。独立配置，不回退到审核、元数据或切题模型。',
  empty: '尚未添加题目初加工模型配置', modelField: '初加工模型',
  activateImpact: '仅影响后续新发布题与显式重新分析；已有任务保留冻结配置，不自动处理存量。',
  deactivateImpact: '新分析会明确记录配置不可用；不影响入库与审核结论，已有任务不改写快照。',
  deleteImpact: '配置版本删除后不可恢复；后续新分析可能不可用，已有任务不改写快照。',
}

/** 切题模型的文案只有一处用途，直接写在这里，不跟随裁剪用途复用。 */
const SPLIT_COPY: ChatBindingCopy = {
  noun: '切题模型',
  heading: '切题模型配置',
  description: '配置切题使用的大模型；启用后对后续导入任务立即生效，不影响已有候选题。',
  empty: '尚未添加切题模型配置',
  modelField: '切题模型',
  activateImpact: '启用后立即对后续导入任务生效；当前生效版本会转为已停用历史配置。',
  deactivateImpact: '停用后新建导入会因没有可用切题模型而被拒绝；配置与历史记录保留，随时可恢复。',
  deleteImpact: '该配置正在使用中；删除后新建导入将无法切题，配置版本与历史记录会被删除，无法恢复。',
}

const PROTECTED_BINDING_STATUSES = new Set([
  'active',
  'ready',
  'testing',
  'rebuilding',
  'switching',
])

function providerStatusDot(provider: ModelProviderDto): { color: string; title: string } {
  if (!provider.enabled) return { color: 'bg-slate-300', title: '已停用' }
  if (provider.connection_status === 'failed') return { color: 'bg-rose-500', title: '连接测试失败' }
  if (isProviderConnectionSuccess(provider.connection_status)) return { color: 'bg-emerald-500', title: '连接正常' }
  return { color: 'bg-amber-400', title: '已配置，尚未测试连接' }
}

type BindingCapabilityRequirement = 'chat' | 'vision' | 'embedding'

function evaluateBindingReadiness(
  binding: ModelBindingDto | null | undefined,
  providersById: Map<string, ModelProviderDto>,
  requirement: BindingCapabilityRequirement,
): { ready: boolean; issue: string | null } {
  if (!binding) return { ready: false, issue: '未配置' }
  if (!binding.enabled) return { ready: false, issue: '已停用' }
  const provider = providersById.get(binding.provider_id)
  if (!provider || !provider.enabled) return { ready: false, issue: '服务商已停用' }
  const model = provider.models.find((item) => item.id === binding.model_name)
  if (!model) return { ready: false, issue: '模型已移除' }
  if (requirement === 'embedding') {
    return model.supports_embeddings ? { ready: true, issue: null } : { ready: false, issue: '缺向量能力' }
  }
  if (!model.supports_chat) return { ready: false, issue: '缺对话能力' }
  if (requirement === 'vision' && model.supports_images !== true) {
    return { ready: false, issue: '缺图像能力' }
  }
  return { ready: true, issue: null }
}

/** 渲染模型服务设置：非管理员显示无权访问，否则按页签展示用途、服务商与变更记录。 */
export function ModelServiceSettings() {
  const currentUser = useCurrentUser()
  const [providers, setProviders] = useState<ModelProviderDto[]>([])
  const [purposes, setPurposes] = useState<ModelBindingPurposeDto[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [tab, setTabState] = useState<SettingsTab>(() =>
    typeof window !== 'undefined' ? parseSettingsTab(new URLSearchParams(window.location.search).get('tab')) : 'provider',
  )
  const refreshSeq = useRef(0)

  const selectTab = useCallback((next: SettingsTab) => {
    setTabState(next)
    if (typeof window === 'undefined') return
    try {
      const url = new URL(window.location.href)
      if (next === 'provider') url.searchParams.delete('tab')
      else url.searchParams.set('tab', next)
      window.history.replaceState(window.history.state, '', `${url.pathname}${url.search}${url.hash}`)
    } catch {
      // 忽略测试环境或受限历史 API 的异常
    }
  }, [])

  const refresh = useCallback(async () => {
    const seq = ++refreshSeq.current
    const [providerResult, bindingResult] = await Promise.all([getModelProviders(), getModelBindings()])
    if (seq !== refreshSeq.current) return
    setProviders(providerResult)
    setPurposes(bindingResult)
    setError(null)
  }, [])

  useEffect(() => {
    if (currentUser.role !== 'admin') return
    let cancelled = false
    const seq = ++refreshSeq.current
    void Promise.all([getModelProviders(), getModelBindings()])
      .then(([providerResult, bindingResult]) => {
        if (!cancelled && seq === refreshSeq.current) {
          setProviders(providerResult)
          setPurposes(bindingResult)
        }
      })
      .catch((loadError) => { if (!cancelled) setError(toErrorView(loadError).message) })
      .finally(() => { if (!cancelled) setLoading(false) })
    return () => { cancelled = true }
  }, [currentUser.role])

  const splitPurpose = purposes.find((item) => item.purpose === 'question_split') || null
  const purpose = purposes.find((item) => item.purpose === 'question_embedding') || null
  const providersById = useMemo(() => new Map(providers.map((item) => [item.id, item])), [providers])
  const enabledProviders = useMemo(() => providers.filter((item) => item.enabled), [providers])
  const connectedProviderCount = useMemo(
    () => enabledProviders.filter((item) => isProviderConnectionSuccess(item.connection_status)).length,
    [enabledProviders],
  )
  const coreCropChecks = useMemo(() => {
    const specs: ReadonlyArray<{ purpose: string; shortLabel: string }> = [
      { purpose: 'question_layout', shortLabel: '定位' },
      { purpose: 'question_extract_vision', shortLabel: '主识别' },
      { purpose: 'question_review', shortLabel: '审核' },
    ]
    return specs.map((spec) => {
      const dto = purposes.find((item) => item.purpose === spec.purpose)
      const check = evaluateBindingReadiness(dto?.active, providersById, 'vision')
      return { ...spec, ...check }
    })
  }, [providersById, purposes])
  const coreCropReadyCount = coreCropChecks.filter((item) => item.ready).length
  const missingCoreCrop = coreCropChecks.filter((item) => !item.ready)
  const embeddingCheck = evaluateBindingReadiness(purpose?.active, providersById, 'embedding')
  const enrichmentCheck = evaluateBindingReadiness(
    purposes.find((item) => item.purpose === 'question_enrichment')?.active,
    providersById,
    'chat',
  )

  const readinessSteps: ReadonlyArray<{
    step: string
    title: string
    badge: string
    targetTab: SettingsTab
    ready: boolean
    detail: string
  }> = [
    {
      step: '第 1 步',
      title: '服务商连接',
      badge: enabledProviders.length === 0
        ? '未添加'
        : connectedProviderCount > 0
          ? `${connectedProviderCount}/${enabledProviders.length}`
          : '待测试',
      targetTab: 'provider',
      ready: connectedProviderCount > 0,
      detail: enabledProviders.length === 0
        ? '尚未添加可用服务商'
        : connectedProviderCount > 0
          ? `已连通 ${connectedProviderCount}/${enabledProviders.length} 个服务商`
          : `已添加 ${enabledProviders.length} 个，待测试连通`,
    },
    {
      step: '第 2 步',
      title: '裁剪与审核模型',
      badge: missingCoreCrop.length === 0
        ? '3/3'
        : `缺${missingCoreCrop.map((item) => item.shortLabel).join('/')}`,
      targetTab: 'crop',
      ready: missingCoreCrop.length === 0,
      detail: missingCoreCrop.length === 0
        ? '定位、主识别与审核模型均已就绪（3/3）'
        : `核心识别/审核已就绪 ${coreCropReadyCount}/3；待处理：${missingCoreCrop.map((item) => `${item.shortLabel}（${item.issue}）`).join('、')}`,
    },
    {
      step: '第 3 步',
      title: '查重向量',
      badge: embeddingCheck.ready ? '已就绪' : (embeddingCheck.issue ?? '未配置'),
      targetTab: 'purpose',
      ready: embeddingCheck.ready,
      detail: embeddingCheck.ready && purpose?.active
        ? `当前生效：${purpose.active.model_name}`
        : purpose?.active && !purpose.active.enabled
          ? '当前配置已停用（影响导入查重）'
          : `${embeddingCheck.issue ?? '未配置'}（影响导入查重）`,
    },
    {
      step: '第 4 步',
      title: '初加工增强',
      badge: enrichmentCheck.ready ? '已启用' : '可选',
      targetTab: 'processing',
      ready: enrichmentCheck.ready,
      detail: enrichmentCheck.ready ? '已启用入库特征提炼' : '按需启用，不阻塞基础导入',
    },
  ]

  // 汇总每个服务商被哪些用途引用（含主绑定与已审批备用模型），供服务商卡片明示阻塞原因及编辑前影响提醒。
  const allBindings = useMemo(() => purposes.flatMap((item) => item.versions), [purposes])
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
      .flatMap((item) => item.versions)
      .filter((binding) => PROTECTED_BINDING_STATUSES.has(binding.status))
      .map((binding) => binding.provider_id),
  ), [purposes])
  const providerBindings = useMemo(() => {
    const order = new Map<string, number>(PURPOSE_ORDER.map((item, idx) => [item, idx]))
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
      for (const binding of item.versions) {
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
  if (loading) return <section aria-label="正在加载模型服务" className="h-96 animate-pulse rounded-xl bg-slate-200" />

  return (
    <section className="space-y-6">
      <header>
        <div className="flex items-center gap-2">
          <span className="inline-flex items-center rounded-md bg-indigo-50 px-2 py-0.5 text-xs font-medium text-indigo-700 ring-1 ring-inset ring-indigo-700/10">
            算力与模型管理
          </span>
        </div>
        <h2 className="mt-1 text-2xl font-bold tracking-tight text-slate-900">模型服务</h2>
        <p className="mt-1 text-sm text-slate-500">统一管理向量、切题与识别模型用途、服务商凭据连接和配置版本。</p>
      </header>
      {error ? (
        <div role="alert" className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-rose-200 bg-rose-50/80 p-3.5 text-sm text-rose-700 shadow-2xs">
          <span>{error}</span>
          <button
            type="button"
            onClick={() => void refresh().catch((cause) => setError(toErrorView(cause).message))}
            className="rounded-lg border border-rose-300 bg-white px-3 py-1 text-xs font-medium text-rose-700 hover:bg-rose-50"
          >
            重试
          </button>
        </div>
      ) : null}
      <section aria-label="模型配置就绪清单" className="flex flex-wrap items-center gap-2 rounded-xl border border-slate-200/80 bg-white px-4 py-3 shadow-2xs">
        <span className="mr-1 text-xs font-semibold text-slate-500">配置顺序</span>
        {readinessSteps.map((item) => (
          <button
            key={item.step}
            type="button"
            title={item.detail}
            onClick={() => selectTab(item.targetTab)}
            className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-xs font-medium transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-indigo-600 ${
              tab === item.targetTab
                ? 'border-indigo-400 bg-indigo-50 text-indigo-700'
                : item.ready
                  ? 'border-emerald-200 bg-emerald-50/50 text-emerald-800 hover:border-emerald-300'
                  : 'border-amber-200 bg-amber-50/50 text-amber-900 hover:border-amber-300'
            }`}
          >
            {item.ready ? (
              <CheckCircle2 aria-hidden="true" className="size-3.5 shrink-0 text-emerald-600" />
            ) : (
              <CircleAlert aria-hidden="true" className="size-3.5 shrink-0 text-amber-600" />
            )}
            <span>{item.step} · {item.title}</span>
            <span className={`rounded-full px-1.5 py-0.5 text-[11px] font-medium ${item.ready ? 'bg-emerald-100/80 text-emerald-800' : 'bg-amber-100/80 text-amber-900'}`}>
              {item.badge}
            </span>
          </button>
        ))}
      </section>
      {providers.length > 0 ? (
        <div className="flex flex-wrap gap-2">
          {providers.map((provider) => {
            const dot = providerStatusDot(provider)
            return (
              <button
                key={provider.id}
                type="button"
                onClick={() => selectTab('provider')}
                className="inline-flex items-center gap-2 rounded-xl border border-slate-200/80 bg-white px-3.5 py-2 text-left text-xs shadow-2xs transition-colors hover:border-slate-300 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-indigo-600"
              >
                <span className={`size-2 shrink-0 rounded-full ${dot.color}`} title={dot.title} aria-label={dot.title} />
                <span className="font-semibold text-slate-900">{provider.name}</span>
                <span className="font-mono text-slate-500">{toProviderView(provider).keyLabel}</span>
              </button>
            )
          })}
        </div>
      ) : null}
      <div className="card-elevated overflow-hidden rounded-2xl border border-slate-200/80 bg-white">
        <div className="border-b border-slate-200/80 bg-slate-50/50 p-2.5">
          <nav aria-label="模型设置标签" className="flex gap-1.5 overflow-x-auto">
            {SETTINGS_TABS.map(([value, label]) => (
              <button
                key={value}
                type="button"
                aria-pressed={tab === value}
                onClick={() => selectTab(value)}
                className={`shrink-0 whitespace-nowrap rounded-xl px-4 py-2 text-sm font-medium transition-all focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-indigo-600 ${
                  tab === value
                    ? 'bg-white text-indigo-600 shadow-xs font-semibold'
                    : 'text-slate-600 hover:bg-white/60 hover:text-slate-900'
                }`}
              >
                {label}
              </button>
            ))}
          </nav>
        </div>
        <div className="border-b border-slate-100 bg-slate-50/30 px-6 py-2.5 text-xs text-slate-600">
          {TAB_GUIDES[tab]}
        </div>
        <div className="p-6">
          {tab === 'purpose' ? <EmbeddingTab purpose={purpose} providers={providers} onRefresh={refresh} /> : null}
          {tab === 'split' ? <ChatBindingPanel purpose="question_split" purposeDto={splitPurpose} providers={providers} copy={SPLIT_COPY} onRefresh={refresh} /> : null}
          {tab === 'crop' ? <CropModelTab purposes={purposes} providers={providers} splitPurpose={splitPurpose} onRefresh={refresh} /> : null}
          {tab === 'processing' ? <div className="space-y-8">
            <ChatBindingPanel purpose="question_enrichment" purposeDto={purposes.find((p) => p.purpose === 'question_enrichment') || null} providers={providers} copy={PROCESSING_COPY} onRefresh={refresh} />
            <RetrievalEmbeddingPanel purpose={purposes.find((p) => p.purpose === 'question_retrieval_embedding') || null} providers={providers} onRefresh={refresh} />
          </div> : null}
          {tab === 'provider' ? <ProviderTab providers={providers} boundProviderIds={boundProviderIds} protectedProviderIds={protectedProviderIds} providerBindings={providerBindings} onSelectTab={selectTab} onRefresh={refresh} /> : null}
          {tab === 'usage' ? <UsageTab /> : null}
          {tab === 'audit' ? <ModelAuditTab providers={providers} /> : null}
        </div>
      </div>
    </section>
  )
}
