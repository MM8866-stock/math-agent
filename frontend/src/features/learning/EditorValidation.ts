// 模块职责：学情编辑弹窗的表单草稿模型、预设快捷项与严格客户端校验（frontend/src/features/learning/EditorValidation.ts）。

import type {
  Exam,
  ExamInput,
  Score,
  Student,
  StudentInput,
  Task,
  TaskInput,
} from '@/lib/api/learning'

export const COMMON_EXAM_CATEGORIES = [
  '单元测试',
  '月考',
  '期中',
  '期末',
  '模拟考',
  '专项练习',
] as const

export interface SubjectPreset {
  name: string
  defaultFullScore: number
}

export const COMMON_SUBJECTS: readonly SubjectPreset[] = [
  { name: '数学', defaultFullScore: 120 },
  { name: '语文', defaultFullScore: 120 },
  { name: '英语', defaultFullScore: 120 },
  { name: '物理', defaultFullScore: 100 },
  { name: '化学', defaultFullScore: 100 },
  { name: '生物', defaultFullScore: 100 },
  { name: '历史', defaultFullScore: 100 },
  { name: '地理', defaultFullScore: 100 },
  { name: '道法', defaultFullScore: 100 },
] as const

export const TARGET_RATE_PRESETS = [75, 80, 85, 90, 95] as const

export const LIMITS = {
  studentName: 80,
  school: 120,
  className: 80,
  term: 80,
  examName: 120,
  category: 40,
  subject: 40,
  taskTitle: 300,
  minSubjects: 1,
  maxSubjects: 30,
  maxFullScore: 100_000,
  maxRate: 100,
  minRank: 1,
  maxRank: 1_000_000,
  minReviewTotal: 1,
  maxReviewCount: 1_000_000,
} as const

/** 生成本地当前日期（YYYY-MM-DD）。 */
export function todayIsoDate(): string {
  const now = new Date()
  const year = now.getFullYear()
  const month = String(now.getMonth() + 1).padStart(2, '0')
  const day = String(now.getDate()).padStart(2, '0')
  return `${year}-${month}-${day}`
}

/** 校验 YYYY-MM-DD 且为真实日历日期。 */
export function isValidIsoDate(raw: string): boolean {
  const trimmed = raw.trim()
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(trimmed)
  if (!match) return false
  const year = Number(match[1])
  const month = Number(match[2])
  const day = Number(match[3])
  if (month < 1 || month > 12 || day < 1 || day > 31) return false
  const date = new Date(Date.UTC(year, month - 1, day))
  return (
    date.getUTCFullYear() === year
    && date.getUTCMonth() === month - 1
    && date.getUTCDate() === day
  )
}

type ParseNumberResult =
  | { kind: 'empty' }
  | { kind: 'ok'; value: number }
  | { kind: 'error'; message: string }

/** 解析最多两位小数的有限数字；空串返回 empty，0 正常返回 ok(0)。 */
export function parseDecimal(raw: string, label: string): ParseNumberResult {
  const trimmed = raw.trim()
  if (trimmed === '') return { kind: 'empty' }
  if (!/^-?\d+(?:\.\d+)?$/.test(trimmed)) {
    return { kind: 'error', message: `${label}请输入有效数字` }
  }
  const dotIndex = trimmed.indexOf('.')
  if (dotIndex !== -1 && trimmed.length - dotIndex - 1 > 2) {
    return { kind: 'error', message: `${label}最多保留两位小数` }
  }
  const value = Number(trimmed)
  if (!Number.isFinite(value)) {
    return { kind: 'error', message: `${label}请输入有效数字` }
  }
  return { kind: 'ok', value: value === 0 ? 0 : value }
}

/** 解析整数；空串返回 empty，0 正常返回 ok(0)。 */
export function parseInteger(raw: string, label: string): ParseNumberResult {
  const trimmed = raw.trim()
  if (trimmed === '') return { kind: 'empty' }
  if (!/^-?\d+$/.test(trimmed)) {
    return { kind: 'error', message: `${label}请输入整数` }
  }
  const value = Number(trimmed)
  if (!Number.isSafeInteger(value)) {
    return { kind: 'error', message: `${label}数值超出范围` }
  }
  return { kind: 'ok', value: value === 0 ? 0 : value }
}

function numberToDraft(value: number | null | undefined): string {
  return value === null || value === undefined ? '' : String(value)
}

