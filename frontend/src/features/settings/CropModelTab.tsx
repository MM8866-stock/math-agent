// 模块职责：前端业务功能模块（frontend/src/features/settings/CropModelTab.tsx）。
/**
 * 模块职责：三个裁剪用途（题目定位、视觉识别、逐题文本识别）的模型绑定页签。
 */

'use client'

import {
  type ModelBindingPurposeDto,
  type ModelProviderDto,
  type RegionPurpose,
  type MetadataPurpose,
} from '@/lib/api'

import { ChatBindingPanel, type ChatBindingCopy } from './ChatBindingPanel'

/** 三个裁剪用途各自的文案：结构复用，措辞与影响面按用途写清楚。 */
function recognitionCopy(noun: string, images: boolean): ChatBindingCopy {
  return {
    noun, heading: `${noun}配置`, modelField: noun,
    description: '默认继承当前视觉配置，可独立配置；只影响以后创建的任务，不改变在途任务快照。',
    empty: '没有独立配置，继承当前视觉配置。',
    activateImpact: '启用独立配置，仅影响以后创建的任务。',
    deactivateImpact: '停用独立配置不会恢复继承；请使用「恢复继承」。',
    deleteImpact: '删除当前覆盖后恢复继承，历史记录将删除；建议使用「恢复继承」保留历史版本。',
    ...(images ? { imageWarning: '此用途必须使用声明图片能力的模型，请在服务商连接中确认图像输入能力。' } : {}),
  }
}
const COPIES: Record<RegionPurpose, ChatBindingCopy> = {
  question_recognize_independent: recognitionCopy('独立视觉识别模型', true),
  question_recognition_compare: recognitionCopy('冲突比较模型', false),
  question_recognition_recheck: recognitionCopy('一次视觉复核模型', true),
  question_layout: {
    noun: '题目定位模型',
    heading: '题目定位模型配置',
    description: '配置在整卷页面上定位题目的模型；启用后对后续导入任务生效。',
    empty: '尚未添加题目定位模型配置',
    modelField: '题目定位模型',
    activateImpact: '启用后立即对后续导入任务生效；当前生效版本会转为已停用历史配置。',
    deactivateImpact: '停用后题目定位会退回使用切题模型（若已启用）；配置与历史记录保留，随时可恢复。',
    deleteImpact: '该配置正在使用中；删除后题目定位将退回使用切题模型（若已启用），配置版本与历史记录会被删除，无法恢复。',
    imageWarning: '题目定位需要能接收图片的模型；所选模型没有声明图片能力，导入会在定位阶段失败。请到「服务商连接」确认该模型支持图像输入。',
  },
  question_extract_vision: {
    noun: '视觉识别模型',
    heading: '视觉识别模型配置',
    description: '配置直接把题目图片识别成文本的模型；只有「视觉 LLM」识别路径使用它。',
    empty: '尚未添加视觉识别模型配置',
    modelField: '视觉识别模型',
    activateImpact: '启用后立即对后续导入任务生效；当前生效版本会转为已停用历史配置。',
    deactivateImpact: '停用后「视觉 LLM」识别路径会退回使用切题模型（要求该模型能接收图片）；配置与历史记录保留，随时可恢复。',
    deleteImpact: '该配置正在使用中；删除后「视觉 LLM」识别路径将退回使用切题模型（要求该模型能接收图片），配置版本与历史记录会被删除，无法恢复。',
    imageWarning: '视觉识别必须使用能接收图片的模型；所选模型没有声明图片能力，「视觉 LLM」识别路径会被判定为不可用。请到「服务商连接」确认该模型支持图像输入。',
  },
  question_extract_text: {
    noun: '逐题文本识别模型',
    heading: '逐题文本识别模型配置',
    description: '供历史文本结构化等仍使用逐题文本识别的流程使用；新 PDF 按已确认块角色程序组装字段，不需要此模型。',
    empty: '尚未添加逐题文本识别模型配置',
    modelField: '逐题文本识别模型',
    activateImpact: '启用后用于后续需要文本识别的任务；不改变已冻结任务或新 PDF 的程序字段组装。当前生效版本会转为已停用历史配置。',
    deactivateImpact: '停用后逐题文本识别会退回使用切题模型（若已启用）；配置与历史记录保留，随时可恢复。',
    deleteImpact: '该配置正在使用中；删除后逐题文本识别将退回使用切题模型（若已启用），配置版本与历史记录会被删除，无法恢复。',
  },
}

const METADATA_ORDER: MetadataPurpose[] = ['metadata_analyze', 'metadata_review']
const METADATA_COPIES: Record<MetadataPurpose, ChatBindingCopy> = {
  metadata_analyze: {
    noun: '元数据分析模型',
    heading: '元数据分析模型配置',
    description: '为高中数学正式题生成知识点与难度建议，不自动应用结果。',
    empty: '尚未添加元数据分析模型配置',
    modelField: '元数据分析模型',
    activateImpact: '启用后用于后续题目元数据分析任务，不改变切题配置或已有分析结果。',
    deactivateImpact: '停用后无法发起需要此用途的新分析任务；不会沿用切题模型，历史记录保留。',
    deleteImpact: '删除后无法发起需要此用途的新分析任务；不会沿用切题模型，配置版本无法恢复。',
    imageWarning: '文本题可使用文本模型；含关键附图的题目需要图片能力，否则会在出站前失败。请到「服务商连接」确认模型支持图像输入。',
  },
  metadata_review: {
    noun: '元数据复核模型',
    heading: '元数据复核模型配置',
    description: '对分析建议进行定向模型复核，不代替人工确认。',
    empty: '尚未添加元数据复核模型配置',
    modelField: '元数据复核模型',
    activateImpact: '启用后用于后续题目元数据复核调用，不改变切题配置或人工确认结果。',
    deactivateImpact: '停用后需要此用途的分析任务不可用；不会沿用切题模型，历史记录保留。',
    deleteImpact: '删除后需要此用途的分析任务不可用；不会沿用切题模型，配置版本无法恢复。',
    imageWarning: '文本题可使用文本模型；含关键附图的题目需要图片能力，否则会在出站前失败。请到「服务商连接」确认模型支持图像输入。',
  },
}

