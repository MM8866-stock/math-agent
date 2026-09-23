import type { CropDraft, CropRect, CropRegion, RecognitionMode } from './mockData'

type JsonQuestion = Record<string, unknown>

const DEFAULT_RECT: CropRect = { x: 8, y: 12, width: 84, height: 18 }

/** 题库区域清单（0..1000 归一化坐标）转成编辑器草稿（百分比坐标）。 */
export function draftFromRegions(
  questions: JsonQuestion[],
  mode: RecognitionMode,
): CropDraft {
  return {
    mode,
    questions: questions.map((question, index) => {
      const key = String(question.question_key ?? `q${index + 1}`)
      const confidence = typeof question.confidence === 'number' ? question.confidence : 1
      const warnings = Array.isArray(question.warnings) ? question.warnings.map(String) : []
      const parts = Array.isArray(question.parts) ? (question.parts as JsonQuestion[]) : []
      return {
        id: key,
        label: typeof question.question_no === 'string' && question.question_no
          ? `第 ${question.question_no} 题`
          : `第 ${index + 1} 题`,
        note: parts.length > 1 ? `跨 ${parts.length} 个片段` : '单个片段',
        confidence,
        // 服务端记着人工核对的结果：保存后重载不能把勾选又抹掉，否则确认按钮永远点不动。
        reviewed: question.reviewed === true || !warnings.includes('low_confidence'),
        regions: parts.map((part, partIndex) => regionFromPart(part, `${key}-${partIndex + 1}`)),
      }
    }),
  }
}

/** 编辑器草稿转回区域清单，坐标归一化到 0..1000。 */
export function regionsFromDraft(draft: CropDraft, questions: JsonQuestion[]): Record<string, unknown>[] {
  const source = new Map(questions.map((question) => [String(question.question_key), question]))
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
      parts: question.regions
        .slice()
        .sort((left, right) => left.page - right.page)
        .map((region) => ({
          page_no: region.page,
          rect: [
            round(region.x * 10),
            round(region.y * 10),
            round((region.x + region.width) * 10),
            round((region.y + region.height) * 10),
          ],
          role: 'question',
        })),
    }
  })
}

/** 低置信题目必须在界面里逐题核对后才能确认。 */
export function warningsToAccept(draft: CropDraft, questions: JsonQuestion[]): string[] {
  const original = new Map(
    questions
      .filter((question) => Array.isArray(question.warnings) && (question.warnings as string[]).includes('low_confidence'))
      .map((question) => [String(question.question_key), true]),
  )
  return draft.questions
    .filter((question) => original.has(question.id) && question.reviewed)
    .map((question) => `${question.id}:low_confidence`)
}

export function requiredWarnings(questions: JsonQuestion[]): string[] {
  return questions
    .filter((question) => question.reviewed !== true)
    .filter((question) => Array.isArray(question.warnings) && (question.warnings as string[]).includes('low_confidence'))
    .map((question) => `${String(question.question_key)}:low_confidence`)
}

function regionFromPart(part: JsonQuestion, id: string): CropRegion {
  const page = typeof part.page_no === 'number' ? part.page_no : 1
  const rect = Array.isArray(part.rect) ? (part.rect as number[]) : []
  if (rect.length !== 4) return { id, page, ...DEFAULT_RECT }
  const [x0, y0, x1, y1] = rect.map(Number)
  return {
    id,
    page,
    x: round(x0 / 10),
    y: round(y0 / 10),
    width: Math.max(round((x1 - x0) / 10), 1),
    height: Math.max(round((y1 - y0) / 10), 1),
  }
}

function round(value: number): number {
  return Math.round(value * 10) / 10
}
