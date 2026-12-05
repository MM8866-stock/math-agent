// 模块职责：前端业务功能模块（frontend/src/features/settings/ModelAuditTab.tsx）。
/**
 * 模块职责：模型配置的变更记录页签，展示不可变的配置版本、服务商更新时间与模型单价。
 */

import type { ModelBindingPurposeDto, ModelProviderDto, ModelProviderModelDto } from '@/lib/api'
import { toStatusView } from '@/lib/view-models/status'
import { toPurposeLabel } from '@/lib/view-models/settings'


/** 已定价的模型条目：单价两个字段都要有值才算定价完成。 */
function pricedModels(provider: ModelProviderDto): ModelProviderModelDto[] {
  return (provider.models ?? []).filter(
    (model) => typeof model.input_price === 'string' && typeof model.output_price === 'string',
  )
}

/** 渲染变更记录：按创建时间倒序列出各用途绑定与服务商摘要，并附上已设置的模型单价。 */
export function ModelAuditTab({ providers, purposes }: { providers: ModelProviderDto[]; purposes: ModelBindingPurposeDto[] }) {
  const versions = purposes
    .flatMap((purpose) => purpose.versions.map((binding) => ({ ...binding, purpose: purpose.purpose })))
    .sort((left, right) => {
      const diff = Date.parse(right.created_at) - Date.parse(left.created_at)
      return Number.isFinite(diff) && diff !== 0 ? diff : right.config_version - left.config_version
    })

  return (
    <section aria-label="变更记录">
      <h2 className="text-lg font-semibold">变更记录</h2>
      <p className="mt-1 text-sm text-slate-600">展示服务商更新时间、模型单价和不可变模型配置版本；密钥明文永不记录。</p>
      <div className="mt-4 space-y-3">
        {versions.length === 0 && providers.length === 0 ? (
          <p role="status" className="rounded-lg border border-dashed border-slate-200 p-6 text-center text-sm text-slate-500">
            暂无模型配置或服务商变更记录。
          </p>
        ) : null}
        {versions.map((binding) => (
          <article key={binding.id} className="rounded-lg border border-slate-200 p-3 text-sm">
            <div className="flex justify-between gap-3">
              <span className="font-medium">{toPurposeLabel(binding.purpose)} · 配置版本 {binding.config_version}</span>
              <span className="text-slate-500">{toStatusView(binding.status).label}</span>
            </div>
            <p className="mt-1 text-slate-600">{binding.model_name} · {new Date(binding.created_at).toLocaleString('zh-CN')}</p>
          </article>
        ))}
        {providers.map((provider) => (
          <article key={provider.id} className="rounded-lg border border-slate-200 p-3 text-sm">
            <div className="flex justify-between gap-3">
              <span className="font-medium">服务商 · {provider.name}</span>
              <span className="text-slate-500">版本 {provider.version}</span>
            </div>
            <p className="mt-1 text-slate-600">
              最后更新 {new Date(provider.updated_at).toLocaleString('zh-CN')} · {provider.key_mask}
            </p>
            {pricedModels(provider).map((model) => (
              <p key={model.id} className="mt-1 text-slate-600">
                单价 · {model.display_name || model.id}：输入 ¥{model.input_price} / 输出 ¥{model.output_price}
                {model.price_updated_at ? ` · 更新于 ${new Date(model.price_updated_at).toLocaleString('zh-CN')}` : ''}
              </p>
            ))}
          </article>
        ))}
      </div>
    </section>
  )
}
