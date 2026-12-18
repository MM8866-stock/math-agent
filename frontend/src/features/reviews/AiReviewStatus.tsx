'use client'

import type { AiReviewCheckName, AiReviewDto, AiReviewFieldName, AiReviewFieldState, AiReviewV4FieldName, ReviewContextDto } from '@/lib/api'
import { CHECK_LABELS, FIELD_LABELS, FIELD_STATES, V4_FIELD_LABELS, checkEvidence, readableMessage, shortFieldLabel, verificationReason } from './aiReviewLabels'
import { AiReviewCorrectionDiff } from './AiReviewCorrectionDiff'
import { AiReviewDisplayView } from './AiReviewDisplayView'
import type { AiReviewSourceLocateResult } from './aiReviewDisplayModel'

interface AiReviewStatusProps {
  review?: AiReviewDto | null
  solutionFiguresPending?: boolean
  candidate?: ReviewContextDto['candidate'] | null
  onLocateSource?: (request: { imageIds: string[]; field?: string }) => AiReviewSourceLocateResult | void
  onRetryAiReview?: () => void
  retryingAiReview?: boolean
  retryAiReviewDisabled?: boolean
}

const CONTENT_CONCERNS = {
  source_completeness: { incomplete: '来源材料不完整', uncertain: '来源材料完整性待确认' },
  transcription: { needs_correction: '原文转写需修正', uncertain: '原文转写待确认' },
  figure_correspondence: { mismatched: '题图不对应', uncertain: '题图对应关系待确认' },
  answer_correctness: { incorrect: '答案不正确', uncertain: '答案正确性待确认', not_checked: '答案正确性未检查' },
  solution_consistency: { inconsistent: '解析不一致', uncertain: '解析一致性待确认', not_checked: '解析一致性未检查' },
} satisfies Partial<Record<AiReviewCheckName, Record<string, string>>>

const SOURCE_STATES: Record<string, string> = {
  selected: '已选取', source_absent: '标记原文无此内容', not_selected: '未选取', unknown: '未知',
  present: '原图有此内容', absent: '原图无此内容', uncertain: '原图内容待确认',
}

function record(value: unknown): Record<string, unknown> | null {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
    ? value as Record<string, unknown>
    : null
}

function text(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}

function records(value: unknown): Record<string, unknown>[] {
  return Array.isArray(value) ? value.flatMap((item) => {
    const entry = record(item)
    return entry ? [entry] : []
  }) : []
}

function fieldLabel(value: unknown): string {
  const field = text(value)
  return Object.prototype.hasOwnProperty.call(V4_FIELD_LABELS, field)
    ? V4_FIELD_LABELS[field as AiReviewV4FieldName]
    : field ? shortFieldLabel(field) : '未指定字段'
}

function Evidence({ value }: { value: unknown }) {
  const evidence = record(value)
  const observation = text(evidence?.observation)
  const images = Array.isArray(evidence?.image_ids) ? evidence.image_ids.map(text).filter(Boolean) : []
  return <p className="mt-1 whitespace-pre-wrap break-words text-xs">
    {observation || '未提供可读证据，请对照来源材料核对。'}
    {images.length ? <span className="ml-2">来源图：{images.join('、')}</span> : null}
  </p>
}

function correctionValue(value: unknown): string {
  if (value === null || value === '') return '（清空）'
  if (typeof value === 'string') return value
  return record(value) || Array.isArray(value) ? JSON.stringify(value, null, 2) : '未提供可读建议值'
}

const TRANSCRIPTION_SCHEMA = 'question-ai-review-transcription-v3'
const TRANSCRIPTION_V4_SCHEMA = 'question-ai-review-transcription-v4'
const TRANSCRIPTION_V5_SCHEMA = 'question-ai-review-transcription-v5'
const TRANSCRIPTION_V6_SCHEMA = 'question-ai-review-transcription-v6'
const TRANSCRIPTION_V7_SCHEMA = 'question-ai-review-transcription-v7'

function savedRepairSchema(result: Record<string, unknown> | null): boolean {
  return result?.schema_version === TRANSCRIPTION_V5_SCHEMA || result?.schema_version === TRANSCRIPTION_V6_SCHEMA || result?.schema_version === TRANSCRIPTION_V7_SCHEMA
}

function deferredSolution(result: Record<string, unknown> | null): Record<string, unknown> | null {
  const marker = record(result?.solution_regeneration_required)
  return (result?.schema_version === TRANSCRIPTION_V6_SCHEMA || result?.schema_version === TRANSCRIPTION_V7_SCHEMA) && marker?.required === true
    && marker.field === 'solution_text' && marker.review_schema === result.schema_version
    && !!text(marker.reason) ? marker : null
}

function isTranscriptionSchema(schema: unknown): boolean {
  return schema === TRANSCRIPTION_SCHEMA
    || schema === TRANSCRIPTION_V4_SCHEMA
    || schema === TRANSCRIPTION_V5_SCHEMA
    || schema === TRANSCRIPTION_V6_SCHEMA
    || schema === TRANSCRIPTION_V7_SCHEMA
}

function isTranscription(result: Record<string, unknown> | null): boolean {
  return isTranscriptionSchema(result?.schema_version)
}

