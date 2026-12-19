// PDF 新导入采用规则字段组装＋AI 图文审核；组卷网保留逐题视觉识别，历史任务按快照读取。
// 旧复用、双路与单路任务按原快照继续，组卷网整卷已弃用，仅保留兼容标识。
'use client'

import { useId } from 'react'
import type { MineruRegionOptionDto, RecognitionOptionsDto } from '@/lib/api'
import { isEnglishSubject } from '@/lib/subjects'
import { isAiExceptionReview, RULE_ASSEMBLY_STRATEGY } from '@/lib/view-models/imports'

export const BLOCK_FIELD_ASSEMBLY_VERSION = 'confirmed-block-fields-v2'

export const MINERU_REGION_SELECTION = {
  recognition_mode: 'mineru',
  pipeline_version: 'mineru-region-v1',
} as const

export const ZJW_QUESTION_SELECTION = {
  recognition_mode: 'vision_llm',
  pipeline_version: 'zjw-question-llm-v1',
} as const

/** 父任务的流水线是否属于已退役的旧定位执行；未知或缺省时交由后端预览判定。 */
export function layoutPipelineRetired(pipeline: string | null | undefined): boolean {
  return pipeline === 'region-v1'
}

export function mineruRegionAvailable(option: MineruRegionOptionDto | null | undefined): boolean {
  return option?.enabled === true && option.available === true && option.configured === true
    && option.deprecated !== true
    && option.pipeline_version === MINERU_REGION_SELECTION.pipeline_version
    && option.recognition_mode === MINERU_REGION_SELECTION.recognition_mode
    && option.recognition_strategy === RULE_ASSEMBLY_STRATEGY
    && isAiExceptionReview(option)
    && Boolean(option.review_model_name?.trim())
}

export function zjwQuestionAvailable(option: RecognitionOptionsDto['zjw_question'] | null | undefined): boolean {
  return option?.available === true
    && option.pipeline_version === ZJW_QUESTION_SELECTION.pipeline_version
    && option.recognition_mode === ZJW_QUESTION_SELECTION.recognition_mode
    && isAiExceptionReview(option)
    && Boolean(option.model_name?.trim()) && Boolean(option.review_model_name?.trim())
}

function RouteDescription({ option, english = false }: { option?: MineruRegionOptionDto | null; english?: boolean }) {
  if (english) {
    return <>
      <p className="text-xs text-slate-600">MinerU 整卷提取 → 定位裁剪 → 规则字段组装 → AI 对照原图与文字核对；不调用逐题字段识别 LLM。</p>
      <p className="text-xs text-slate-600">正常裁剪默认通过；异常裁剪保留人工处理，之后仍可查看清单并重开。AI 仅对照原图与文字核对题干、选项、配图、答案与解析，不会替代人工入库；英语题统一须人工确认后入库，遇缺音频或缺少共享材料须人工核对。</p>
      <p className="text-xs text-amber-800">本批次所选年级对全部试卷生效（固定附带地区「上海」、学段「高中」）；不解题、不生成答案或解析，原图没有答案或解析时可正常留空，发布遵守已有门禁。</p>
      {option?.review_model_name ? <p className="text-xs text-slate-600">审核模型：{option.review_model_name}</p> : null}
    </>
  }
  return <>
    <p className="text-xs text-slate-600">MinerU 整卷提取 → 定位裁剪 → 规则字段组装 → AI 仅图文核对；不调用逐题字段识别 LLM。</p>
    <p className="text-xs text-slate-600">正常裁剪默认通过；异常裁剪保留人工处理，之后仍可查看清单并重开。AI 仅核对题干、选项、配图、答案与解析是否与原图一致，正常题目自动通过，仅疑问进入人工队列。</p>
    <p className="text-xs text-amber-800">不解题、不判断数学正确性、不生成答案或解析；原图没有答案或解析时可正常留空。自动审核不保证绝对正确，发布仍遵守已有门禁。</p>
    {option?.review_model_name ? <p className="text-xs text-slate-600">审核模型：{option.review_model_name}</p> : null}
  </>
}

