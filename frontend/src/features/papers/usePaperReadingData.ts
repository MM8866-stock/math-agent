'use client'

import { useEffect, useState } from 'react'
import {
  API_BASE_URL, getQuestion, getQuestionMetadata, getQuestionMetadataRun, getQuestionProcessing, getQuestionSolutionSources,
  type ProcessingFeatureCardDto, type ProcessingSolutionCardDto,
  type MetadataDimensionView, type MetadataRunDto, type QuestionDto, type QuestionMetadataDto, type QuestionProcessingDto,
} from '@/lib/api'
import { isMatrixV2Scheme, metadataScopeLabels, metadataTagNames } from '@/lib/view-models/question-metadata'
import type { ReaderData, ReaderRow } from './PaperReaderTypes'

export const empty: ReaderData = {
  options_json: null, figures: [], answer_text: null, solution_text: null,
  answer: '', entry: '', steps: [], verification: '', pitfall: '',
  knowledge: [], methods: [], difficulty: [], correction: null, review_owner: null, review_reasons: [],
}

function isFeatureCard(card: ProcessingSolutionCardDto): card is ProcessingFeatureCardDto {
  return 'knowledge' in card
}

function projectQuestion(question: QuestionDto, processing?: QuestionProcessingDto): ReaderData {
  const data: ReaderData = {
    ...empty, options_json: question.options_json, figures: question.figures ?? [],
    provenance: question.content_provenance, methods: [], review_reasons: [],
  }
  const run = processing?.run
  const card = processing && run && run.input_hash === processing.input_hash &&
    (processing.status === 'ready' || processing.status === 'needs_review') &&
    (run.status === 'ready' || run.status === 'needs_review') ? run.result : null
  if (card) {
    const { completeness, uncertainties, final_answer: answer } = card
    const review = processing?.status === 'needs_review' || run?.status === 'needs_review' || completeness.status !== 'analyzable'
    if (review) data.review_reasons.push(...completeness.missing, ...completeness.conflicts, ...uncertainties)
    if (answer?.text.trim() && (!review || (completeness.status === 'analyzable' && !uncertainties.length))) {
      if (answer.step_ids.length && answer.step_ids.every(id => card.steps.some(step => step.id === id))) data.answer = answer.text
      else data.review_reasons.push('答案缺少可核对的解题步骤')
    }
    data.steps = card.steps.map(step => step.action)
    data.entry = card.entry ?? ''
    data.verification = card.verification ?? ''
    data.pitfall = card.pitfall ?? ''
    if (isFeatureCard(card)) {
      data.aiKnowledge = true
      data.knowledge = card.knowledge.map(({ name, role, evidence_refs }) => ({ name, role, note: evidence_refs.join('、') }))
      data.methods = card.methods.map(({ name, evidence_refs }) => ({ name, note: evidence_refs.join('、') }))
      const scope = card.course_scope
      data.courseScope = scope.uncertain ? '待确定' : card.assessment_scope ? metadataScopeLabels[card.assessment_scope]
        : scope.applicable.map(key => metadataScopeLabels[key as keyof typeof metadataScopeLabels]).filter(Boolean).join('、')
    }
  }

  // 与题库详情一致，缺少来源凭据的历史正文不能推断为原文或 AI。
  const history: string[] = []
  for (const [key, label] of [['answer', '答案'], ['analysis', '思路'], ['solution', '详解'], ['key_point', '点睛']] as const) {
    const field = `${key}_text` as const
    const text = question[field]
    if (!text?.trim()) continue
    const source = question.content_provenance?.[key]
    if (source?.source === 'ai_generated') {
      if (source.content_hash?.trim() && !card?.applied_fields?.includes(field)) history.push(`${label}：${text}`)
    } else data[field] = text
  }
  if (history.length) data.aiSolution = `题库留存的历史 AI 解答，请结合当前题面核对。\n${history.join('\n')}`
  return data
}

