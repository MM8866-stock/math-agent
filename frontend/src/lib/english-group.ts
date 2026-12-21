/**
 * 模块职责：上海英语阅读理解与完形填空只读分区的结构校验、原文一致性核对与摘要生成（单一事实源）。
 */

import type { EnglishGroupDto, EnglishGroupItemDto, EnglishGroupKind, EnglishGroupOptionDto } from '@/lib/api/types'
import { questionPreview } from '@/lib/view-models/question-preview'

const EXPECTED_OPTION_LABELS = ['A', 'B', 'C', 'D'] as const
const ITEM_NUMBER_PATTERN = /^[1-9][0-9]{0,2}$/
export const CLOZE_BLANK_PATTERN = /(?<!_)_{3,}([1-9][0-9]{0,2})_{3,}(?!_)/g

export interface ValidatedEnglishGroup {
  kind: EnglishGroupKind
  group: EnglishGroupDto
  /** group.passage 在原始 stem_text 中的精确字符区间 [passageStart, passageEnd)。 */
  passageStart: number
  passageEnd: number
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

export function isEnglishGroupKind(value: unknown): value is EnglishGroupKind {
  return value === 'reading_comprehension' || value === 'cloze'
}

/** 从不可信 JSON（如快照）中收窄合法形状的 english_group；缺省或非法时返回 null，不抛异常。 */
export function parseEnglishGroupDto(value: unknown): EnglishGroupDto | null {
  if (!isRecord(value) || typeof value.passage !== 'string' || !value.passage.trim() || !Array.isArray(value.items) || !value.items.length) {
    return null
  }
  const items: EnglishGroupItemDto[] = []
  for (const rawItem of value.items) {
    if (!isRecord(rawItem)
      || typeof rawItem.number !== 'string'
      || !ITEM_NUMBER_PATTERN.test(rawItem.number)
      || typeof rawItem.stem !== 'string'
      || !Array.isArray(rawItem.options)
      || rawItem.options.length !== EXPECTED_OPTION_LABELS.length) {
      return null
    }
    const options: EnglishGroupOptionDto[] = []
    for (let index = 0; index < EXPECTED_OPTION_LABELS.length; index += 1) {
      const rawOption = rawItem.options[index]
      if (!isRecord(rawOption)
        || rawOption.label !== EXPECTED_OPTION_LABELS[index]
        || typeof rawOption.text !== 'string'
        || !rawOption.text.trim()) {
        return null
      }
      options.push({ label: EXPECTED_OPTION_LABELS[index], text: rawOption.text })
    }
    items.push({ number: rawItem.number, stem: rawItem.stem, options })
  }
  return { passage: value.passage, items }
}

function skipWhitespace(text: string, index: number): number {
  let cursor = index
  while (cursor < text.length && /\s/.test(text[cursor])) cursor += 1
  return cursor
}

function matchToken(text: string, index: number, token: string): number | null {
  return text.startsWith(token, index) ? index + token.length : null
}

/**
 * 校验 english_group 是否结构完整、符合对应题型约束且与完整原文 stem_text 逐段无损一致。
 * 任意缺失、错序、多余正文或编辑后不一致都返回 null，调用方回退原有完整原文展示。
 */
export function resolveEnglishGroup({
  kind,
  group,
  stemText,
}: {
  kind: unknown
  group: unknown
  stemText: string | null | undefined
}): ValidatedEnglishGroup | null {
  if (!isEnglishGroupKind(kind) || typeof stemText !== 'string' || !stemText.trim()) return null
  const parsed = parseEnglishGroupDto(group)
  if (!parsed) return null

  const { items } = parsed
  for (let index = 0; index < items.length; index += 1) {
    const item = items[index]
    if (index > 0 && Number(items[index - 1].number) + 1 !== Number(item.number)) return null
    const hasStem = item.stem.trim().length > 0
    if (hasStem !== (kind === 'reading_comprehension')) return null
  }

  const passageTrimmed = parsed.passage.trim()
  if (kind === 'cloze') {
    const blankNumbers = Array.from(passageTrimmed.matchAll(CLOZE_BLANK_PATTERN), (match) => match[1])
    if (blankNumbers.length !== items.length || blankNumbers.some((num, index) => num !== items[index].number)) {
      return null
    }
  }

  let cursor = skipWhitespace(stemText, 0)
  const passageStart = cursor
  const afterPassage = matchToken(stemText, cursor, passageTrimmed)
  if (afterPassage === null) return null
  const passageEnd = afterPassage
  cursor = afterPassage

  for (const item of items) {
    cursor = skipWhitespace(stemText, cursor)
    const afterNumber = matchToken(stemText, cursor, `${item.number}.`) ?? matchToken(stemText, cursor, `${item.number}．`)
    if (afterNumber === null) return null
    cursor = skipWhitespace(stemText, afterNumber)

    if (kind === 'reading_comprehension') {
      const afterStem = matchToken(stemText, cursor, item.stem.trim())
      if (afterStem === null) return null
      cursor = skipWhitespace(stemText, afterStem)
    }

    for (const option of item.options) {
      const afterLabel = matchToken(stemText, cursor, `${option.label}.`) ?? matchToken(stemText, cursor, `${option.label}．`)
      if (afterLabel === null) return null
      cursor = skipWhitespace(stemText, afterLabel)
      const afterText = matchToken(stemText, cursor, option.text.trim())
      if (afterText === null) return null
      cursor = skipWhitespace(stemText, afterText)
    }
  }

  if (cursor !== stemText.length) return null

  return {
    kind,
    group: { passage: passageTrimmed, items },
    passageStart,
    passageEnd,
  }
}

/** 返回完形原文中所有 `___N___` 空位在原始 stem_text 中的字符区间，用于防止图文锚点切开空位标记。 */
export function clozeBlankRanges(stemText: string, passageStart: number, passageEnd: number): Array<[number, number]> {
  const slice = stemText.slice(passageStart, passageEnd)
  return Array.from(slice.matchAll(CLOZE_BLANK_PATTERN), (match) => [
    passageStart + match.index,
    passageStart + match.index + match[0].length,
  ])
}

/** 生成紧凑题号范围与数量标签，如「小题 51–54 · 共 4 题」或「分空 21–35 · 共 15 空」。 */
export function englishGroupRangeLabel(kind: EnglishGroupKind, items: EnglishGroupItemDto[]): string {
  const first = items[0]?.number ?? ''
  const last = items[items.length - 1]?.number ?? first
  const range = first === last ? first : `${first}–${last}`
  return kind === 'reading_comprehension'
    ? `小题 ${range} · 共 ${items.length} 题`
    : `分空 ${range} · 共 ${items.length} 空`
}

/** 试卷逐题目录使用的单行紧凑摘要文本。 */
export function englishGroupDirectoryPreview(resolved: ValidatedEnglishGroup): string {
  const section = resolved.kind === 'reading_comprehension' ? '阅读原文' : '完形原文'
  const range = englishGroupRangeLabel(resolved.kind, resolved.group.items)
  const excerpt = questionPreview(resolved.group.passage).replace(/\s+/g, ' ').trim()
  return `${section} · ${range} · ${excerpt}`
}
