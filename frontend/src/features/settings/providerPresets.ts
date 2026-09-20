/**
 * 服务商预设目录：与 PI-Desktop 的 NAMED_ENDPOINT_PRESETS 同源。
 *
 * 添加服务商时只选“服务”，名称与 API 地址由预设决定，用户只需粘贴密钥；
 * 自定义服务才要求手填名称与地址。预设只保留 OpenAI 兼容的
 * chat/completions 服务——后端网关只会用 Bearer 访问 {base}/chat/completions
 * 与 {base}/embeddings，Anthropic Messages、Gemini 原生等协议无法工作。
 */

export const CUSTOM_SERVICE = 'custom'

export interface NamedEndpointPreset {
  id: string
  /** 落库到 model_providers.provider_type。 */
  providerType: string
  name: string
  baseUrl: string
  aliases?: readonly string[]
}

export const NAMED_ENDPOINT_PRESETS: readonly NamedEndpointPreset[] = [
  {
    id: 'openai',
    providerType: 'openai',
    name: 'OpenAI',
    baseUrl: 'https://api.openai.com/v1',
  },
  {
    id: 'deepseek',
    providerType: 'deepseek',
    name: 'DeepSeek',
    baseUrl: 'https://api.deepseek.com',
  },
  {
    id: 'siliconflow-cn',
    providerType: 'siliconflow',
    name: 'SiliconFlow (China)',
    baseUrl: 'https://api.siliconflow.cn/v1',
    aliases: ['siliconflow'],
  },
  {
    id: 'zhipuai',
    providerType: 'zhipuai',
    name: 'Zhipu AI',
    baseUrl: 'https://open.bigmodel.cn/api/paas/v4',
    aliases: ['zhipu', 'bigmodel'],
  },
  {
    id: 'zhipuai-coding-plan',
    providerType: 'zhipuai-coding-plan',
    name: 'Zhipu AI Coding Plan',
    baseUrl: 'https://open.bigmodel.cn/api/coding/paas/v4',
    aliases: ['zai-coding-cn'],
  },
  {
    id: 'zai',
    providerType: 'zai',
    name: 'Z.AI',
    baseUrl: 'https://api.z.ai/api/paas/v4',
  },
  {
    id: 'zai-coding-plan',
    providerType: 'zai-coding-plan',
    name: 'Z.AI Coding Plan',
    baseUrl: 'https://api.z.ai/api/coding/paas/v4',
  },
  {
    id: 'alibaba-cn',
    providerType: 'alibaba-cn',
    name: 'Alibaba (China)',
    baseUrl: 'https://dashscope.aliyuncs.com/compatible-mode/v1',
    aliases: ['dashscope', 'qwen'],
  },
  {
    id: 'moonshotai-cn',
    providerType: 'moonshotai-cn',
    name: 'Moonshot AI (China)',
    baseUrl: 'https://api.moonshot.cn/v1',
    aliases: ['moonshot', 'kimi'],
  },
  {
    id: 'volcengine',
    providerType: 'volcengine',
    name: 'Volcengine Ark',
    baseUrl: 'https://ark.cn-beijing.volces.com/api/v3',
    aliases: ['doubao', 'ark'],
  },
  {
    id: 'minimax-cn-openai',
    providerType: 'minimax-cn',
    name: 'MiniMax (OpenAI)',
    baseUrl: 'https://api.minimaxi.com/v1',
    aliases: ['minimax', 'minimax-openai'],
  },
  {
    id: 'xiaomi',
    providerType: 'xiaomi',
    name: 'Xiaomi',
    baseUrl: 'https://api.xiaomimimo.com/v1',
    aliases: ['mimo', 'xiaomimimo'],
  },
  {
    id: 'openrouter',
    providerType: 'openrouter',
    name: 'OpenRouter',
    baseUrl: 'https://openrouter.ai/api/v1',
  },
  {
    id: 'groq',
    providerType: 'groq',
    name: 'Groq',
    baseUrl: 'https://api.groq.com/openai/v1',
  },
  {
    id: 'xai',
    providerType: 'xai',
    name: 'xAI',
    baseUrl: 'https://api.x.ai/v1',
  },
  {
    id: 'mistral',
    providerType: 'mistral',
    name: 'Mistral',
    baseUrl: 'https://api.mistral.ai/v1',
  },
  {
    id: 'togetherai',
    providerType: 'togetherai',
    name: 'Together AI',
    baseUrl: 'https://api.together.xyz/v1',
    aliases: ['together'],
  },
  {
    id: 'fireworks-ai',
    providerType: 'fireworks-ai',
    name: 'Fireworks',
    baseUrl: 'https://api.fireworks.ai/inference/v1',
    aliases: ['fireworks'],
  },
]

