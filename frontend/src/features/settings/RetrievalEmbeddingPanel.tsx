'use client'

import { useState } from 'react'

import { ConfirmDialog } from '@/components/ConfirmDialog'
import {
  activateModelBinding,
  bindingTestTimeoutMs,
  createRetrievalEmbeddingDraft,
  deactivateModelBinding,
  deleteModelBinding,
  reactivateModelBinding,
  testModelBinding,
  type ModelBindingDto,
  type ModelBindingPurposeDto,
  type ModelProviderDto,
} from '@/lib/api'
import { toErrorView } from '@/lib/view-models/errors'
import { toBindingStatusView } from '@/lib/view-models/settings'

import { BindingFormDrawer } from './BindingFormDrawer'
import { SettingsHint } from './SettingsHint'
import { cropButtonClass, cropPrimaryClass } from './cropModelSettings'

type Action = 'activate' | 'deactivate' | 'reactivate' | 'delete'

/** 独立检索空间只在显式分析时生成；绝不使用去重向量面板的重建/清理操作。 */
export function RetrievalEmbeddingPanel({ purpose, providers, onRefresh }: {
  purpose: ModelBindingPurposeDto | null
  providers: ModelProviderDto[]
  onRefresh: () => Promise<void>
}) {
  const choices = providers.filter((p) => p.enabled && p.models.some((m) => m.supports_embeddings))
  const [drawerSource, setDrawerSource] = useState<ModelBindingDto | null | undefined>(undefined)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [stale, setStale] = useState(false)
  const [confirmation, setConfirmation] = useState<{ action: Action; binding: ModelBindingDto } | null>(null)

  const run = async (action: () => Promise<unknown>) => {
    setBusy(true)
    setError(null)
    setNotice(null)
    let succeeded = false
    try {
      await action()
      succeeded = true
    } catch (cause) {
      setError(toErrorView(cause).message)
    }
    try {
      await onRefresh()
      setStale(false)
    } catch {
      setStale(true)
      setNotice('配置列表刷新失败，请刷新页面确认最新状态。')
    }
    setBusy(false)
    return succeeded
  }

  const reloadList = async () => {
    setBusy(true)
    setError(null)
    setNotice(null)
    try {
      await onRefresh()
      setStale(false)
    } catch {
      setStale(true)
      setNotice('配置列表刷新失败，请刷新页面确认最新状态。')
    } finally {
      setBusy(false)
    }
  }

  const saveDraft = async (providerId: string, modelName: string) => {
    return run(() => createRetrievalEmbeddingDraft({ provider_id: providerId, model_name: modelName.trim() }))
  }

  const confirm = async () => {
    if (!confirmation) return
    const { action, binding } = confirmation
    const call = () => {
      if (action === 'activate') return activateModelBinding(binding.id, binding.config_version)
      if (action === 'deactivate') return deactivateModelBinding(binding.id, binding.config_version)
      if (action === 'reactivate') return reactivateModelBinding(binding.id, binding.config_version)
      return deleteModelBinding(binding.id, binding.config_version, binding.status)
    }
    await run(call)
    setConfirmation(null)
  }

  const versions = purpose?.versions || []

  return (
    <section aria-label="派生检索向量配置" className="space-y-4 border-t border-slate-200 pt-6">
      <header className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <div className="flex items-center gap-2">
            <h2 className="text-lg font-semibold text-slate-950">派生检索向量</h2>
            <SettingsHint label="派生检索向量说明">
              独立的 1024 维摘要向量，不参与原题去重。切换只影响后续分析与语义查询，不自动重建存量；旧空间不会混合检索。
            </SettingsHint>
          </div>
          <p className="mt-1 text-sm text-slate-600">
            独立的 1024 维摘要向量，不参与原题去重。切换只影响后续分析与语义查询，不自动重建存量；旧空间不会混合检索。第一版固定单次传输（含首次共 1 次），失败不透明重试。
          </p>
        </div>
        <button
          type="button"
          className={`${cropPrimaryClass} shrink-0 whitespace-nowrap`}
          disabled={busy || stale || choices.length === 0}
          onClick={() => {
            setError(null)
            setNotice(null)
            setDrawerSource(null)
          }}
        >
          添加检索向量配置
        </button>
      </header>

      {!purpose?.active?.enabled ? (
        <p className="rounded-lg bg-amber-50 p-3 text-sm text-amber-800">
          尚无已启用的独立检索向量配置。初加工特征卡与关键词检索仍可使用；语义索引会明确显示不可用，不会沿用去重模型。
        </p>
      ) : null}
      {error ? <p role="alert" className="rounded-lg bg-red-50 p-3 text-sm text-red-700">{error}</p> : null}
      {notice ? (
        <div role="status" className="flex flex-wrap items-center justify-between gap-2 rounded-lg bg-amber-50 p-3 text-sm text-amber-800">
          <span>{notice}</span>
          {stale ? (
            <button type="button" disabled={busy} onClick={() => void reloadList()} className="rounded-md border border-amber-300 bg-white px-2.5 py-1 text-xs font-medium text-amber-900 hover:bg-amber-50 disabled:opacity-50">
              重新读取
            </button>
          ) : null}
        </div>
      ) : null}

      <div className="rounded-xl border border-slate-200 bg-white">
        <div className="overflow-x-auto">
          <table className="w-full min-w-[760px] table-fixed border-collapse text-left text-sm">
            <caption className="sr-only">派生检索向量配置列表</caption>
            <colgroup>
              <col className="w-[30%]" />
              <col className="w-[20%]" />
              <col className="w-[16%]" />
              <col className="w-[34%]" />
            </colgroup>
            <thead className="bg-slate-50 text-xs text-slate-500">
              <tr>
                {['模型', '服务商', '状态', '操作'].map((label) => (
                  <th scope="col" key={label} className="px-4 py-3 font-medium">{label}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {versions.length > 0 ? versions.map((binding) => {
                const provider = providers.find((p) => p.id === binding.provider_id) ?? null
                const providerUnavailable = !provider || !provider.enabled
                const providerIssue = !provider ? '服务商不存在' : !provider.enabled ? '服务商已停用' : null
                const isCurrent = binding.id === purpose?.active?.id
                const status = toBindingStatusView(binding.status, isCurrent, binding.enabled)
                const model = provider?.models.find((item) => item.id === binding.model_name)
                const label = model?.alias || model?.display_name || binding.model_name
                return (
                  <tr key={binding.id} className={`border-t border-slate-100 align-top hover:bg-slate-50/70 ${isCurrent ? 'bg-blue-50/40' : ''}`}>
                    <td className="px-4 py-3">
                      <p className="break-all font-medium text-slate-900">{label}</p>
                      {label !== binding.model_name ? <p className="mt-0.5 break-all text-xs text-slate-500">{binding.model_name}</p> : null}
                    </td>
                    <td className="px-4 py-3 text-slate-600">
                      <p className="break-all">{provider?.name || '服务商不可用'}</p>
                      <p className="mt-0.5 text-xs text-slate-500">v{binding.config_version}</p>
                      {providerIssue ? <p className="mt-1 text-xs text-amber-800">{providerIssue}</p> : null}
                    </td>
                    <td className="px-4 py-3">
                      <span className={`inline-flex items-center gap-1.5 whitespace-nowrap rounded-full px-2.5 py-0.5 text-xs font-medium ${status.badgeClass}`}>
                        <span aria-hidden="true" className={`size-1.5 rounded-full ${status.dotClass}`} />
                        {status.label}
                      </span>
                    </td>
                    <td className="px-3 py-2">
                      <div className="flex flex-wrap items-center gap-1">
                        {isCurrent ? (
                          <button
                            type="button"
                            disabled={busy || stale || (!binding.enabled && providerUnavailable)}
                            className={`${cropButtonClass} ${binding.enabled ? 'text-amber-800' : 'text-blue-700'}`}
                            onClick={() => setConfirmation({ action: binding.enabled ? 'deactivate' : 'reactivate', binding })}
                          >
                            {binding.enabled ? '停用' : '恢复启用'}
                          </button>
                        ) : null}
                        {binding.status === 'ready' ? (
                          <button
                            type="button"
                            disabled={busy || stale || providerUnavailable}
                            className={`${cropButtonClass} text-blue-700`}
                            onClick={() => setConfirmation({ action: 'activate', binding })}
                          >
                            启用
                          </button>
                        ) : null}
                        {['draft', 'failed'].includes(binding.status) ? (
                          <button
                            type="button"
                            disabled={busy || stale || providerUnavailable}
                            className={`${cropButtonClass} text-slate-700`}
                            onClick={() => void run(() => testModelBinding(binding.id, binding.config_version, bindingTestTimeoutMs(binding.parameters)))}
                          >
                            测试
                          </button>
                        ) : null}
                        <button
                          type="button"
                          disabled={busy || stale}
                          className={`${cropButtonClass} text-slate-700`}
                          onClick={() => {
                            setError(null)
                            setNotice(null)
                            setDrawerSource(binding)
                          }}
                        >
                          编辑
                        </button>
                        <button
                          type="button"
                          disabled={busy || stale || binding.status === 'testing'}
                          className={`${cropButtonClass} text-red-700 hover:bg-red-50 active:bg-red-100`}
                          onClick={() => setConfirmation({ action: 'delete', binding })}
                        >
                          删除
                        </button>
                      </div>
                    </td>
                  </tr>
                )
              }) : (
                <tr>
                  <td colSpan={4} className="border-t border-slate-200 px-4 py-8 text-center text-sm text-slate-500">
                    尚未添加独立检索向量配置
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </div>

      {drawerSource !== undefined ? (
        <BindingFormDrawer
          eyebrow="派生检索向量"
          title={drawerSource ? '编辑并另存新配置' : '添加检索向量配置'}
          providerFieldLabel="检索向量服务商"
          modelFieldLabel="检索向量模型"
          capability="embedding"
          helperText="创建后需先测试通过才能启用；切换只影响后续分析与语义查询，不自动重建存量。"
          emptyProvidersText="暂无可选服务商。请先在「服务商连接」启用服务商，并配置声明向量能力的模型。"
          source={drawerSource}
          providers={providers}
          busy={busy}
          error={error}
          notice={notice}
          onClose={() => setDrawerSource(undefined)}
          onSave={saveDraft}
        />
      ) : null}

      <ConfirmDialog
        open={Boolean(confirmation)}
        title="确认变更检索向量配置"
        description={
          confirmation?.action === 'delete'
            ? '删除配置不可恢复；已有分析快照不改写，但后续使用此配置可能不可用。不删除原题去重向量。'
            : '仅影响后续新分析与语义查询的当前检索空间；已有任务继续使用冻结配置，不自动重建存量，不改变去重配置。'
        }
        confirmLabel="确认"
        busy={busy}
        onCancel={() => setConfirmation(null)}
        onConfirm={() => void confirm()}
      />
    </section>
  )
}
