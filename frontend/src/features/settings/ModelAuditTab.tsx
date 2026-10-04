// 模块职责：前端业务功能模块（frontend/src/features/settings/ModelAuditTab.tsx）。
/**
 * 模块职责：模型配置的变更记录页签，展示不可变的配置版本与服务商更新时间。
 */

import type { ModelBindingPurposeDto, ModelProviderDto } from '@/lib/api'
import { toStatusView } from '@/lib/view-models/status'
import { toPurposeLabel } from '@/lib/view-models/settings'


/** 渲染变更记录：按配置版本倒序列出各用途绑定与服务商摘要。 */
export function ModelAuditTab({ providers, purposes }: { providers: ModelProviderDto[]; purposes: ModelBindingPurposeDto[] }) {
  const versions = purposes.flatMap((purpose) => purpose.versions.map((binding) => ({ ...binding, purpose: purpose.purpose }))).sort((left, right) => right.config_version - left.config_version)
  return <section aria-label="变更记录"><h2 className="text-lg font-semibold">变更记录</h2><p className="mt-1 text-sm text-slate-600">展示服务商更新时间和不可变模型配置版本；密钥明文永不记录。</p><div className="mt-4 space-y-3">{versions.map((binding) => <article key={binding.id} className="rounded-lg border border-slate-200 p-3 text-sm"><div className="flex justify-between gap-3"><span className="font-medium">{toPurposeLabel(binding.purpose)} · 配置版本 {binding.config_version}</span><span className="text-slate-500">{toStatusView(binding.status).label}</span></div><p className="mt-1 text-slate-600">{binding.model_name} · {new Date(binding.created_at).toLocaleString('zh-CN')}</p></article>)}{providers.map((provider) => <article key={provider.id} className="rounded-lg border border-slate-200 p-3 text-sm"><div className="flex justify-between gap-3"><span className="font-medium">服务商 · {provider.name}</span><span className="text-slate-500">版本 {provider.version}</span></div><p className="mt-1 text-slate-600">最后更新 {new Date(provider.updated_at).toLocaleString('zh-CN')} · {provider.key_mask}</p></article>)}</div></section>
}