export function projectMetadata(data: ReaderData, metadata: QuestionMetadataDto, run?: MetadataRunDto) {
  const { knowledge, difficulty } = metadata.dimensions
  if ('generated_course_scope' in metadata) {
    data.courseScope = metadata.generated_course_scope ? metadataScopeLabels[metadata.generated_course_scope] : '待确定'
  }
  const assessment = run?.status === 'succeeded' ? run.assessment : null
  function projection(state: MetadataDimensionView, allowCurrent = true, allowSuggestion = true) {
    const stale = state.stale || state.applicability === 'stale'
    if (state.review_status === 'skipped') return
    if (allowCurrent && !stale && !state.legacy && state.current_assessment && (
      state.review_status === 'confirmed' || (state.applicability === 'current' && state.current_source === 'model')
    )) return 'current'
    const suggestion = state.latest_suggestion
    if (!allowSuggestion || !suggestion || suggestion.legacy || (stale && !state.fresh_suggestion)) return
    if (suggestion.id === assessment?.assessment_id) return 'suggestion'
    if (allowCurrent && !stale && suggestion.id === state.current_assessment?.id) return 'current'
  }
  const topics = projection(knowledge)
  if (!topics && (knowledge.review_status === 'skipped' || knowledge.stale || knowledge.applicability === 'stale')) {
    data.knowledge = []
    data.methods = []
    data.aiKnowledge = false
  }
  if (topics) data.aiKnowledge = topics === 'suggestion' || (topics === 'current' && knowledge.current_source === 'model' && knowledge.review_status !== 'confirmed')
  const entries = topics === 'suggestion' ? assessment?.knowledge_entries : topics === 'current' ? knowledge.entries : null
  const source = topics === 'suggestion' ? assessment?.evidence : topics === 'current' ? knowledge : null
  if (Array.isArray(entries) || (source && typeof source === 'object' && 'methods' in source && Array.isArray(source.methods))) {
    data.knowledge = []
    data.methods = []
    for (const entry of entries ?? []) {
      const name = (typeof entry.name === 'string' && entry.name.trim()) || entry.stable_id
      const note = entry.evidence?.map(item => item.ref).join('、') ?? ''
      if (entry.category === 'method') data.methods.push({ name, note })
      else if (entry.category !== 'pitfall') data.knowledge.push({ name, note, role: entry.role })
    }
    for (const name of metadataTagNames(source, 'methods')) {
      if (!data.methods.some(item => item.name === name)) data.methods.push({ name, note: '' })
    }
  }
  const detail = difficulty.difficulty
  const currentScheme = detail?.scheme ?? difficulty.current_assessment?.difficulty_scheme
  const latest = difficulty.latest_suggestion
  const suggested = latest && latest.id === assessment?.assessment_id ? assessment : null
  const projected = latest && latest.id === difficulty.current_assessment?.id ? detail : null
  const suggestionScheme = latest?.difficulty_scheme ?? suggested?.difficulty_scheme ?? projected?.scheme
  const scores = projection(difficulty, isMatrixV2Scheme(currentScheme, detail?.dimensions),
    isMatrixV2Scheme(suggestionScheme, suggested?.difficulty_dimensions ?? projected?.dimensions))
  if (!scores) return
  data.aiDifficulty = scores === 'suggestion' || (scores === 'current' && difficulty.current_source === 'model' && difficulty.review_status !== 'confirmed')
  const dimensions = scores === 'suggestion' ? assessment?.difficulty_dimensions : detail?.dimensions
  data.difficultyScheme = scores === 'suggestion' ? suggestionScheme : currentScheme
  data.difficultyLabel = scores === 'suggestion' ? assessment?.difficulty_label : detail ? detail.label : difficulty.current_assessment?.difficulty_label
  data.difficulty = (dimensions ?? []).map(row => ({
    key: row.key, name: row.name || row.key, level: row.uncertain ? null : row.level,
    note: row.note ?? '', evidence_ref: row.evidence_ref ?? '',
  }))
}