function textToOptional(raw: string): string | null {
  const trimmed = raw.trim()
  return trimmed === '' ? null : trimmed
}

/* ---------------- 学生档案草稿与校验 ---------------- */

export interface StudentDraft {
  name: string
  school: string
  class_name: string
  term: string
  target_rate: string
}

export type StudentFieldKey = keyof StudentDraft
export type StudentErrors = Partial<Record<StudentFieldKey, string>>

export function createStudentDraft(student?: Student): StudentDraft {
  if (!student) {
    return {
      name: '',
      school: '',
      class_name: '',
      term: '',
      target_rate: '90',
    }
  }
  return {
    name: student.name,
    school: student.school ?? '',
    class_name: student.class_name ?? '',
    term: student.term ?? '',
    target_rate: String(student.target_rate),
  }
}

export function studentFieldId(field: StudentFieldKey): string {
  return `le-student-${field}`
}

export type ValidationResult<T, E> =
  | { ok: true; data: T }
  | { ok: false; errors: E; firstErrorId: string | null; count: number }

export function validateStudentDraft(draft: StudentDraft): ValidationResult<StudentInput, StudentErrors> {
  const errors: StudentErrors = {}
  let firstErrorId: string | null = null
  const record = (field: StudentFieldKey, message: string) => {
    if (!errors[field]) {
      errors[field] = message
      if (!firstErrorId) firstErrorId = studentFieldId(field)
    }
  }

  const name = draft.name.trim()
  if (!name) {
    record('name', '请填写学生姓名')
  } else if (name.length > LIMITS.studentName) {
    record('name', `学生姓名不能超过 ${LIMITS.studentName} 个字`)
  }

  const school = textToOptional(draft.school)
  if (school && school.length > LIMITS.school) {
    record('school', `学校名称不能超过 ${LIMITS.school} 个字`)
  }

  const className = textToOptional(draft.class_name)
  if (className && className.length > LIMITS.className) {
    record('class_name', `班级不能超过 ${LIMITS.className} 个字`)
  }

  const term = textToOptional(draft.term)
  if (term && term.length > LIMITS.term) {
    record('term', `学期不能超过 ${LIMITS.term} 个字`)
  }

  let targetRate = 0
  const parsedRate = parseDecimal(draft.target_rate, '目标得分率')
  if (parsedRate.kind === 'empty') {
    record('target_rate', '请填写目标得分率（0–100）')
  } else if (parsedRate.kind === 'error') {
    record('target_rate', parsedRate.message)
  } else if (parsedRate.value < 0 || parsedRate.value > LIMITS.maxRate) {
    record('target_rate', '目标得分率须在 0 到 100 之间')
  } else {
    targetRate = parsedRate.value
  }

  const count = Object.keys(errors).length
  if (count > 0) {
    return { ok: false, errors, firstErrorId, count }
  }

  return {
    ok: true,
    data: {
      name,
      school,
      class_name: className,
      term,
      target_rate: targetRate,
    },
  }
}

/* ---------------- 考试成绩草稿与校验 ---------------- */

export interface ScoreRowDraft {
  key: string
  subject: string
  score: string
  full_score: string
  class_rank: string
  grade_rank: string
  class_average: string
  expanded: boolean
}

export interface ExamDraft {
  name: string
  exam_date: string
  category: string
  class_rank: string
  class_size: string
  grade_rank: string
  grade_size: string
  paper_id: string | null
  paper_title: string | null
  scores: ScoreRowDraft[]
}

export type ExamTopFieldKey =
  | 'name'
  | 'exam_date'
  | 'category'
  | 'class_rank'
  | 'class_size'
  | 'grade_rank'
  | 'grade_size'
  | 'scores'

export type ScoreFieldKey =
  | 'subject'
  | 'score'
  | 'full_score'
  | 'class_rank'
  | 'grade_rank'
  | 'class_average'

export interface ExamErrors {
  top: Partial<Record<ExamTopFieldKey, string>>
  scores: Record<string, Partial<Record<ScoreFieldKey, string>>>
}

export function createScoreRow(
  key: string,
  preset?: { subject?: string; fullScore?: number },
): ScoreRowDraft {
  return {
    key,
    subject: preset?.subject ?? '',
    score: '',
    full_score: String(preset?.fullScore ?? 100),
    class_rank: '',
    grade_rank: '',
    class_average: '',
    expanded: false,
  }
}

