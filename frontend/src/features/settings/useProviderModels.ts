// 模块职责：前端业务功能模块（frontend/src/features/settings/useProviderModels.ts）。
/**
 * 模块职责：服务商模型清单的发现与缓存 Hook。
 */

'use client'

import { useCallback, useEffect, useMemo, useRef, useState } from 'react'

import {
  discoverModelProviderModels,
  type ModelProviderDto,
  type ModelProviderModelDiscoveryRequestDto,
  type ModelProviderModelItemDto,
  type ProviderApiStyle,
} from '@/lib/api'
import { toErrorView } from '@/lib/view-models/errors'

/** 模型发现状态：加载中/就绪/失败，以及模型列表与数据来源（远端或缓存）。 */
export type ProviderModelsState = {
  status: 'idle' | 'loading' | 'ready' | 'error'
  error?: string
  truncated?: boolean
} & (
  | { source: 'cache'; models: ModelProviderDto['models'] }
  | { source?: 'remote'; models: ModelProviderModelItemDto[] }
)

interface DiscoveryForm {
  apiUrl: string
  apiKey: string
  apiStyle: ProviderApiStyle
  headers: Record<string, string>
}

interface DiscoveryOptions {
  /** 是否在目标变更时自动拉取模型列表；换址保留密钥时关闭，仅允许用户显式点击获取。 */
  autoDiscover?: boolean
  /** 仅在用户显式点击获取列表且换址复用已保存密钥时置 true。 */
  confirmReuseApiKey?: boolean
}

const IDLE: ProviderModelsState = { status: 'idle', models: [] }
const DEBOUNCE_MS = 600

const DISCOVERY_FAILURE_TEXT: Record<string, string> = {
  api_key_required_for_changed_endpoint: '请替换 API Key，或在模型发现、连接测试或保存时确认复用已保存的密钥。',
  api_key_unreadable: '已保存的 API Key 无法读取，请替换密钥后重试。',
  headers_required_for_changed_endpoint: '接口地址变化后需要重新填写或移除已保存的自定义请求头。',
  connection_error: '无法连接到服务，请检查网络、域名和端口。',
  empty_model_list: '服务返回的模型列表为空。',
  invalid_model_list_response: '服务返回的模型列表无法识别。',
  models_endpoint_not_found: '该服务没有可用的模型列表接口，仍可手工添加模型。',
  provider_validation_failed: '接口地址格式无效或域名无法解析，请检查地址和端口。',
  redirect_not_allowed: '服务返回了重定向，安全网关不会跟随。',
  response_too_large: '模型列表响应超过安全上限。',
  request_failed: '获取模型列表失败，请检查服务配置后重试。',
  timeout: '获取模型列表超时，请稍后重试。',
  tls_error: 'TLS 握手失败，请检查 HTTPS 证书和接口地址。',
  unauthorized: 'API Key 无权读取模型列表，请确认密钥或请求头。',
  upstream_http_error: '服务返回 HTTP 错误，请确认接口格式、请求头和密钥。',
}

function discoveryFailureText(reason: string | null | undefined) {
  if (reason && reason in DISCOVERY_FAILURE_TEXT) return DISCOVERY_FAILURE_TEXT[reason]
  return DISCOVERY_FAILURE_TEXT.request_failed
}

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
  options?: DiscoveryOptions,
) {
  const autoDiscover = options?.autoDiscover ?? true
  const confirmReuseApiKey = Boolean(options?.confirmReuseApiKey)
  const target = useMemo(
    () => ({
      apiUrl: form.apiUrl,
      apiKey: form.apiKey,
      apiStyle: form.apiStyle,
      headers: form.headers,
      providerId: provider?.id,
      confirmReuseApiKey,
    }),
    [confirmReuseApiKey, form.apiKey, form.apiStyle, form.apiUrl, form.headers, provider?.id],
  )
  type TargetResult = { target: typeof target; state: ProviderModelsState }
  const [initial] = useState<TargetResult>(() => ({
    target,
    state: provider?.models.length ? { status: 'ready', models: provider.models, source: 'cache' } : IDLE,
  }))
  const [result, setResult] = useState<TargetResult | null>(null)
  const requestSequence = useRef(0)
  const cached = target === initial.target ? initial.state : IDLE
  const canRequest = active && canDiscover(target.apiUrl)
  const state = canRequest ? (result?.target === target ? result.state : cached) : IDLE

  const run = useCallback(async (requestId: number, explicit: boolean) => {
    if (requestId !== requestSequence.current) return
    setResult((current) => ({
      target,
      state: { ...(current?.target === target ? current.state : cached), status: 'loading', error: undefined },
    }))
    const reportFailed = (error: string) => {
      setResult((current) => ({
        target,
        state: { ...(current?.target === target ? current.state : cached), status: 'error', error },
      }))
    }
    try {
      const payload: ModelProviderModelDiscoveryRequestDto = {
        api_url: target.apiUrl.trim(),
        api_key: target.apiKey.trim() || undefined,
        api_style: target.apiStyle,
        headers: target.headers,
        provider_id: target.providerId,
        ...(explicit && target.confirmReuseApiKey ? { confirm_reuse_api_key: true } : {}),
      }
      const result = await discoverModelProviderModels(payload)
      if (requestId !== requestSequence.current) return
      if (result.status === 'success' && result.models.length) {
        setResult({
          target,
          state: {
            status: 'ready',
            models: result.models,
            truncated: result.truncated,
            source: 'remote',
          },
        })
        return
      }
      reportFailed(discoveryFailureText(result.failure_reason))
    } catch (error) {
      if (requestId !== requestSequence.current) return
      reportFailed(toErrorView(error).message)
    }
  }, [cached, target])

  const immediate = target === initial.target && Boolean(target.providerId && !target.apiKey)
  useEffect(() => {
    if (!canRequest || !autoDiscover) {
      return () => {
        requestSequence.current += 1
      }
    }
    const requestId = ++requestSequence.current
    const timer = window.setTimeout(() => void run(requestId, false), immediate ? 0 : DEBOUNCE_MS)
    return () => {
      window.clearTimeout(timer)
      requestSequence.current += 1
    }
  }, [autoDiscover, canRequest, immediate, run])

  const reload = () => {
    if (!canRequest) return
    void run(++requestSequence.current, true)
  }

  return {
    ...state,
    reload,
    canReload: canRequest && state.status !== 'loading',
  }
}