/** Only actual server audit records can make a suggestion appear applied. */
function appliedCorrections(result: Record<string, unknown> | null): Record<string, unknown>[] {
  const v5 = savedRepairSchema(result)
  if (!result || (!v5 && result.schema_version !== TRANSCRIPTION_V4_SCHEMA)) return []
  return records(result.applied_corrections).filter((item) => {
    const evidence = record(item.evidence)
    return item.source === 'original' && (v5 || item.field !== 'figures')
      && Object.prototype.hasOwnProperty.call(V4_FIELD_LABELS, text(item.field))
      && Object.prototype.hasOwnProperty.call(item, 'before') && Object.prototype.hasOwnProperty.call(item, 'after')
      && !!text(item.reason) && !!text(evidence?.observation) && !!record(item.model)
      && Array.isArray(evidence?.image_ids) && evidence.image_ids.length > 0
  })
}

/** 历史 v4 使用原有展示投影；v5 已由服务端保存修后结论，前端不再次裁决。 */
function postCorrectionResult(result: Record<string, unknown>): Record<string, unknown> {
  if (result.schema_version !== TRANSCRIPTION_V4_SCHEMA) return result
  const applied = appliedCorrections(result)
  if (!applied.length) return result
  const fields = { ...record(result.field_checks) }
  const appliedFields = new Set(applied.map((item) => text(item.field)))
  for (const item of applied) fields[text(item.field)] = item.after === null || item.after === '' ? 'not_applicable' : 'ok'
  const issues = records(result.issues).filter((item) => item.certainty !== 'confirmed' || !appliedFields.has(text(item.field).replace(/^field_checks\./, '')))
  const corrections = records(result.corrections).filter((item) => !appliedFields.has(text(item.field)))
  const content = { ...record(result.content_checks) }
  if (content.transcription === 'needs_correction' && !corrections.length
    && Object.values(fields).every((state) => state === 'ok' || state === 'not_applicable')
    && !issues.some((item) => ['transcription', 'content_checks.transcription'].includes(text(item.field)))) content.transcription = 'consistent'
  return { ...result, field_checks: fields, content_checks: content, corrections, issues }
}
const TRANSCRIPTION_CHECKS = ['source_completeness', 'transcription', 'figure_correspondence'] as const

function structuredResult(value: unknown): Record<string, unknown> | null {
  const result = record(value)
  if (!result || !record(result.content_checks) || !record(result.source_content) || !record(result.field_checks)
    || !Array.isArray(result.corrections) || !Array.isArray(result.source_conflicts) || !Array.isArray(result.issues)) return null

  const content = record(result.content_checks)
  const source = record(result.source_content)
  const fields = record(result.field_checks)
  if (!Object.keys(FIELD_LABELS).every((field) => Object.prototype.hasOwnProperty.call(FIELD_STATES, text(fields?.[field])))
    || !['answer', 'solution'].every((field) => ['present', 'absent', 'uncertain'].includes(text(source?.[field])))
    || !['complete', 'incomplete', 'uncertain'].includes(text(content?.source_completeness))
    || !['consistent', 'needs_correction', 'uncertain'].includes(text(content?.transcription))
    || !['matched', 'mismatched', 'not_applicable', 'uncertain'].includes(text(content?.figure_correspondence))) return null

  if (result.schema_version === TRANSCRIPTION_V4_SCHEMA || savedRepairSchema(result)) {
    if (!['notes_text', 'formulas'].every((field) => !fields?.[field] || Object.prototype.hasOwnProperty.call(FIELD_STATES, text(fields?.[field])))
      || !['present', 'absent', 'uncertain'].includes(text(source?.notes)) || !Array.isArray(result.applied_corrections)) return null
    if (savedRepairSchema(result) && (!Array.isArray(result.unresolved) || !Array.isArray(result.repair_outcomes))) return null
    return result
  }
  if (result.schema_version === TRANSCRIPTION_SCHEMA) return result
  if (result.schema_version !== undefined && result.schema_version !== 'question-ai-review-compact-v2') return null
  return record(result.generated_content)
    && ['correct', 'incorrect', 'uncertain', 'not_checked'].includes(text(content?.answer_correctness))
    && ['consistent', 'inconsistent', 'uncertain', 'not_checked'].includes(text(content?.solution_consistency)) ? result : null
}

