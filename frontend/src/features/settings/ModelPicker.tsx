// 模块职责：前端业务功能模块（frontend/src/features/settings/ModelPicker.tsx）。
/**
 * 模块职责：服务商模型选择控件，负责拉取模型列表、翻译失败原因并支持手工填写模型名。
 */

'use client'

import { useRef, useState } from 'react'

import type { ModelProviderModelItemDto, ModelProviderModelsDto } from '@/lib/api'
import { toErrorView } from '@/lib/view-models/errors'

// 后端的 failure_reason 是稳定的机器口径，这里统一翻成管理员能直接行动的说明。
// 所有失败都保留手工填写路径：不少自建网关没有 /models，或者用另一套权限。
const FETCH_FAILURE_TEXT: Record<string, string> = {
  models_endpoint_not_found: '该服务没有 /models 接口，请手工填写模型名。',
  unauthorized: 'API Key 无权读取模型列表，请确认密钥，或手工填写模型名。',
  empty_model_list: '服务返回的模型列表为空，请手工填写模型名。',
  invalid_model_list_response: '服务返回的模型列表无法识别，请手工填写模型名。',
  timeout: '拉取模型列表超时，可稍后重试，或手工填写模型名。',
  connection_error: '无法连接到服务，请检查网络、域名和端口，或手工填写模型名。',
  tls_error: 'TLS 握手失败，请检查 HTTPS 证书和接口地址，或手工填写模型名。',
  upstream_http_error: '服务返回 HTTP 错误，请确认接口格式、请求头与密钥。',
  provider_validation_failed: 'API 地址格式无效或域名无法解析，请检查地址和端口。',
  response_too_large: '模型列表过大已放弃解析，请手工填写模型名。',
  redirect_not_allowed: '服务返回了重定向，出于安全不跟随，请确认 API 地址。',
  api_key_required_for_changed_endpoint: '接口地址变化后需要重新填写 API Key。',
  api_key_unreadable: '已保存的密钥无法解密，请先替换该服务商的 API Key。',
  request_failed: '拉取模型列表失败，请稍后重试，或手工填写模型名。',
}

function failureText(reason: string | null): string {
  if (reason && reason in FETCH_FAILURE_TEXT) return FETCH_FAILURE_TEXT[reason]
  return FETCH_FAILURE_TEXT.request_failed
}

interface ModelPickerProps {
  value: string
  onChange: (value: string) => void
  /** 拉取模型列表；由调用方决定用草稿表单还是已保存服务商的密钥。 */
  onFetch: () => Promise<ModelProviderModelsDto>
  /** 前置条件是否满足（例如已填地址和密钥、或已选服务商）。 */
  canFetch: boolean
  /**
   * 发现结果的归属标识：服务商、API 地址或密钥一变就必须换一个新值。
   * 变化时组件丢弃已缓存的模型列表、提示与在途请求，避免把上一套凭据的
   * 模型留给新的目标。不能依赖 onFetch 的函数身份：内联箭头函数每次渲染
   * 都是新引用，既无法表达「同一目标」也无法表达「换了目标」。
   */
  resetKey?: string | number
  /** 前置条件不满足时的按钮悬停说明。 */
  fetchHint?: string
  label?: string
  placeholder?: string
  disabled?: boolean
  className?: string
}

/**
 * 模型输入：可从服务商拉取列表下拉选择，也可以随时切回手工填写。
 *
 * resetKey 变化时整体重挂载，而不是在渲染期清状态：重挂载会连带丢掉
 * models、hint、manual 和序号 ref，迟到的响应回来时组件实例已经不在，
 * 三条收尾路径都写不到界面上，比逐项清空更彻底也更难写漏。
 */
export function ModelPicker({ resetKey = '', ...props }: ModelPickerProps) {
  return <ModelPickerInner key={String(resetKey)} {...props} />
}

