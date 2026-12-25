import { toPurposeLabel } from '@/lib/view-models/settings'
import { isAxiosError } from 'axios'
import type { ChatBindingPurpose, ModelBindingPurposeDto, ModelBindingDto, ModelBindingRole, ModelProviderDto } from '@/lib/api'
import { toErrorView } from '@/lib/view-models/errors'
import { isFallbackAvailable } from './cropModelSettings'

export type AssignmentPurpose = ModelBindingRole

export interface AssignmentSpec {
  purpose: AssignmentPurpose
  title: string
  description: string
  activateImpact: string
  deactivateImpact: string
  deleteImpact: string
  requiresImages?: boolean
  optional?: boolean
}

export const OPTIONAL_INACTIVE_LABEL = '未启用（可选）'

export const ASSIGNMENTS: readonly AssignmentSpec[] = [
  {
    purpose: 'question_extract_vision', title: toPurposeLabel('question_extract_vision'), requiresImages: true,
    description: '用于题目定位、视觉识别、文本提取和切题。',
    activateImpact: '启用后对后续使用视觉识别角色的任务生效。',
    deactivateImpact: '停用后，需要视觉识别角色的新任务无法启动。稍后可恢复此配置。',
    deleteImpact: '删除此配置后，需要视觉识别角色的新任务须重新配置模型。',
  },
  {
    purpose: 'question_review', title: toPurposeLabel('question_review'), requiresImages: true,
    description: '用于导入一次审核和单独发起的元数据分析。',
    activateImpact: '启用后对后续使用审核与分析角色的任务生效。',
    deactivateImpact: '停用后，需要审核与分析角色的新任务无法启动。稍后可恢复此配置。',
    deleteImpact: '删除此配置后，需要审核与分析角色的新任务须重新配置模型。',
  },
  {
    purpose: 'question_secondary_review', title: toPurposeLabel('question_secondary_review'),
    optional: true, requiresImages: true,
    description: '用于导入自动终审修复（可独立关闭）、单题重解析和元数据条件复核。',
    activateImpact: '启用后，后续新任务会在需要时独立调用此模型，可能产生模型费用。',
    deactivateImpact: '基础导入和一次审核仍可使用，不确定题项将直接进入人工复核，单题重解析与元数据条件复核将不可用或跳过。',
    deleteImpact: '删除此配置后，基础导入和一次审核仍可使用，不确定题项将直接进入人工复核，单题重解析与元数据条件复核将不可用或跳过。',
  },
  {
    purpose: 'question_solution_generation', title: toPurposeLabel('question_solution_generation'),
    optional: true, requiresImages: true,
    description: '用于题库单题和批量生成答案、解析、知识点与难度。',
    activateImpact: '启用后，题库单题和批量 AI 生成答案与解析将独立调用此模型，可能产生模型费用。',
    deactivateImpact: '停用后，题库单题和批量 AI 生成答案与解析将不可用；基础导入、审核与向量检索不受影响。',
    deleteImpact: '删除此配置后，题库单题和批量 AI 生成答案与解析须重新配置模型；基础导入、审核与向量检索不受影响。',
  },
  {
    purpose: 'english_collocation_grading', title: toPurposeLabel('english_collocation_grading'),
    optional: true,
    description: '只对正式题命中的英语搭配词条分级，不发送题目原文。',
    activateImpact: '启用后，新增搭配会自动调用此模型分级，可能产生费用。已有分级按提示词版本复用。',
    deactivateImpact: '停用后新词条将保持未分级，已分级的统计仍可查询。',
    deleteImpact: '删除后须重新绑定才能继续分级。',
  },
  {
    purpose: 'question_embedding', title: toPurposeLabel('question_embedding'),
    description: '用于原题查重和派生特征语义检索，两类向量各自存储和查询。',
    activateImpact: '题库已有题目时，须确认后启动查重向量重建。重建完成后切换配置。',
    deactivateImpact: '停用后，依赖此模型的新导入、查重和语义检索不可用。稍后可恢复此配置。',
    deleteImpact: '删除会一并移除关联向量。题库已有题目时，须先启用替代配置。',
  },
]

export function assignmentSpec(purpose: string) {
  return ASSIGNMENTS.find((spec) => spec.purpose === purpose)
}

export function assignmentTitle(purpose: string) {
  return toPurposeLabel(purpose)
}

export function isChatPurpose(purpose: AssignmentPurpose): purpose is ChatBindingPurpose {
  return purpose !== 'question_embedding'
}

export function bindingIssue(binding: ModelBindingDto, spec: AssignmentSpec, providers: ModelProviderDto[]) {
  const provider = providers.find((item) => item.id === binding.provider_id)
  if (!provider) return '服务商不存在'
  if (!provider.enabled) return '服务商已停用'
  const model = provider.models.find((item) => item.id === binding.model_name)
  if (!model) return '模型已移除'
  if (!isChatPurpose(spec.purpose) && !model.supports_embeddings) return '模型未声明向量能力'
  if (isChatPurpose(spec.purpose) && !model.supports_chat) return '模型未声明聊天能力'
  if (spec.requiresImages && model.supports_images !== true) return '模型未声明图片能力'
  return null
}

export function bindingLabel(binding: ModelBindingDto, providers: ModelProviderDto[]) {
  const provider = providers.find((item) => item.id === binding.provider_id)
  const model = provider?.models.find((item) => item.id === binding.model_name)
  return { model: model?.alias || model?.display_name || binding.model_name, provider: provider?.name || '服务商不可用' }
}

export function assignmentId(purpose: string) {
  return `assignment-${purpose}`
}

export function isAssignmentConflict(cause: unknown) {
  return toErrorView(cause).conflict || (isAxiosError(cause) && cause.response?.status === 409)
}

export function assignmentError(cause: unknown) {
  return isAssignmentConflict(cause)
    ? '配置已被其他管理员更新，请核对最新版本后重新操作。'
    : toErrorView(cause).message
}

/** 页面状态栏和角色行共用相同的生效状态判断。 */
export function getSlot(spec: AssignmentSpec, dto: ModelBindingPurposeDto | undefined, providers: ModelProviderDto[]) {
  const active = dto?.active ?? null
  const enabled = Boolean(active?.enabled)
  const fallback = active?.fallback
  const fallbackOk = isFallbackAvailable(fallback, providers, spec.requiresImages)
  const provider = providers.find((item) => item.id === active?.provider_id)
  const optionalInactive = Boolean(spec.optional && !enabled)
  const issue = optionalInactive ? null : active
    ? enabled && active.namespace_state === 'quarantined'
      ? '向量修复中，检索和新导入暂不可用'
      : bindingIssue(active, spec, providers) || (enabled && provider?.connection_status === 'failed' ? '服务商连接测试失败' : null)
    : dto?.versions[0]?.status === 'failed' ? '最近一次测试失败' : null
  return { active, enabled, fallback, fallbackOk, issue, optionalInactive,
    inactiveLabel: optionalInactive ? OPTIONAL_INACTIVE_LABEL : active ? '已停用' : '未配置' }
}