/** 需要能接收图片的裁剪用途；其余用途只要文本模型。 */
const IMAGE_PURPOSES: RegionPurpose[] = ['question_layout', 'question_extract_vision', 'question_recognize_independent', 'question_recognition_recheck']

const PANEL_ORDER: RegionPurpose[] = [
  'question_layout',
  'question_extract_vision',
  'question_extract_text',
  'question_recognize_independent',
  'question_recognition_compare',
  'question_recognition_recheck',
]

function modelImagesOk(
  providers: ModelProviderDto[],
  providerId: string,
  modelId: string,
): boolean {
  return providers
    .find((provider) => provider.id === providerId)
    ?.models.find((model) => model.id === modelId)
    ?.supports_images === true
}

/** 渲染裁剪用途的绑定面板，按固定顺序展示并标记需要图片能力的用途。 */
export function CropModelTab({
  purposes,
  providers,
  splitPurpose,
  onRefresh,
}: {
  purposes: ModelBindingPurposeDto[]
  providers: ModelProviderDto[]
  /** 未配置专用绑定时，裁剪用途会沿用当前生效的切题模型。 */
  splitPurpose: ModelBindingPurposeDto | null
  onRefresh: () => Promise<void>
}) {
  const purposeDto = (purpose: string) =>
    purposes.find((item) => item.purpose === purpose) || null
  const splitActive = splitPurpose?.active || null

  return (
    <div className="space-y-10">
      <section aria-label="裁剪模型" className="space-y-8">
        <div>
          <h2 className="text-lg font-semibold">裁剪模型配置</h2>
          <p className="mt-1 text-sm text-slate-600">
            原有裁剪用途保持可配置；正式双路识别新增独立视觉识别、冲突比较、一次视觉复核三个用途。比较允许纯文本模型；复核职责不表示默认模型能力更强。
            {splitActive
              ? `未配置的用途会沿用当前生效的切题模型（${splitActive.model_name}）；题目定位与视觉识别还要求该模型能接收图片，否则对应路径不可用。`
              : '未配置的用途会沿用当前生效的切题模型；当前还没有生效的切题模型，导入会因缺少模型被拒绝。'}
          </p>
          <p className="mt-1 text-sm text-slate-500">
            每个用途都需要先测试通过才能启用；启用只影响后续导入任务，不会改写已有的题目与候选记录。
          </p>
        </div>

        {PANEL_ORDER.map((purpose) => {
          const dto = purposeDto(purpose)
          const recognition = purpose === 'question_recognize_independent' || purpose === 'question_recognition_compare' || purpose === 'question_recognition_recheck'
          const inherited = purposeDto('question_extract_vision')?.active || splitActive
          const requiresImages = IMAGE_PURPOSES.includes(purpose)
          const splitImagesOk = splitActive
            ? modelImagesOk(providers, splitActive.provider_id, splitActive.model_name)
            : false
          return (
            <ChatBindingPanel
              key={purpose}
              purpose={purpose}
              purposeDto={dto}
              providers={providers}
              copy={COPIES[purpose]}
              onRefresh={onRefresh}
              note={recognition ? (
                <p className="text-sm text-slate-600">
                  {dto?.active ? `独立配置${dto.active.enabled ? '' : '（已停用，不自动继承）'}` : `继承当前视觉配置：${inherited?.enabled ? inherited.model_name : '尚无启用的视觉模型'}`}
                  {!dto?.active && requiresImages && inherited && !modelImagesOk(providers, inherited.provider_id, inherited.model_name) ? '；模型未声明图片能力，此用途不可用。' : ''}
                </p>
              ) : !dto?.active && splitActive ? (
                <p className="text-sm text-slate-600">
                  当前未配置专用绑定，运行时沿用切题模型 <span className="font-medium text-slate-900">{splitActive.model_name}</span>
                  {requiresImages && !splitImagesOk ? '；该模型未声明图片能力，这条识别路径会不可用。' : '。'}
                </p>
              ) : null}
            />
          )
        })}
      </section>
      <section aria-label="题目元数据分析" className="space-y-8 border-t border-slate-200 pt-8">
        <div>
          <h2 className="text-lg font-semibold">题目元数据分析</h2>
          <p className="mt-1 text-sm text-slate-600">
            分析与复核使用独立的生产对话模型绑定，需分别测试通过后启用，不沿用切题模型。
            文本题可使用文本模型；含关键附图的题目要求模型支持图片。
          </p>
          <p className="mt-1 text-sm text-slate-500">
            结构化输出固定为 JSON 对象，提示词版本为 metadata-v1；仅生成建议，最终由人工确认。
          </p>
        </div>
        {METADATA_ORDER.map((purpose) => (
          <ChatBindingPanel
            key={purpose}
            purpose={purpose}
            purposeDto={purposeDto(purpose)}
            providers={providers}
            copy={METADATA_COPIES[purpose]}
            onRefresh={onRefresh}
          />
        ))}
      </section>
    </div>
  )
}