export function createExamDraft(exam?: Exam): ExamDraft {
  if (!exam) {
    return {
      name: '',
      exam_date: todayIsoDate(),
      category: '月考',
      class_rank: '',
      class_size: '',
      grade_rank: '',
      grade_size: '',
      paper_id: null,
      paper_title: null,
      scores: [createScoreRow('row-0', { subject: '数学', fullScore: 120 })],
    }
  }
  const rows: ScoreRowDraft[] = exam.scores.length > 0
    ? exam.scores.map((item, idx) => ({
      key: `row-${idx}`,
      subject: item.subject,
      score: numberToDraft(item.score),
      full_score: String(item.full_score),
      class_rank: numberToDraft(item.class_rank),
      grade_rank: numberToDraft(item.grade_rank),
      class_average: numberToDraft(item.class_average),
      expanded: item.class_rank !== null || item.grade_rank !== null || item.class_average !== null,
    }))
    : [createScoreRow('row-0', { subject: '数学', fullScore: 120 })]

  return {
    name: exam.name,
    exam_date: exam.exam_date,
    category: exam.category,
    class_rank: numberToDraft(exam.class_rank),
    class_size: numberToDraft(exam.class_size),
    grade_rank: numberToDraft(exam.grade_rank),
    grade_size: numberToDraft(exam.grade_size),
    paper_id: exam.paper_id,
    paper_title: exam.paper_title,
    scores: rows,
  }
}

export function examFieldId(field: ExamTopFieldKey): string {
  return `le-exam-${field}`
}

export function scoreFieldId(rowKey: string, field: ScoreFieldKey): string {
  return `le-score-${rowKey}-${field}`
}

function validateOptionalRankOrSize(
  raw: string,
  label: string,
): { value: number | null; error?: string } {
  const parsed = parseInteger(raw, label)
  if (parsed.kind === 'empty') return { value: null }
  if (parsed.kind === 'error') return { value: null, error: parsed.message }
  if (parsed.value < LIMITS.minRank || parsed.value > LIMITS.maxRank) {
    return { value: null, error: `${label}须在 ${LIMITS.minRank}–${LIMITS.maxRank} 之间` }
  }
  return { value: parsed.value }
}

