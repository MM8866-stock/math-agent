import type { ProviderApiStyle, ThinkingLevel } from '@/lib/api'
import defaults from './modelFamilyDefaults.json'

interface ProviderPreset {
  id: string
  name: string
  api_url: string
  api_style: ProviderApiStyle
}

export const THINKING_LEVELS: readonly ThinkingLevel[] = ['off', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max']

export const THINKING_LEVEL_LABELS: Record<ThinkingLevel, string> = {
  off: '关闭思考（off）',
  minimal: '极低（minimal）',
  low: '低（low）',
  medium: '中（medium）',
  high: '高（high）',
  xhigh: '超高（xhigh）',
  max: '最大（max）',
}

export const PROVIDER_PRESETS: readonly ProviderPreset[] = [
  { id: 'openai', name: 'OpenAI', api_url: 'https://api.openai.com/v1', api_style: 'responses' },
  { id: 'anthropic', name: 'Anthropic', api_url: 'https://api.anthropic.com/v1', api_style: 'anthropic_messages' },
  { id: 'gemini', name: 'Google Gemini', api_url: 'https://generativelanguage.googleapis.com/v1beta', api_style: 'google_generative_ai' },
  { id: 'deepseek', name: 'DeepSeek', api_url: 'https://api.deepseek.com/v1', api_style: 'chat_completions' },
  { id: 'qwen', name: '阿里云百炼 / Qwen', api_url: 'https://dashscope.aliyuncs.com/compatible-mode/v1', api_style: 'chat_completions' },
  { id: 'openrouter', name: 'OpenRouter', api_url: 'https://openrouter.ai/api/v1', api_style: 'chat_completions' },
  { id: 'ollama', name: '本地 Ollama', api_url: 'http://localhost:11434/v1', api_style: 'chat_completions' },
  { id: 'custom', name: '自定义端点', api_url: '', api_style: 'chat_completions' },
]

interface ModelDefaults {
  context_window: number
  max_output_tokens: number
  supports_chat: boolean
  supports_embeddings: boolean
  supports_images: boolean
}

interface FamilySpec {
  prefixes: string[]
  context_window?: number
  max_output_tokens?: number
  supports_images?: boolean
  max_thinking_level?: ThinkingLevel
  allow_thinking_off?: boolean
}

type DiscoverySpecs = { [K in keyof ModelDefaults]?: ModelDefaults[K] | null }
type ThinkingDiscoverySpecs = Pick<DiscoverySpecs, 'supports_chat' | 'supports_embeddings' | 'supports_images'> & {
  supports_reasoning?: boolean | null
  thinking_levels?: ThinkingLevel[] | null
  default_thinking_level?: ThinkingLevel | null
}
type ModelCapabilities = Pick<ModelDefaults, 'supports_chat' | 'supports_embeddings' | 'supports_images'>
type DeclaredCapabilities = Omit<ModelCapabilities, 'supports_images'> & { supports_images: boolean | null }

export const MODEL_TYPES = [
  { id: 'vision', label: '多模态视觉', capabilities: { supports_chat: true, supports_embeddings: false, supports_images: true } },
  { id: 'text', label: '纯文本', capabilities: { supports_chat: true, supports_embeddings: false, supports_images: false } },
  { id: 'embedding', label: '向量', capabilities: { supports_chat: false, supports_embeddings: true, supports_images: false } },
] as const

export function getModelType(model: DeclaredCapabilities) {
  return MODEL_TYPES.find(({ capabilities }) =>
    model.supports_chat === capabilities.supports_chat
    && model.supports_embeddings === capabilities.supports_embeddings
    && model.supports_images === capabilities.supports_images,
  )
}

export function supportsEmbeddingRequests(apiStyle: ProviderApiStyle) {
  return apiStyle === 'chat_completions' || apiStyle === 'google_generative_ai'
}

export const MAX_MODEL_TOKEN_LIMIT = 1_000_000
export const CHAT_TOKEN_DEFAULTS = defaults.chat

const EMBEDDING_DEFAULTS: ModelDefaults = {
  ...defaults.embedding,
  ...MODEL_TYPES[2].capabilities,
}
const CHAT_DEFAULTS: ModelDefaults = {
  ...CHAT_TOKEN_DEFAULTS,
  ...MODEL_TYPES[0].capabilities,
}

export function isModelTokenLimit(value: number | undefined | null): value is number {
  return typeof value === 'number' && Number.isInteger(value) && value >= 1 && value <= MAX_MODEL_TOKEN_LIMIT
}

function normalizedFamilyId(modelId: string): string {
  // 网关可以通过路径或 global: 前缀标记模型归属，提交时仍使用原始 ID。
  const id = modelId.trim().toLowerCase()
  return (id.split('/').at(-1) || id).replace(/^global:/, '')
}

function isEmbeddingSpec(familyId: string, upstream?: Pick<DiscoverySpecs, 'supports_chat' | 'supports_embeddings' | 'supports_images'>): boolean {
  const nameSuggestsEmbedding = upstream?.supports_images !== true && defaults.embeddingMarkers.some((marker) => familyId.includes(marker))
  return upstream?.supports_chat !== true && (upstream?.supports_embeddings ?? nameSuggestsEmbedding)
}

function findFamilySpec(familyId: string): FamilySpec | undefined {
  return (defaults.families as FamilySpec[]).find(({ prefixes }) => prefixes.some((prefix) => familyId.startsWith(prefix)))
}

/** 生成从最高思考强度向下兼容到 off（或 minimal）的级别列表。 */
export function thinkingLevelsUpTo(maxLevel: ThinkingLevel, allowOff = true): ThinkingLevel[] {
  const index = THINKING_LEVELS.indexOf(maxLevel)
  if (index <= 0) return ['off']
  return THINKING_LEVELS.slice(allowOff ? 0 : 1, index + 1)
}

/** 将模型声明的思考级别按标准强度阶梯去重排序。 */
export function normalizeThinkingLevels(
  levels: readonly ThinkingLevel[] | null | undefined,
  supportsReasoning: boolean | null | undefined,
): ThinkingLevel[] {
  if (!supportsReasoning) return ['off']
  const allowed = new Set(levels ?? [])
  const ordered = THINKING_LEVELS.filter((level) => allowed.has(level))
  return ordered.length ? ordered : ['off']
}

/** 读取模型已配置的最高思考强度。 */
export function maxThinkingLevel(model: {
  thinking_levels?: readonly ThinkingLevel[] | null
  supports_reasoning?: boolean | null
}): ThinkingLevel {
  const levels = normalizeThinkingLevels(model.thinking_levels, model.supports_reasoning)
  return levels[levels.length - 1] ?? 'off'
}

/** 为新模型补齐缺省规格；已保存模型的配置由表单直接读取。 */
export function resolveModelDefaults(modelId: string, upstream?: DiscoverySpecs): ModelDefaults {
  const familyId = normalizedFamilyId(modelId)
  const embedding = isEmbeddingSpec(familyId, upstream)
  const family = embedding ? undefined : findFamilySpec(familyId)
  const specs = embedding ? EMBEDDING_DEFAULTS : { ...CHAT_DEFAULTS, ...family }
  return {
    context_window: isModelTokenLimit(upstream?.context_window)
      ? upstream.context_window : specs.context_window,
    max_output_tokens: isModelTokenLimit(upstream?.max_output_tokens)
      ? upstream.max_output_tokens : specs.max_output_tokens,
    supports_chat: upstream?.supports_chat ?? specs.supports_chat,
    supports_embeddings: upstream?.supports_embeddings ?? specs.supports_embeddings,
    supports_images: upstream?.supports_images ?? (upstream?.supports_chat === false ? false : specs.supports_images),
  }
}

/** 为新模型补齐思考范围默认值；上游已声明或明确关闭推理时保持原值。 */
export function resolveModelThinkingDefaults(
  modelId: string,
  upstream?: ThinkingDiscoverySpecs,
): { supports_reasoning: boolean; thinking_levels: ThinkingLevel[]; default_thinking_level: ThinkingLevel | null } {
  const familyId = normalizedFamilyId(modelId)
  const embedding = isEmbeddingSpec(familyId, upstream)
  if (embedding || upstream?.supports_reasoning === false) {
    return { supports_reasoning: false, thinking_levels: ['off'], default_thinking_level: 'off' }
  }
  const hasExplicitNonOffLevels = Boolean(upstream?.thinking_levels?.some((level) => level !== 'off'))
  if (upstream?.supports_reasoning === true || hasExplicitNonOffLevels) {
    const fallbackLevels = upstream?.default_thinking_level && upstream.default_thinking_level !== 'off'
      ? thinkingLevelsUpTo(upstream.default_thinking_level)
      : (['off'] as ThinkingLevel[])
    const levels = normalizeThinkingLevels(
      upstream?.thinking_levels?.length ? upstream.thinking_levels : fallbackLevels,
      true,
    )
    const defaultLevel = upstream?.default_thinking_level && levels.includes(upstream.default_thinking_level)
      ? upstream.default_thinking_level
      : null
    return { supports_reasoning: true, thinking_levels: levels, default_thinking_level: defaultLevel }
  }
  const family = findFamilySpec(familyId)
  if (family?.max_thinking_level) {
    const levels = thinkingLevelsUpTo(family.max_thinking_level, family.allow_thinking_off ?? true)
    const defaultLevel = upstream?.default_thinking_level && levels.includes(upstream.default_thinking_level)
      ? upstream.default_thinking_level
      : null
    return { supports_reasoning: true, thinking_levels: levels, default_thinking_level: defaultLevel }
  }
  return { supports_reasoning: false, thinking_levels: ['off'], default_thinking_level: 'off' }
}