function StructuredReviewResult({ result, passed, hasOtherIssues }: { result: Record<string, unknown>; passed: boolean; hasOtherIssues: boolean }) {
  const transcription = isTranscription(result)
  const fields = record(result.field_checks)
  const sourceContent = record(result.source_content)
  const absentSources = ['answer', 'solution'].filter((field) => sourceContent?.[field] === 'absent')
  const fieldConcerns = (Object.keys(FIELD_LABELS) as AiReviewFieldName[]).flatMap((field) => {
    const state = text(fields?.[field])
    const absentOriginal = transcription && state === 'missing'
      && ((field === 'answer_text' && sourceContent?.answer === 'absent') || (field === 'solution_text' && sourceContent?.solution === 'absent'))
    return state && state !== 'ok' && state !== 'not_applicable' && !absentOriginal
      ? [{ field, state: FIELD_STATES[state as AiReviewFieldState] || '状态待确认' }]
      : []
  })
  const content = record(result.content_checks)
  const contentConcerns = Object.entries(CONTENT_CONCERNS).flatMap(([name, states]) => {
    if (transcription && !TRANSCRIPTION_CHECKS.some((check) => check === name)) return []
    const label = (states as Record<string, string>)[text(content?.[name])]
    return label ? [label] : []
  })
  const uncertainSources = ['answer', 'solution'].filter((field) => sourceContent?.[field] === 'uncertain')
  const corrections = records(result.corrections)
  const conflicts = records(result.source_conflicts)
  const issues = records(result.issues)
  const confirmed = issues.filter((issue) => issue.certainty === 'confirmed')
  const uncertain = issues.filter((issue) => issue.certainty !== 'confirmed')
  const generated = record(result.generated_content)
  const generatedFields = transcription ? [] : (['answer_text', 'solution_text'] as const).filter((field) => record(generated?.[field])?.source === 'ai_generated')
  const hasConcerns = fieldConcerns.length || contentConcerns.length || uncertainSources.length || corrections.length || (!transcription && conflicts.length) || issues.length

  return <div className="mt-2 space-y-3">
    <p className="text-xs">{transcription
      ? '仅核对题干、选项、配图、答案和解析与原图是否一致；不解题、不判断数学正确性、不自动生成答案或解析。原图没有答案或解析时，留空属于正常的不适用情形。'
      : '历史审核记录（compact v2）：保留当时的内容正确性、字段检查与生成摘要，不代表新版图文一致性审核；原文修正建议不代表已修复，来源冲突不代表已更新来源状态。'}</p>
    {transcription && absentSources.length ? <p className="text-xs">原图无{absentSources.map((field) => field === 'answer' ? '答案' : '解析').join('、')}：对应字段留空不适用，不视为缺失；原图有而漏录或误录才属于图文异常。</p> : null}
    {fieldConcerns.length ? <section aria-label="字段检查异常">
      <h4 className="font-medium">字段缺失、错位与其他异常</h4>
      <ul className="mt-1 list-disc pl-5">{fieldConcerns.map(({ field, state }) => <li key={field}>{FIELD_LABELS[field]}：{state}</li>)}</ul>
    </section> : null}
    {contentConcerns.length ? <section aria-label="内容检查异常">
      <h4 className="font-medium">{transcription ? '图文一致性检查疑问' : '内容检查异常与未检查项'}</h4>
      <ul className="mt-1 list-disc pl-5">{contentConcerns.map((label) => <li key={label}>{label}</li>)}</ul>
    </section> : null}
    {uncertainSources.length ? <p>来源内容待确认：{uncertainSources.map((field) => field === 'answer' ? '答案' : '解析').join('、')}</p> : null}
    {corrections.length ? <section aria-label="原文修正建议">
      <h4 className="font-medium">原文修正建议（建议，未自动应用）</h4>
      <p className="mt-1 text-xs">以下建议来自原图转录或字段归位，不是 AI 补写；不会自动修改已保存内容。</p>
      <ul className="mt-1 space-y-2">{corrections.map((correction, index) => <li key={`${text(correction.field)}:${index}`}>
        <p className="break-words">{fieldLabel(correction.field)}：{text(correction.reason) || '请对照原图核对修正建议。'}</p>
        <details className="mt-1">
          <summary className="cursor-pointer text-xs">建议内容与原图证据（未自动应用）</summary>
          <pre className="mt-1 whitespace-pre-wrap break-words text-xs">{correctionValue(correction.value)}</pre>
          <Evidence value={correction.evidence} />
        </details>
      </li>)}</ul>
    </section> : null}
    {conflicts.length ? <details aria-label="来源状态冲突" open={transcription ? undefined : true}>
      <summary className="cursor-pointer font-medium">来源状态冲突（{transcription ? '元数据提示，未自动修改' : '未自动修改'}）</summary>
      {transcription ? <p className="mt-1 text-xs">以下仅提示声明的来源状态与原图观察不同，不会自动修改来源状态，也不会单独阻断图文一致的题目。</p> : null}
      <ul className="mt-1 space-y-2">{conflicts.map((conflict, index) => <li key={`${text(conflict.field)}:${index}`}>
        <p className="break-words">{conflict.field === 'bundle.answer_state' ? '答案来源' : conflict.field === 'bundle.solution_state' ? '解析来源' : fieldLabel(conflict.field)}：声明为“{SOURCE_STATES[text(conflict.declared)] || '未知'}”，原图观察为“{SOURCE_STATES[text(conflict.observed)] || '待确认'}”</p>
        <Evidence value={conflict.evidence} />
      </li>)}</ul>
    </details> : null}
    {([{ label: '已确认问题', items: confirmed }, { label: '待人工确认', items: uncertain }]).map(({ label, items }) => items.length ? <section key={label} aria-label={label}>
      <h4 className="font-medium">{label}</h4>
      <ul className="mt-1 space-y-2">{items.map((issue, index) => <li key={`${text(issue.code)}:${index}`}>
        <p className="break-words">{fieldLabel(issue.field)}：{readableMessage(text(issue.message)) || '请对照来源材料核对。'}</p>
        <Evidence value={issue.evidence} />
      </li>)}</ul>
    </section> : null)}
    {generatedFields.length ? <p className="text-xs">本次审核记录含 AI 生成内容：{generatedFields.map((field) => FIELD_LABELS[field]).join('、')}。实际已保存内容的来源以答案、解析旁的来源标记为准，此处不重复展示生成正文。</p> : null}
    {!passed && !hasConcerns && !hasOtherIssues ? <p>未提供具体疑问，请对照来源材料核对。</p> : null}
  </div>
}

