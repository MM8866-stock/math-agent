// 模块职责：前端业务功能模块（frontend/src/features/settings/ModelServiceSettings.tsx）。
/**
 * 模块职责：模型服务设置页，加载服务商与绑定数据并按页签组织各用途配置。
 */

'use client'

import { useCallback, useEffect, useMemo, useState } from 'react'

import { getModelBindings, getModelProviders, type ModelBindingPurposeDto, type ModelProviderDto } from '@/lib/api'
import type { CurrentUser } from '@/lib/auth/types'
import { useCurrentUser } from '@/lib/auth/useCurrentUser'
import { toErrorView } from '@/lib/view-models/errors'
import { toProviderView } from '@/lib/view-models/settings'
import { ChatBindingPanel, type ChatBindingCopy } from './ChatBindingPanel'
import { CropModelTab } from './CropModelTab'
import { EmbeddingTab } from './EmbeddingTab'
import { RetrievalEmbeddingPanel } from './RetrievalEmbeddingPanel'
import { ModelAuditTab } from './ModelAuditTab'
import { ProviderTab } from './ProviderTab'
import { AccessDenied } from './ReviewPolicySettings'
import { UsageTab } from './UsageTab'


type SettingsTab = 'purpose' | 'split' | 'crop' | 'processing' | 'provider' | 'usage' | 'audit'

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

/** 渲染模型服务设置：非管理员显示无权访问，否则按页签展示用途、服务商与变更记录。 */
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
      {error ? <p role="alert" className="rounded-xl border border-rose-200 bg-rose-50/80 p-3.5 text-sm text-rose-700 shadow-2xs">{error}</p> : null}
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
        {providers.map((provider) => (
          <div key={provider.id} className="card-elevated rounded-xl border border-slate-200/80 bg-white p-4 transition-all hover:-translate-y-0.5">
            <div className="flex items-center justify-between">
              <p className="font-semibold text-slate-900">{provider.name}</p>
              <span className="size-2 rounded-full bg-emerald-500" title="已配置" />
            </div>
            <p className="mt-1.5 font-mono text-xs text-slate-500">{toProviderView(provider).keyLabel}</p>
          </div>
        ))}
      </div>
      <div className="card-elevated overflow-hidden rounded-2xl border border-slate-200/80 bg-white">
        <div className="border-b border-slate-200/80 bg-slate-50/50 p-2.5">
          <nav aria-label="模型设置标签" className="flex gap-1.5 overflow-x-auto">
            {([
              ['purpose', '题目向量'],
              ['split', '切题模型'],
              ['crop', '裁剪模型'],
              ['processing', '题目初加工'],
              ['provider', '服务商连接'],
              ['usage', '用量统计'],
              ['audit', '变更记录'],
            ] as const).map(([value, label]) => (
              <button
                key={value}
                type="button"
                onClick={() => setTab(value)}
                className={`rounded-xl px-4 py-2 text-sm font-medium transition-all ${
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
        <div className="p-6">
          {tab === 'purpose' ? <EmbeddingTab purpose={purpose} providers={providers} onRefresh={refresh} /> : null}
          {tab === 'split' ? <ChatBindingPanel purpose="question_split" purposeDto={splitPurpose} providers={providers} copy={SPLIT_COPY} onRefresh={refresh} /> : null}
          {tab === 'crop' ? <CropModelTab purposes={purposes} providers={providers} splitPurpose={splitPurpose} onRefresh={refresh} /> : null}
          {tab === 'processing' ? <div className="space-y-8">
            <ChatBindingPanel purpose="question_enrichment" purposeDto={purposes.find((p) => p.purpose === 'question_enrichment') || null} providers={providers} copy={PROCESSING_COPY} onRefresh={refresh} />
            <RetrievalEmbeddingPanel purpose={purposes.find((p) => p.purpose === 'question_retrieval_embedding') || null} providers={providers} onRefresh={refresh} />
          </div> : null}
          {tab === 'provider' ? <ProviderTab providers={providers} boundProviderIds={boundProviderIds} protectedProviderIds={protectedProviderIds} onRefresh={refresh} /> : null}
          {tab === 'usage' ? <UsageTab /> : null}
          {tab === 'audit' ? <ModelAuditTab providers={providers} purposes={purposes} /> : null}
        </div>
      </div>
    </section>
  )
}
