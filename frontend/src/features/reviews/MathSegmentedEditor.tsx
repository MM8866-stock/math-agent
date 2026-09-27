'use client'

import { useEffect, useMemo, useRef } from 'react'

import { QuestionContent, splitMathSegments, type MathSegment } from '@/components/QuestionContent'

/** 公式段的可访问提示：本轮不支持编辑公式本身，只保证原样保留。 */
export const MATH_SEGMENT_HINT = '公式（暂不支持直接编辑）'

interface MathSegmentedEditorProps {
  value: string
  onChange: (next: string) => void
  disabled?: boolean
  placeholder?: string
}

/**
 * 文本与公式混排的分段编辑器。
 *
 * 参数:
 * value: 候选里的原始字符串，切分规则与 QuestionContent 渲染完全一致。
 * onChange: 交回重新拼好的完整字符串；公式 token 逐字节不变。
 * disabled: 为真时文本段只读（与原来的 textarea 行为一致）。
 * placeholder: 空值时的占位文案。
 *
 * 返回:
 * 文本段是自适应高度的多行输入框；公式段用 KaTeX 渲染、不可编辑。
 */
export function MathSegmentedEditor({ value, onChange, disabled = false, placeholder }: MathSegmentedEditorProps) {
  const segments = useMemo(() => editableSegments(value), [value])

  /** 只替换被改的那一段文字，公式段与顺序原样拼回。 */
  const changeSegment = (position: number, next: string) => {
    onChange(segments.map((segment, index) => (index === position ? next : segment.text)).join(''))
  }

  return (
    <div className="grid gap-1">
      {segments.map((segment, index) => segment.kind === 'math' ? (
        <div
          key={`${index}-math`}
          role="group"
          aria-label={MATH_SEGMENT_HINT}
          title={MATH_SEGMENT_HINT}
          className="rounded-lg bg-slate-50 px-2 py-1"
        >
          <QuestionContent text={segment.text} className="text-sm leading-6" />
        </div>
      ) : (
        <TextSegment
          key={`${index}-text`}
          value={segment.text}
          disabled={disabled}
          placeholder={placeholder}
          onChange={(next) => changeSegment(index, next)}
        />
      ))}
    </div>
  )
}

/**
 * 空值（刚点“添加选项”）和纯公式字段（例如选项 $0$）也要有一个可输入的文本段：
 * 没有输入框用户就无从下手，选项行里“删除”按钮也会变成 label 的第一个可标记元素。
 */
function editableSegments(value: string): MathSegment[] {
  const segments = splitMathSegments(value)
  return segments.some((segment) => segment.kind === 'text') ? segments : [...segments, { kind: 'text', text: '' }]
}

function TextSegment({
  value,
  disabled,
  placeholder,
  onChange,
}: {
  value: string
  disabled: boolean
  placeholder?: string
  onChange: (next: string) => void
}) {
  const ref = useRef<HTMLTextAreaElement | null>(null)

  // 文本段是原句子的碎片，固定行数会藏住换行后的内容：按实际内容高度撑开。
  useEffect(() => {
    const node = ref.current
    if (!node || !node.scrollHeight) return
    node.style.height = 'auto'
    node.style.height = `${node.scrollHeight}px`
  }, [value])

  return (
    <textarea
      ref={ref}
      value={value}
      disabled={disabled}
      placeholder={placeholder}
      rows={Math.max(1, value.split('\n').length)}
      onChange={(event) => onChange(event.target.value)}
      className="w-full resize-none whitespace-pre-wrap rounded-lg border border-slate-300 px-2 py-1 font-normal leading-6"
    />
  )
}
