import type {
  ModelBindingDto,
  ModelBindingPurposeDto,
  ModelProviderDto,
  RecognitionPurpose,
  RegionPurpose,
  MetadataPurpose,
} from '@/lib/api'

export type CropPurpose = RegionPurpose | MetadataPurpose
export type CropBindingStatus = 'enabled' | 'disabled'

export interface CropPurposeConfig {
  purpose: CropPurpose
  title: string
  description: string
  activateImpact: string
  deactivateImpact: string
  deleteImpact: string
  requiresImages?: boolean
  imageWarning?: string
}

const RECOGNITION_DESCRIPTIONS: Record<RecognitionPurpose, string> = {
  question_recognize_independent: '独立读取题目原图，生成用于交叉核对的识别结果。',
  question_recognition_compare: '对比不同来源的识别结果，分析不一致的内容。',
  question_recognition_recheck: '结合题目原图，复核有争议的识别内容。',
}

function recognitionConfig(purpose: RecognitionPurpose, title: string, requiresImages: boolean): CropPurposeConfig {
  return {
    purpose, title, requiresImages,
    description: RECOGNITION_DESCRIPTIONS[purpose],
    activateImpact: '启用独立配置，仅影响以后创建的任务；当前独立配置会转为已停用历史配置。',
    deactivateImpact: '停用独立配置不会恢复继承；请使用「恢复继承」。配置与历史记录保留。',
    deleteImpact: '删除当前独立覆盖后恢复继承，此配置版本与历史记录将删除；建议使用「恢复继承」保留历史版本。',
    ...(requiresImages ? { imageWarning: '此用途必须使用声明图片能力的模型，请在「服务商连接」中确认图像输入能力。' } : {}),
  }
}

/** 固定的八个用途共用一张表；流程设置仍以用途为唯一生命周期。 */
export const CROP_PURPOSES: readonly CropPurposeConfig[] = [
  {
    purpose: 'question_layout', title: '题目定位', requiresImages: true,
    description: '在试卷页面上定位各道题目，确定题目区域。',
    activateImpact: '启用后立即对后续导入任务生效；当前生效版本会转为已停用历史配置。',
    deactivateImpact: '停用后题目定位会退回使用切题模型（若已启用）；配置与历史记录保留，随时可恢复。',
    deleteImpact: '删除后题目定位将退回使用切题模型（若已启用），此配置版本与历史记录会被删除，无法恢复。',
    imageWarning: '题目定位需要能接收图片的模型；所选模型未声明图片能力。请到「服务商连接」确认图像输入能力。',
  },
  {
    purpose: 'question_extract_vision', title: '视觉识别', requiresImages: true,
    description: '将题目图片中的内容识别为文本。',
    activateImpact: '启用后立即对后续导入任务生效；当前生效版本会转为已停用历史配置。',
    deactivateImpact: '停用后「视觉 LLM」识别路径会退回使用切题模型（要求该模型能接收图片）；配置与历史记录保留，随时可恢复。',
    deleteImpact: '删除后「视觉 LLM」识别路径将退回使用切题模型（要求该模型能接收图片），此配置版本与历史记录会被删除，无法恢复。',
    imageWarning: '视觉识别必须使用能接收图片的模型；所选模型未声明图片能力。请到「服务商连接」确认图像输入能力。',
  },
  {
    purpose: 'question_extract_text', title: '逐题文本识别',
    description: '从已有文本中提取并整理每道题的题干、选项、答案和解析。',
    activateImpact: '启用后用于后续需要文本识别的任务；不改变已冻结任务或新 PDF 的程序字段组装。当前生效版本会转为已停用历史配置。',
    deactivateImpact: '停用后逐题文本识别会退回使用切题模型（若已启用）；配置与历史记录保留，随时可恢复。',
    deleteImpact: '删除后逐题文本识别将退回使用切题模型（若已启用），此配置版本与历史记录会被删除，无法恢复。',
  },
  recognitionConfig('question_recognize_independent', '独立视觉识别', true),
  recognitionConfig('question_recognition_compare', '冲突比较', false),
  recognitionConfig('question_recognition_recheck', '一次视觉复核', true),
  {
    purpose: 'metadata_analyze', title: '元数据分析',
    description: '分析题目内容，给出知识点与难度建议。',
    activateImpact: '启用后用于后续题目元数据分析任务，不改变切题配置或已有分析结果。',
    deactivateImpact: '停用后无法发起需要此用途的新分析任务；不会沿用切题模型，历史记录保留。',
    deleteImpact: '删除后无法发起需要此用途的新分析任务；不会沿用切题模型，此配置版本无法恢复。',
    imageWarning: '文本题可使用文本模型；含关键附图的题目需要图片能力，否则会在出站前失败。',
  },
  {
    purpose: 'metadata_review', title: '元数据复核',
    description: '复核题目的知识点与难度建议，检查是否准确、合理。',
    activateImpact: '启用后用于后续题目元数据复核调用，不改变切题配置或人工确认结果。',
    deactivateImpact: '停用后需要此用途的分析任务不可用；不会沿用切题模型，历史记录保留。',
    deleteImpact: '删除后需要此用途的分析任务不可用；不会沿用切题模型，此配置版本无法恢复。',
    imageWarning: '文本题可使用文本模型；含关键附图的题目需要图片能力，否则会在出站前失败。',
  },
]

