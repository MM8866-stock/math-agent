// 模块职责：前端业务功能模块（frontend/src/features/settings/ProviderTab.tsx）。
/**
 * 模块职责：服务商列表页签，提供服务商的测试、停用、删除与配置入口。
 */

'use client'

import { useRef, useState } from 'react'

import { ConfirmDialog } from '@/components/ConfirmDialog'
import {
  deleteModelProvider,
  disableModelProvider,
  enableModelProvider,
  testModelProvider,
  type ModelProviderDto,
  type ModelUsageModelDto,
} from '@/lib/api'
import { connectionFailureText, toErrorView } from '@/lib/view-models/errors'
import { toProviderView, toPurposeLabel } from '@/lib/view-models/settings'

import { PriceDialog } from './PriceDialog'
import { ProviderSetupDialog, type ProviderActiveBindingRef } from './ProviderSetupDialog'

export type BindingTargetTab = 'purpose' | 'split' | 'crop' | 'processing'

/** 服务商被各用途绑定的摘要，用于明确展示停用/删除阻塞原因与快捷跳转。 */
export interface ProviderBindingUsage {
  protectedPurposes: string[]
  historicalPurposes: string[]
  primaryPurposes?: string[]
  fallbackPurposes?: string[]
  activeFallbackPurposes?: string[]
  allPurposes: string[]
  activeBindings?: ProviderActiveBindingRef[]
}

interface ProviderTabProps {
  providers: ModelProviderDto[]
  boundProviderIds: Set<string>
  protectedProviderIds: Set<string>
  providerBindings?: Map<string, ProviderBindingUsage>
  onSelectTab?: (tab: BindingTargetTab) => void
  onRefresh: () => Promise<void>
}

const BINDING_TAB_LABELS: Record<BindingTargetTab, string> = {
  purpose: '题目向量',
  split: '切题模型',
  crop: '裁剪模型',
  processing: '题目初加工',
}

function tabForPurpose(purpose: string): BindingTargetTab {
  if (purpose === 'question_embedding') return 'purpose'
  if (purpose === 'question_split') return 'split'
  if (purpose === 'question_enrichment' || purpose === 'question_retrieval_embedding') return 'processing'
  return 'crop'
}

// 冲突说明统一一处文案：列表已刷新，管理员需要重新操作。
const CONFLICT_REFRESH_TEXT = '配置已被其他管理员更新，列表已刷新，请重新操作。'

