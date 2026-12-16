import type { PaperPilotSolution, PaperQuestionDto, QuestionDto } from '@/lib/api'

export type { PaperPilotSolution }

export type ReaderRow = PaperQuestionDto & {
  pilot_solution?: PaperPilotSolution | null
  pilot_reading?: Pick<ReaderData, 'provenance'> | null
}

export type ReaderData = Omit<PaperPilotSolution, 'batch' | 'n' | 'version' | 'difficulty' | 'score' | 'recheck'> & {
  provenance?: QuestionDto['content_provenance']
  originalLoading?: boolean
  analysis_text?: string | null
  key_point_text?: string | null
  courseScope?: string
  difficultyScheme?: string | null
  difficultyLabel?: string | null
  difficulty: Omit<PaperPilotSolution['difficulty'][number], 'score' | 'max_score'>[]
  aiKnowledge?: boolean
  aiDifficulty?: boolean
  aiSolution?: string
  hasSolutionPreview?: boolean
  originalImage?: string
  originalError?: string
  loading?: boolean
  error?: string
}
