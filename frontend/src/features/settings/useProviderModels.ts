'use client'

import { useEffect, useMemo, useRef, useState } from 'react'

import {
  discoverModelProviderModels,
  type ModelProviderDto,
  type ModelProviderModelItemDto,
  type ProviderApiStyle,
} from '@/lib/api'
import { toErrorView } from '@/lib/view-models/errors'

export interface ProviderModelsState {
  status: 'idle' | 'loading' | 'ready' | 'error'
  models: ModelProviderModelItemDto[]
  error?: string
  truncated?: boolean
  source?: 'remote' | 'cache'
}

interface DiscoveryForm {
  apiUrl: string
  apiKey: string
  apiStyle: ProviderApiStyle
  headers: Record<string, string>
}

const IDLE: ProviderModelsState = { status: 'idle', models: [] }
const DEBOUNCE_MS = 600

function canDiscover(value: string) {
  try {
    const parsed = new URL(value.trim())
    return (parsed.protocol === 'http:' || parsed.protocol === 'https:') && Boolean(parsed.hostname)
  } catch {
    return false
  }
}

/**
 * 自定义端点的模型发现状态机。
 *
 * 地址、密钥、接口格式或请求头变更即换目标：旧列表和迟到请求都作废；同一目标
 * 的临时请求失败则保留最后一次成功列表。列表只来自用户填写的端点，从不走预设或 catalog。
 */
export function useProviderModels(
  active: boolean,
  form: DiscoveryForm,
  provider?: ModelProviderDto | null,
) {
  const [state, setState] = useState<ProviderModelsState>(() => provider?.models.length
    ? {
      status: 'ready',
      models: provider.models.map((model) => ({ ...model, owned_by: null, source: 'cache' })),
      source: 'cache',
    }
    : IDLE)
  const requestSequence = useRef(0)
  const targetRef = useRef<string | null>(null)
  const stateRef = useRef(state)

  // ref 只在 effect 中同步，避免在 render 期间写 ref；reload 与异步收尾仍能读取缓存。
  useEffect(() => {
    stateRef.current = state
  }, [state])

  const headersKey = useMemo(() => JSON.stringify(form.headers), [form.headers])
  const params = useMemo(
    () => ({
      active,
      apiUrl: form.apiUrl,
      apiKey: form.apiKey,
      apiStyle: form.apiStyle,
      headers: form.headers,
      providerId: provider?.id,
    }),
    [active, form.apiKey, form.apiStyle, form.apiUrl, form.headers, provider?.id],
  )
  // 密钥是发现目标的一部分：换钥后绝不能把旧凭据的模型列表继续用于新凭据。
  const targetKey = `${params.apiUrl.trim()}|${params.apiKey}|${params.apiStyle}|${headersKey}|${params.providerId || ''}`

  const run = async (
    requestId: number,
    params: DiscoveryForm & { active: boolean; providerId?: string },
    cached: ProviderModelsState,
  ) => {
    if (requestId !== requestSequence.current) return
    if (!params.active || !canDiscover(params.apiUrl)) return
    setState((current) => ({ ...current, status: 'loading', error: undefined }))
    try {
      const result = await discoverModelProviderModels({
        api_url: params.apiUrl.trim(),
        api_key: params.apiKey.trim() || undefined,
        api_style: params.apiStyle,
        headers: params.headers,
        provider_id: params.providerId,
      })
      if (requestId !== requestSequence.current) return
      if (result.status === 'success' && result.models.length) {
        setState({
          status: 'ready',
          models: result.models,
          truncated: result.truncated,
          source: 'remote',
        })
        return
      }
      setState({
        status: 'error',
        models: cached.models,
        error: result.failure_reason || '模型列表为空。',
        truncated: cached.truncated,
        source: cached.models.length ? cached.source : undefined,
      })
    } catch (error) {
      if (requestId !== requestSequence.current) return
      setState({
        status: 'error',
        models: cached.models,
        error: toErrorView(error).message,
        truncated: cached.truncated,
        source: cached.models.length ? cached.source : undefined,
      })
    }
  }

  useEffect(() => {
    const changed = targetRef.current !== null && targetRef.current !== targetKey
    targetRef.current = targetKey
    if (!params.active || !canDiscover(params.apiUrl)) {
      requestSequence.current += 1
      // 延迟到 effect 之外更新，避免 React 的同步 effect-state lint 规则；同时作废在途请求。
      const timer = window.setTimeout(() => setState(IDLE), 0)
      return () => window.clearTimeout(timer)
    }
    const requestId = ++requestSequence.current
    const immediate = Boolean(params.providerId && !params.apiKey && !changed)
    const cached = changed ? IDLE : stateRef.current
    const timer = window.setTimeout(() => {
      if (changed) setState(IDLE)
      void run(requestId, params, cached)
    }, immediate ? 0 : DEBOUNCE_MS)
    return () => window.clearTimeout(timer)
  }, [params, targetKey])

  const reload = () => {
    if (!params.active || !canDiscover(params.apiUrl)) return
    const requestId = ++requestSequence.current
    void run(requestId, params, stateRef.current)
  }

  return {
    ...state,
    reload,
    canReload: params.active && canDiscover(params.apiUrl) && state.status !== 'loading',
  }
}
