// 模块职责：前端业务功能模块（frontend/src/features/settings/ModelAuditTab.tsx）。
/**
 * 模块职责：模型配置的变更记录页签，展示真实审计变更流（按时间倒序）与当前模型单价快照。
 */

'use client'

import { useCallback, useEffect, useState } from 'react'

import {
  getModelAuditEvents,
  type ModelAuditEventDto,
  type ModelBindingPurposeDto,
  type ModelProviderDto,
  type ModelProviderModelDto,
} from '@/lib/api'
import { toErrorView } from '@/lib/view-models/errors'
import {
  toActorRoleLabel,
  toAuditActionLabel,
  toProviderConnectionStatusView,
  toPurposeLabel,
} from '@/lib/view-models/settings'


/** 已定价的模型条目：单价两个字段都要有值才算定价完成。 */
function pricedModels(provider: ModelProviderDto): ModelProviderModelDto[] {
  return (provider.models ?? []).filter(
    (model) => typeof model.input_price === 'string' && typeof model.output_price === 'string',
  )
}

function formatChangeSummary(event: ModelAuditEventDto): string[] {
  const notes: string[] = []
  const changes = event.changes
  const evidence = event.evidence

  if (changes && typeof changes.enabled === 'object' && changes.enabled !== null) {
    const enabledChange = changes.enabled as { old?: unknown; new?: unknown }
    if (typeof enabledChange.old === 'boolean' && typeof enabledChange.new === 'boolean') {
      notes.push(`启用状态：${enabledChange.old ? '已启用' : '已停用'} → ${enabledChange.new ? '已启用' : '已停用'}`)
    }
  }
  if (changes && typeof changes.connection_status === 'object' && changes.connection_status !== null) {
    const statusChange = changes.connection_status as { old?: unknown; new?: unknown }
    const oldLabel = toProviderConnectionStatusView(typeof statusChange.old === 'string' ? statusChange.old : null).label
    const newLabel = toProviderConnectionStatusView(typeof statusChange.new === 'string' ? statusChange.new : null).label
    notes.push(`连接状态：${oldLabel} → ${newLabel}`)
  }
  if (changes?.key_replaced === true) {
    const mask = typeof changes.key_mask === 'string' ? `（${changes.key_mask}）` : ''
    notes.push(`已更换密钥${mask}`)
  }
  if (changes && typeof changes.input_price === 'object' && typeof changes.output_price === 'object') {
    const inputNew = (changes.input_price as { new?: unknown } | null)?.new
    const outputNew = (changes.output_price as { new?: unknown } | null)?.new
    if (typeof inputNew === 'string' && typeof outputNew === 'string') {
      notes.push(`单价更新为：输入 ¥${inputNew} / 输出 ¥${outputNew}`)
    }
  }
  if (evidence && event.action === 'model_provider.connection_tested') {
    const status = typeof evidence.status === 'string' ? toProviderConnectionStatusView(evidence.status).label : null
    const probeKind = typeof evidence.probe_kind === 'string' ? evidence.probe_kind : null
    const detail = [status, probeKind].filter(Boolean).join(' · ')
    if (detail) notes.push(detail)
  }
  if (event.reason) {
    notes.push(event.reason)
  }
  return notes
}

function eventTargetTitle(event: ModelAuditEventDto): string {
  if (event.entity_type === 'model_provider') {
    return event.entity_label ? `服务商 · ${event.entity_label}` : '服务商配置'
  }
  if (event.entity_type === 'model_binding') {
    const purpose = event.purpose ? toPurposeLabel(event.purpose) : '模型绑定'
    return event.entity_label ? `${purpose} · ${event.entity_label}` : purpose
  }
  if (event.entity_type === 'embedding_rebuild') {
    return '题目向量重建'
  }
  return event.purpose ? toPurposeLabel(event.purpose) : '模型配置'
}

