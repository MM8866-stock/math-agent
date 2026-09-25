import type { CropDraft, CropRect, CropRegion, PartSourceValue, RecognitionMode } from './mockData'

const DEFAULT_RECT: CropRect = { x: 8, y: 12, width: 84, height: 18 }
const MANUAL_SOURCE = 'manual_region'
const SOURCE_SKIP = new Set(['page_no', 'rect', 'role'])

/** 题库区域清单（0..1000，最终两位小数）转成编辑器草稿（百分比坐标）。 */
export function draftFromRegions(
  questions: readonly unknown[],
  mode: RecognitionMode,
): CropDraft {
  const usedIds = new Set<string>()
  return {
    mode,
    questions: questions.map((question, index) => {
      const record = asRecord(question)
      const key = readQuestionKey(record, index)
      const confidence = typeof record.confidence === 'number' && Number.isFinite(record.confidence)
        ? record.confidence
        : 1
      const warnings = Array.isArray(record.warnings) ? record.warnings.filter((item): item is string => typeof item === 'string') : []
      const parts = Array.isArray(record.parts) ? record.parts : []
      return {
        id: key,
        label: typeof record.question_no === 'string' && record.question_no
          ? `第 ${record.question_no} 题`
          : `第 ${index + 1} 题`,
        note: parts.length > 1 ? `跨 ${parts.length} 个片段` : '单个片段',
        confidence,
        // 服务端记着人工核对的结果：保存后重载不能把勾选又抹掉，否则确认按钮永远点不动。
        reviewed: record.reviewed === true || !warnings.includes('low_confidence'),
        regions: parts.map((part, partIndex) => regionFromPart(part, `${key}-${partIndex + 1}`, usedIds)),
      }
    }),
  }
}

/** 编辑器草稿转回区域清单。未改动的坐标按 0..1000 两位小数原样返回，不按页重排。 */
export function regionsFromDraft(draft: CropDraft, questions: readonly unknown[]): Record<string, unknown>[] {
  const source = new Map<string, Record<string, unknown>>()
  questions.forEach((question) => {
    const record = asRecord(question)
    const key = record.question_key
    if (typeof key === 'string') source.set(key, record)
  })
  return draft.questions.map((question, index) => {
    const original = source.get(question.id) ?? {}
    const warnings = question.confidence < 0.85 && !question.reviewed ? ['low_confidence'] : []
    return {
      ...original,
      question_key: question.id,
      source_order: index + 1,
      question_no: typeof original.question_no === 'string' ? original.question_no : null,
      confidence: question.confidence,
      warnings,
      reviewed: question.reviewed,
      parts: question.regions.map((region) => partFromRegion(region)),
    }
  })
}

/** 低置信题目必须在界面里逐题核对后才能确认。 */
export function warningsToAccept(draft: CropDraft, questions: readonly unknown[]): string[] {
  const original = new Set(
    questions
      .filter((question) => hasLowConfidence(asRecord(question).warnings))
      .map((question) => readQuestionKey(asRecord(question), -1))
      .filter((key) => key.length > 0),
  )
  return draft.questions
    .filter((question) => original.has(question.id) && question.reviewed)
    .map((question) => `${question.id}:low_confidence`)
}

export function requiredWarnings(questions: readonly unknown[]): string[] {
  return questions
    .map((question) => asRecord(question))
    .filter((question) => question.reviewed !== true && hasLowConfidence(question.warnings))
    .map((question) => `${readQuestionKey(question, -1)}:low_confidence`)
}

/**
 * 人工新框使用稳定的 manual 片段 ID，不复制任何源内容块。
 * existingIds 决定下一个未占用的编号，重排后 ID 不变。
 */
export function createManualRegion(
  rect: { page: number } & CropRect,
  existingIds: readonly string[],
): CropRegion {
  const used = new Set(existingIds)
  let serial = 1
  let id = `manual-p${serial}`
  while (used.has(id)) {
    serial += 1
    id = `manual-p${serial}`
  }
  return {
    id,
    page: rect.page,
    x: rect.x,
    y: rect.y,
    width: rect.width,
    height: rect.height,
    role: 'question',
    sourceFields: {
      part_id: id,
      source: MANUAL_SOURCE,
    },
  }
}