export function isRecognitionPurpose(purpose: CropPurpose): purpose is RecognitionPurpose {
  return purpose === 'question_recognize_independent' || purpose === 'question_recognition_compare' || purpose === 'question_recognition_recheck'
}

/** enabled 是版本的开关，不代表它是当前使用的版本。 */
export function isCropBindingEnabled(binding: ModelBindingDto, dto: ModelBindingPurposeDto | null): boolean {
  return binding.id === dto?.active?.id && binding.enabled
}

export function cropBindings(dto: ModelBindingPurposeDto | null): ModelBindingDto[] {
  if (!dto) return []
  // active 与 versions 通常同时返回；仍确保当前绑定不会因列表缺项而消失。
  return dto.active && !dto.versions.some((binding) => binding.id === dto.active?.id)
    ? [dto.active, ...dto.versions]
    : dto.versions
}

export function cropModelInfo(binding: ModelBindingDto, providers: ModelProviderDto[]) {
  const provider = providers.find((item) => item.id === binding.provider_id)
  const model = provider?.models.find((item) => item.id === binding.model_name)
  return {
    label: model?.alias || model?.display_name || binding.model_name,
    providerName: provider?.name || '服务商不可用',
    imagesOk: model?.supports_images === true,
    providerOk: Boolean(provider?.enabled && model?.supports_chat),
    issue: !provider ? '服务商不存在' : !provider.enabled ? '服务商已停用' : !model?.supports_chat ? '模型未声明聊天能力' : null,
    searchText: [binding.model_name, model?.alias, model?.display_name, provider?.name].filter(Boolean).join(' ').toLocaleLowerCase(),
  }
}

export interface CropPurposeNote { message: string; warning: boolean }

/** 展示实际来源：独立识别停用不继承，元数据无 fallback，其余沿用启用的切题配置。 */
export function cropPurposeNote(
  config: CropPurposeConfig,
  dto: ModelBindingPurposeDto | null,
  purposes: ModelBindingPurposeDto[],
  splitPurpose: ModelBindingPurposeDto | null,
  providers: ModelProviderDto[],
): CropPurposeNote | null {
  const active = dto?.active
  if (active?.enabled) {
    const model = cropModelInfo(active, providers)
    const issue = model.issue || (config.requiresImages && !model.imagesOk ? '模型未声明图片能力' : null)
    return issue ? { message: `当前专用配置不可用：${issue}。`, warning: true } : null
  }
  if (isRecognitionPurpose(config.purpose) && active) {
    return { message: '独立配置已停用，此用途不可用；不会自动继承。可启用配置或恢复继承。', warning: true }
  }
  if (config.purpose === 'metadata_analyze' || config.purpose === 'metadata_review') {
    return { message: '尚无已启用的专用配置，此用途不可用；不沿用切题模型。', warning: true }
  }
  const split = splitPurpose?.active?.enabled ? splitPurpose.active : null
  const vision = purposes.find((item) => item.purpose === 'question_extract_vision')?.active
  const recognition = isRecognitionPurpose(config.purpose)
  const source = recognition && vision?.enabled ? vision : split
  const sourceName = recognition ? (vision?.enabled ? '视觉识别模型' : '视觉识别 → 切题模型') : '切题模型'
  const prefix = active ? '专用配置已停用；' : ''
  if (!source) return { message: `${prefix}${recognition ? '继承当前视觉配置' : '沿用切题模型'}，但尚无已启用的来源模型，此用途不可用。`, warning: true }
  const info = cropModelInfo(source, providers)
  const issue = info.issue || (config.requiresImages && !info.imagesOk ? '来源模型未声明图片能力' : null)
  return {
    message: `${prefix}${recognition ? '继承' : '沿用'}${sourceName}：${info.label}（${info.providerName}）${issue ? `；${issue}，此用途不可用。` : '。'}`,
    warning: Boolean(issue),
  }
}