/** 渲染服务商列表与操作；支持停用/重新启用，并明示受绑定阻塞的用途。 */
export function ProviderTab({
  providers,
  boundProviderIds,
  protectedProviderIds,
  providerBindings,
  onSelectTab,
  onRefresh,
}: ProviderTabProps) {
  const [setupProvider, setSetupProvider] = useState<ModelProviderDto | 'new' | null>(null)
  const [confirmAction, setConfirmAction] = useState<{
    kind: 'disable' | 'enable' | 'delete'
    provider: ModelProviderDto
  } | null>(null)
  const [busyId, setBusyId] = useState<string | null>(null)
  const [testModels, setTestModels] = useState<Record<string, string>>({})
  const [priceModel, setPriceModel] = useState<ModelUsageModelDto | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [message, setMessage] = useState<string | null>(null)
  // 快速连点会在 busyId 生效前再次触发；这里用 ref 挡住同一服务商的并发操作。
  const runningRef = useRef(new Set<string>())

  const beginRun = (providerId: string) => {
    if (runningRef.current.has(providerId)) return false
    runningRef.current.add(providerId)
    setBusyId(providerId)
    setError(null)
    setNotice(null)
    setMessage(null)
    return true
  }

  const finishRun = (providerId: string) => {
    runningRef.current.delete(providerId)
    setBusyId(null)
  }

  // 刷新失败只补一条提示，不改写操作结果：列表仍是旧版本，界面不能假装没发生过。
  const refreshList = async () => {
    try {
      await onRefresh()
    } catch {
      // 刷新失败不改写操作结果，只提示列表可能已过期。
      setNotice('操作结果已返回，但配置列表刷新失败，请刷新页面确认最新状态。')
    }
  }

  const run = async (provider: ModelProviderDto, action: () => Promise<unknown>, success: string) => {
    if (!beginRun(provider.id)) return false
    try {
      await action()
      setMessage(success)
      await refreshList()
      return true
    } catch (cause) {
      const view = toErrorView(cause)
      setError(view.conflict ? CONFLICT_REFRESH_TEXT : view.message)
      await refreshList()
      return false
    } finally {
      finishRun(provider.id)
    }
  }

  /** 执行测试并保留真实结果；失败原因与冲突说明都照实显示。 */
  const runTest = async (provider: ModelProviderDto) => {
    const selected = testModels[provider.id]
    const validSelected = selected && provider.models.some((item) => item.id === selected) ? selected : undefined
    try {
      const result = await testModelProvider(provider.id, provider.version, validSelected)
      if (result.status !== 'success') {
        setError(connectionFailureText(result.failure_reason) || '模型连接测试失败，请检查服务地址和配置。')
        return
      }
      setMessage(`连接成功 · ${result.probe_kind}${result.model_name ? ` · ${result.model_name}` : ''} · ${Math.round(result.latency_ms)} ms`)
    } catch (cause) {
      const view = toErrorView(cause)
      setError(view.conflict ? CONFLICT_REFRESH_TEXT : view.message)
    }
  }

  const test = async (provider: ModelProviderDto) => {
    if (!beginRun(provider.id)) return
    try {
      await runTest(provider)
      // 成功和业务失败都会推进后端版本，冲突则说明列表已过期；这些结果都必须刷新。
      // 否则列表里的版本还是旧的，下一次测试或保存会继续拿过期版本重试。
      await refreshList()
    } finally {
      finishRun(provider.id)
    }
  }

  const confirm = async () => {
    if (!confirmAction) return
    const { kind, provider } = confirmAction
    const succeeded = await run(
      provider,
      () => kind === 'disable'
        ? disableModelProvider(provider.id, provider.version)
        : kind === 'enable'
          ? enableModelProvider(provider.id, provider.version)
          : deleteModelProvider(provider.id, provider.version),
      kind === 'disable' ? '服务已停用。' : kind === 'enable' ? '服务已启用。' : '服务已删除。',
    )
    if (succeeded) setConfirmAction(null)
  }

  return (
    <section aria-label="服务商连接" className="space-y-4">
      <div className="flex items-center justify-between gap-3">
        <div>
          <h2 className="text-lg font-semibold">服务商连接</h2>
          <p className="mt-1 text-sm text-slate-600">仅支持自定义端点；密钥和请求头值加密保存且不会回显。</p>
        </div>
        <button type="button" onClick={() => setSetupProvider('new')} className="rounded-lg bg-slate-950 px-4 py-2 text-sm font-medium text-white">添加 AI 服务</button>
      </div>
      {error ? <p role="alert" className="rounded-lg bg-red-50 p-3 text-sm text-red-700">{error}</p> : null}
      {message ? <p role="status" className="rounded-lg bg-emerald-50 p-3 text-sm text-emerald-800">{message}</p> : null}
      {notice ? <p role="status" className="rounded-lg bg-amber-50 p-3 text-sm text-amber-800">{notice}</p> : null}
      {!providers.length ? <div className="rounded-lg border border-dashed border-slate-300 p-10 text-center text-sm text-slate-500">还没有 AI 服务</div> : null}
      <div className="space-y-3">
        {providers.map((provider) => {
          const view = toProviderView(provider)
          const busy = busyId === provider.id
          const protectedBinding = protectedProviderIds.has(provider.id)
          const bound = boundProviderIds.has(provider.id)
          const usage = providerBindings?.get(provider.id)
          const disableDisabled = busy || !provider.enabled || protectedBinding
          const deleteDisabled = busy || provider.enabled || bound
          const disableTitle = busy
            ? '正在执行操作，请稍候。'
            : protectedBinding
              ? '正在被运行中配置使用。'
              : undefined
          const deleteTitle = busy
            ? '正在执行操作，请稍候。'
            : provider.enabled
              ? '删除前请先停用。'
              : bound
                ? '仍有用途绑定，请先清理绑定后再删除。'
                : undefined
          const connectionToneClass = view.connectionStatus.tone === 'success'
            ? 'text-emerald-700'
            : view.connectionStatus.tone === 'danger'
              ? 'text-rose-600'
              : 'text-slate-500'
          const blockerPurposes = provider.enabled
            ? (usage?.protectedPurposes ?? [])
            : (usage?.allPurposes ?? [])
          const blockerTabs = Array.from(new Set(blockerPurposes.map(tabForPurpose)))
          const showBlockerNotice = blockerPurposes.length > 0
            && ((provider.enabled && protectedBinding) || (!provider.enabled && bound))
          return (
            <article key={provider.id} className="rounded-xl border border-slate-200 p-4">
              <div className="flex flex-wrap items-start justify-between gap-3">
                <div className="min-w-0">
                  <h3 className="font-semibold text-slate-950">{view.name}</h3>
                  <p className="mt-1 break-all text-sm text-slate-600">{provider.api_url}</p>
                  <p className="mt-1 text-sm text-slate-600">{view.keyLabel} · {provider.api_style} · 已配置 {provider.models.length} 个模型</p>
                  {provider.models.some((item) => item.provider_model_id) ? (
                    <div className="mt-2 flex flex-wrap gap-1.5">
                      {provider.models.filter((item) => item.provider_model_id).map((item) => (
                        <button
                          key={item.id}
                          type="button"
                          disabled={busy}
                          onClick={() => setPriceModel({
                            provider_model_id: item.provider_model_id ?? null,
                            provider_name: view.name,
                            model: item.id,
                            calls: 0,
                            total_tokens: 0,
                            cost_micros: null,
                            input_price: item.input_price ?? null,
                            output_price: item.output_price ?? null,
                          })}
                          className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-slate-50 px-2 py-1 text-xs text-slate-700 hover:border-slate-300 hover:bg-slate-100 disabled:opacity-50"
                        >
                          <span className="font-medium text-slate-900">{item.alias || item.display_name || item.id}</span>
                          <span className="text-slate-500">
                            {item.input_price && item.output_price ? `¥${item.input_price} / ¥${item.output_price}` : '设置单价'}
                          </span>
                        </button>
                      ))}
                    </div>
                  ) : null}
                </div>
                <div className="text-right text-xs">
                  <p className={provider.enabled ? 'font-medium text-emerald-700' : 'text-slate-500'}>{view.enabledLabel}</p>
                  <p className={`mt-1 ${connectionToneClass}`}>{view.connectionStatus.label}</p>
                </div>
              </div>
              {showBlockerNotice ? (
                <div className="mt-3 flex flex-wrap items-center justify-between gap-2 rounded-lg bg-amber-50/70 px-3 py-2 text-xs text-amber-900">
                  <span>
                    {provider.enabled
                      ? `以下运行中用途正在使用，暂不可停用：${blockerPurposes.map(toPurposeLabel).join('、')}`
                      : (() => {
                        const hasPrimary = (usage?.primaryPurposes?.length ?? 0) > 0
                        const hasFallback = (usage?.fallbackPurposes?.length ?? 0) > 0
                        const hasActiveRef = (usage?.protectedPurposes.length ?? 0) > 0
                          || (usage?.activeFallbackPurposes?.length ?? 0) > 0
                        const prefix = hasFallback && !hasPrimary
                          ? '删除前需先清理备用模型引用：'
                          : hasFallback && hasPrimary
                            ? '删除前需先清理绑定与备用模型引用：'
                            : '删除前需先清理绑定：'
                        return `${prefix}${blockerPurposes.map(toPurposeLabel).join('、')}${!hasActiveRef ? '（均为已停用历史配置）' : ''}`
                      })()}
                  </span>
                  {onSelectTab && blockerTabs.length > 0 ? (
                    <div className="flex flex-wrap gap-1.5">
                      {blockerTabs.map((targetTab) => (
                        <button
                          key={targetTab}
                          type="button"
                          onClick={() => onSelectTab(targetTab)}
                          className="rounded-md border border-amber-300 bg-white px-2 py-0.5 font-medium text-amber-900 hover:bg-amber-50"
                        >
                          前往{BINDING_TAB_LABELS[targetTab]}
                        </button>
                      ))}
                    </div>
                  ) : null}
                </div>
              ) : null}
              <div className="mt-4 flex flex-wrap items-center gap-2">
                {provider.models.length > 1 ? (
                  <select
                    aria-label={`${view.name}测试模型`}
                    disabled={busy}
                    value={provider.models.some((item) => item.id === testModels[provider.id]) ? (testModels[provider.id] ?? '') : ''}
                    onChange={(event) => setTestModels((current) => ({ ...current, [provider.id]: event.target.value }))}
                    className="max-w-52 rounded-lg border border-slate-300 bg-white px-2.5 py-2 text-sm text-slate-700 disabled:opacity-50"
                  >
                    <option value="">默认测试模型</option>
                    {provider.models.map((item) => (
                      <option key={item.id} value={item.id}>{item.alias || item.display_name || item.id}</option>
                    ))}
                  </select>
                ) : null}
                <button type="button" disabled={busy} onClick={() => void test(provider)} className="rounded-lg border border-slate-300 px-3 py-2 text-sm disabled:opacity-50">{busy ? '测试中' : '测试连接'}</button>
                <button type="button" disabled={busy} onClick={() => setSetupProvider(provider)} className="rounded-lg border border-slate-300 px-3 py-2 text-sm disabled:opacity-50">编辑</button>
                {provider.enabled ? (
                  <span title={disableTitle}><button type="button" disabled={disableDisabled} onClick={() => setConfirmAction({ kind: 'disable', provider })} className="rounded-lg border border-amber-200 px-3 py-2 text-sm text-amber-800 disabled:opacity-40">停用</button></span>
                ) : (
                  <span title={busy ? '正在执行操作，请稍候。' : undefined}><button type="button" disabled={busy} onClick={() => setConfirmAction({ kind: 'enable', provider })} className="rounded-lg border border-emerald-200 px-3 py-2 text-sm text-emerald-800 hover:bg-emerald-50 disabled:opacity-40">启用</button></span>
                )}
                <span title={deleteTitle}><button type="button" disabled={deleteDisabled} onClick={() => setConfirmAction({ kind: 'delete', provider })} className="rounded-lg border border-red-200 px-3 py-2 text-sm text-red-700 disabled:opacity-40">删除</button></span>
              </div>
            </article>
          )
        })}
      </div>

      {setupProvider ? (
        <ProviderSetupDialog
          provider={setupProvider === 'new' ? null : setupProvider}
          activeBindings={setupProvider === 'new' ? [] : (providerBindings?.get(setupProvider.id)?.activeBindings ?? [])}
          onClose={() => setSetupProvider(null)}
          onSaved={onRefresh}
        />
      ) : null}
      {priceModel ? (
        <PriceDialog
          model={priceModel}
          onClose={() => setPriceModel(null)}
          onSaved={() => {
            setPriceModel(null)
            setMessage(`已更新 ${priceModel.model} 的单价配置。`)
            void refreshList()
          }}
        />
      ) : null}
      <ConfirmDialog
        open={confirmAction !== null}
        title={
          confirmAction?.kind === 'disable'
            ? '确认停用服务？'
            : confirmAction?.kind === 'enable'
              ? '确认启用服务？'
              : '确认删除服务？'
        }
        description={
          confirmAction?.kind === 'disable'
            ? '停用后不能用于新的模型请求。'
            : confirmAction?.kind === 'enable'
              ? '启用后可用于后续模型绑定与请求；不会自动启用任何已停用的历史用途配置。'
              : '服务和加密凭据将删除，审计记录仍会保留。'
        }
        confirmLabel={
          confirmAction?.kind === 'disable'
            ? '确认停用'
            : confirmAction?.kind === 'enable'
              ? '确认启用'
              : '确认删除'
        }
        busy={Boolean(confirmAction && busyId === confirmAction.provider.id)}
        danger={confirmAction?.kind === 'delete'}
        onCancel={() => setConfirmAction(null)}
        onConfirm={confirm}
      />
    </section>
  )
}