function partFromRegion(region: CropRegion): Record<string, unknown> {
  const part: Record<string, unknown> = {
    page_no: region.page,
    rect: rectFromRegion(region),
    role: region.role && region.role.trim() ? region.role : 'question',
  }
  if (!region.sourceFields) return part
  Object.entries(region.sourceFields).forEach(([key, value]) => {
    part[key] = Array.isArray(value) ? [...value] : value
  })
  return part
}

function regionFromPart(part: unknown, fallbackId: string, usedIds: Set<string>): CropRegion {
  const record = asRecord(part)
  const page = readPage(record.page_no)
  const rect = readRect(record.rect)
  const sourceFields = readSourceFields(record)
  const partId = typeof sourceFields?.part_id === 'string' ? sourceFields.part_id : ''
  const id = takeId(partId, fallbackId, usedIds)
  return {
    id,
    page,
    ...(rect ? percentFromRect(rect) : DEFAULT_RECT),
    ...(typeof record.role === 'string' && record.role.trim() ? { role: record.role } : {}),
    ...(sourceFields ? { sourceFields } : {}),
  }
}

function readSourceFields(part: Record<string, unknown>): Record<string, PartSourceValue> | undefined {
  const fields: Record<string, PartSourceValue> = {}
  Object.entries(part).forEach(([key, value]) => {
    if (SOURCE_SKIP.has(key)) return
    const copied = readSourceValue(value)
    if (copied !== undefined) fields[key] = copied
  })
  return Object.keys(fields).length > 0 ? fields : undefined
}

function readSourceValue(value: unknown): PartSourceValue | undefined {
  if (value === null || typeof value === 'boolean') return value
  if (typeof value === 'string') {
    const trimmed = value.trim()
    if (!trimmed || trimmed.length > 256) return undefined
    return value
  }
  if (typeof value === 'number') return Number.isFinite(value) ? value : undefined
  if (!Array.isArray(value) || value.length > 64) return undefined
  if (value.every((item) => typeof item === 'string' && item.trim().length > 0 && item.length <= 256)) {
    return value.slice()
  }
  if (value.every((item) => typeof item === 'number' && Number.isFinite(item))) {
    return value.slice()
  }
  return undefined
}

function percentFromRect(rect: readonly [number, number, number, number]): CropRect {
  const [x0, y0, x1, y1] = rect
  return {
    x: x0 / 10,
    y: y0 / 10,
    width: (x1 - x0) / 10,
    height: (y1 - y0) / 10,
  }
}

function rectFromRegion(region: CropRect): number[] {
  return [
    quantizeUnit(region.x * 10),
    quantizeUnit(region.y * 10),
    quantizeUnit((region.x + region.width) * 10),
    quantizeUnit((region.y + region.height) * 10),
  ]
}

/** 0..1000 最终保留两位小数，不把薄片段抬到 1%。 */
function quantizeUnit(value: number): number {
  const clamped = Math.min(1000, Math.max(0, value))
  return Math.round(clamped * 100) / 100
}

function readRect(value: unknown): [number, number, number, number] | null {
  if (!Array.isArray(value) || value.length !== 4) return null
  const numbers: number[] = []
  for (const item of value) {
    if (typeof item !== 'number' || !Number.isFinite(item)) return null
    numbers.push(quantizeUnit(item))
  }
  const x0 = numbers[0]
  const y0 = numbers[1]
  const x1 = numbers[2]
  const y1 = numbers[3]
  if (x0 === undefined || y0 === undefined || x1 === undefined || y1 === undefined) return null
  if (x1 <= x0 || y1 <= y0) return null
  return [x0, y0, x1, y1]
}

function readPage(value: unknown): number {
  if (typeof value !== 'number' || !Number.isInteger(value) || value < 1) return 1
  return value
}

function readQuestionKey(question: Record<string, unknown>, index: number): string {
  if (typeof question.question_key === 'string' && question.question_key.trim()) return question.question_key
  return index >= 0 ? `q${index + 1}` : ''
}

function hasLowConfidence(value: unknown): boolean {
  return Array.isArray(value) && value.includes('low_confidence')
}

function takeId(preferred: string, fallback: string, usedIds: Set<string>): string {
  const candidate = preferred || fallback
  if (!usedIds.has(candidate)) {
    usedIds.add(candidate)
    return candidate
  }
  let serial = 2
  let next = `${fallback}-${serial}`
  while (usedIds.has(next)) {
    serial += 1
    next = `${fallback}-${serial}`
  }
  usedIds.add(next)
  return next
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function asRecord(value: unknown): Record<string, unknown> {
  return isRecord(value) ? value : {}
}