export type CropBindingActionKind = 'test' | 'activate' | 'reactivate' | 'deactivate' | 'delete' | 'inherit'
export interface CropBindingAction {
  kind: CropBindingActionKind
  config: CropPurposeConfig
  binding: ModelBindingDto
  isCurrent: boolean
}

export function cropConfirmation(action: CropBindingAction) {
  const { kind, config, binding, isCurrent } = action
  const target = `${config.title} · ${binding.model_name}`
  if (kind === 'test') return {
    title: '测试此配置？', description: `${target}。测试会向服务商发送真实请求，可能产生费用；仅更新测试结果，不会启用配置或改变当前模型。`,
    confirmLabel: '确认测试（可能计费）', busyLabel: '测试中…', danger: false,
  }
  if (kind === 'inherit') return {
    title: '恢复继承当前视觉配置？', description: `${config.title}将停用当前独立覆盖并保留历史版本。仅后续新任务继承当前视觉配置，不改变在途任务或流程设置。`,
    confirmLabel: '确认恢复继承', busyLabel: '恢复中…', danger: false,
  }
  if (kind === 'delete') return {
    title: '删除此配置？', description: `${target}。${isCurrent ? config.deleteImpact : '仅删除此配置版本，不改变当前模型。此操作无法恢复。'}`,
    confirmLabel: '确认删除', busyLabel: '删除中…', danger: true,
  }
  if (kind === 'deactivate') return {
    title: `停用此${config.title}模型？`, description: `${target}。${config.deactivateImpact}`,
    confirmLabel: '确认停用', busyLabel: '停用中…', danger: true,
  }
  return {
    title: `启用此${config.title}模型？`, description: `${target}。${config.activateImpact} 不改变该用途的流程设置。`,
    confirmLabel: '确认启用', busyLabel: '启用中…', danger: false,
  }
}

export function cropActionSuccess(action: CropBindingAction): string {
  const messages: Record<CropBindingActionKind, string> = {
    test: '测试通过，尚未启用。请显式启用此配置。',
    activate: '已启用配置。', reactivate: '已启用配置。',
    deactivate: '已停用配置。', delete: '已删除配置。', inherit: '已恢复继承，独立配置历史已保留。',
  }
  return `${action.config.title}：${messages[action.kind]}`
}

export const cropControlClass = 'rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm text-slate-800 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-blue-600 disabled:cursor-not-allowed disabled:opacity-50'
export const cropButtonClass = 'inline-flex items-center justify-center gap-1 rounded-lg px-3 py-1.5 text-sm font-medium transition-colors duration-150 ease-out hover:bg-slate-100 active:bg-slate-200 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-blue-600 disabled:cursor-not-allowed disabled:opacity-45 motion-reduce:transition-none'
export const cropPrimaryClass = `${cropButtonClass} bg-slate-950 text-white hover:bg-slate-800 active:bg-slate-700`
export const cropSecondaryClass = `${cropButtonClass} border border-slate-300 bg-white text-slate-700`

export interface CropBindingEntry {
  config: CropPurposeConfig
  dto: ModelBindingPurposeDto | null
  binding: ModelBindingDto
}

export const CROP_PAGE_SIZES = [10, 20, 50] as const
