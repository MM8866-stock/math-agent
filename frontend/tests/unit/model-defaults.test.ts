import { describe, expect, it } from 'vitest'

import {
  maxThinkingLevel,
  normalizeThinkingLevels,
  resolveModelDefaults,
  resolveModelThinkingDefaults,
  thinkingLevelsUpTo,
} from '@/features/settings/modelDefaults'

describe('model catalog defaults', () => {
  it.each([
    ['gpt-6.2-astra', 1_000_000, 128_000, true],
    ['gpt-6-sol', 1_000_000, 128_000, true],
    ['gpt-5.4', 1_000_000, 128_000, true],
    ['claude-fable-5', 1_000_000, 128_000, true],
    ['claude-sonnet-5-5', 1_000_000, 128_000, true],
    ['claude-4-sonnet', 1_000_000, 128_000, true],
    ['gemini-4-argon', 1_000_000, 65_536, true],
    ['gemini-4-live-preview', 128_000, 65_536, true],
    ['gemini-3-pro', 1_000_000, 65_536, true],
    ['gemini-2.5-pro', 1_000_000, 65_536, true],
    ['deepseek-flash', 1_000_000, 393_216, true],
    ['deepseek-v4.1', 1_000_000, 393_216, true],
    ['deepseek-v4-flash', 1_000_000, 393_216, true],
    ['deepseek-v4-pro', 1_000_000, 393_216, false],
    ['qwen4-max', 1_000_000, 262_144, true],
    ['qwen-4-plus', 1_000_000, 262_144, true],
    ['qwen3.8-max', 1_000_000, 128_000, true],
    ['qwen3.7-plus', 1_000_000, 128_000, true],
    ['my-custom-chat', 1_000_000, 128_000, true],
  ])('uses the configured chat defaults for %s', (id, context, output, vision) => {
    expect(resolveModelDefaults(id)).toEqual({
      context_window: context,
      max_output_tokens: output,
      supports_chat: true,
      supports_embeddings: false,
      supports_images: vision,
    })
  })

  it.each(['text-embedding-4', 'BAAI/bge-m3', 'qwen4-reranker'])('uses vector defaults for %s', (id) => {
    expect(resolveModelDefaults(id)).toEqual({
      context_window: 8_192,
      max_output_tokens: 4_096,
      supports_chat: false,
      supports_embeddings: true,
      supports_images: false,
    })
  })

  it('uses explicit embedding capability even when the model ID gives no hint', () => {
    expect(resolveModelDefaults('similarity-v1', { supports_chat: false, supports_embeddings: true }))
      .toMatchObject({ context_window: 8_192, max_output_tokens: 4_096, supports_images: false })
  })

  it('uses family defaults only for missing fields, preserving the explicit 8K/4K pair', () => {
    expect(resolveModelDefaults('gemini-4-argon', { context_window: null, max_output_tokens: null })).toEqual(resolveModelDefaults('gemini-4-argon'))
    expect(resolveModelDefaults('BAAI/bge-m3', { supports_chat: null, supports_embeddings: null })).toEqual(resolveModelDefaults('BAAI/bge-m3'))
    expect(resolveModelDefaults('gpt-6.2-astra', { context_window: 8192, max_output_tokens: 4096, supports_images: false }))
      .toMatchObject({ context_window: 8192, max_output_tokens: 4096, supports_images: false })
  })

  it('preserves explicit remote specifications inside the supported range', () => {
    const upstream = {
      context_window: 256_000,
      max_output_tokens: 32_768,
      supports_chat: true,
      supports_embeddings: false,
      supports_images: false,
    }
    expect(resolveModelDefaults('qwen4-max', upstream)).toEqual(upstream)
    expect(resolveModelDefaults('qwen4-max', { ...upstream, context_window: 1, max_output_tokens: 1_000_000 }))
      .toMatchObject({ context_window: 1, max_output_tokens: 1_000_000 })
  })

  it.each([0, -1, 1_000_001, 1.5])('keeps invalid remote token limit %s out of the form', (value) => {
    expect(resolveModelDefaults('deepseek-flash', { context_window: value, max_output_tokens: value }))
      .toMatchObject({ context_window: 1_000_000, max_output_tokens: 393_216 })
  })

  it('derives thinking levels downward from the configured ceiling', () => {
    expect(thinkingLevelsUpTo('off')).toEqual(['off'])
    expect(thinkingLevelsUpTo('high')).toEqual(['off', 'minimal', 'low', 'medium', 'high'])
    expect(thinkingLevelsUpTo('high', false)).toEqual(['minimal', 'low', 'medium', 'high'])
    expect(normalizeThinkingLevels(['high', 'off', 'low', 'high'], true)).toEqual(['off', 'low', 'high'])
    expect(normalizeThinkingLevels(['high', 'medium'], false)).toEqual(['off'])
    expect(maxThinkingLevel({ supports_reasoning: true, thinking_levels: ['off', 'minimal', 'low'] })).toBe('low')
    expect(maxThinkingLevel({ supports_reasoning: false, thinking_levels: ['off', 'high'] })).toBe('off')
  })

  it('pre-populates family reasoning ceilings when upstream /models omits thinking fields', () => {
    expect(resolveModelThinkingDefaults('codex-aeon/gpt-6.2-astra')).toEqual({
      supports_reasoning: true,
      thinking_levels: ['off', 'minimal', 'low', 'medium', 'high', 'xhigh'],
      default_thinking_level: null,
    })
    expect(resolveModelThinkingDefaults('global:deepseek-v4.1-flash')).toEqual({
      supports_reasoning: true,
      thinking_levels: ['off', 'minimal', 'low', 'medium', 'high'],
      default_thinking_level: null,
    })
    expect(resolveModelThinkingDefaults('gemini-2.5-pro')).toEqual({
      supports_reasoning: true,
      thinking_levels: ['minimal', 'low', 'medium', 'high'],
      default_thinking_level: null,
    })
    expect(resolveModelThinkingDefaults('text-embedding-4')).toEqual({
      supports_reasoning: false,
      thinking_levels: ['off'],
      default_thinking_level: 'off',
    })
    expect(resolveModelThinkingDefaults('my-custom-chat')).toEqual({
      supports_reasoning: false,
      thinking_levels: ['off'],
      default_thinking_level: 'off',
    })
    expect(resolveModelThinkingDefaults('gpt-6.2-astra', { supports_reasoning: false })).toEqual({
      supports_reasoning: false,
      thinking_levels: ['off'],
      default_thinking_level: 'off',
    })
    expect(resolveModelThinkingDefaults('my-custom-chat', { supports_reasoning: true, default_thinking_level: 'medium' })).toEqual({
      supports_reasoning: true,
      thinking_levels: ['off', 'minimal', 'low', 'medium'],
      default_thinking_level: 'medium',
    })
  })
})