/** 规范化端点地址，用于预设匹配（忽略协议大小写与结尾斜杠）。 */
export function normalizeEndpointUrl(value: string | undefined): string | undefined {
  const raw = value?.trim()
  if (!raw) return undefined
  try {
    const parsed = new URL(raw)
    const pathname = parsed.pathname.replace(/\/+$/, '')
    return `${parsed.protocol.toLowerCase()}//${parsed.host.toLowerCase()}${pathname}`
  } catch {
    return raw.replace(/\/+$/, '').toLowerCase()
  }
}

function normalizedProviderType(value: string | undefined): string {
  return (value ?? '').trim().toLowerCase().replace(/_/g, '-')
}

function presetByUrl(url: string): NamedEndpointPreset | undefined {
  const exact = NAMED_ENDPOINT_PRESETS.find(
    (preset) => normalizeEndpointUrl(preset.baseUrl) === url,
  )
  if (exact) return exact
  // 同一站点可能有正式版与 Coding Plan 两个路径，按路径区分。
  if (url.includes('open.bigmodel.cn')) {
    return NAMED_ENDPOINT_PRESETS.find((preset) =>
      preset.id === (url.includes('/coding/') ? 'zhipuai-coding-plan' : 'zhipuai'),
    )
  }
  if (url.includes('api.z.ai')) {
    return NAMED_ENDPOINT_PRESETS.find((preset) =>
      preset.id === (url.includes('/coding/') ? 'zai-coding-plan' : 'zai'),
    )
  }
  return undefined
}

/** 由已存服务商或草稿反查命中的预设；地址优先，避免 Coding Plan 误判。 */
export function matchNamedPreset(input: {
  providerType?: string
  baseUrl?: string
}): NamedEndpointPreset | undefined {
  const url = normalizeEndpointUrl(input.baseUrl)
  if (url) {
    const byUrl = presetByUrl(url)
    if (byUrl) return byUrl
  }
  const key = normalizedProviderType(input.providerType)
  if (!key || key === CUSTOM_SERVICE) return undefined
  return NAMED_ENDPOINT_PRESETS.find(
    (preset) =>
      preset.providerType === key || preset.aliases?.includes(key) || preset.id === key,
  )
}

const BASE_URL_ISSUE = 'invalid' as const
export type BaseUrlIssue = typeof BASE_URL_ISSUE

/** 预设地址直接来自目录，只有自定义地址需要校验。 */
export function getBaseUrlIssue(value: string): BaseUrlIssue | null {
  const trimmed = value.trim()
  if (!trimmed) return null
  try {
    const parsed = new URL(trimmed)
    if (
      !['http:', 'https:'].includes(parsed.protocol) ||
      !parsed.hostname ||
      parsed.username ||
      parsed.password ||
      parsed.search ||
      parsed.hash
    ) {
      return BASE_URL_ISSUE
    }
    return null
  } catch {
    return BASE_URL_ISSUE
  }
}

function endpointPathSuffixes(): string[] {
  // 后端网关按 {base}/chat/completions 与 {base}/embeddings 拼接，两类后缀都剥掉。
  return ['/chat/completions', '/embeddings', '/models']
}

/** 允许粘贴完整接口地址：落库前去掉接口后缀，只留服务根地址。 */
export function normalizeBaseUrlInput(value: string): string {
  const trimmed = value.trim()
  if (!trimmed || getBaseUrlIssue(trimmed)) return trimmed
  let normalized = trimmed.replace(/\/+$/, '')
  const suffixes = endpointPathSuffixes().sort((left, right) => right.length - left.length)
  for (const suffix of suffixes) {
    if (normalized.toLowerCase().endsWith(suffix)) {
      normalized = normalized.slice(0, -suffix.length).replace(/\/+$/, '')
      break
    }
  }
  return normalized || trimmed
}

/** 一行主机摘要，让用户确认选中的服务指向哪里。 */
export function endpointHost(url: string): string {
  try {
    const parsed = new URL(url)
    return `${parsed.host}${parsed.pathname.replace(/\/+$/, '')}`
  } catch {
    return url
  }
}
