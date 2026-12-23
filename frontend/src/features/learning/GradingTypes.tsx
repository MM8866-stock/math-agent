// 模块职责：答卷自动批改的领域常量、展示映射、草稿状态转换、校验与安全数学公式渲染辅助。

'use client'

import { isAxiosError } from 'axios'

import { QuestionContent } from '@/components/QuestionContent'
import type {
  ErrorCause,
  GradeEdit,
  GradeItem,
  GradingRun,
  GradingSummary,
} from '@/lib/api/learningGrading'

import { parseDecimal } from './EditorValidation'
import styles from './Grading.module.css'

export const GRADING_MAX_FILE_BYTES = 15 * 1024 * 1024
export const GRADING_MAX_PDF_PAGES = 12
export const GRADING_ACCEPT = '.pdf,.png,.jpg,.jpeg,application/pdf,image/png,image/jpeg'

const ALLOWED_MIME_TYPES = new Set(['application/pdf', 'image/png', 'image/jpeg'])
const ALLOWED_EXTENSIONS = /\.(pdf|png|jpe?g)$/i

/** 生成用于幂等防重复扣费的请求 ID。 */
export function createGradingRequestId(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID()
  }
  // 局域网 HTTP 环境没有 randomUUID，但仍能使用 getRandomValues。
  const bytes = crypto.getRandomValues(new Uint8Array(16))
  bytes[6] = (bytes[6] & 15) | 64
  bytes[8] = (bytes[8] & 63) | 128
  const hex = Array.from(bytes, byte => byte.toString(16).padStart(2, '0')).join('')
  return [hex.slice(0, 8), hex.slice(8, 12), hex.slice(12, 16), hex.slice(16, 20), hex.slice(20)].join('-')
}

/** 校验上传的私有答卷文件（单个 PDF 或 PNG/JPEG，大小不超过 15 MiB）。 */
export function validateGradingFile(file: File): string | null {
  if (file.size <= 0) {
    return '所选文件为空，请重新选择有效的答卷文件。'
  }
  if (file.size > GRADING_MAX_FILE_BYTES) {
    return `文件大小 ${formatFileSize(file.size)} 超过 15 MiB 上限，请压缩或拆分后再上传。`
  }
  const extOk = ALLOWED_EXTENSIONS.test(file.name)
  const mimeOk = file.type === '' || ALLOWED_MIME_TYPES.has(file.type.toLowerCase())
  if (!extOk || !mimeOk) {
    return '仅支持单个 PDF（至多 12 页）或 PNG / JPEG 格式图片（.pdf / .png / .jpg / .jpeg）。'
  }
  return null
}