async function loadQuestion(id: string, signal: AbortSignal, pilot?: ReaderData & { version: number }): Promise<ReaderData> {
  const [detail, processing, metadata] = await Promise.allSettled([
    getQuestion(id), getQuestionProcessing(id, signal), getQuestionMetadata(id, signal),
  ])
  if (signal.aborted) return empty
  if (detail.status === 'rejected' || detail.value.id !== id) return { ...(pilot ?? empty), error: '题目详情加载失败' }
  const question = detail.value
  const errors: string[] = []
  const current = <T extends { question_id: string; version: number }>(result: PromiseSettledResult<T>, name: string) => {
    if (result.status === 'rejected') errors.push(`${name}加载失败`)
    else if (result.value.question_id !== id || result.value.version !== question.version) errors.push(`${name}版本已变化，请刷新`)
    else return result.value
  }
  const generation = current(processing, 'AI 解答')
  let data = projectQuestion(question, generation)
  // 同版本的试评可保留解答。正式难度独立取自题库，证据不能跳到试评步骤。
  if (pilot && pilot.version === question.version && !data.steps.length) {
    data = { ...pilot, courseScope: data.courseScope ?? pilot.courseScope, review_reasons: [...pilot.review_reasons], methods: [...pilot.methods] }
  }
  data.hasSolutionPreview = Boolean(generation?.preview_run)
  const view = current(metadata, '知识点与难度')
  if (view) {
    let run: MetadataRunDto | undefined
    const latest = view.latest_run
    if (latest?.status === 'succeeded') {
      try {
        const result = await getQuestionMetadataRun(id, latest.id, signal)
        if (result.question_id === id && result.run_id === latest.id && result.status === 'succeeded') run = result
      } catch {
        errors.push('分析明细加载失败')
      }
    }
    projectMetadata(data, view, run)
  }
  if (errors.length) data.error = errors.join('；')
  return data
}

/** 调用组件按卷内题次重挂载。试评只可回显到原题次、原版本。 */
export function usePaperReadingData(row: ReaderRow, paperId: string): ReaderData {
  const { question_id: id, pilot_solution: pilot, source_order: order, solution_source_id, has_zjw_annotated_source } = row
  const pilotScope = pilot?.assessment_scope ? metadataScopeLabels[pilot.assessment_scope] : undefined
  const sourceId = has_zjw_annotated_source && solution_source_id
  const [detail, setDetail] = useState<ReaderData>({ ...empty, loading: true })
  const [image, setImage] = useState<Pick<ReaderData, 'originalImage' | 'originalError' | 'originalLoading'>>({ originalLoading: !!sourceId })

  useEffect(() => {
    const controller = new AbortController()
    const { signal } = controller
    void loadQuestion(id, signal, pilot ? { ...pilot, ...row.pilot_reading, courseScope: pilotScope, difficulty: [] } : undefined).then(data => {
      if (!signal.aborted) setDetail(data)
    }).catch(() => {
      if (!signal.aborted) setDetail({ ...empty, error: '题目详情读取失败' })
    })
    return () => controller.abort()
  }, [id, pilot, pilotScope, row.pilot_reading])

  useEffect(() => {
    if (!sourceId) return
    const controller = new AbortController()
    const { signal } = controller
    void getQuestionSolutionSources(id, signal).then(({ items }) => {
      if (signal.aborted) return
      const source = items.find(item => item.id === sourceId && item.paper_id === paperId && item.source_order === order)
      setImage(source ? { originalImage: `${API_BASE_URL}/questions/${encodeURIComponent(id)}/solution-sources/${encodeURIComponent(source.id)}/image` }
        : { originalError: '该题次原解析来源不可用' })
    }).catch(() => {
      if (!signal.aborted) setImage({ originalError: '原解析来源加载失败' })
    })
    return () => controller.abort()
  }, [id, order, paperId, sourceId])

  if (!pilot || !detail.loading) return { ...detail, ...image }
  const note = row.pilot_reading
  return { ...pilot, difficulty: [], courseScope: pilotScope, provenance: note?.provenance, ...image }
}
