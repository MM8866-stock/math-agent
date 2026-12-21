/**
 * 集中维护学科列表、中文标签、上海高中英语与物理导入常量及学科能力边界。
 */

export const SUBJECT_OPTIONS = [
  { value: 'math', label: '数学' },
  { value: 'english', label: '英语' },
  { value: 'physics', label: '物理' },
  { value: 'chemistry', label: '化学' },
] as const

export type SubjectCode = (typeof SUBJECT_OPTIONS)[number]['value']

export const HIGH_SCHOOL_GRADE_OPTIONS = ['高一', '高二', '高三'] as const
export type HighSchoolGrade = (typeof HIGH_SCHOOL_GRADE_OPTIONS)[number]

export const DEFAULT_QUESTION_TYPE_OPTIONS = [
  { value: 'choice', label: '选择题' },
  { value: 'fill_blank', label: '填空题' },
  { value: 'subjective', label: '解答题' },
  { value: 'proof', label: '证明题' },
] as const

export const ENGLISH_QUESTION_TYPE_OPTIONS = [
  { value: 'choice', label: '选择题' },
  { value: 'fill_blank', label: '填空题' },
  { value: 'subjective', label: '综合题（含整组语篇）' },
] as const

/** 上海高中英语笔试八大主筛选细题型（按常见卷面顺序）。 */
export const ENGLISH_PRIMARY_QUESTION_KIND_OPTIONS = [
  { value: 'grammar_fill', label: '语法填空' },
  { value: 'vocabulary_bank', label: '十一选十（选词填空）' },
  { value: 'cloze', label: '完形填空' },
  { value: 'reading_comprehension', label: '阅读理解' },
  { value: 'sentence_restoration', label: '六选四（选句填空）' },
  { value: 'summary_writing', label: '概要写作' },
  { value: 'translation', label: '翻译' },
  { value: 'guided_writing', label: '作文' },
] as const

/** 兼容高一/高二英语笔试题型。 */
export const ENGLISH_COMPAT_QUESTION_KIND_OPTIONS = [
  { value: 'single_choice', label: '单项选择' },
  { value: 'blank_filling', label: '词汇/首字母填空' },
  { value: 'other_subjective', label: '其他读写主观题' },
] as const

export const ENGLISH_QUESTION_KIND_OPTIONS = [
  ...ENGLISH_PRIMARY_QUESTION_KIND_OPTIONS,
  ...ENGLISH_COMPAT_QUESTION_KIND_OPTIONS,
] as const

export type EnglishFineQuestionKind = (typeof ENGLISH_QUESTION_KIND_OPTIONS)[number]['value']

/** 上海高中英语阅读理解篇别筛选与展示选项（缺省不猜测）。 */
export const ENGLISH_READING_PASSAGE_OPTIONS = [
  { value: 'A', label: 'A篇' },
  { value: 'B', label: 'B篇' },
  { value: 'C', label: 'C篇' },
] as const

export type EnglishReadingPassageCode = (typeof ENGLISH_READING_PASSAGE_OPTIONS)[number]['value']

const ENGLISH_QUESTION_KIND_LABELS = Object.fromEntries(
  ENGLISH_QUESTION_KIND_OPTIONS.map(({ value, label }) => [value, label]),
)

export const ENGLISH_IMPORT_SCOPE_NOTE =
  '本批次选择的年级对全部试卷生效，地区为上海，学段为高中。英语仅导入笔试题目，自动跳过听力和口语。题组缺少共享材料时，需人工核对。'

export const PHYSICS_QUESTION_TYPE_OPTIONS = [
  { value: 'choice', label: '选择题' },
  { value: 'fill_blank', label: '填空题' },
  { value: 'subjective', label: '实验与计算综合题' },
] as const

export const SHANGHAI_REGION = '上海'
export const HIGH_SCHOOL_STAGE = 'high_school'

const SUBJECT_LABELS: Record<SubjectCode, string> = {
  math: '数学',
  english: '英语',
  physics: '物理',
  chemistry: '化学',
}

/** 判断字符串是否为前端支持的已知学科代码；使用 Object.hasOwn 避免命中原型继承键。 */
export function isKnownSubject(value: string | null | undefined): value is SubjectCode {
  return typeof value === 'string' && Object.hasOwn(SUBJECT_LABELS, value)
}

/** 规范化 URL 或表单中的学科参数；未知值返回 undefined。 */
export function normalizeSubjectParam(value: string | null | undefined): SubjectCode | undefined {
  return isKnownSubject(value) ? value : undefined
}

