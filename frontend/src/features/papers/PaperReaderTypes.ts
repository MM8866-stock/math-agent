import type { PaperQuestionDto, QuestionDto, QuestionFigureDto } from '@/lib/api'

type Topic = { name: string; note: string }
type Dimension = {
  key: string
  name: string
  level: string | null
  score: number | null
  max_score: number
  note: string
  evidence_ref: string
}

interface PaperPilotSolution {
  n: number
  batch: string
  version: number
  answer: string
  entry: string
  steps: string[]
  verification: string
  pitfall: string
  recheck: string
  knowledge: (Topic & { role: string })[]
  methods: Topic[]
  difficulty: Dimension[]
  score: number | null
  correction: { title: string; problem: string; fix: string; explanation: string; verification: string } | null
  review_owner: string | null
  review_reasons: string[]
  options_json: unknown
  answer_text: string | null
  solution_text: string | null
  figures: QuestionFigureDto[]
}

export type ReaderRow = PaperQuestionDto & {
  pilot_solution?: PaperPilotSolution | null
  pilot_reading?: Pick<ReaderData, 'courseScope' | 'provenance'> | null
}

export type ReaderData = Omit<PaperPilotSolution, 'batch' | 'n' | 'version'> & {
  provenance?: QuestionDto['content_provenance']
  originalLoading?: boolean
  analysis_text?: string | null
  key_point_text?: string | null
  courseScope?: string
  aiSolution?: string
  originalImage?: string
  originalError?: string
  loading?: boolean
  error?: string
}
