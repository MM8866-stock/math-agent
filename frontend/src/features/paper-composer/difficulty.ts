// 模块职责：统一组卷难度条件的展示，不把未校准估计分档呈现为正式难度。

import type { ComposerDifficulty } from './types'

export const COMPOSER_DIFFICULTY_LABELS: Record<ComposerDifficulty, string> = {
  any: '难度不限',
  estimated_easy: '估计较易',
  estimated_medium: '估计中等',
  estimated_hard: '估计较难',
}

export function difficultyConditionText(difficulty: ComposerDifficulty): string {
  const label = COMPOSER_DIFFICULTY_LABELS[difficulty]
  return difficulty === 'any' ? label : `${label} · 历史组卷条件，未校准`
}