/** 将字节数格式化为易读体积文本。 */
export function formatFileSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KiB`
  return `${(bytes / (1024 * 1024)).toFixed(2)} MiB`
}

/** 提取后端接口或网络异常的可读中文提示。 */
export function gradingErrorMessage(error: unknown, fallback: string): string {
  if (!isAxiosError(error)) return fallback
  const status = error.response?.status ?? 0
  if (status === 413) {
    return '上传文件超过 15 MiB 限制，请压缩或拆分后再上传。'
  }
  const data = error.response?.data as {
    error?: { code?: string; message?: string }
    detail?: string
  } | undefined
  if (data?.error?.code === 'VERSION_CONFLICT') {
    return '该批改记录已被更新，请刷新当前记录后重试。'
  }
  if ([400, 404, 409, 413, 415, 422].includes(status) && typeof data?.error?.message === 'string' && data.error.message.trim()) {
    return data.error.message
  }
  if ([400, 404, 409, 413, 415, 422].includes(status) && typeof data?.detail === 'string' && data.detail.trim()) {
    return data.detail
  }
  return fallback
}

export const WORK_KIND_LABEL: Record<NonNullable<GradingSummary['work_kind']>, string> = {
  homework: '作业',
  test: '阶段测试',
}

/** 批改记录的显示标题。学生上传优先用其填写的标题，否则用种类加日期。 */
export function gradingTitle(run: GradingSummary, fallback = '答卷批改记录'): string {
  if (run.work_kind) return run.work_title || `${run.work_date} ${WORK_KIND_LABEL[run.work_kind]}`
  return run.exam_name || run.paper_title || fallback
}

/** 格式化 ISO 创建时间为紧凑本地时间文本。 */
export function formatGradingTime(iso: string): string {
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return iso
  const month = String(date.getMonth() + 1).padStart(2, '0')
  const day = String(date.getDate()).padStart(2, '0')
  const hour = String(date.getHours()).padStart(2, '0')
  const minute = String(date.getMinutes()).padStart(2, '0')
  return `${month}-${day} ${hour}:${minute}`
}

export const RUN_STATUS_META: Record<
  GradingSummary['status'],
  { label: string; badgeClass: string }
> = {
  uploading: { label: '学生上传中', badgeClass: styles.badgeNeutral },
  submitted: { label: '待老师批改', badgeClass: styles.badgeAmber },
  queued: { label: '排队批改', badgeClass: styles.badgeBlue },
  processing: { label: '识别批改中', badgeClass: styles.badgeBlue },
  ready: { label: '待核对草稿', badgeClass: styles.badgeOrange },
  failed: { label: '识别失败', badgeClass: styles.badgeRed },
  returned: { label: '已退回学生', badgeClass: styles.badgeNeutral },
  confirmed: { label: '已确认写入', badgeClass: styles.badgeGreen },
}

export const ITEM_STATUS_META: Record<
  GradeItem['status'],
  { label: string; badgeClass: string }
> = {
  correct: { label: '正确', badgeClass: styles.badgeGreen },
  partial: { label: '部分得分', badgeClass: styles.badgeBlue },
  incorrect: { label: '错误', badgeClass: styles.badgeRed },
  blank: { label: '空白未答', badgeClass: styles.badgeNeutral },
  uncertain: { label: '待核对', badgeClass: styles.badgeAmber },
}

export const ITEM_KIND_LABEL: Record<GradeItem['kind'], string> = {
  choice: '选择题',
  fill_blank: '填空题',
  subjective: '解答题',
  proof: '证明题',
  unknown: '未分类',
}

export const ITEM_SOURCE_LABEL: Record<GradeItem['source'], string> = {
  rule: '规则自动判',
  model: '模型批改',
  review: '待核对',
  manual: '人工给分',
}

type EvidenceSource = GradeItem['reference_source']

export const EVIDENCE_SOURCE_META: Record<
  Exclude<EvidenceSource, 'none'>,
  { label: string; badgeClass: string }
> = {
  paper: { label: '来自题库', badgeClass: styles.badgeGreen },
  model: { label: '模型推导', badgeClass: styles.badgeAmber },
}

function readEvidenceSource(raw: EvidenceSource): Exclude<EvidenceSource, 'none'> | null {
  return raw === 'paper' || raw === 'model' ? raw : null
}

export function getReferenceSourceMeta(item: GradeItem) {
  const source = readEvidenceSource(item.reference_source)
  return source ? EVIDENCE_SOURCE_META[source] : null
}

export function getKnowledgeSourceMeta(item: GradeItem) {
  const source = readEvidenceSource(item.knowledge_source)
  return source ? EVIDENCE_SOURCE_META[source] : null
}

/** 区分“确实空白（未作答）”与“未识别作答（未确认为空白）”。 */
export function emptyAnswerText(item: GradeItem): string {
  if (item.status === 'blank') return '确实空白（未作答）'
  return item.page === null ? '未识别 / 待补录作答' : '未识别作答（未确认为空白）'
}

export function isItemNeedsReview(item: GradeItem): boolean {
  return item.status === 'uncertain' || item.source === 'review'
}

export function canRuleRegrade(item: GradeItem): boolean {
  const refSource = item.reference_source
  return (
    (item.kind === 'choice' || item.kind === 'fill_blank')
    && refSource === 'paper'
    && Boolean(item.reference?.trim())
  )
}

export function isComplexKind(kind: GradeItem['kind']): boolean {
  return kind === 'subjective' || kind === 'proof' || kind === 'unknown'
}

/** 渲染包含潜在 LaTeX 公式的批改文本，使用项目现有安全 KaTeX 渲染器。 */
export function GradingMathText({
  text,
  emptyText = '—',
  className = '',
}: {
  text: string | null | undefined
  emptyText?: string
  className?: string
}) {
  const trimmed = text?.trim() ?? ''
  if (!trimmed) {
    return <span className={styles.mutedText}>{emptyText}</span>
  }
  return (
    <div className={`question-math-layout ${className}`}>
      <QuestionContent text={trimmed} />
    </div>
  )
}

/* ==================== 逐题草稿模型与差异比较 ==================== */

export const ERROR_CAUSE_LABEL: Record<ErrorCause, string> = {
  concept: '概念不清',
  method: '思路方法',
  calculation: '计算失误',
  reading: '审题抄写',
  incomplete: '步骤不全',
}

export const ERROR_CAUSES = Object.keys(ERROR_CAUSE_LABEL) as ErrorCause[]

export interface ItemDraft {
  answer: string
  fullScore: string
  manualScore: string
  note: string
  /** 空字符串表示未选择错因。 */
  errorCause: ErrorCause | ''
  /** 标记当前人工给分是否来自服务端已保存记录，修改答案时须清空。 */
  manualFromServer: boolean
  /** 标记当前备注是否仍为服务端原有人工诊断，清空原有人工分时同步清空。 */
  noteFromServer: boolean
}

export interface ItemDraftErrors {
  fullScore?: string
  manualScore?: string
  errorCause?: string
}

export function normalizeOptionalText(raw: string): string | null {
  const trimmed = raw.trim()
  return trimmed === '' ? null : trimmed
}

function numberToInput(value: number | null): string {
  return value === null ? '' : String(value)
}

/** 从服务端 GradeItem 构造初始草稿与基线快照。 */
export function createItemDraft(item: GradeItem): ItemDraft {
  const isManual = item.source === 'manual'
  return {
    answer: item.answer ?? '',
    fullScore: numberToInput(item.full_score),
    manualScore: isManual && item.score !== null ? String(item.score) : '',
    note: isManual ? item.diagnosis : '',
    errorCause: item.error_cause ?? '',
    manualFromServer: isManual,
    noteFromServer: isManual,
  }
}

export function createRunDrafts(items: GradeItem[]): ItemDraft[] {
  return items.map(createItemDraft)
}

/** 判断某一行相对服务端基线是否发生过改动。 */
export function isItemDraftDirty(draft: ItemDraft, baseline: ItemDraft): boolean {
  return (
    normalizeOptionalText(draft.answer) !== normalizeOptionalText(baseline.answer)
    || draft.fullScore.trim() !== baseline.fullScore.trim()
    || draft.manualScore.trim() !== baseline.manualScore.trim()
    || normalizeOptionalText(draft.note) !== normalizeOptionalText(baseline.note)
    || draft.errorCause !== baseline.errorCause
  )
}

/** 判断某一行是否修改了学生答案。 */
export function isAnswerModified(draft: ItemDraft, baseline: ItemDraft): boolean {
  return normalizeOptionalText(draft.answer) !== normalizeOptionalText(baseline.answer)
}

/** 校验全部已改动的行并构造仅含改动行的 GradeEdit[]。 */
export function buildGradeEdits(
  items: GradeItem[],
  drafts: ItemDraft[],
  baselines: ItemDraft[],
): { ok: true; edits: GradeEdit[] } | { ok: false; errors: Record<number, ItemDraftErrors>; count: number } {
  const edits: GradeEdit[] = []
  const errors: Record<number, ItemDraftErrors> = {}
  let errorCount = 0

  for (let index = 0; index < items.length; index += 1) {
    const draft = drafts[index]
    const baseline = baselines[index]
    if (!draft || !baseline || !isItemDraftDirty(draft, baseline)) continue

    const rowErrors: ItemDraftErrors = {}
    let parsedFull: number | null = null
    let parsedManual: number | null = null

    const fullRes = parseDecimal(draft.fullScore, '满分')
    if (fullRes.kind === 'error') {
      rowErrors.fullScore = fullRes.message
    } else if (fullRes.kind === 'ok') {
      if (fullRes.value <= 0 || fullRes.value > 10000) {
        rowErrors.fullScore = '满分须大于 0 且不超过 10000'
      } else {
        parsedFull = fullRes.value
      }
    }

    const normalizedAnswer = normalizeOptionalText(draft.answer)
    const manualRes = parseDecimal(draft.manualScore, '人工给分')
    if (manualRes.kind === 'error') {
      rowErrors.manualScore = manualRes.message
    } else if (manualRes.kind === 'ok') {
      if (manualRes.value < 0) {
        rowErrors.manualScore = '人工给分不能小于 0'
      } else if (parsedFull === null) {
        rowErrors.manualScore = '请先填写本题满分，再输入人工给分'
      } else if (manualRes.value > parsedFull) {
        rowErrors.manualScore = `人工给分不能超过满分 ${parsedFull}`
      } else if (manualRes.value > 0 && normalizedAnswer === null) {
        rowErrors.manualScore = '判为得分前请先补录学生作答（确认空白请给 0 分）'
      } else {
        parsedManual = manualRes.value
      }
    }

    // 人工判为错或部分对时须选择错因；判满分时不提交错因。
    const losesPoints = parsedManual !== null && parsedFull !== null && parsedManual < parsedFull
      && normalizedAnswer !== null
    if (losesPoints && draft.errorCause === '') {
      rowErrors.errorCause = '判为错或部分对时请选择错因'
    }

    if (rowErrors.fullScore || rowErrors.manualScore || rowErrors.errorCause) {
      errors[index] = rowErrors
      errorCount += [rowErrors.fullScore, rowErrors.manualScore, rowErrors.errorCause].filter(Boolean).length
      continue
    }

    const normalizedNote = normalizeOptionalText(draft.note)
    const dropStaleManualNote =
      parsedManual === null
      && baseline.manualFromServer
      && normalizedNote !== null
      && normalizedNote === normalizeOptionalText(baseline.note)

    edits.push({
      index,
      answer: normalizedAnswer,
      full_score: parsedFull,
      manual_score: parsedManual,
      note: dropStaleManualNote ? null : normalizedNote,
      error_cause: draft.errorCause === '' ? null : draft.errorCause,
    })
  }

  if (errorCount > 0) {
    return { ok: false, errors, count: errorCount }
  }
  return { ok: true, edits }
}

/** 计算整份批改记录的统计摘要。 */
export function summarizeGradingItems(items: GradeItem[]) {
  let totalScoreCents = 0
  let totalFullCents = 0
  let missingFull = 0
  let missingScore = 0
  let missingAnyScore = 0
  let correct = 0
  let partial = 0
  let incorrect = 0
  let blank = 0
  let uncertain = 0

  for (const item of items) {
    if (item.full_score === null) {
      missingFull += 1
    } else {
      totalFullCents += Math.round(item.full_score * 100)
    }
    if (item.score === null) {
      missingScore += 1
    } else {
      totalScoreCents += Math.round(item.score * 100)
    }
    if (item.full_score === null || item.score === null) {
      missingAnyScore += 1
    }
    if (isItemNeedsReview(item)) uncertain += 1
    if (item.status === 'correct') correct += 1
    else if (item.status === 'partial') partial += 1
    else if (item.status === 'incorrect') incorrect += 1
    else if (item.status === 'blank') blank += 1
  }

  const allScored = items.length > 0 && missingFull === 0 && missingScore === 0
  const totalScore = totalScoreCents / 100
  const totalFull = totalFullCents / 100
  const rate = allScored && totalFull > 0 ? (totalScoreCents * 100) / totalFullCents : null

  return {
    count: items.length,
    totalScore,
    totalFull,
    rate,
    allScored,
    missingFull,
    missingScore,
    correct,
    partial,
    incorrect,
    blank,
    uncertain,
    wrongOrLost: incorrect + partial + blank,
    missingAnyScore,
    canConfirmServerState: items.length > 0 && missingFull === 0 && missingScore === 0 && uncertain === 0,
  }
}

/** 将 GradingRun 投影为历史列表中的 GradingSummary。 */
export function toGradingSummary(run: GradingRun): GradingSummary {
  return {
    id: run.id,
    version: run.version,
    status: run.status,
    paper_id: run.paper_id,
    paper_title: run.paper_title,
    exam_id: run.exam_id,
    exam_name: run.exam_name,
    created_at: run.created_at,
    error: run.error,
    page_count: run.page_count,
    work_kind: run.work_kind,
    work_date: run.work_date,
    work_title: run.work_title,
    published_at: run.published_at,
    return_note: run.return_note,
  }
}
