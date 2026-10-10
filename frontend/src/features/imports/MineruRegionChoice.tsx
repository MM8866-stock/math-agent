// 新版 PDF 的双审核是两次人工审核，不是双模型一致。
'use client'

import { useId } from 'react'
import type { MineruRegionOptionDto } from '@/lib/api'

export const MINERU_REGION_SELECTION = {
  recognition_mode: 'mineru_llm',
  pipeline_version: 'mineru-region-v1',
} as const

export const ZJW_MINERU_REGION_SELECTION = {
  recognition_mode: 'vision_llm',
  pipeline_version: 'mineru-region-v1',
} as const

export function mineruRegionAvailable(option: MineruRegionOptionDto | null | undefined, reuseFirst = true): boolean {
  return option?.enabled === true && option.available === true && option.configured === true
    && option.pipeline_version === MINERU_REGION_SELECTION.pipeline_version
    && option.recognition_mode === (reuseFirst ? 'mineru_llm' : 'vision_llm')
    && (!reuseFirst || option.reuse_policy === 'whole-mineru-reuse-v1')
    && option.review_policy === 'two-human-gates-v1'
}

export function MineruRegionChoice({ option, selected, onChange, disabled = false, reprocess = false, reuseFirst = true }: {
  option?: MineruRegionOptionDto | null
  selected: boolean
  onChange: (selected: boolean) => void
  disabled?: boolean
  reprocess?: boolean
  reuseFirst?: boolean
}) {
  const group = useId()
  const available = mineruRegionAvailable(option, reuseFirst)
  return (
    <fieldset disabled={disabled} className="mb-5 space-y-3 rounded-xl border border-slate-200 p-4">
      <legend className="px-1 text-sm font-semibold text-slate-900">导入流程</legend>
      <label className="flex items-center gap-2 text-sm">
        <input type="radio" name={group} checked={!selected} onChange={() => onChange(false)} />
        {reprocess ? '沿用父任务流程（默认，仅流程选择）' : '旧流程（默认）'}
      </label>
      <label className="flex items-center gap-2 text-sm">
        <input type="radio" name={group} checked={selected} disabled={disabled || !available} onChange={() => onChange(true)} />
        新版整卷 MinerU 双审核
      </label>
      <p className="text-xs text-slate-600">{reuseFirst
        ? '整卷 MinerU → 裁剪人工确认 → 整卷结果复用与文本结构化 → 题目人工审核。'
        : '整卷 MinerU → 裁剪确认 → 视觉精识别 → 题目审核。'}</p>
      <p className="text-xs text-amber-800">{reuseFirst
        ? '双审核指两次人工审核，不能自动批准。无法可靠复用的题自动单题 MinerU 重解析一次，仍失败转人工；裁漏内容须退回裁剪。'
        : '有异常的题目仍进入人工审核，模型一致或复核完成不会自动批准或发布。'}</p>
      {!available ? <p className="text-xs text-amber-800">{option?.reason || '新版入口尚未就绪或未提供可用配置。'}</p> : null}
      {reprocess ? <p className="text-xs text-slate-500">流程选择不决定参数来源；请在下方单独选择沿用原配置或使用当前配置。选择整卷 MinerU 会重新解析整卷，仍须两次人工审核，不会直接发布。</p> : null}
    </fieldset>
  )
}
