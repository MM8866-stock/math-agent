import type { PaperPilotSolution, PaperQuestionDto } from '@/lib/api'

export type ReaderRow = PaperQuestionDto

export type ReaderData = Pick<PaperPilotSolution, 'knowledge' | 'methods'> & {
  courseScope?: string
  difficultyScheme?: string | null
  difficultyLabel?: string | null
  difficulty: Omit<PaperPilotSolution['difficulty'][number], 'score' | 'max_score'>[]
  aiKnowledge?: boolean
  aiDifficulty?: boolean
  loading?: boolean
  error?: string
}