interface ReviewHighlight {
  field: string
  message: string
  uncertain?: boolean
}

/** 只提取已保存的具体问题，不改写模型结论，也不把关联检查当成新问题。 */
function reviewHighlights(result: Record<string, unknown> | null, issues: { code: string; message: string }[], concerns: { label: string; status: string; evidence: string }[], includeSuggestions = true, explainedFields: string[] = []): ReviewHighlight[] {
  const highlights: ReviewHighlight[] = []
  const coveredFields = new Set(explainedFields)
  const add = (item: ReviewHighlight) => {
    if (!highlights.some((existing) => existing.field === item.field && existing.message === item.message)) highlights.push(item)
  }
  if (result) {
    for (const issue of records(result.issues)) {
      const message = readableMessage(text(issue.message))
      if (!message) continue
      const field = savedRepairSchema(result) ? text(issue.field).replace(/^(field_checks|content_checks)\./, '') : text(issue.field)
      coveredFields.add(field)
      add({ field: shortFieldLabel(field), message, uncertain: issue.certainty !== 'confirmed' })
    }
    for (const correction of includeSuggestions ? records(result.corrections) : []) {
      const field = text(correction.field)
      if (coveredFields.has(field)) continue
      const message = text(correction.reason) || '请对照原图核对修正建议。'
      add({ field: shortFieldLabel(field), message })
      coveredFields.add(field)
    }
    const fields = record(result.field_checks)
    const source = record(result.source_content)
    for (const field of Object.keys(result.schema_version === TRANSCRIPTION_V4_SCHEMA || savedRepairSchema(result) ? V4_FIELD_LABELS : FIELD_LABELS) as AiReviewV4FieldName[]) {
      const state = text(fields?.[field])
      const absentOriginal = isTranscription(result)
        && ((field === 'answer_text' && source?.answer === 'absent') || (field === 'solution_text' && source?.solution === 'absent') || (field === 'notes_text' && source?.notes === 'absent'))
      if (coveredFields.has(field) || !state || state === 'ok' || state === 'not_applicable' || (state === 'missing' && absentOriginal)) continue
      add({ field: shortFieldLabel(field), message: FIELD_STATES[state as AiReviewFieldState] || '请对照原图核对。', uncertain: state === 'uncertain' })
      coveredFields.add(field)
    }
    const content = record(result.content_checks)
    if (content?.source_completeness === 'incomplete' || content?.source_completeness === 'uncertain') {
      if (!coveredFields.has('source_completeness')) add({ field: '来源材料', message: content.source_completeness === 'incomplete' ? '不完整，请核对裁图。' : '完整性待确认。' })
    }
    if (content?.figure_correspondence === 'mismatched' || content?.figure_correspondence === 'uncertain') {
      if (!coveredFields.has('figures') && !coveredFields.has('figure_correspondence')) add({ field: '配图', message: content.figure_correspondence === 'mismatched' ? '与题目不对应。' : '对应关系待确认。' })
    }
    if (!highlights.length && !explainedFields.length && (content?.transcription === 'needs_correction' || content?.transcription === 'uncertain')) {
      add({ field: '识别内容', message: content.transcription === 'needs_correction' ? '与原图有差异，请核对。' : '与原图是否一致尚待确认。' })
    }
  }

  const projectionCodes = new Set([...Object.keys(CHECK_LABELS).map((name) => `ai_review_${name}`), 'ai_review_correction_pending'])
  for (const issue of issues) {
    if (result && (highlights.length || explainedFields.length) && projectionCodes.has(issue.code)) continue
    add({ field: '', message: issue.message })
  }
  if (!highlights.length && !explainedFields.length) {
    for (const concern of concerns) add({ field: concern.label, message: concern.evidence || concern.status })
  }
  return highlights
}