export function validateExamDraft(draft: ExamDraft): ValidationResult<ExamInput, ExamErrors> {
  const errors: ExamErrors = { top: {}, scores: {} }
  let firstErrorId: string | null = null
  let count = 0

  const recordTop = (field: ExamTopFieldKey, message: string) => {
    if (!errors.top[field]) {
      errors.top[field] = message
      count += 1
      if (!firstErrorId) firstErrorId = examFieldId(field)
    }
  }

  const recordScore = (rowKey: string, field: ScoreFieldKey, message: string) => {
    const existing = errors.scores[rowKey] ?? {}
    if (!existing[field]) {
      existing[field] = message
      errors.scores[rowKey] = existing
      count += 1
      if (!firstErrorId) firstErrorId = scoreFieldId(rowKey, field)
    }
  }

  const name = draft.name.trim()
  if (!name) {
    recordTop('name', '请填写考试名称')
  } else if (name.length > LIMITS.examName) {
    recordTop('name', `考试名称不能超过 ${LIMITS.examName} 个字`)
  }

  const examDate = draft.exam_date.trim()
  if (!examDate) {
    recordTop('exam_date', '请选择考试日期')
  } else if (!isValidIsoDate(examDate)) {
    recordTop('exam_date', '考试日期格式须为 YYYY-MM-DD 的有效日期')
  }

  const category = draft.category.trim()
  if (!category) {
    recordTop('category', '请填写或选择考试类别')
  } else if (category.length > LIMITS.category) {
    recordTop('category', `考试类别不能超过 ${LIMITS.category} 个字`)
  }

  const classRankRes = validateOptionalRankOrSize(draft.class_rank, '班级总排名')
  if (classRankRes.error) recordTop('class_rank', classRankRes.error)

  const classSizeRes = validateOptionalRankOrSize(draft.class_size, '班级人数')
  if (classSizeRes.error) recordTop('class_size', classSizeRes.error)

  if (
    classRankRes.value !== null
    && classSizeRes.value !== null
    && classRankRes.value > classSizeRes.value
  ) {
    recordTop('class_rank', '班级总排名不能超过班级人数')
  }

  const gradeRankRes = validateOptionalRankOrSize(draft.grade_rank, '年级总排名')
  if (gradeRankRes.error) recordTop('grade_rank', gradeRankRes.error)

  const gradeSizeRes = validateOptionalRankOrSize(draft.grade_size, '年级人数')
  if (gradeSizeRes.error) recordTop('grade_size', gradeSizeRes.error)

  if (
    gradeRankRes.value !== null
    && gradeSizeRes.value !== null
    && gradeRankRes.value > gradeSizeRes.value
  ) {
    recordTop('grade_rank', '年级总排名不能超过年级人数')
  }

  if (draft.scores.length < LIMITS.minSubjects) {
    recordTop('scores', '至少需要录入 1 个科目')
  } else if (draft.scores.length > LIMITS.maxSubjects) {
    recordTop('scores', `最多录入 ${LIMITS.maxSubjects} 个科目`)
  }

  const seenSubjects = new Set<string>()
  const parsedScores: Score[] = []

  for (const row of draft.scores) {
    const subject = row.subject.trim()
    if (!subject) {
      recordScore(row.key, 'subject', '请填写科目名称')
    } else if (subject.length > LIMITS.subject) {
      recordScore(row.key, 'subject', `科目名称不能超过 ${LIMITS.subject} 个字`)
    } else if (seenSubjects.has(subject.toLowerCase())) {
      recordScore(row.key, 'subject', '科目名称重复，请区分或移除重复项')
    } else {
      seenSubjects.add(subject.toLowerCase())
    }

    let fullScore: number | null = null
    const fullRes = parseDecimal(row.full_score, '满分')
    if (fullRes.kind === 'empty') {
      recordScore(row.key, 'full_score', '请填写满分')
    } else if (fullRes.kind === 'error') {
      recordScore(row.key, 'full_score', fullRes.message)
    } else if (fullRes.value <= 0 || fullRes.value > LIMITS.maxFullScore) {
      recordScore(row.key, 'full_score', `满分须大于 0 且不超过 ${LIMITS.maxFullScore}`)
    } else {
      fullScore = fullRes.value
    }

    let scoreValue: number | null = null
    const scoreRes = parseDecimal(row.score, '得分')
    if (scoreRes.kind === 'error') {
      recordScore(row.key, 'score', scoreRes.message)
    } else if (scoreRes.kind === 'ok') {
      if (scoreRes.value < 0) {
        recordScore(row.key, 'score', '得分不能小于 0')
      } else if (fullScore !== null && scoreRes.value > fullScore) {
        recordScore(row.key, 'score', '得分不能超过满分')
      } else {
        scoreValue = scoreRes.value
      }
    }

    let classAvgValue: number | null = null
    const avgRes = parseDecimal(row.class_average, '班级均分')
    if (avgRes.kind === 'error') {
      recordScore(row.key, 'class_average', avgRes.message)
    } else if (avgRes.kind === 'ok') {
      if (avgRes.value < 0) {
        recordScore(row.key, 'class_average', '班级均分不能小于 0')
      } else if (fullScore !== null && avgRes.value > fullScore) {
        recordScore(row.key, 'class_average', '班级均分不能超过满分')
      } else {
        classAvgValue = avgRes.value
      }
    }

    const rowClassRank = validateOptionalRankOrSize(row.class_rank, '单科班排')
    if (rowClassRank.error) {
      recordScore(row.key, 'class_rank', rowClassRank.error)
    } else if (
      rowClassRank.value !== null
      && classSizeRes.value !== null
      && rowClassRank.value > classSizeRes.value
    ) {
      recordScore(row.key, 'class_rank', `单科班排不能超过班级人数（${classSizeRes.value}）`)
    }

    const rowGradeRank = validateOptionalRankOrSize(row.grade_rank, '单科年排')
    if (rowGradeRank.error) {
      recordScore(row.key, 'grade_rank', rowGradeRank.error)
    } else if (
      rowGradeRank.value !== null
      && gradeSizeRes.value !== null
      && rowGradeRank.value > gradeSizeRes.value
    ) {
      recordScore(row.key, 'grade_rank', `单科年排不能超过年级人数（${gradeSizeRes.value}）`)
    }

    if (fullScore !== null) {
      parsedScores.push({
        subject,
        score: scoreValue,
        full_score: fullScore,
        class_rank: rowClassRank.value,
        grade_rank: rowGradeRank.value,
        class_average: classAvgValue,
      })
    }
  }

  if (count > 0) {
    return { ok: false, errors, firstErrorId, count }
  }

  return {
    ok: true,
    data: {
      name,
      exam_date: examDate,
      category,
      class_rank: classRankRes.value,
      class_size: classSizeRes.value,
      grade_rank: gradeRankRes.value,
      grade_size: gradeSizeRes.value,
      scores: parsedScores,
      paper_id: draft.paper_id,
    },
  }
}

