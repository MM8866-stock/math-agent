import { api } from './client'

interface Versioned {
  id: string
  version: number
}

export interface StudentInput {
  name: string
  school: string | null
  class_name: string | null
  term: string | null
  target_rate: number
}

export type Student = StudentInput & Versioned & { access_enabled: boolean }

interface Ranks {
  class_rank: number | null
  grade_rank: number | null
}

export interface Score extends Ranks {
  subject: string
  score: number | null
  full_score: number
  class_average: number | null
}

export interface ExamInput extends Ranks {
  name: string
  exam_date: string
  category: string
  class_size: number | null
  grade_size: number | null
  scores: Score[]
  paper_id: string | null
}

export type Exam = ExamInput & Versioned & { paper_title: string | null, grading_id?: string | null }

export interface SourceMistakeRef {
  work_id: string
  index: number
  number: string
}

export interface TaskInput {
  title: string
  subject: string | null
  due_date: string | null
  status: 'pending' | 'done' | 'verified'
  review_correct: number | null
  review_total: number | null
  source_mistakes?: SourceMistakeRef[] | null
  composed_paper_id?: string | null
}

export type Task = TaskInput & Versioned

export interface Profile {
  student: Student
  exams: Exam[]
  tasks: Task[]
}

const students = '/learning/students'
const studentPath = (id: string) => `${students}/${encodeURIComponent(id)}`

export async function listStudents(signal: AbortSignal) {
  return (await api.get<Student[]>(students, { signal })).data
}

export async function getProfile(id: string, signal: AbortSignal) {
  return (await api.get<Profile>(studentPath(id), { signal })).data
}

async function save<T extends Versioned>(
  collection: string, body: StudentInput | ExamInput | TaskInput, current?: T,
): Promise<T> {
  if (!current) return (await api.post<T>(collection, body)).data
  const path = `${collection}/${encodeURIComponent(current.id)}`
  return (await api.put<T>(path, { ...body, version: current.version })).data
}

export const saveStudent = (body: StudentInput, current?: Student) => save<Student>(students, body, current)
export const saveExam = (id: string, body: ExamInput, current?: Exam) =>
  save<Exam>(`${studentPath(id)}/exams`, body, current)
export const saveTask = (id: string, body: TaskInput, current?: Task) =>
  save<Task>(`${studentPath(id)}/tasks`, body, current)

export async function removeRecord(studentId: string, kind: 'student' | 'exam' | 'task', record: Versioned) {
  const path = studentPath(studentId)
  const suffix = kind === 'student' ? '' : `/${kind}s/${encodeURIComponent(record.id)}`
  await api.delete(path + suffix, { params: { version: record.version } })
}

/** 生成学生端登录码，只在本次响应中返回明文。旧登录码与已登录设备随即失效。 */
export async function issueAccessCode(id: string) {
  return (await api.post<{ code: string }>(`${studentPath(id)}/access-code`)).data.code
}

export async function revokeAccessCode(id: string) {
  await api.delete(`${studentPath(id)}/access-code`)
}