/** 图文审核只展示能帮助核对的依据和建议，不重复服务端投影或内部错误码。 */
function TranscriptionReviewDetails({
  result, metadata, hasConcerns, applied, historical, verificationSummary,
}: {
  result: Record<string, unknown>
  metadata: string
  hasConcerns: boolean
  applied: Record<string, unknown>[]
  historical: boolean
  verificationSummary?: string
}) {
  const v5 = savedRepairSchema(result)
  // v5 corrections 是原始模型提案留档，不是当前待应用列表；执行结果由服务端审计和 outcomes 表达。
  const corrections = v5 ? [] : records(result.corrections)
  const conflicts = records(result.source_conflicts)
  const evidence: { field: string; observation: string }[] = []
  const addEvidence = (item: Record<string, unknown>) => {
    const observation = text(record(item.evidence)?.observation)
    const field = text(item.field)
    if (observation && !evidence.some((entry) => entry.field === field && entry.observation === observation)) {
      evidence.push({ field, observation })
    }
  }
  for (const issue of records(result.issues)) addEvidence(issue)
  if (v5) {
    for (const unresolved of records(result.unresolved)) addEvidence(unresolved)
  }
  for (const item of applied) addEvidence(item)
  // 同一字段已有具体问题的依据时，不再重复其修正建议中的同义依据。
  for (const correction of corrections) {
    if (!evidence.some((entry) => entry.field === text(correction.field))) addEvidence(correction)
  }
  const source = record(result.source_content)
  const absent = ['answer', 'solution'].filter((field) => source?.[field] === 'absent')

  return <div className="mt-3 space-y-3">
    {verificationSummary ? <p className="text-xs">{verificationSummary}</p> : null}
    {absent.length ? <p className="text-xs">原图没有{absent.map((field) => field === 'answer' ? '答案' : '解析').join('、')}，对应内容留空正常。</p> : null}
    {evidence.length ? <section aria-label="原图依据">
      <h4 className="font-medium">原图依据</h4>
      <ul className="mt-1 space-y-2">{evidence.map((entry, index) => <li key={`${entry.field}:${index}`} className="whitespace-pre-wrap break-words">
        <span className="font-medium">{shortFieldLabel(entry.field)}：</span>{readableMessage(entry.observation)}
      </li>)}</ul>
    </section> : hasConcerns ? <p>未提供具体原图依据，请对照来源图片核对。</p> : null}
    {corrections.length ? <section aria-label="修正建议">
      <h4 className="font-medium">修正建议</h4>
      <ul className="mt-1 space-y-2">{corrections.map((correction, index) => <li key={`${text(correction.field)}:${index}`}>
        <p className="break-words">{shortFieldLabel(correction.field)}：{text(correction.reason) || '请按原图核对下方建议文本。'}</p>
        <details className="mt-1">
          <summary className="cursor-pointer text-xs">查看建议文本（尚未应用）</summary>
          <pre className="mt-1 whitespace-pre-wrap break-words text-xs">{correctionValue(correction.value)}</pre>
        </details>
      </li>)}</ul>
    </section> : hasConcerns && !v5 && !historical ? <p className="text-xs">{applied.length ? '确定的原文修正已保存，剩余疑问请对照原图核对。' : '请对照原图核对上述差异，确认后再编辑；系统未自动修改内容。'}</p> : null}
    {conflicts.length ? <section aria-label="来源记录提示">
      <h4 className="font-medium">来源记录提示</h4>
      <p className="mt-1 text-xs">仅提示来源记录与图片不同，不代表题目内容有错，也未自动修改。</p>
      <ul className="mt-1 space-y-2">{conflicts.map((conflict, index) => <li key={`${text(conflict.field)}:${index}`} className="break-words">
        {conflict.field === 'bundle.answer_state' ? '答案' : conflict.field === 'bundle.solution_state' ? '解析' : '来源'}：记录为“{SOURCE_STATES[text(conflict.declared)] || '未知'}”，原图为“{SOURCE_STATES[text(conflict.observed)] || '待确认'}”。
        {text(record(conflict.evidence)?.observation) ? <p className="mt-1 text-xs">{readableMessage(text(record(conflict.evidence)?.observation))}</p> : null}
      </li>)}</ul>
    </section> : null}
    {!hasConcerns && !conflicts.length && !historical ? <p className="text-xs">{applied.length ? '上述修正已保存，未发现其他需要核对的图文差异。' : '未发现需要核对的图文差异。'}</p> : null}
    <details className="mt-2">
      <summary className="cursor-pointer text-xs">审核记录信息</summary>
      <p className="mt-1 text-xs">仅对照原图核对已保存内容，不含未保存修改；不验算、不生成答案或解析。</p>
      {metadata ? <p className="mt-1 break-words text-xs">{metadata}</p> : null}
    </details>
  </div>
}

function AppliedRepairSummary({ applied, historical }: { applied: Record<string, unknown>[]; historical: boolean }) {
  if (!applied.length) return null
  return <section aria-label={historical ? '历史已应用的原文修正' : '已应用的原文修正'} className="mt-3 space-y-2">
    {historical ? null : <h4 className="font-medium">已保存的原文修复</h4>}
    <ul className="space-y-2">{applied.map((item, index) => <li key={`${text(item.field)}:${index}`} className="min-w-0 rounded border border-slate-200 bg-white p-2.5">
      <AiReviewCorrectionDiff
        field={text(item.field)}
        before={item.before}
        after={item.after}
        historical={historical}
        reason={text(item.reason)}
        evidence={text(record(item.evidence)?.observation)}
      />
    </li>)}</ul>
  </section>
}

interface PendingRepair {
  field: string
  message: string
  code: string
}