function ModelPickerInner({
  value,
  onChange,
  onFetch,
  canFetch,
  fetchHint = '',
  label = '模型',
  placeholder = '例如 Qwen/Qwen3-Embedding-8B',
  disabled = false,
  className = '',
}: Omit<ModelPickerProps, 'resetKey'>) {
  const [models, setModels] = useState<ModelProviderModelItemDto[]>([])
  const [truncated, setTruncated] = useState(false)
  const [loading, setLoading] = useState(false)
  const [manual, setManual] = useState(false)
  const [hint, setHint] = useState<{ text: string; tone: string } | null>(null)
  // 同一目标内的连续拉取仍要防迟到响应：递增序号后，旧那一轮整轮作废。
  const sequence = useRef(0)

  const fetchModels = async () => {
    const current = sequence.current + 1
    sequence.current = current
    setLoading(true)
    setHint(null)
    try {
      const result = await onFetch()
      if (sequence.current !== current) return
      if (result.status === 'success' && result.models.length) {
        setModels(result.models)
        setTruncated(result.truncated)
        setManual(false)
        setHint({
          text: result.truncated
            ? `已获取 ${result.models.length} 个模型（上游数量过多，列表已截断）。`
            : `已获取 ${result.models.length} 个模型。`,
          tone: 'text-emerald-700',
        })
        return
      }
      // 失败或空结果时保留上一次成功的列表：/models 时好时坏的网关很常见，
      // 直接清空会把用户已经选好的模型和可选项一起弄丢。目标真的变了时，
      // 上面的 resetKey 分支已经清过一轮。
      setHint({ text: failureText(result.failure_reason), tone: 'text-amber-700' })
      setManual((previous) => previous || models.length === 0)
    } catch (fetchError) {
      if (sequence.current !== current) return
      setHint({ text: toErrorView(fetchError).message, tone: 'text-red-700' })
      setManual((previous) => previous || models.length === 0)
    } finally {
      if (sequence.current === current) setLoading(false)
    }
  }

  const listMode = models.length > 0 && !manual
  // 已填的模型名可能不在列表里（手工填过、或上游列表被截断），补一个选项避免被清空。
  const extraOption = listMode && value && !models.some((item) => item.id === value) ? value : ''

  return (
    <div className={`grid gap-1 text-sm ${className}`}>
      <div className="flex items-center justify-between gap-2">
        <span className="font-medium text-slate-800">{label}</span>
        <div className="flex items-center gap-2">
          {listMode ? (
            <button
              type="button"
              disabled={disabled || loading}
              onClick={() => setManual(true)}
              className="text-xs text-slate-600 underline hover:text-slate-950 disabled:opacity-50"
            >
              手工填写
            </button>
          ) : null}
          {manual && models.length > 0 ? (
            <button
              type="button"
              disabled={disabled || loading}
              onClick={() => setManual(false)}
              className="text-xs text-slate-600 underline hover:text-slate-950 disabled:opacity-50"
            >
              从列表选择
            </button>
          ) : null}
          <span className="inline-flex" title={!canFetch ? fetchHint : undefined}>
            <button
              type="button"
              disabled={disabled || loading || !canFetch}
              onClick={() => void fetchModels()}
              className="text-xs text-slate-600 underline hover:text-slate-950 disabled:cursor-not-allowed disabled:no-underline disabled:opacity-40"
            >
              {loading ? '获取中' : models.length ? '重新获取' : '获取模型列表'}
            </button>
          </span>
        </div>
      </div>
      {listMode ? (
        <select
          aria-label={label}
          value={value}
          disabled={disabled || loading}
          onChange={(event) => onChange(event.target.value)}
          className="rounded-lg border border-slate-300 bg-white px-3 py-2 font-normal"
        >
          <option value="">请选择</option>
          {extraOption ? <option value={extraOption}>{extraOption}（手工填写）</option> : null}
          {models.map((item) => (
            <option key={item.id} value={item.id}>
              {item.owned_by ? `${item.id} · ${item.owned_by}` : item.id}
            </option>
          ))}
        </select>
      ) : (
        <input
          aria-label={label}
          value={value}
          disabled={disabled || loading}
          placeholder={placeholder}
          onChange={(event) => onChange(event.target.value)}
          className="rounded-lg border border-slate-300 bg-white px-3 py-2 font-normal"
        />
      )}
      {hint ? <p className={`text-xs ${hint.tone}`}>{hint.text}</p> : null}
      {manual && models.length > 0 ? (
        <p className="text-xs text-slate-500">已保留上一次获取到的 {models.length} 个模型，可切回列表选择。</p>
      ) : null}
      {listMode && truncated ? (
        <p className="text-xs text-slate-500">列表已截断，需要的模型不在其中时可改用手工填写。</p>
      ) : null}
    </div>
  )
}
