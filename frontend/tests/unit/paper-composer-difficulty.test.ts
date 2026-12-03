// 模块职责：估计难度展示文案与组卷难度契约校验的单元测试。

import { describe, expect, it } from 'vitest'

import { COMPOSER_DIFFICULTY_LABELS, difficultyConditionText } from '@/features/paper-composer/difficulty'
import { COMPOSER_DIFFICULTIES } from '@/features/paper-composer/types'
import { isComposerConditions, isComposerOptions } from '@/features/paper-composer/validation'
import { composerOptions, composerOptionsEstimated, conditionsA } from '../paper-composer-fixtures'

describe('difficulty labels', () => {
  it('labels every option and marks only estimated values as uncalibrated', () => {
    expect(COMPOSER_DIFFICULTY_LABELS).toEqual({
      any: '难度不限',
      estimated_easy: '估计较易（0–33 分）',
      estimated_medium: '估计中等（34–66 分）',
      estimated_hard: '估计较难（67–100 分）',
    })
    expect(difficultyConditionText('any')).toBe('难度不限')
    for (const difficulty of COMPOSER_DIFFICULTIES) {
      if (difficulty === 'any') continue
      expect(difficultyConditionText(difficulty)).toBe(
        `${COMPOSER_DIFFICULTY_LABELS[difficulty]} · 估计难度·未校准，非正式难度`,
      )
    }
  })
})

describe('composer difficulty contract', () => {
  it('accepts all four difficulties and rejects unknown values', () => {
    for (const difficulty of COMPOSER_DIFFICULTIES) {
      expect(isComposerConditions({ ...conditionsA, difficulty })).toBe(true)
    }
    expect(isComposerConditions({ ...conditionsA, difficulty: 'estimated_extreme' })).toBe(false)
    expect(isComposerConditions({ ...conditionsA, difficulty: '' })).toBe(false)
    expect(isComposerConditions({ ...conditionsA, difficulty: null })).toBe(false)
    expect(isComposerConditions({ ...conditionsA, difficulty: undefined })).toBe(false)
  })

  it('accepts the ordered four options and the legacy any-only options', () => {
    expect(isComposerOptions(composerOptionsEstimated)).toBe(true)
    expect(isComposerOptions(composerOptions)).toBe(true)
  })

  it('rejects missing, reordered, duplicated or extra difficulty options', () => {
    expect(isComposerOptions({
      ...composerOptionsEstimated,
      difficulty_options: ['any', 'estimated_easy', 'estimated_medium'],
    })).toBe(false)
    expect(isComposerOptions({
      ...composerOptionsEstimated,
      difficulty_options: ['any', 'estimated_medium', 'estimated_easy', 'estimated_hard'],
    })).toBe(false)
    expect(isComposerOptions({
      ...composerOptionsEstimated,
      difficulty_options: ['any', 'estimated_easy', 'estimated_medium', 'estimated_medium'],
    })).toBe(false)
    expect(isComposerOptions({
      ...composerOptionsEstimated,
      difficulty_options: ['any', 'estimated_easy', 'estimated_medium', 'estimated_hard', 'estimated_hard'],
    })).toBe(false)
    expect(isComposerOptions({ ...composerOptionsEstimated, difficulty_options: [] })).toBe(false)
  })
})
