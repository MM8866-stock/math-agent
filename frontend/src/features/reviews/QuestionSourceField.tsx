// 模块职责：前端业务功能模块（frontend/src/features/reviews/QuestionSourceField.tsx）。
/**
 * 模块职责：审核编辑区的单个字段控件，默认只读渲染，按需切换为源码编辑。
 */

'use client'

import { useEffect, useRef, useState } from 'react'

import { QuestionContent } from '@/components/QuestionContent'
import { ContentProvenance } from '@/components/ContentProvenance'
import type { ContentProvenanceEntryDto } from '@/lib/api'

interface QuestionSourceFieldProps {
  /** 字段名，用于可见标签、按钮可访问名（如「编辑题干源码」）。 */
  label: string
  value: string
  onChange: (value: string) => void
  disabled?: boolean
  /** 编辑态行数。 */
  rows?: number
  /** 空值时的只读提示。 */
  placeholder?: string
  /** 外层已经有同样的可见标签时（例如选项行的 A/B/C/D），只保留无障碍名，不再重复显示。 */
  hideVisibleLabel?: boolean
  /** 只读字段来源；未保存的草稿变更不沿用原标签。 */
  provenance?: ContentProvenanceEntryDto | null
  modified?: boolean
}

const DEFAULT_ROWS = 4
const DEFAULT_PLACEHOLDER = '暂无内容'

/**
 * 审核编辑区的单个字段：默认只读渲染（公式正常显示），点「编辑源码」才露出受控 textarea。
 *
 * 参数:
 * label: 字段名，同时作为只读容器 / textarea 的可访问名与按钮名。
 * value: 字段源码；只读态交给 QuestionContent 渲染，编辑态就是 textarea 的原始值。
 * onChange: 编辑态下的受控回调，直接回传新值，不在组件内留副本。
 * disabled: 提交中或不允许编辑时，按钮不可用，进不了编辑态。
 * rows: 编辑态行数。
 * placeholder: value 为空时只读容器里显示的提示。
 *
 * 返回:
 * 一个字段的只读渲染或编辑态 textarea；两种状态互斥，页面同一时刻只出现其中一种。
 */
export function QuestionSourceField({
  label,
  value,
  onChange,
  disabled = false,
  rows = DEFAULT_ROWS,
  placeholder = DEFAULT_PLACEHOLDER,
  hideVisibleLabel = false,
  provenance,
  modified = false,
}: QuestionSourceFieldProps) {
  const [editing, setEditing] = useState(false)
  const textareaRef = useRef<HTMLTextAreaElement>(null)

  // 进入编辑态就聚焦：源码是这里的编辑对象，不用再点一次。
  useEffect(() => {
    if (editing) textareaRef.current?.focus()
  }, [editing])

  return (
    <div className="grid gap-1.5 text-sm">
      <div className="flex items-center justify-between gap-3">
        {hideVisibleLabel ? null : <span className="flex flex-wrap items-center gap-2 font-medium text-slate-700">{label}<ContentProvenance provenance={provenance} modified={modified} /></span>}
        <button
          type="button"
          disabled={disabled}
          aria-expanded={editing}
          aria-label={editing ? `收起${label}源码` : `编辑${label}源码`}
          onClick={() => setEditing((current) => !current)}
          className="rounded-lg border border-slate-300 px-3 py-1.5 text-xs font-medium disabled:opacity-50"
        >
          {editing ? '只看渲染' : '编辑源码'}
        </button>
      </div>
      {editing ? (
        <textarea
          ref={textareaRef}
          aria-label={label}
          value={value}
          disabled={disabled}
          rows={rows}
          onChange={(event) => onChange(event.target.value)}
          className="rounded-lg border border-slate-300 px-3 py-2 font-normal"
        />
      ) : (
        <div aria-label={label} className="rounded-lg border border-slate-300 px-3 py-2 font-normal leading-7 text-slate-800">
          {value ? <QuestionContent text={value} /> : <p className="text-slate-500">{placeholder}</p>}
        </div>
      )}
    </div>
  )
}
