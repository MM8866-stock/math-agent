'use client'

import { useEffect, useState } from 'react'

import {
  getModelProviderModels,
  type ModelDiscoveryDto,
  type ModelProviderDto,
} from '@/lib/api'
import { toErrorView } from '@/lib/view-models/errors'
import { toModelDiscoveryView } from '@/lib/view-models/settings'


interface ModelDiscoveryDialogProps {
  provider: ModelProviderDto | null
  onClose: () => void
}

interface DiscoveryContentProps {
  provider: ModelProviderDto
  onClose: () => void
}

export function ModelDiscoveryDialog({ provider, onClose }: ModelDiscoveryDialogProps) {
  if (!provider) return null
  return <DiscoveryContent key={`${provider.id}:${provider.version}`} provider={provider} onClose={onClose} />
}

function DiscoveryContent({ provider, onClose }: DiscoveryContentProps) {
  const [result, setResult] = useState<ModelDiscoveryDto | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [loading, setLoading] = useState(true)
  const providerId = provider.id
  const providerVersion = provider.version

  useEffect(() => {
    let cancelled = false
    void getModelProviderModels(providerId)
      .then((next) => { if (!cancelled) setResult(next) })
      .catch((requestError) => {
        if (!cancelled) {
          const view = toErrorView(requestError)
          setError(view.forbidden
            ? '模型发现失败：当前账号没有读取服务商模型列表的权限。'
            : '模型发现失败，请检查服务商凭据、权限或安全出站配置。')
        }
      })
      .finally(() => { if (!cancelled) setLoading(false) })
    return () => { cancelled = true }
  }, [providerId, providerVersion])

  const view = result ? toModelDiscoveryView(result) : null

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label={`可用模型 · ${provider.name}`}
      className="rounded-xl border border-slate-300 bg-white p-5 shadow-sm"
    >
      <div className="flex items-start justify-between gap-4">
        <div>
          <h3 className="font-semibold text-slate-950">可用模型 · {provider.name}</h3>
          <p className="mt-1 text-sm text-slate-600">在线列表不代表推理权限或模型健康。</p>
        </div>
        <button type="button" onClick={onClose} className="rounded-lg border border-slate-300 px-3 py-1.5 text-sm">关闭</button>
      </div>
      {loading ? <p className="mt-4 text-sm text-slate-600">正在安全读取模型列表…</p> : null}
      {error ? <p role="alert" className="mt-4 rounded-lg bg-red-50 p-3 text-sm text-red-700">{error}</p> : null}
      {result && view ? (
        <div className="mt-4 space-y-3">
          <p className={view.shouldWarn ? 'text-sm text-amber-800' : 'text-sm text-emerald-800'}>{view.sourceLabel}</p>
          {view.shouldWarn ? <p className="rounded-lg bg-amber-50 p-3 text-sm text-amber-900">上游发现当前不可用，以下结果不代表服务商连接健康。</p> : null}
          {!result.models.length ? <p className="rounded-lg bg-slate-50 p-3 text-sm text-slate-700">未取得可用模型列表；可手动填写模型名，但仍须完成真实连接测试。</p> : (
            <ul aria-label="发现的模型" className="divide-y rounded-lg border border-slate-200">
              {result.models.map((model) => <li key={model.id} className="flex items-center justify-between gap-3 p-3 text-sm"><span className="break-all font-medium text-slate-900">{model.id}</span><span className="shrink-0 text-slate-500">{model.type === 'unknown' ? '能力待验证' : model.type}</span></li>)}
            </ul>
          )}
          <p className="text-xs text-slate-600">列表仅供参考；选择或手动填写模型名后仍须完成真实连接测试。</p>
        </div>
      ) : null}
    </div>
  )
}
