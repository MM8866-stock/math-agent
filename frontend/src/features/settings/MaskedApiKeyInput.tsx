// 模块职责：前端业务功能模块（frontend/src/features/settings/MaskedApiKeyInput.tsx）。
/**
 * 模块职责：使用字面星号遮罩的 API Key 输入框，支持粘贴与局部编辑且不在 DOM 中暴露明文。
 */

'use client'

import { useLayoutEffect, useRef } from 'react'

const SAVED_KEY_MASK = '********'

interface SelectionRange {
  start: number
  end: number
}

function clamp(value: number, min: number, max: number) {
  return Math.max(min, Math.min(max, value))
}

function reconcileMaskedChange(
  prevSecret: string,
  nextRaw: string,
  prevSel: SelectionRange,
  nextCaret: number | null,
): { nextSecret: string; caret: number } {
  const prevLen = prevSecret.length
  const nextLen = nextRaw.length
  if (nextLen === 0) return { nextSecret: '', caret: 0 }

  const selStart = clamp(prevSel.start, 0, prevLen)
  const selEnd = clamp(prevSel.end, selStart, prevLen)
  const caret = nextCaret !== null ? clamp(nextCaret, 0, nextLen) : nextLen

  // 1. 命中已追踪选区 [selStart, selEnd) 内的插入或替换（含字面 '*' 字符）。
  const unchangedCount = prevLen - (selEnd - selStart)
  const insertedLen = nextLen - unchangedCount
  if (insertedLen >= 0) {
    const expectedPrefix = '*'.repeat(selStart)
    const expectedSuffix = '*'.repeat(prevLen - selEnd)
    if (
      nextRaw.startsWith(expectedPrefix)
      && nextRaw.endsWith(expectedSuffix)
      && selStart + insertedLen + (prevLen - selEnd) === nextLen
    ) {
      const inserted = nextRaw.slice(selStart, selStart + insertedLen)
      return {
        nextSecret: prevSecret.slice(0, selStart) + inserted + prevSecret.slice(selEnd),
        caret: selStart + insertedLen,
      }
    }
  }

  // 2. 纯删除（Backspace / Delete / 词行删除）：保留值全为 '*' 且长度缩短。
  if (nextLen < prevLen && nextRaw === '*'.repeat(nextLen)) {
    const deletedCount = prevLen - nextLen
    const deleteAt = Math.min(caret, nextLen)
    return {
      nextSecret: prevSecret.slice(0, deleteAt) + prevSecret.slice(deleteAt + deletedCount),
      caret: deleteAt,
    }
  }

  // 3. 选区未提前同步时的局部编辑兜底：根据前后保留的 '*' 与新光标位置还原修改。
  let prefixStars = 0
  while (prefixStars < prevLen && prefixStars < nextLen && nextRaw[prefixStars] === '*') {
    prefixStars += 1
  }
  let suffixStars = 0
  while (
    suffixStars < prevLen - prefixStars
    && suffixStars < nextLen - prefixStars
    && nextRaw[nextLen - 1 - suffixStars] === '*'
  ) {
    suffixStars += 1
  }
  if (prefixStars + suffixStars > 0) {
    const inserted = nextRaw.slice(prefixStars, nextLen - suffixStars)
    if (nextCaret === null || caret === prefixStars + inserted.length) {
      const keptPrefix = prevSecret.slice(0, prefixStars)
      const keptSuffix = suffixStars > 0 ? prevSecret.slice(prevLen - suffixStars) : ''
      return {
        nextSecret: keptPrefix + inserted + keptSuffix,
        caret: prefixStars + inserted.length,
      }
    }
  }

  // 4. 整段替换（如合成 change 事件或自动填充）。
  return {
    nextSecret: nextRaw,
    caret: nextRaw.length,
  }
}

/**
 * 以字面 `*` 遮罩展示的 API Key 输入框：
 * - 已保存密钥但未输入新值时，以固定 `********` 占位，不回显真实密钥或长度；
 * - 用户输入或粘贴时，DOM 中仅呈现等长 `*`，真实明文只保存在受控状态中，避免复制到剪贴板或把星号误发到后端。
 */
