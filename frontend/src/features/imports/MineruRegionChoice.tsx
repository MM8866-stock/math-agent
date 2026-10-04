// 模块职责：前端业务功能模块（frontend/src/features/imports/MineruRegionChoice.tsx）。
/**
 * 模块职责：新版「整卷 MinerU + 双人工审核」导入流程的选择控件与可用性判断。
 */

'use client'

import { useId } from 'react'
import type { MineruRegionOptionDto } from '@/lib/api'

/** 新版流程固定使用的识别模式与流水线版本，作为重新处理请求的参数。 */
export const MINERU_REGION_SELECTION = {
  recognition_mode: 'vision_llm',
  pipeline_version: 'mineru-region-v1',
} as const

/** 判断新版流程是否可用：需同时满足后端开关、可用配置与双人工审核策略。 */
export function mineruRegionAvailable(option: MineruRegionOptionDto | null | undefined): boolean {
  return option?.enabled === true && option.available === true && option.configured === true
    && option.pipeline_version === MINERU_REGION_SELECTION.pipeline_version
    && option.recognition_mode === MINERU_REGION_SELECTION.recognition_mode
    && option.review_policy === 'two-human-gates-v1'
}

/** 渲染导入流程单选：旧流程与新版整卷 MinerU 双审核；不可用时给出原因。 */
export function MineruRegionChoice({ option, selected, onChange, disabled = false, reprocess = false }: {
  option?: MineruRegionOptionDto | null
  selected: boolean
  onChange: (selected: boolean) => void
  disabled?: boolean
  reprocess?: boolean
}) {
  const group = useId()
  const available = mineruRegionAvailable(option)
  return (
    <fieldset disabled={disabled} className="mb-5 space-y-3 rounded-xl border border-slate-200 p-4">
      <legend className="px-1 text-sm font-semibold text-slate-900">导入流程</legend>
      <label className="flex items-center gap-2 text-sm">
        <input type="radio" name={group} checked={!selected} onChange={() => onChange(false)} />
        {reprocess ? '沿用父任务处理约定（默认）' : '旧流程（默认）'}
      </label>
      <label className="flex items-center gap-2 text-sm">
        <input type="radio" name={group} checked={selected} disabled={disabled || !available} onChange={() => onChange(true)} />
        新版整卷 MinerU 双审核
      </label>
      <p className="text-xs text-slate-600">整卷 MinerU → 裁剪确认 → 视觉精识别 → 题目审核。</p>
      <p className="text-xs text-amber-800">新建导入可选择人工或规则自动审核；有异常的题目仍进入人工审核，完成审核后才会正式入库。</p>
      {!available ? <p className="text-xs text-amber-800">{option?.reason || '新版入口尚未就绪或未提供可用配置。'}</p> : null}
      {reprocess ? <p className="text-xs text-slate-500">未选择新版时省略流水线版本：新版父任务沿用冻结快照，旧任务按原重新处理流程。显式选择新版才按当前配置重新冻结并重新解析整卷。</p> : null}
    </fieldset>
  )
}
