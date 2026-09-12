import type { LlmBindingPurposeDto, ModelBindingPurposeDto, ModelProviderDto } from '@/lib/api'
import { metricPurposeLabels } from '@/lib/view-models/model-metrics'
import { toStatusView } from '@/lib/view-models/status'


export function ModelAuditTab({ providers, purposes, llmPurposes = [] }: { providers: ModelProviderDto[]; purposes: ModelBindingPurposeDto[]; llmPurposes?: LlmBindingPurposeDto[] }) {
  const versions = [...purposes, ...llmPurposes].flatMap((purpose) => purpose.versions.map((binding) => ({ id: binding.id, purpose: purpose.purpose, config_version: binding.config_version, status: binding.status, model_name: binding.model_name, created_at: binding.created_at }))).sort((left, right) => right.config_version - left.config_version)
  const names: Record<string, string> = metricPurposeLabels
  return <section aria-label="变更记录"><h2 className="text-lg font-semibold">变更记录</h2><p className="mt-1 text-sm text-slate-600">展示已加载的服务商更新时间和不可变模型配置版本；密钥明文永不记录。</p><div className="mt-4 space-y-3">{versions.map((binding) => <article key={binding.id} className="rounded-lg border border-slate-200 p-3 text-sm"><div className="flex justify-between gap-3"><span className="font-medium">{names[binding.purpose] || '模型'} · 配置版本 {binding.config_version}</span><span className="text-slate-500">{binding.status === 'active' ? '已启用' : toStatusView(binding.status).label}</span></div><p className="mt-1 break-words text-slate-600">{binding.model_name} · {new Date(binding.created_at).toLocaleString('zh-CN')}</p></article>)}{providers.map((provider) => <article key={provider.id} className="rounded-lg border border-slate-200 p-3 text-sm"><div className="flex justify-between gap-3"><span className="font-medium">服务商 · {provider.name}</span><span className="text-slate-500">版本 {provider.version}</span></div><p className="mt-1 text-slate-600">最后更新 {new Date(provider.updated_at).toLocaleString('zh-CN')} · {provider.key_mask}</p></article>)}</div></section>
}