export function MaskedApiKeyInput({
  value,
  hasSavedValue = false,
  placeholder = 'sk-...',
  disabled = false,
  'aria-invalid': ariaInvalid,
  onChange,
}: {
  value: string
  hasSavedValue?: boolean
  placeholder?: string
  disabled?: boolean
  'aria-invalid'?: boolean
  onChange: (value: string) => void
}) {
  const inputRef = useRef<HTMLInputElement>(null)
  const selectionRef = useRef<SelectionRange>({ start: value.length, end: value.length })
  const pendingCaretRef = useRef<number | null>(null)
  const maskedValue = '*'.repeat(value.length)

  const syncSelection = (node: HTMLInputElement) => {
    const start = clamp(node.selectionStart ?? value.length, 0, value.length)
    const end = clamp(node.selectionEnd ?? start, start, value.length)
    selectionRef.current = { start, end }
  }

  useLayoutEffect(() => {
    if (pendingCaretRef.current === null) return
    const caret = clamp(pendingCaretRef.current, 0, value.length)
    pendingCaretRef.current = null
    selectionRef.current = { start: caret, end: caret }
    const node = inputRef.current
    if (node && document.activeElement === node) {
      node.setSelectionRange(caret, caret)
    }
  }, [value])

  return (
    <input
      ref={inputRef}
      type="text"
      autoComplete="off"
      autoCorrect="off"
      autoCapitalize="off"
      spellCheck={false}
      aria-invalid={ariaInvalid}
      disabled={disabled}
      value={maskedValue}
      placeholder={hasSavedValue ? SAVED_KEY_MASK : placeholder}
      onFocus={(event) => syncSelection(event.currentTarget)}
      onSelect={(event) => syncSelection(event.currentTarget)}
      onKeyDown={(event) => syncSelection(event.currentTarget)}
      onKeyUp={(event) => syncSelection(event.currentTarget)}
      onMouseDown={(event) => syncSelection(event.currentTarget)}
      onMouseUp={(event) => syncSelection(event.currentTarget)}
      onCopy={(event) => event.preventDefault()}
      onDragStart={(event) => event.preventDefault()}
      onCut={(event) => {
        event.preventDefault()
        if (disabled) return
        const node = event.currentTarget
        const start = clamp(node.selectionStart ?? selectionRef.current.start, 0, value.length)
        const end = clamp(node.selectionEnd ?? selectionRef.current.end, start, value.length)
        if (start === end) return
        const nextSecret = value.slice(0, start) + value.slice(end)
        pendingCaretRef.current = start
        selectionRef.current = { start, end: start }
        onChange(nextSecret)
      }}
      onPaste={(event) => {
        if (disabled || !event.clipboardData) return
        event.preventDefault()
        const pasted = event.clipboardData.getData('text').replace(/[\r\n]/g, '')
        const node = event.currentTarget
        const start = clamp(node.selectionStart ?? selectionRef.current.start, 0, value.length)
        const end = clamp(node.selectionEnd ?? selectionRef.current.end, start, value.length)
        const nextSecret = value.slice(0, start) + pasted + value.slice(end)
        const nextCaret = start + pasted.length
        selectionRef.current = { start: nextCaret, end: nextCaret }
        if (nextSecret === value) {
          pendingCaretRef.current = null
          if (document.activeElement === node) {
            node.setSelectionRange(nextCaret, nextCaret)
          }
          return
        }
        pendingCaretRef.current = nextCaret
        onChange(nextSecret)
      }}
      onChange={(event) => {
        const node = event.currentTarget
        const { nextSecret, caret } = reconcileMaskedChange(
          value,
          node.value,
          selectionRef.current,
          node.selectionStart,
        )
        selectionRef.current = { start: caret, end: caret }
        if (nextSecret === value) {
          // React 状态未变时不会重渲染，立即把 DOM 恢复为星号并归位光标，避免明文残留。
          pendingCaretRef.current = null
          node.value = '*'.repeat(value.length)
          if (document.activeElement === node) {
            node.setSelectionRange(caret, caret)
          }
          return
        }
        pendingCaretRef.current = caret
        onChange(nextSecret)
      }}
    />
  )
}
