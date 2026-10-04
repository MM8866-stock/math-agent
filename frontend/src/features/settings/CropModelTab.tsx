// 模块职责：前端业务功能模块（frontend/src/features/settings/CropModelTab.tsx）。
/**
 * 模块职责：三个裁剪用途（题目定位、视觉识别、逐题文本识别）的模型绑定页签。
 */

'use client'

import {
  type ModelBindingPurposeDto,
  type ModelProviderDto,
  type RegionPurpose,
} from '@/lib/api'

import { ChatBindingPanel, type ChatBindingCopy } from './ChatBindingPanel'

/** 三个裁剪用途各自的文案：结构复用，措辞与影响面按用途写清楚。 */
const COPIES: Record<RegionPurpose, ChatBindingCopy> = {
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
    description: '配置按文本逐题识别题目的模型；「MinerU + LLM」识别路径使用它。',
    empty: '尚未添加逐题文本识别模型配置',
    modelField: '逐题文本识别模型',
    activateImpact: '启用后立即对后续导入任务生效；当前生效版本会转为已停用历史配置。',
    deactivateImpact: '停用后逐题文本识别会退回使用切题模型（若已启用）；配置与历史记录保留，随时可恢复。',
    deleteImpact: '该配置正在使用中；删除后逐题文本识别将退回使用切题模型（若已启用），配置版本与历史记录会被删除，无法恢复。',
  },
}

/** 需要能接收图片的裁剪用途；其余用途只要文本模型。 */
const IMAGE_PURPOSES: RegionPurpose[] = ['question_layout', 'question_extract_vision']

const PANEL_ORDER: RegionPurpose[] = [
  'question_layout',
  'question_extract_vision',
  'question_extract_text',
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
    <section aria-label="裁剪模型" className="space-y-8">
      <div>
        <h2 className="text-lg font-semibold">裁剪模型配置</h2>
        <p className="mt-1 text-sm text-slate-600">
          先裁题流水线按「题目定位 → 逐题识别」两步调用大模型，三个用途可分别配置、分别启停。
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
            note={!dto?.active && splitActive ? (
              <p className="text-sm text-slate-600">
                当前未配置专用绑定，运行时沿用切题模型 <span className="font-medium text-slate-900">{splitActive.model_name}</span>
                {requiresImages && !splitImagesOk ? '；该模型未声明图片能力，这条识别路径会不可用。' : '。'}
              </p>
            ) : null}
          />
        )
      })}
    </section>
  )
}