/** v5 直接展示服务端无法应用的结果；不从 corrections 或 field_checks 重新推导应用状态。 */
function pendingRepairs(result: Record<string, unknown>): PendingRepair[] {
  const pending = records(result.repair_outcomes)
    .filter((item) => item.status === 'unresolved' || item.status === 'blocked')
    .map((item) => ({ field: text(item.field), message: text(item.message), code: text(item.code) }))
  for (const item of records(result.unresolved)) {
    const field = text(item.field)
    const code = text(item.code)
    const message = text(item.message)
    const deferred = records(result.repair_outcomes).some((outcome) => outcome.status === 'deferred' && outcome.field === field && outcome.code === code && outcome.message === message)
    if (deferred && deferredSolution(result)) continue
    if (!pending.some((entry) => entry.field === field && (entry.code === code || entry.message === message))) pending.push({ field, code, message })
  }
  return pending.filter((item, index) => pending.findIndex((entry) => entry.field === item.field && entry.code === item.code && entry.message === item.message) === index)
}

function SecondaryVerificationNotice({
  verificationKind,
  pendingSummary,
  reasons,
  proposedFields,
  issues,
  modelName,
}: {
  verificationKind: string
  pendingSummary: string
  reasons: string[]
  proposedFields: string[]
  issues: { field: string; message: string }[]
  modelName: string
}) {
  const title = verificationKind === 'technical'
    ? '独立二审暂未完成（技术异常）'
    : '独立二审未通过，修正未自动保存'
  const fallbackSummary = verificationKind === 'technical'
    ? '初审已完成，但独立二审因技术故障未能完成；可通过重试失败审核恢复二审，或对照原图人工处理。'
    : '初审建议调整内容，但独立二审未确认通过，请对照原图与以下复核意见人工核对。'
  return (
    <section aria-label="独立二审结果" className="mt-2 rounded border border-current/15 bg-white/60 p-2 text-xs">
      <p className="font-medium">{title}{modelName ? ` · 复核模型：${modelName}` : ''}</p>
      <p className="mt-1">{pendingSummary || fallbackSummary}</p>
      {proposedFields.length ? (
        <p className="mt-1">初审建议修正字段：{proposedFields.map((field) => shortFieldLabel(field)).join('、')}</p>
      ) : null}
      {reasons.length ? (
        <p className="mt-1">复核原因：{reasons.map(verificationReason).join('、')}</p>
      ) : null}
      {issues.length ? (
        <ul className="mt-1 list-disc space-y-1 pl-4">
          {issues.map((item, index) => (
            <li key={`${item.field}:${index}`} className="break-words">
              {item.field ? `${shortFieldLabel(item.field)}：` : ''}{readableMessage(item.message)}
            </li>
          ))}
        </ul>
      ) : null}
    </section>
  )
}

function pendingFieldLabel(field: string): string {
  return Object.prototype.hasOwnProperty.call(CHECK_LABELS, field) ? CHECK_LABELS[field as AiReviewCheckName] : fieldLabel(field)
}

function statusLabel(status: unknown): string {
  switch (status) {
    case 'passed': return 'AI审核通过'
    case 'needs_review': return 'AI审核发现疑问，需人工二次审核'
    case 'failed': return 'AI审核失败，未确认通过'
    case 'stale': return 'AI 历史审核'
    default: return 'AI审核状态未知，未确认通过'
  }
}

function ReviewHeader({ historical, title }: { historical: boolean; title: string }) {
  if (!historical) return <h3 className="font-semibold">{title}</h3>
  return (
    <div className="flex flex-wrap items-center gap-2">
      <h3 className="font-semibold text-slate-900">AI 历史审核</h3>
      <span className="rounded-full border border-amber-200 bg-amber-50 px-2 py-0.5 text-xs font-medium text-amber-800">已过期</span>
    </div>
  )
}