/** 判断是否为英语学科。 */
export function isEnglishSubject(subject: string | null | undefined): boolean {
  return subject === 'english'
}

/** 判断是否为物理学科。 */
export function isPhysicsSubject(subject: string | null | undefined): boolean {
  return subject === 'physics'
}

/** 判断是否为按上海高中高一至高三统一规范推广的新学科（英语、物理）。 */
export function isShanghaiRolloutSubject(subject: string | null | undefined): boolean {
  return isEnglishSubject(subject) || isPhysicsSubject(subject)
}

/** 返回上海高中新推学科全称。 */
export function shanghaiRolloutLabel(subject: string | null | undefined): string {
  if (isPhysicsSubject(subject)) return '上海高中物理'
  if (isEnglishSubject(subject)) return '上海高中英语'
  return `上海高中${subjectLabel(subject, '该学科')}`
}

/** 判断年级是否为明确的高一/高二/高三。 */
export function isHighSchoolGrade(grade: string | null | undefined): grade is HighSchoolGrade {
  return grade === '高一' || grade === '高二' || grade === '高三'
}

/** 获取学科中文名称；未知非空值原样返回，空值返回 fallback。 */
export function subjectLabel(subject: string | null | undefined, fallback = '学科未填写'): string {
  if (!subject) return fallback
  return isKnownSubject(subject) ? SUBJECT_LABELS[subject] : subject
}

/** 仅数学开放沪教版高中数学教材章节关联与筛选。 */
export function supportsMathTextbook(subject: string | null | undefined): boolean {
  return subject === 'math'
}

/** 英语与物理首版暂未开放数学知识点与三维难度元数据体系。 */
export function supportsQuestionMetadata(subject: string | null | undefined): boolean {
  return !isShanghaiRolloutSubject(subject)
}

/** 英语与物理首版暂未开放 AI 解题与批量 AI 解答生成，保留原题原解。 */
export function supportsAiSolution(subject: string | null | undefined): boolean {
  return !isShanghaiRolloutSubject(subject)
}

/** 按学科返回题型选项；英语与物理均不含证明题，分别展示各自综合大题名称。 */
export function questionTypeOptionsForSubject(subject: string | null | undefined) {
  if (isEnglishSubject(subject)) return ENGLISH_QUESTION_TYPE_OPTIONS
  if (isPhysicsSubject(subject)) return PHYSICS_QUESTION_TYPE_OPTIONS
  return DEFAULT_QUESTION_TYPE_OPTIONS
}

/** 判断字符串是否为前端支持的英语笔试细题型代码；使用 Object.hasOwn 避免命中原型继承键。 */
export function isEnglishQuestionKind(value: string | null | undefined): value is EnglishFineQuestionKind {
  return typeof value === 'string' && Object.hasOwn(ENGLISH_QUESTION_KIND_LABELS, value)
}

/** 获取英语细题型中文名称；未知或空值返回 null 以便回退到通用分类展示。 */
export function englishQuestionKindLabel(kind: string | null | undefined): string | null {
  return isEnglishQuestionKind(kind) ? ENGLISH_QUESTION_KIND_LABELS[kind] : null
}

/** 判断值是否为合法的英语阅读理解篇别（A/B/C）。 */
export function isEnglishReadingPassage(value: unknown): value is EnglishReadingPassageCode {
  return ENGLISH_READING_PASSAGE_OPTIONS.some(option => option.value === value)
}

/** 仅限明确为阅读理解且携带合法篇别（A/B/C）时返回规范值；缺省或其他题型一律返回 null，绝不按顺序或题号猜测。 */
export function normalizeEnglishReadingPassage(
  englishQuestionKind: string | null | undefined,
  passage: unknown,
): EnglishReadingPassageCode | null {
  return englishQuestionKind === 'reading_comprehension' && isEnglishReadingPassage(passage)
    ? passage
    : null
}

/** 按学科展示题型名称；英语优先展示细题型，缺省时将 subjective 展示为「综合题（含整组语篇）」，物理展示为「实验与计算综合题」。 */
export function subjectQuestionTypeLabel(
  subject: string | null | undefined,
  questionType: string,
  fallbackLabel: string,
  englishQuestionKind?: string | null,
): string {
  if (isEnglishSubject(subject)) {
    const fineLabel = englishQuestionKindLabel(englishQuestionKind)
    if (fineLabel) return fineLabel
  }
  if (questionType === 'subjective') {
    if (isEnglishSubject(subject)) return '综合题（含整组语篇）'
    if (isPhysicsSubject(subject)) return '实验与计算综合题'
  }
  return fallbackLabel
}
