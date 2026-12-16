import type { MetadataDimensionView, MetadataRunDto, QuestionMetadataDto } from '@/lib/api'
import { isMatrixV2Scheme, metadataScopeLabels, metadataTagNames } from '@/lib/view-models/question-metadata'
import type { ReaderData } from '@/features/papers/PaperReaderTypes'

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