/* ---------------- 任务与复查草稿与校验 ---------------- */

export type TaskStatus = TaskInput['status']

export interface TaskDraft {
  title: string
  subject: string
  due_date: string
  status: TaskStatus
  review_correct: string
  review_total: string
}

export type TaskFieldKey = keyof TaskDraft
export type TaskErrors = Partial<Record<TaskFieldKey, string>>

export function createTaskDraft(task?: Task, preset?: Partial<TaskInput>): TaskDraft {
  if (!task) {
    return {
      title: preset?.title ?? '',
      subject: preset?.subject ?? '',
      due_date: preset?.due_date ?? '',
      status: preset?.status ?? 'pending',
      review_correct: '',
      review_total: '',
    }
  }
  return {
    title: task.title,
    subject: task.subject ?? '',
    due_date: task.due_date ?? '',
    status: task.status,
    review_correct: numberToDraft(task.review_correct),
    review_total: numberToDraft(task.review_total),
  }
}

export function taskFieldId(field: TaskFieldKey): string {
  return `le-task-${field}`
}

export function validateTaskDraft(draft: TaskDraft): ValidationResult<TaskInput, TaskErrors> {
  const errors: TaskErrors = {}
  let firstErrorId: string | null = null
  const record = (field: TaskFieldKey, message: string) => {
    if (!errors[field]) {
      errors[field] = message
      if (!firstErrorId) firstErrorId = taskFieldId(field)
    }
  }

  const title = draft.title.trim()
  if (!title) {
    record('title', '请填写任务内容')
  } else if (title.length > LIMITS.taskTitle) {
    record('title', `任务内容不能超过 ${LIMITS.taskTitle} 个字`)
  }

  const subject = textToOptional(draft.subject)
  if (subject && subject.length > LIMITS.subject) {
    record('subject', `科目不能超过 ${LIMITS.subject} 个字`)
  }

  const dueDateRaw = draft.due_date.trim()
  let dueDate: string | null = null
  if (dueDateRaw !== '') {
    if (!isValidIsoDate(dueDateRaw)) {
      record('due_date', '截止日期格式须为 YYYY-MM-DD 的有效日期')
    } else {
      dueDate = dueDateRaw
    }
  }

  let reviewCorrect: number | null = null
  let reviewTotal: number | null = null

  if (draft.status === 'verified') {
    const correctRes = parseInteger(draft.review_correct, '复查正确数')
    if (correctRes.kind === 'empty') {
      record('review_correct', '已复查状态必须填写复查正确数')
    } else if (correctRes.kind === 'error') {
      record('review_correct', correctRes.message)
    } else if (correctRes.value < 0 || correctRes.value > LIMITS.maxReviewCount) {
      record('review_correct', `复查正确数须在 0–${LIMITS.maxReviewCount} 之间`)
    } else {
      reviewCorrect = correctRes.value
    }

    const totalRes = parseInteger(draft.review_total, '复查总题量')
    if (totalRes.kind === 'empty') {
      record('review_total', '已复查状态必须填写复查总题量')
    } else if (totalRes.kind === 'error') {
      record('review_total', totalRes.message)
    } else if (totalRes.value < LIMITS.minReviewTotal || totalRes.value > LIMITS.maxReviewCount) {
      record('review_total', `复查总题量须在 ${LIMITS.minReviewTotal}–${LIMITS.maxReviewCount} 之间`)
    } else {
      reviewTotal = totalRes.value
    }

    if (
      reviewCorrect !== null
      && reviewTotal !== null
      && reviewCorrect > reviewTotal
    ) {
      record('review_correct', '复查正确数不能超过复查总题量')
    }
  }

  const count = Object.keys(errors).length
  if (count > 0) {
    return { ok: false, errors, firstErrorId, count }
  }

  return {
    ok: true,
    data: {
      title,
      subject,
      due_date: dueDate,
      status: draft.status,
      review_correct: draft.status === 'verified' ? reviewCorrect : null,
      review_total: draft.status === 'verified' ? reviewTotal : null,
    },
  }
}