/** 独立于历史双路识别的只读审核摘要，不参与按钮权限或审核门禁。 */
export function AiReviewStatus({
  review,
  solutionFiguresPending = false,
  candidate,
  onLocateSource,
  onRetryAiReview,
  retryingAiReview = false,
  retryAiReviewDisabled = false,
}: AiReviewStatusProps) {
  const data = record(review)
  if (!data) return null

  if (Object.prototype.hasOwnProperty.call(data, 'display') && data.display !== undefined) {
    return (
      <AiReviewDisplayView
        review={review as AiReviewDto}
        rawDisplay={data.display}
        solutionFiguresPending={solutionFiguresPending}
        candidate={candidate}
        onLocateSource={onLocateSource}
        onRetryAiReview={onRetryAiReview}
        retryingAiReview={retryingAiReview}
        retryAiReviewDisabled={retryAiReviewDisabled}
      />
    )
  }

  const savedResult = structuredResult(data.result)
  // 失败/未知状态即使夹带旧审计，也不能宣称本次内容已修复。
  const historical = data.status === 'stale'
  const applied = historical || data.status === 'passed' || data.status === 'needs_review' ? appliedCorrections(savedResult) : []
  const result = savedResult ? postCorrectionResult(savedResult) : null
  const transcription = isTranscription(result)
  const verification = record(data.post_repair_verification)
  const verificationTriggered = verification?.triggered === true
  const verificationVerified = verification?.verified === true
  const verificationReasons = Array.isArray(verification?.reasons) ? verification.reasons.map(text).filter(Boolean) : []
  const verificationIssues = records(verification?.issues)
    .map((item) => ({ field: text(item.field), message: text(item.message) }))
    .filter((item) => item.message)
  const verificationModel = text(verification?.model_name)
  const verificationKind = text(verification?.failure_kind)
  const proposedFields = Array.isArray(data.primary_proposed_fields) ? data.primary_proposed_fields.map(text).filter(Boolean) : []
  const pendingSummary = text(data.pending_verification_summary)
  const transcriptionFlow = transcription || isTranscriptionSchema(data.response_schema)
  const hideVerifyIssue = verificationTriggered && !verificationVerified && (verificationIssues.length > 0 || Boolean(pendingSummary))
  const resultIssues = records(result?.issues)
  const issues = Array.isArray(data.issues) ? data.issues.flatMap((value) => {
    const issue = record(value)
    if (!issue) return []
    const code = text(issue.code)
    const rawMessage = text(issue.message)
    if (hideVerifyIssue && (code === 'ai_review_post_repair_verify_failed' || code.startsWith('secondary_review_'))) return []
    if (result && resultIssues.some((item) => text(item.code) === code && text(item.message) === rawMessage)) return []
    const message = readableMessage(rawMessage)
    return code || message ? [{ code, message: message || '此项存在疑问，请对照来源材料核对。' }] : []
  }) : []
  const checks = record(data.checks)
  const concerns = (Object.keys(CHECK_LABELS) as AiReviewCheckName[]).flatMap((code) => {
    const value = checks?.[code]
    if (value === undefined || value === null) return []
    const check = record(value)
    const status = check ? text(check.status) : text(value)
    if (status === 'passed' || (status === 'deferred' && deferredSolution(result))) return []
    const rawEvidence = check ? text(check.evidence) : ''
    return [{
      code,
      label: CHECK_LABELS[code],
      status: status === 'failed' ? '未通过' : status === 'uncertain' ? '不确定' : '状态待确认',
      evidence: rawEvidence ? checkEvidence(code, rawEvidence) : '',
    }]
  })
  const model = record(data.model)
  const modelName = text(model?.model_name)
  const reviewedAt = text(data.reviewed_at)
  const metadata = [modelName ? `模型：${modelName}` : '', reviewedAt ? `审核时间：${reviewedAt}` : ''].filter(Boolean).join(' · ')
  const passed = data.status === 'passed'
  const pendingFigureReview = passed && solutionFiguresPending
  const heading = pendingFigureReview ? 'AI 初审通过，解析配图待人工复审' : statusLabel(data.status)
  const statusColor = historical
    ? 'border-slate-200 bg-white text-slate-900'
    : passed && !pendingFigureReview
      ? 'border-emerald-200 bg-emerald-50 text-emerald-950'
      : 'border-amber-200 bg-amber-50 text-amber-950'

  if (transcription && result) {
    const v5 = savedRepairSchema(result)
    const regeneration = deferredSolution(result)
    const pending = v5 ? pendingRepairs(result) : []
    const otherIssues = v5 ? issues.filter((item) => !pending.some((entry) => entry.message === item.message)) : issues
    const highlights = reviewHighlights(result, otherIssues, concerns, !v5, [...pending.map((item) => item.field), ...(regeneration ? ['solution_text', 'transcription'] : [])])
      .filter((item) => !pending.some((entry) => pendingFieldLabel(entry.field).replace('字段', '') === item.field && entry.message === item.message))
    const hasSuggestions = !v5 && records(result.corrections).length > 0
    const summary = `已修复${applied.length}项${pending.length ? `，剩${pending.length}项无法自动修复` : ''}${applied.length ? '，修复内容已保存。' : '。'}`
    const transcriptionHeading = passed && regeneration && !pendingFigureReview
      ? 'AI审核通过，解析待重生成'
      : data.status === 'needs_review' ? '发现识别差异，请核对' : heading
    return <section aria-label="AI审核" className={`mt-4 rounded-lg border p-3 text-sm ${statusColor}`}>
      <ReviewHeader historical={historical} title={transcriptionHeading} />
      {historical ? (
        <p className="mt-1.5 text-xs text-slate-600">
          {applied.length || pending.length
            ? `当时已修复 ${applied.length} 项${pending.length ? `，另有 ${pending.length} 项未自动修复` : ''}；旧版本记录，不代表当前内容，请以当前正文核对。`
            : '旧版本记录，不代表当前内容，请以当前正文核对。'}
        </p>
      ) : applied.length || pending.length ? (
        <p className="mt-2 font-medium">{summary}</p>
      ) : null}
      {regeneration ? <section
        aria-label={historical ? '历史解析重生成标记' : '解析待重生成'}
        className={`mt-2 rounded border p-2 ${historical ? 'border-slate-200 bg-slate-50 text-slate-900' : 'border-amber-300 bg-amber-50 text-amber-950'}`}
      >
        <p className="font-medium">{historical ? '当时标记：解析待重生成' : '解析已标记，留待后续 AI 重生成'}</p>
        <p className="mt-1 whitespace-pre-wrap break-words">{text(regeneration.reason)}</p>
        <p className="mt-1 text-xs">{historical ? '仅记录后续处理需求；当时未生成、未修复解析，也不代表解析已验证正确。' : '仅记录后续处理需求；本次未生成、未修复解析，也不代表解析已验证正确。'}</p>
      </section> : null}
      <AppliedRepairSummary applied={applied} historical={historical} />
      {pending.length ? <section aria-label={historical ? '历史无法自动修复原因' : '无法自动修复原因'} className="mt-3">
        <h4 className="font-medium">{historical ? '当时未自动修复原因' : '剩余无法自动修复的原因'}</h4>
        <ul className="mt-1 space-y-2">{pending.map((item, index) => <li key={`${item.field}:${item.code}:${index}`} className="whitespace-pre-wrap break-words">
          <span className="font-medium">{pendingFieldLabel(item.field)}：</span>{readableMessage(item.message) || '审核记录未提供具体原因，未确认自动修复。'}
        </li>)}</ul>
      </section> : null}
      {highlights.length ? <ul aria-label={historical ? '历史审核疑问' : '需要核对的问题'} className="mt-2 space-y-2">
        {highlights.map((item, index) => <li key={`${item.field}:${index}`} className="break-words">
          {item.field ? <span className="font-medium">{item.field}：{item.uncertain ? '待确认 · ' : ''}</span> : null}{item.message}
        </li>)}
      </ul> : !passed && !historical && !pending.length ? <p className="mt-2">未提供具体疑问，请对照原图核对。</p> : null}
      {hasSuggestions ? <p className="mt-2 text-xs">{historical ? '当时建议未自动应用，请对照原图核对。' : '修正建议尚未应用，请核对后编辑。'}</p> : null}
      <details className="mt-2">
        <summary className="cursor-pointer text-xs">审核详情</summary>
        <TranscriptionReviewDetails
          result={result}
          metadata={metadata}
          hasConcerns={!passed || highlights.length > 0 || pending.length > 0}
          applied={applied}
          historical={historical}
          verificationSummary={verificationTriggered && verificationVerified
            ? `已通过独立二审复核${verificationModel ? `（${verificationModel}）` : ''}${verificationReasons.length ? `，复核原因：${verificationReasons.map(verificationReason).join('、')}` : ''}。`
            : undefined}
        />
      </details>
    </section>
  }

  return (
    <section aria-label="AI审核" className={`mt-4 rounded-lg border p-3 text-sm ${statusColor}`}>
      <ReviewHeader historical={historical} title={heading} />
      <p className={`mt-1 text-xs ${historical ? 'text-slate-600' : ''}`}>{historical
        ? '旧版本记录，不代表当前内容，请以当前正文核对。'
        : transcriptionFlow
          ? '以下是已保存内容的图文一致性审核记录，不包含未保存修改。'
          : result
            ? '以下是已保存内容的历史AI审核记录，不包含未保存修改；历史审核状态与答案、解析的生成来源分别展示。'
            : '以下展示已保存的历史或兼容审核摘要，不包含未保存修改；保留原检查结论，不代表新版图文一致性审核。'}</p>
      {metadata ? <p className="mt-1 break-words text-xs">{metadata}</p> : null}
      {verificationTriggered && !verificationVerified ? (
        <SecondaryVerificationNotice
          verificationKind={verificationKind}
          pendingSummary={pendingSummary}
          reasons={verificationReasons}
          proposedFields={proposedFields}
          issues={verificationIssues}
          modelName={verificationModel}
        />
      ) : null}
      {result ? <StructuredReviewResult result={result} passed={passed} hasOtherIssues={issues.length > 0} /> : null}
      {issues.length ? <ul aria-label={result ? '其他审核疑问' : 'AI审核疑问'} className="mt-2 list-disc space-y-1 pl-5">
        {issues.map((issue, index) => <li key={`${issue.code}:${index}`} className="break-words">
          {issue.message}{!transcriptionFlow && issue.code ? <span className="ml-2 font-mono text-xs">（{issue.code}）</span> : null}
        </li>)}
      </ul> : null}
      {!result && concerns.length ? <details className="mt-2">
        <summary className="cursor-pointer font-medium">检查疑问与证据（{concerns.length}项）</summary>
        <ul className="mt-2 space-y-2">
          {concerns.map((check) => <li key={check.code} className="break-words">
            <p>{check.label}：{check.status}{!transcriptionFlow ? <span className="ml-2 font-mono text-xs">（{check.code}）</span> : null}</p>
            <p className="mt-1 whitespace-pre-wrap text-xs">{check.evidence || '未提供可读证据，请对照来源材料核对。'}</p>
          </li>)}
        </ul>
      </details> : null}
      {!result && !passed && !issues.length && !concerns.length && !(verificationTriggered && !verificationVerified)
        ? <p className="mt-2">未提供具体疑问，请对照来源材料核对。</p>
        : null}
      {!historical && onRetryAiReview && candidate?.can_retry_ai_review === true ? (
        <div className="mt-2.5 flex flex-wrap items-center gap-2">
          <button
            type="button"
            disabled={retryingAiReview || retryAiReviewDisabled}
            onClick={onRetryAiReview}
            className="rounded border border-indigo-300 bg-white px-2.5 py-1 text-xs font-medium text-indigo-800 hover:bg-indigo-50 disabled:cursor-not-allowed disabled:opacity-50"
          >
            {retryingAiReview ? '重新 AI 审核中…' : '重新 AI 审核本题'}
          </button>
        </div>
      ) : null}
    </section>
  )
}