/** 渲染真实审计变更流（按时间倒序）以及当前已配置的模型单价快照。 */
export function ModelAuditTab({
  providers,
}: {
  providers: ModelProviderDto[]
  purposes?: ModelBindingPurposeDto[]
}) {
  const [events, setEvents] = useState<ModelAuditEventDto[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)

  const load = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const data = await getModelAuditEvents(50)
      setEvents(data)
    } catch (cause) {
      setError(toErrorView(cause).message)
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    let cancelled = false
    void getModelAuditEvents(50)
      .then((data) => {
        if (!cancelled) {
          setEvents(data)
          setError(null)
        }
      })
      .catch((cause) => {
        if (!cancelled) setError(toErrorView(cause).message)
      })
      .finally(() => {
        if (!cancelled) setLoading(false)
      })
    return () => { cancelled = true }
  }, [])

  const providersWithPrices = providers.filter((provider) => pricedModels(provider).length > 0)

  return (
    <section aria-label="变更记录" className="space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 className="text-lg font-semibold">变更记录</h2>
          <p className="mt-1 text-sm text-slate-600">按时间倒序展示服务商启停、连接测试、绑定切换与模型单价等真实审计事件；密钥明文永不记录。</p>
        </div>
        <button
          type="button"
          disabled={loading}
          onClick={() => void load()}
          className="rounded-lg border border-slate-300 px-3 py-1.5 text-sm text-slate-700 hover:bg-slate-50 disabled:opacity-50"
        >
          {loading ? '刷新中' : '刷新记录'}
        </button>
      </div>

      {error ? (
        <p role="alert" className="rounded-lg bg-red-50 p-3 text-sm text-red-700">{error}</p>
      ) : null}

      <div className="space-y-3">
        {loading && events.length === 0 ? (
          <p role="status" className="rounded-lg border border-slate-200 p-6 text-center text-sm text-slate-500">
            正在加载审计记录…
          </p>
        ) : null}
        {!loading && !error && events.length === 0 ? (
          <p role="status" className="rounded-lg border border-dashed border-slate-200 p-6 text-center text-sm text-slate-500">
            暂无模型配置或服务商变更记录。
          </p>
        ) : null}
        {events.map((event) => {
          const summaryNotes = formatChangeSummary(event)
          return (
            <article key={event.id} className="rounded-lg border border-slate-200 p-3 text-sm">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-medium text-slate-900">{toAuditActionLabel(event.action)}</span>
                  <span className="text-slate-600">· {eventTargetTitle(event)}</span>
                </div>
                <span className="text-xs text-slate-500">
                  {toActorRoleLabel(event.actor_role)} · {new Date(event.created_at).toLocaleString('zh-CN')}
                </span>
              </div>
              {event.model_name ? (
                <p className="mt-1 text-xs text-slate-600">模型：{event.model_name}</p>
              ) : null}
              {summaryNotes.length > 0 ? (
                <p className="mt-1 text-xs text-slate-600">{summaryNotes.join(' · ')}</p>
              ) : null}
            </article>
          )
        })}
      </div>

      {providersWithPrices.length > 0 ? (
        <section aria-label="当前模型单价快照" className="space-y-3 border-t border-slate-200 pt-5">
          <h3 className="text-sm font-semibold text-slate-800">当前已配置的模型单价</h3>
          {providersWithPrices.map((provider) => (
            <article key={provider.id} className="rounded-lg border border-slate-200 bg-slate-50/50 p-3 text-sm">
              <div className="flex justify-between gap-3">
                <span className="font-medium">服务商 · {provider.name}</span>
                <span className="text-xs text-slate-500">版本 {provider.version}</span>
              </div>
              {pricedModels(provider).map((model) => (
                <p key={model.id} className="mt-1 text-slate-600">
                  单价 · {model.display_name || model.id}：输入 ¥{model.input_price} / 输出 ¥{model.output_price}
                  {model.price_updated_at ? ` · 更新于 ${new Date(model.price_updated_at).toLocaleString('zh-CN')}` : ''}
                </p>
              ))}
            </article>
          ))}
        </section>
      ) : null}
    </section>
  )
}
