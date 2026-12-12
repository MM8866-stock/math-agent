import type {
  ModelBindingDto,
  ModelBindingPurposeDto,
  ModelProviderDto,
} from '@/lib/api'

export function cropBindings(dto: ModelBindingPurposeDto | null): ModelBindingDto[] {
  if (!dto) return []
  // active 与 versions 通常同时返回；仍确保当前绑定不会因列表缺项而消失。
  return dto.active && !dto.versions.some((binding) => binding.id === dto.active?.id)
    ? [dto.active, ...dto.versions]
    : dto.versions
}

/** 判定已审批备用模型当前是否可用（服务商启用、模型仍在清单、具备对话及所需图像能力）。 */
export function isFallbackAvailable(
  fallback: ModelBindingDto['fallback'],
  providers: ReadonlyArray<ModelProviderDto>,
  requiresImages = false,
): boolean {
  if (!fallback) return false
  const provider = providers.find((item) => item.id === fallback.provider_id)
  if (!provider?.enabled) return false
  const model = provider.models.find((item) => item.id === fallback.model_name)
  if (!model?.supports_chat) return false
  return !requiresImages || model.supports_images === true
}

interface CropBindingAction {
  kind: 'reactivate' | 'deactivate' | 'delete'
  config: { title: string; deactivateImpact: string; deleteImpact: string }
  binding: ModelBindingDto
  isCurrent: boolean
}

export function cropConfirmation(action: CropBindingAction) {
  const { kind, config, binding, isCurrent } = action
  const target = `${config.title} · ${binding.model_name}`
  if (kind === 'reactivate') return {
    title: `恢复此${config.title}？`, description: `${target}。恢复当前配置，对后续请求生效。${binding.purpose === 'question_embedding' ? '复用现有向量，无需重新生成。' : ''}`,
    confirmLabel: '确认启用', busyLabel: '恢复中…', danger: false,
  }
  if (kind === 'delete') return {
    title: '删除此配置？', description: `${target}。${isCurrent ? config.deleteImpact : '此配置将被永久删除。'}`,
    confirmLabel: '确认删除', busyLabel: '删除中…', danger: true,
  }
  return {
    title: `停用此${config.title}？`, description: `${target}。${config.deactivateImpact}`,
    confirmLabel: '确认停用', busyLabel: '停用中…', danger: true,
  }
}

export const cropControlClass = 'rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm text-slate-800 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-blue-600 disabled:cursor-not-allowed disabled:opacity-50'
export const cropButtonClass = 'inline-flex items-center justify-center gap-1 rounded-lg px-3 py-1.5 text-sm font-medium transition-colors duration-150 ease-out hover:bg-slate-100 active:bg-slate-200 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-blue-600 disabled:cursor-not-allowed disabled:opacity-45 motion-reduce:transition-none'
export const cropPrimaryClass = `${cropButtonClass} bg-slate-950 text-white hover:bg-slate-800 active:bg-slate-700`
export const cropSecondaryClass = `${cropButtonClass} border border-slate-300 bg-white text-slate-700`