/** 新建 PDF：只允许当前规则字段组装＋AI 图文审核流程，不可用时明确禁止提交。 */
export function MineruRegionRoute({ option, subject }: { option?: MineruRegionOptionDto | null; subject?: string }) {
  const available = mineruRegionAvailable(option)
  const english = isEnglishSubject(subject)
  return (
    <section aria-label="导入流程" className="space-y-2 rounded-xl bg-slate-50 p-3">
      <p className="text-sm font-medium text-slate-800">
        {english ? 'AI 核对原图与文字，英语题须人工确认后入库' : '自动提取与图文核对，仅疑问需人工处理'}
      </p>
      {english ? (
        <p className="text-xs leading-5 text-slate-600">
          AI 仅对照图文，不会替代人工入库；遇缺音频或缺少材料须人工核对。本批次选择的年级对全部试卷生效。
        </p>
      ) : null}
      <details className="text-xs leading-5 text-slate-600">
        <summary className="cursor-pointer py-1 font-medium">流程与责任说明</summary>
        <div className="mt-2 space-y-2"><RouteDescription option={option} english={english} /></div>
      </details>
      {!available ? (
        <p role="alert" className="text-xs text-amber-800">
          {option?.reason || '当前规则组装流程或独立审核模型尚未就绪。'} 暂不能提交，不会回退旧流程或改用其他审核模型。
        </p>
      ) : null}
    </section>
  )
}

/** 重新解析：流程选择独立于配置来源；显式选择新流程后仍须手动选择 current。 */
export function MineruRegionChoice({ option, zjwOption, source, selected, onChange, disabled = false, parentRetired = false }: {
  option?: MineruRegionOptionDto | null
  zjwOption?: RecognitionOptionsDto['zjw_question'] | null
  source?: string
  selected: boolean
  onChange: (selected: boolean) => void
  disabled?: boolean
  parentRetired?: boolean
}) {
  const group = useId()
  const sourceKnown = source === 'zjw' || source === 'local_upload'
  const available = source === 'zjw' ? zjwQuestionAvailable(zjwOption)
    : source === 'local_upload' && mineruRegionAvailable(option)
  const activeOption = source === 'zjw' ? zjwOption : option
  return (
    <fieldset disabled={disabled} className="mb-5 space-y-3 rounded-xl border border-slate-200 p-4">
      <legend className="px-1 text-sm font-semibold text-slate-900">导入流程</legend>
      <label className={`flex items-center gap-2 text-sm ${parentRetired ? 'text-slate-400' : ''}`}>
        <input type="radio" name={group} checked={!selected && !parentRetired} disabled={disabled || parentRetired} onChange={() => onChange(false)} />
        {parentRetired ? '沿用父任务流程（旧定位流程已退役，不可用）' : '沿用父任务流程（默认，仅流程选择）'}
      </label>
      {sourceKnown ? <label className="flex items-center gap-2 text-sm">
        <input type="radio" name={group} checked={selected} disabled={disabled || !available} onChange={() => onChange(true)} />
        {source === 'zjw' ? '逐题视觉识别＋AI 图文审核（来源逐题图片）' : '规则字段组装＋AI 图文审核（整卷 MinerU 定位）'}
      </label> : <p className="text-xs text-amber-800">未确认来源，暂不提供新流程选项；沿用流程的可用性由后端配置预览判定。</p>}
      {parentRetired ? (
        <p className="rounded-lg bg-amber-50 p-2 text-xs leading-5 text-amber-900">
          父任务使用的旧定位流程已退役，不能再沿用它重新定位，也不会自动升级。需要重新定位时，请显式选择来源对应的新流程，并在下方明确选择「使用当前配置」。历史结果与已审核内容保持原样可读。
        </p>
      ) : null}
      {source === 'local_upload' ? <RouteDescription option={option} /> : source === 'zjw' ? <>
        <p className="text-xs text-slate-600">来源逐题图片 → 主视觉模型识别 → AI 仅图文核对；正常自动通过，仅疑问转人工。没有整卷 PDF、MinerU、裁剪或规则字段组装流程。</p>
        <p className="text-xs text-amber-800">仅核对题干、选项、配图、答案与解析是否与原图一致，不解题、不判断数学正确性、不生成答案或解析；原图没有答案或解析时可正常留空。自动审核不保证绝对正确。</p>
        {zjwOption?.model_name ? <p className="text-xs text-slate-600">主识别模型：{zjwOption.model_name}</p> : null}
        {zjwOption?.review_model_name ? <p className="text-xs text-slate-600">审核模型：{zjwOption.review_model_name}</p> : null}
      </> : null}
      {sourceKnown && !available ? <p className="text-xs text-amber-800">{activeOption?.reason || (source === 'zjw' ? '当前逐题视觉流程、主识别模型或独立审核模型尚未就绪。' : '当前规则组装流程或独立审核模型尚未就绪。')} 新流程暂不可选，不会回退其他流程。</p> : null}
      <p className="text-xs text-slate-500">流程选择不决定配置来源；沿用原配置保留父任务已冻结的复用、双路、单路或 AI 审核策略，不升级历史快照。显式选择新流程必须另选「使用当前配置」，不会替你切换。上述 AI 审核说明仅适用于新流程：PDF 重新规则组装、组卷网逐题视觉识别，再做图文核对，正常自动通过，仅疑问转人工。</p>
    </fieldset>
  )
}
