// 新版 PDF 的双审核是两次人工审核，不是双模型一致。
// 2026-10-13 起旧定位执行（region-v1 / v3）退役：新建只走当前整卷 MinerU 流程，重新处理须显式选择。
'use client'

import { useId } from 'react'
import type { MineruRegionOptionDto } from '@/lib/api'

export const BLOCK_FIELD_ASSEMBLY_VERSION = 'confirmed-block-fields-v2'

export const MINERU_REGION_SELECTION = {
  recognition_mode: 'mineru_llm',
  pipeline_version: 'mineru-region-v1',
} as const

export const ZJW_MINERU_REGION_SELECTION = {
  recognition_mode: 'vision_llm',
  pipeline_version: 'mineru-region-v1',
} as const

/** 已退役定位执行的父任务流水线标识；仍用于历史读取与展示，不能再沿用它重新定位。 */
const RETIRED_LAYOUT_PIPELINES: ReadonlySet<string> = new Set(['region-v1'])

/** 父任务的流水线是否属于已退役的旧定位执行；未知或缺省时交由后端预览判定。 */
export function layoutPipelineRetired(pipeline: string | null | undefined): boolean {
  return pipeline !== null && pipeline !== undefined && RETIRED_LAYOUT_PIPELINES.has(pipeline)
}

export function mineruRegionAvailable(option: MineruRegionOptionDto | null | undefined, reuseFirst = true): boolean {
  return option?.enabled === true && option.available === true && option.configured === true
    && option.pipeline_version === MINERU_REGION_SELECTION.pipeline_version
    && option.recognition_mode === (reuseFirst ? 'mineru_llm' : 'vision_llm')
    && (!reuseFirst || (option.reuse_policy === 'whole-mineru-reuse-v1'
      && option.reuse_extraction_version === BLOCK_FIELD_ASSEMBLY_VERSION))
    && option.review_policy === 'two-human-gates-v1'
}

function RouteDescription({ reuseFirst }: { reuseFirst: boolean }) {
  return <>
    <p className="text-xs text-slate-600">{reuseFirst
      ? '整卷 MinerU → 定位与裁剪人工确认 → 按块角色组装题目字段 → 题目人工审核。'
      : '整卷 MinerU → 裁剪确认 → 视觉精识别 → 题目审核。'}</p>
    <p className="text-xs text-amber-800">{reuseFirst
      ? '复用已确认的块角色与原文，不再逐题调用文本或视觉 LLM。字段不确定时保留原文并标记待审，来源或裁剪有误须退回裁剪；不会自动批准或用 LLM 兜底。'
      : '有异常的题目仍进入人工审核，模型一致或复核完成不会自动批准或发布。'}</p>
  </>
}

/** 新建导入：当前整卷 MinerU 是唯一定位流程，不提供旧流程选择；不可用时明确禁止提交，不回退。 */
export function MineruRegionRoute({ option, reuseFirst = true }: {
  option?: MineruRegionOptionDto | null
  reuseFirst?: boolean
}) {
  const available = mineruRegionAvailable(option, reuseFirst)
  return (
    <section aria-label="导入流程" className="mb-5 space-y-3 rounded-xl border border-slate-200 p-4">
      <h3 className="text-sm font-semibold text-slate-900">导入流程 · 新版整卷 MinerU 双审核</h3>
      <p className="text-xs text-slate-600">定位只使用当前整卷 MinerU 流程；旧定位流程已退役，不提供选择。</p>
      <RouteDescription reuseFirst={reuseFirst} />
      {!available ? (
        <p role="alert" className="text-xs text-amber-800">
          {option?.reason || '新版入口尚未就绪或未提供可用配置。'} 当前流程不可用，暂不能提交；不会改用已退役的旧定位流程。
        </p>
      ) : null}
    </section>
  )
}

/** 重新解析：流程选择独立于参数来源；父任务为已退役定位流程时不能沿用，须显式选择当前流程。 */
export function MineruRegionChoice({ option, selected, onChange, disabled = false, parentRetired = false }: {
  option?: MineruRegionOptionDto | null
  selected: boolean
  onChange: (selected: boolean) => void
  disabled?: boolean
  parentRetired?: boolean
}) {
  const group = useId()
  const available = mineruRegionAvailable(option)
  return (
    <fieldset disabled={disabled} className="mb-5 space-y-3 rounded-xl border border-slate-200 p-4">
      <legend className="px-1 text-sm font-semibold text-slate-900">导入流程</legend>
      <label className={`flex items-center gap-2 text-sm ${parentRetired ? 'text-slate-400' : ''}`}>
        <input type="radio" name={group} checked={!selected && !parentRetired} disabled={disabled || parentRetired} onChange={() => onChange(false)} />
        {parentRetired ? '沿用父任务流程（旧定位流程已退役，不可用）' : '沿用父任务流程（默认，仅流程选择）'}
      </label>
      <label className="flex items-center gap-2 text-sm">
        <input type="radio" name={group} checked={selected} disabled={disabled || !available} onChange={() => onChange(true)} />
        新版整卷 MinerU 双审核
      </label>
      {parentRetired ? (
        <p className="rounded-lg bg-amber-50 p-2 text-xs leading-5 text-amber-900">
          父任务使用的旧定位流程已退役，不能再沿用它重新定位，也不会自动升级。需要重新定位时，请显式选择「新版整卷 MinerU 双审核」，并在下方明确选择「使用当前配置」；原配置属于旧流程，不能用于新流程。历史结果与已审核内容保持原样可读。
        </p>
      ) : null}
      <RouteDescription reuseFirst />
      {!available ? <p className="text-xs text-amber-800">{option?.reason || '新版入口尚未就绪或未提供可用配置。'}{parentRetired ? ' 当前流程不可用时无法重新定位，不会改用旧流程。' : ''}</p> : null}
      <p className="text-xs text-slate-500">流程选择不决定参数来源；请在下方单独选择沿用原配置或使用当前配置。选择整卷 MinerU 会重新解析整卷，仍须两次人工审核，不会直接发布。</p>
    </fieldset>
  )
}
